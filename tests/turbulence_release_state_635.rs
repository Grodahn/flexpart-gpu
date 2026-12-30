//! Common turbulent release state on the device before the first turbulence dispatch (#635).
//!
//! The declared state is `fixtures/turbulence/release-state-635-v1/handoff.json`. Its owner,
//! `scripts/turbulence/release_state.py`, derives and admits it from the original FLEXPART 11.2
//! `init_particle`. This test writes the state into the candidate particles, reads it back from the
//! buffer that the production kernel then uses, and runs both registered #630 schedules.
//!
//! Validation only. `Particle::new`, and with it every production release, keeps its zero state.

#[path = "support/gpu_context.rs"]
mod gpu_context;
#[path = "support/prescribed_pbl.rs"]
mod prescribed_pbl;

use std::path::Path;

use flexpart_gpu::content_digest::sha256_hex;
use flexpart_gpu::gpu::evidence::{
    GpuAdapterEvidence, GpuCalculationPath, GpuExecutionEvidence, GpuExecutionStatus,
};
use flexpart_gpu::gpu::{
    compute_hanna_params_gpu, encode_langevin_fused_gpu, GpuContext, LangevinFusedDispatchKernel,
    ParticleBuffers,
};
use flexpart_gpu::particle_identity::LogicalParticlePopulation;
use flexpart_gpu::particles::{Particle, ParticleInit, MAX_SPECIES};
use flexpart_gpu::pbl::{HannaParams, PblState};
use flexpart_gpu::physics::LangevinStep;
use prescribed_pbl::prescribed_pbl;
use serde::Deserialize;
use serde_json::{json, Value};

const FIXTURE: &str = "fixtures/turbulence/release-state-635-v1";
const REPORT: &str = "target/ci-gate/release-state-635/device.json";
/// Outer interval of every #630 arm [s].
const OUTER_INTERVAL_S: u32 = 300;
const PHILOX_KEY: [u32; 2] = [3_737_180_555, 305_419_896];
const PRODUCTION_SHADERS: &str = concat!(
    include_str!("../src/shaders/hanna_profiles.wgsl"),
    include_str!("../src/shaders/langevin_update.wgsl"),
    include_str!("../src/shaders/turbulence_lane_inputs.wgsl"),
    include_str!("../src/shaders/langevin_fused.wgsl"),
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct DeclaredParticle {
    logical_id: u32,
    profile: String,
    release_time: i32,
    height_agl: f32,
    turb_u: f32,
    turb_v: f32,
    w_over_sigw: f32,
    sigma_w: f32,
    reflection_sign: i32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Profile {
    ust: f32,
    wst: f32,
    ol: f32,
    h: f32,
}

#[derive(Deserialize)]
struct Schedule {
    id: String,
    local_step_s: u32,
    substeps: u32,
}

struct Handoff {
    bytes: Vec<u8>,
    names: Vec<String>,
    profiles: Vec<Profile>,
    particles: Vec<DeclaredParticle>,
    canonical: Vec<String>,
}

fn fixture(name: &str) -> (Vec<u8>, Value) {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join(FIXTURE)
        .join(name);
    let bytes = std::fs::read(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()));
    let value = serde_json::from_slice(&bytes).expect("JSON");
    (bytes, value)
}

fn read_handoff() -> Handoff {
    let (bytes, value) = fixture("handoff.json");
    assert_eq!(value["schema"], "flexpart-gpu.common-release-state.v1");
    let profiles = value["profiles"].as_object().expect("profiles");
    Handoff {
        bytes,
        names: profiles.keys().cloned().collect(),
        profiles: profiles
            .values()
            .map(|profile| Profile::deserialize(profile).expect("complete profile"))
            .collect(),
        particles: Vec::deserialize(&value["particles"]).expect("complete particles"),
        canonical: Vec::deserialize(&value["canonical"]).expect("canonical records"),
    }
}

fn read_schedules() -> Vec<Schedule> {
    let (_, registration) = fixture("registration.json");
    Vec::deserialize(&registration["schedules"]).expect("schedules")
}

impl Handoff {
    fn cell(&self, particle: &DeclaredParticle) -> usize {
        self.names
            .iter()
            .position(|name| *name == particle.profile)
            .expect("declared profile")
    }

    /// The state that the production release gives: `Particle::new` with its logical ID.
    fn production_release(&self) -> Vec<Particle> {
        self.particles
            .iter()
            .map(|declared| {
                let mut particle = Particle::new(&ParticleInit {
                    cell_x: i32::try_from(self.cell(declared)).unwrap(),
                    cell_y: 0,
                    pos_x: 0.0,
                    pos_y: 0.0,
                    pos_z: declared.height_agl,
                    mass: [1.0; MAX_SPECIES],
                    release_point: 0,
                    class: 0,
                    time: declared.release_time,
                });
                particle.pad0 = declared.logical_id;
                particle
            })
            .collect()
    }

    /// The candidate injection point: the four turbulence words of the released particle.
    fn common_release(&self) -> Vec<Particle> {
        let mut particles = self.production_release();
        for (particle, declared) in particles.iter_mut().zip(&self.particles) {
            particle.turb_u = declared.turb_u;
            particle.turb_v = declared.turb_v;
            particle.turb_w = declared.w_over_sigw;
            particle.cbt = declared.reflection_sign;
        }
        particles
    }

    fn boundary_layer(&self) -> PblState {
        let mut state = PblState::new(self.profiles.len(), 1);
        for (index, profile) in self.profiles.iter().enumerate() {
            state.ustar[[index, 0]] = profile.ust;
            state.wstar[[index, 0]] = profile.wst;
            state.oli[[index, 0]] = 1.0 / profile.ol;
            state.hmix[[index, 0]] = profile.h;
        }
        state
    }
}

/// The start record in the canonical format of the handoff.
fn canonical(particle: &Particle) -> String {
    format!(
        "{} {} {:08x} {:08x} {:08x} {:08x} {}",
        particle.pad0,
        particle.time_mem,
        particle.pos_z.to_bits(),
        particle.turb_u.to_bits(),
        particle.turb_v.to_bits(),
        particle.turb_w.to_bits(),
        particle.cbt
    )
}

fn canonical_rows(particles: &[Particle]) -> Vec<String> {
    particles.iter().map(canonical).collect()
}

/// Accepts a readback only if every start record equals the declared one.
fn admit(handoff: &Handoff, rows: &[String]) -> Result<(), Vec<u32>> {
    assert_eq!(rows.len(), handoff.canonical.len(), "incomplete readback");
    let rejected: Vec<u32> = handoff
        .particles
        .iter()
        .zip(rows.iter().zip(&handoff.canonical))
        .filter(|(_, (row, declared))| row != declared)
        .map(|(particle, _)| particle.logical_id)
        .collect();
    if rejected.is_empty() {
        Ok(())
    } else {
        Err(rejected)
    }
}

fn upload(ctx: &GpuContext, particles: &[Particle]) -> ParticleBuffers {
    let count = u64::try_from(particles.len()).unwrap();
    let population = LogicalParticlePopulation::new(count).expect("population");
    ParticleBuffers::from_logical_particles(ctx, particles, population).expect("logical particles")
}

fn read_back(ctx: &GpuContext, buffers: &ParticleBuffers) -> Vec<Particle> {
    pollster::block_on(buffers.download_particles(ctx)).expect("readback")
}

struct ScheduleRun {
    start: Vec<String>,
    profile: Vec<HannaParams>,
    after: Vec<String>,
}

/// Reads the start state, then runs the production kernel over one outer interval.
fn run_schedule(
    ctx: &GpuContext,
    pbl: &PblState,
    particles: &[Particle],
    schedule: &Schedule,
) -> ScheduleRun {
    let buffers = upload(ctx, particles);
    let start = canonical_rows(&read_back(ctx, &buffers));
    let lanes = prescribed_pbl(ctx, pbl, particles);
    let profile = pollster::block_on(compute_hanna_params_gpu(ctx, &buffers, &lanes.inputs()))
        .expect("Hanna profile");
    let kernel = LangevinFusedDispatchKernel::new(ctx);
    let step = LangevinStep {
        dt_seconds: schedule.local_step_s as f32,
        rho_grad_over_rho: 0.0,
        n_substeps: schedule.substeps,
    };
    assert_eq!(OUTER_INTERVAL_S % schedule.local_step_s, 0);
    for index in 0..OUTER_INTERVAL_S / schedule.local_step_s {
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        encode_langevin_fused_gpu(
            ctx,
            &buffers,
            &lanes.inputs(),
            step,
            PHILOX_KEY,
            [0, index, 0, 0],
            &kernel,
            &mut encoder,
        )
        .expect("dispatch");
        ctx.queue.submit(Some(encoder.finish()));
    }
    ScheduleRun {
        start,
        profile,
        after: canonical_rows(&read_back(ctx, &buffers)),
    }
}

fn write_report(ctx: &GpuContext, handoff: &Handoff, schedules: &[Value], zero: &[String]) {
    let execution = GpuExecutionEvidence {
        status: GpuExecutionStatus::Passed,
        calculation_path: GpuCalculationPath::WgslDevice,
        adapter: Some(GpuAdapterEvidence::from_context(ctx)),
        failure: None,
        skip_reason: None,
    };
    let report = json!({
        "schema": "flexpart-gpu.release-state-device.v1",
        "scope": "start state and its schedule independence; no comparison of the turbulence and no parity verdict",
        "handoff_sha256": sha256_hex(&handoff.bytes),
        "shader_sha256": sha256_hex(PRODUCTION_SHADERS.replace("\r\n", "\n").as_bytes()),
        "execution": execution,
        "schedules": schedules,
        "zero_state_control": zero,
    });
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join(REPORT);
    std::fs::create_dir_all(path.parent().unwrap()).expect("report directory");
    let mut bytes = serde_json::to_vec_pretty(&report).expect("report");
    bytes.push(b'\n');
    std::fs::write(path, bytes).expect("report");
}

#[test]
fn test_release_state_readback_is_independent_of_the_schedule() {
    let ctx = gpu_context::open().expect("device execution required");
    let handoff = read_handoff();
    let schedules = read_schedules();
    assert_eq!(schedules.len(), 2);
    let pbl = handoff.boundary_layer();

    let particles = handoff.common_release();
    let runs: Vec<ScheduleRun> = schedules
        .iter()
        .map(|schedule| run_schedule(&ctx, &pbl, &particles, schedule))
        .collect();
    for (schedule, run) in schedules.iter().zip(&runs) {
        assert_eq!(admit(&handoff, &run.start), Ok(()), "{}", schedule.id);
        for (declared, row) in handoff.particles.iter().zip(&run.profile) {
            let profile = &handoff.profiles[handoff.cell(declared)];
            assert_eq!(
                [row.ust, row.wst, row.ol, row.h],
                [profile.ust, profile.wst, profile.ol, profile.h],
                "the device uses another profile"
            );
            // Registered #500 profile rule.
            let error = (row.sigw - declared.sigma_w).abs();
            assert!(error <= 1.0e-9 || error <= 1.0e-4 * declared.sigma_w);
        }
        // Without a change the readback could show the state of an unused buffer.
        for (start, after) in run.start.iter().zip(&run.after) {
            assert_ne!(start, after, "{}: turbulence did not advance", schedule.id);
        }
    }
    assert_eq!(runs[0].start, runs[1].start);
    for (first, second) in runs[0].after.iter().zip(&runs[1].after) {
        assert_ne!(first, second, "the schedules are not active");
    }

    let zero = canonical_rows(&read_back(
        &ctx,
        &upload(&ctx, &handoff.production_release()),
    ));
    let every_id: Vec<u32> = handoff.particles.iter().map(|p| p.logical_id).collect();
    assert_eq!(admit(&handoff, &zero), Err(every_id));

    let rows: Vec<Value> = schedules
        .iter()
        .zip(&runs)
        .map(|(schedule, run)| {
            let sigma: Vec<[f32; 3]> = run
                .profile
                .iter()
                .map(|row| [row.sigu, row.sigv, row.sigw])
                .collect();
            json!({"id": schedule.id, "local_step_s": schedule.local_step_s, "substeps": schedule.substeps,
                   "start": run.start, "sigma_m_s": sigma, "after": run.after})
        })
        .collect();
    write_report(&ctx, &handoff, &rows, &zero);
    println!(
        "RELEASE-STATE-635: adapter={:?} backend={:?} software_adapter={} start_records={} zero_state_rejected={}",
        ctx.adapter_info().name,
        ctx.adapter_info().backend,
        ctx.is_software_adapter(),
        runs[0].start.len(),
        zero.len()
    );
}
