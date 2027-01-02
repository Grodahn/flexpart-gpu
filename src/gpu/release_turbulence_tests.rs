//! Device controls reusing the phase-1 FLEXPART 11.2 records.

pub(crate) use super::ensemble::OBSERVE_TRANSPORT_NUMBERS;
use super::*;
use crate::gpu::turbulence_inputs::{PrescribedPblSamples, TEST_LANE_RULE};
use crate::gpu::{
    download_buffer_typed, encode_langevin_fused_gpu, evidence::GpuAdapterEvidence,
    LangevinFusedDispatchKernel, PblBuffers,
};
use crate::particle_identity::{LogicalParticleId, LogicalParticlePopulation};
use crate::particles::{Particle, ParticleInit};
use crate::pbl::PblState;
use crate::physics::{philox_counter_add, sample_langevin_noise, LangevinStep, PhiloxRng};
use bytemuck::Zeroable;
use wgpu::util::DeviceExt;

const ORIGINAL_INPUT: &str =
    include_str!("../../fixtures/turbulence/release-ensemble-650-v1/input.txt");
const ORIGINAL_OUTPUT: &str =
    include_str!("../../fixtures/turbulence/release-ensemble-650-v1/output.txt");
const KEY: PhiloxKey = [3737180555, 305419896];
/// Prescribed releases above the mixing height, and what the original made of them.
const ABOVE_INPUT: &str = include_str!("../../fixtures/turbulence/release-above-650-v1/input.txt");
const ABOVE_OUTPUT: &str =
    include_str!("../../fixtures/turbulence/release-above-650-v1/output.txt");
/// Registered rule of a release above the layer (`release-above-650-v1`): relative.
const ABOVE_RULE: f32 = 1e-6;
/// Scale of its horizontal velocity \[m/s\].
const ABOVE_SCALE_M_S: f32 = 0.3;

/// Production shader with the numbers of the row instead of its own.
fn prescribed_shader() -> String {
    let own = "release_normals(particle.logical_id - 1u)";
    assert_eq!(SHADER.matches(own).count(), 1);
    SHADER.replace(
        own,
        "bitcast<vec3<f32>>(vec3<u32>(release.key, release.process_base.x))",
    )
}

/// Words of one release with these numbers, for [`prescribed_shader`].
fn prescribed(epoch: i32, numbers: [f32; 3]) -> [u32; 20] {
    let mut words = params(1, 0, 1, 1, u32::try_from(epoch).unwrap());
    [words[16], words[17], words[12]] = numbers.map(f32::to_bits);
    words
}

/// The registered rule of a release above the layer. Counts the components with the bits of the original.
fn is_above_accepted(state: &Particle, original: [f32; 3], equal: &mut usize) -> bool {
    let found = [state.turb_u, state.turb_v, state.turb_w];
    let pairs = || found.into_iter().zip(original);
    *equal += pairs().filter(|(a, b)| a.to_bits() == b.to_bits()).count();
    pairs()
        .take(2)
        .all(|(a, b)| (a - b).abs() <= ABOVE_RULE * b.abs())
        && found[2].to_bits() == 0
        && original[2].to_bits() == 0
        && state.cbt == 1
}

fn float(word: &str) -> f32 {
    f32::from_bits(u32::from_str_radix(word, 16).unwrap())
}

fn grid_buffers(context: &GpuContext, lines: &[&str]) -> [PblBuffers; 2] {
    std::array::from_fn(|analysis| {
        let mut state = PblState::new(2, 2);
        for (quantity, field) in [
            &mut state.hmix,
            &mut state.ustar,
            &mut state.wstar,
            &mut state.oli,
        ]
        .into_iter()
        .enumerate()
        {
            let corners: Vec<f32> = lines[quantity * 2 + analysis]
                .split_whitespace()
                .map(float)
                .collect();
            // The input fixture lists corners in longitude-fast order.
            for (value, corner) in field.iter_mut().zip([0, 2, 1, 3]) {
                *value = corners[corner];
            }
        }
        PblBuffers::from_state(context, &state).unwrap()
    })
}

fn particle(id: u64, x: f32, y: f32, z: f32, epoch: i32) -> Particle {
    Particle::new_with_logical_id(
        &ParticleInit {
            cell_x: 0,
            cell_y: 0,
            pos_x: x,
            pos_y: y,
            pos_z: z,
            time: epoch,
            mass: [1.0, 0.0, 0.0, 0.0],
            release_point: 0,
            class: 0,
        },
        LogicalParticleId::new(id).unwrap(),
    )
}

/// Identification of an address, no accuracy claim (`device-registration-addendum-1.json`).
pub(crate) const NUMBER_BOUND: f32 = 1e-5;

/// The three numbers of the Philox block at `counter`, calculated on the host.
pub(crate) fn host_numbers(counter: PhiloxCounter, key: PhiloxKey) -> [f32; 3] {
    let noise = sample_langevin_noise(&mut PhiloxRng::new(key, counter));
    [noise.eta_u, noise.eta_v, noise.eta_w]
}

pub(crate) fn same_numbers(observed: [f32; 3], expected: [f32; 3]) -> bool {
    observed
        .into_iter()
        .zip(expected)
        .all(|(a, b)| (a - b).abs() <= NUMBER_BOUND)
}

/// Digest that does not depend on the line ends of the checkout.
fn text_sha256(text: &str) -> String {
    crate::content_digest::sha256_hex(text.replace("\r\n", "\n").as_bytes())
}

/// A release batch on the device after the release stage.
struct Released {
    particles: ParticleBuffers,
    payload: Vec<Particle>,
    status: Vec<u32>,
}

fn dispatch(
    context: &GpuContext,
    kernel: &QueryPass,
    grids: &[PblBuffers; 2],
    resident: &[Particle],
    releases: &[Particle],
    words: [u32; 20],
) -> (Vec<Particle>, Vec<Particle>, Vec<u32>) {
    let released = release(context, kernel, grids, resident, releases, words);
    let particles = pollster::block_on(released.particles.download_particles(context)).unwrap();
    (particles, released.payload, released.status)
}

fn release(
    context: &GpuContext,
    kernel: &QueryPass,
    grids: &[PblBuffers; 2],
    resident: &[Particle],
    releases: &[Particle],
    words: [u32; 20],
) -> Released {
    let population = LogicalParticlePopulation::new(u64::from(words[3])).unwrap();
    let particles = ParticleBuffers::from_logical_particles(context, resident, population).unwrap();
    let payload = context
        .device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("release arithmetic fixture"),
            contents: bytemuck::cast_slice(releases),
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
        });
    let records = RetirementRecords::new(context, resident.len());
    let status = ResidentTransportStatus::new(context, resident.len()).unwrap();
    let stage = ReleaseTurbulence {
        pipeline: kernel.clone(),
        batch: Some(ReleaseProfileBatch {
            grids: std::array::from_fn(|i| bound_grids(&grids[i / 4])[i % 4].clone()),
            words,
        }),
    };
    let mut encoder = context.device.create_command_encoder(&Default::default());
    stage.encode(
        context,
        &payload,
        &particles,
        &status,
        &records,
        &mut encoder,
    );
    let submitted = context.submit(encoder.finish()).unwrap();
    super::super::buffers::wait_for_submission(context, submitted).unwrap();
    let (payload, status) = pollster::block_on(async {
        (
            download_buffer_typed(context, &payload, releases.len(), "initialized release")
                .await
                .unwrap(),
            download_buffer_typed(
                context,
                status.buffer(),
                6 * (resident.len() + 1) + 1,
                "release status",
            )
            .await
            .unwrap(),
        )
    });
    Released {
        particles,
        payload,
        status,
    }
}

/// Address and step of one transport dispatch. The dispatch and the capture metadata use this value.
#[derive(Clone, Copy)]
struct Transport {
    key: PhiloxKey,
    base: PhiloxCounter,
    step: LangevinStep,
}

/// One dispatch of the fused production kernel on the particles that the release stage has left.
fn transport(
    context: &GpuContext,
    kernel: &LangevinFusedDispatchKernel,
    particles: &ParticleBuffers,
    lane: [f32; 4],
    Transport { key, base, step }: Transport,
) -> Vec<Particle> {
    let lanes = PrescribedPblSamples::new(context, &vec![lane; particles.capacity()]);
    let mut encoder = context.device.create_command_encoder(&Default::default());
    encode_langevin_fused_gpu(
        context,
        particles,
        &lanes.inputs(),
        step,
        key,
        base,
        kernel,
        &mut encoder,
    )
    .unwrap();
    let submitted = context.submit(encoder.finish()).unwrap();
    super::super::buffers::wait_for_submission(context, submitted).unwrap();
    pollster::block_on(particles.download_particles(context)).unwrap()
}

/// The production kernel, and the same one with the observation.
fn transport_kernels(context: &GpuContext) -> [LangevinFusedDispatchKernel; 2] {
    [None, Some(OBSERVE_TRANSPORT_NUMBERS)].map(|rule| {
        TEST_LANE_RULE.set(rule);
        let kernel = LangevinFusedDispatchKernel::new(context);
        TEST_LANE_RULE.set(None);
        kernel
    })
}

/// Both analyses with the same values \[u\*, w\*, 1/L, h\] in every node.
fn uniform_grids(context: &GpuContext, [ust, wst, oli, h]: [f32; 4]) -> [PblBuffers; 2] {
    let mut state = PblState::new(2, 2);
    state.ustar.fill(ust);
    state.wstar.fill(wst);
    state.oli.fill(oli);
    state.hmix.fill(h);
    std::array::from_fn(|_| PblBuffers::from_state(context, &state).unwrap())
}

fn assert_same_transport(observed: &[Particle], plain: &[Particle]) {
    assert_eq!(observed.len(), plain.len());
    for (a, b) in observed.iter().zip(plain) {
        assert_eq!(velocity(a), velocity(b));
        assert_eq!(a.pos_z.to_bits(), b.pos_z.to_bits());
    }
}

fn params(capacity: u32, slot: u32, count: u32, population: u32, epoch: u32) -> [u32; 20] {
    let dt1 = epoch as f32;
    [
        capacity,
        slot,
        count,
        population,
        2,
        2,
        epoch,
        0,
        dt1.to_bits(),
        (8192.0_f32 - dt1).to_bits(),
        (1.0_f32 / 8192.0).to_bits(),
        0,
        0,
        0,
        2,
        0,
        KEY[0],
        KEY[1],
        0,
        0,
    ]
}

fn velocity(particle: &Particle) -> [u32; 4] {
    [
        particle.turb_u.to_bits(),
        particle.turb_v.to_bits(),
        particle.turb_w.to_bits(),
        u32::from_ne_bytes(particle.cbt.to_ne_bytes()),
    ]
}

#[test]
fn test_release_turbulence_prescribed_profile_matches_original() {
    let context = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let shader = prescribed_shader();
    let pipeline = QueryPass::new(
        &context,
        "prescribed release normals",
        &shader,
        &[
            false, true, true, true, true, true, true, true, true, false, false, true,
        ],
    );
    let lines: Vec<_> = ORIGINAL_INPUT.lines().skip(17).take(32).collect();
    let profiles: Vec<_> = lines
        .chunks_exact(8)
        .map(|lines| grid_buffers(&context, lines))
        .collect();
    let mut counts = [0, 0];
    let mut equal = 0;
    let mut original_velocities = Vec::new();
    let mut device_velocities = Vec::new();
    for line in ORIGINAL_OUTPUT
        .lines()
        .filter(|line| line.starts_with("P "))
    {
        let row: Vec<_> = line.split_whitespace().collect();
        let profile = row[2].parse::<usize>().unwrap() - 1;
        let epoch = row[3].parse::<i32>().unwrap();
        let released = particle(0, float(row[4]), float(row[5]), float(row[6]), epoch);
        let words = prescribed(epoch, [16, 17, 18].map(|column| float(row[column])));
        let (particles, payload, status) = dispatch(
            &context,
            &pipeline,
            &profiles[profile],
            &[released],
            &[released],
            words,
        );
        let inside = float(row[11]) > 0.0;
        counts[usize::from(inside)] += 1;
        assert_eq!(status[6 * 2], 0, "{line}");
        let state = &particles[0];
        assert_eq!(velocity(state), velocity(&payload[0]));
        if inside {
            for (actual, expected) in [
                (state.turb_u, float(row[19])),
                (state.turb_v, float(row[20])),
            ] {
                assert!(
                    (actual - expected).abs() <= 1e-4 * expected.abs(),
                    "{line}: {actual} vs {expected}"
                );
            }
            assert_eq!(state.turb_w.to_bits(), float(row[21]).to_bits(), "{line}");
            assert_eq!(state.cbt, 1);
            original_velocities.extend([19, 20, 21].map(|column| f64::from(float(row[column]))));
            device_velocities.extend([state.turb_u, state.turb_v, state.turb_w].map(f64::from));
        } else {
            let original = [19, 20, 21].map(|column| float(row[column]));
            assert!(
                is_above_accepted(state, original, &mut equal),
                "{line}: {state:?}"
            );
        }
    }
    assert_eq!(counts, [32, 48]);
    println!(
        "RELEASE-ABOVE-650 section P: 32 rows accepted, {equal} of 96 components with equal bits"
    );
    if let Ok(revision) = std::env::var("FLEXPART_GPU_CANDIDATE_REVISION") {
        report_prescribed_comparison(
            &context,
            revision,
            &shader,
            &original_velocities,
            &device_velocities,
        );
    }
    let common = include_str!("../../fixtures/turbulence/release-state-635-v1/output.txt");
    let profiles = common
        .lines()
        .filter(|line| line.starts_with("P prescribed Baseline "));
    let states = common
        .lines()
        .filter(|line| line.starts_with("I prescribed Baseline "));
    let mut matched = 0;
    for (profile, state) in profiles.zip(states) {
        let profile: Vec<_> = profile.split_whitespace().collect();
        let state: Vec<_> = state.split_whitespace().collect();
        assert_eq!(profile[3], state[3]);
        let value = |word: &str| word.parse::<f32>().unwrap();
        let mut grids = PblState::new(2, 2);
        grids.ustar.fill(value(profile[8]));
        grids.wstar.fill(value(profile[9]));
        grids.oli.fill(1.0 / value(profile[10]));
        grids.hmix.fill(value(profile[11]));
        let grids = std::array::from_fn(|_| PblBuffers::from_state(&context, &grids).unwrap());
        let release = particle(0, 0.25, 0.5, value(profile[7]), 0);
        let words = prescribed(0, [4, 5, 6].map(|column| value(state[column])));
        let (particles, _, status) =
            dispatch(&context, &pipeline, &grids, &[release], &[release], words);
        assert_eq!(status[12], 0);
        let actual = &particles[0];
        let expected = [value(state[7]), value(state[8])];
        for (actual, expected) in [actual.turb_u, actual.turb_v].into_iter().zip(expected) {
            assert!(
                (actual - expected).abs() <= 1e-4 * expected.abs(),
                "{state:?}: {actual}"
            );
        }
        assert_eq!(actual.turb_w.to_bits(), value(state[9]).to_bits());
        assert_eq!(actual.cbt, 1);
        matched += 1;
    }
    assert_eq!(matched, 9);
    println!(
        "RELEASE-650 prescribed profile: {counts:?}, {:?}",
        GpuAdapterEvidence::from_context(&context)
    );
}

/// Bind the registered P rows to the shader that consumes their prescribed noise.
fn report_prescribed_comparison(
    context: &GpuContext,
    revision: String,
    shader: &str,
    original: &[f64],
    candidate: &[f64],
) {
    use crate::content_digest::sha256_hex;
    use crate::gpu::evidence::{
        compare_finite_values, ComparisonPolicy, GpuCalculationEvidence, GpuCalculationPath,
        GpuCandidateEvidence, GpuEvidenceSchema, GpuExecutionEvidence, GpuExecutionStatus,
        PinnedOracleEvidence,
    };

    let original_receipt: serde_json::Value = serde_json::from_str(include_str!(
        "../../fixtures/turbulence/release-ensemble-650-v1/oracle.json"
    ))
    .unwrap();
    let inputs = serde_json::json!({
        "registered_profiles_sha256": sha256_hex(ORIGINAL_INPUT.as_bytes()),
        "prescribed_numbers_source_sha256": sha256_hex(ORIGINAL_OUTPUT.as_bytes()),
        "section": "P",
    });
    let evidence = GpuCalculationEvidence {
        schema: GpuEvidenceSchema::default(),
        case_id: "RELEASE-650-P".into(),
        candidate: GpuCandidateEvidence {
            implementation_id: "turbulent-release-with-prescribed-normals".into(),
            revision,
            shader_sha256: text_sha256(shader),
            input_sha256: sha256_hex(&serde_json::to_vec(&inputs).unwrap()),
        },
        execution: GpuExecutionEvidence {
            status: GpuExecutionStatus::Passed,
            calculation_path: GpuCalculationPath::WgslDevice,
            adapter: Some(GpuAdapterEvidence::from_context(context)),
            failure: None,
            skip_reason: None,
        },
        oracle: Some(PinnedOracleEvidence {
            implementation_id: "FLEXPART-11.2 initialise_mod::init_particle, section P".into(),
            revision: "d511c8cf8877a7fd1e57c48308706d0930687a62".into(),
            executable_sha256: original_receipt["driver_executable_sha256"][0]
                .as_str()
                .unwrap()
                .into(),
            output_sha256: original_receipt["sha256"]
                ["fixtures/turbulence/release-ensemble-650-v1/output.txt"]
                .as_str()
                .unwrap()
                .into(),
        }),
        comparison: compare_finite_values(
            original,
            candidate,
            ComparisonPolicy::new(0.0, 1e-4).unwrap(),
        )
        .unwrap(),
    };
    evidence.require_paired_pass().unwrap();
    println!(
        "RELEASE-650 PAIRED {}",
        serde_json::to_string(&evidence).unwrap()
    );
}

/// The releases above the layer whose first steps `release-above-650-v1` has.
#[test]
fn test_release_turbulence_above_the_layer_matches_original() {
    let context = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let pipeline = QueryPass::new(
        &context,
        "prescribed release above the layer",
        &prescribed_shader(),
        &[
            false, true, true, true, true, true, true, true, true, false, false, true,
        ],
    );
    let mut words = ABOVE_INPUT.split_whitespace();
    let mut next = || words.next().expect("a longer input");
    let value = |word: &str| word.parse::<f32>().unwrap();
    let count = |word: &str| word.parse::<usize>().unwrap();
    let (cases, tape) = (count(next()), count(next()));
    let (mut accepted, mut equal) = (0, 0);
    for _ in 0..cases {
        let case = next();
        let _direction_and_interval = [next(), next()];
        let [calls, heights, lanes] = [(); 3].map(|()| count(next()));
        let _tropopause_and_wind = [(); 3].map(|()| next());
        let [ust, wst, oli] = [(); 3].map(|()| value(next()));
        let mixing_height_m = value(next());
        // The other calls and the numbers of the steps.
        for _ in 1..2 * calls + heights * calls * tape {
            next();
        }
        let grids = uniform_grids(&context, [ust, wst, oli, mixing_height_m]);
        for lane in 1..=lanes {
            let _height = next();
            let [start_m, a, b, c] = [(); 4].map(|()| value(next()));
            let released = particle(0, 0.25, 0.5, start_m, 0);
            let (particles, _, status) = dispatch(
                &context,
                &pipeline,
                &grids,
                &[released],
                &[released],
                prescribed(0, [a, b, c]),
            );
            assert_eq!(status[6 * 2], 0, "{case} {lane}");
            let prefix = format!("I {case} {lane} 0 ");
            let mut originals = ABOVE_OUTPUT
                .lines()
                .filter(|line| line.starts_with(&prefix));
            let row: Vec<_> = originals.next().unwrap().split_whitespace().collect();
            let original = [7, 8, 9].map(|column| value(row[column]));
            assert!(
                is_above_accepted(&particles[0], original, &mut equal),
                "{case} {lane}: {:?}",
                particles[0]
            );
            accepted += 1;
        }
    }
    assert!(accepted == 72 && words.next().is_none());
    println!("RELEASE-ABOVE-650 releases: {accepted} rows accepted, {equal} of 216 components with equal bits");
}

/// The registered statistics of the two numbers, also together with the three numbers of another block, in
/// standard errors.
fn release_statistics(numbers: &[[f32; 2]], others: &[[f32; 3]]) -> Vec<(String, f64)> {
    use crate::gpu::turbulence_inputs::above_layer_gate_tests::{
        limited_variance, standard_errors,
    };
    let column = |k: usize| numbers.iter().map(move |row| f64::from(row[k]));
    let other = |k: usize| others.iter().map(move |row| f64::from(row[k]));
    let product = |(a, b): (f64, f64)| a * b;
    let mut found = vec![(
        "product 0 1".to_owned(),
        standard_errors(column(0).zip(column(1)).map(product), 0.0),
    )];
    for k in 0..2 {
        found.push((format!("mean {k}"), standard_errors(column(k), 0.0)));
        let squares = column(k).map(|value| value * value);
        let distance = standard_errors(squares, limited_variance());
        found.push((format!("second moment {k}"), distance));
        for step in 0..3 {
            let products = column(k).zip(other(step)).map(product);
            let distance = standard_errors(products, 0.0);
            found.push((format!("number {k} with first step {step}"), distance));
        }
    }
    found
}

/// The production draw above the layer: the registered address, and the registered statistics, also
/// together with the numbers of the first step above the layer.
#[test]
fn test_release_turbulence_above_the_layer_draws_the_registered_numbers() {
    const PARTICLES: u32 = 65_536;
    const BOUND: f64 = 5.0;
    let context = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let population = LogicalParticlePopulation::new(u64::from(PARTICLES)).unwrap();
    let base = |process| {
        let layout = LogicalPhiloxLayout::new(population, process).unwrap();
        layout.step_counter([0; 4], 0)
    };
    let host = |process| -> Vec<[f32; 3]> {
        let base = base(process);
        let counters = (0..u64::from(PARTICLES)).map(|id| philox_counter_add(base, id));
        counters.map(|counter| host_numbers(counter, KEY)).collect()
    };
    let release_base = base(ParticlePhiloxProcess::ReleaseTurbulence);
    assert_eq!(release_base, [0, 0, 2, 0]);
    let expected = host(ParticlePhiloxProcess::ReleaseTurbulence);
    let first_step = host(ParticlePhiloxProcess::AboveLayerTurbulence);
    let grids = uniform_grids(&context, [0.4, 0.5, 0.01, 300.0]);
    // Another order than the identities. The factor is odd.
    let batch: Vec<_> = (0..PARTICLES)
        .map(|slot| u64::from(slot.wrapping_mul(40_503).wrapping_add(11) % PARTICLES))
        .map(|id| particle(id, 0.25, 0.5, 900.0, 0))
        .collect();
    let draw = |shader: &str, batch: &[Particle]| -> Vec<[f32; 2]> {
        let pipeline = QueryPass::new(
            &context,
            "release above the layer",
            shader,
            &[
                false, true, true, true, true, true, true, true, true, false, false, true,
            ],
        );
        let count = u32::try_from(batch.len()).unwrap();
        let words = params(count, 0, count, PARTICLES, 0);
        let (particles, _, status) = dispatch(&context, &pipeline, &grids, batch, batch, words);
        assert!(status.iter().all(|word| *word == 0));
        let mut numbers = vec![[f32::NAN; 2]; expected.len()];
        for particle in &particles {
            assert_eq!((particle.turb_w.to_bits(), particle.cbt), (0, 1));
            let id = usize::try_from(particle.logical_identity().unwrap().index()).unwrap();
            numbers[id] = [particle.turb_u, particle.turb_v].map(|value| value / ABOVE_SCALE_M_S);
        }
        numbers
    };
    let agreeing = |numbers: &[[f32; 2]], expected: &[[f32; 3]]| {
        let agrees = |(found, host): &(&[f32; 2], &[f32; 3])| {
            same_numbers([found[0], found[1], 0.0], [host[0], host[1], 0.0])
        };
        numbers.iter().zip(expected).filter(agrees).count()
    };
    let worst = |found: &[(String, f64)]| found.iter().map(|(_, d)| *d).fold(0.0, f64::max);

    let numbers = draw(SHADER, &batch);
    assert_eq!(agreeing(&numbers, &expected), batch.len());
    // A partition into two cohorts gives every particle the same bits.
    let (first, second) = batch.split_at(30_011);
    let parts = [first, second].map(|part| draw(SHADER, part));
    for (whole, parts) in numbers.iter().zip(parts[0].iter().zip(&parts[1])) {
        let own = if parts.0[0].is_nan() {
            parts.1
        } else {
            parts.0
        };
        assert_eq!(whole.map(f32::to_bits), own.map(f32::to_bits));
    }

    let found = release_statistics(&numbers, &first_step);
    for (name, distance) in &found {
        println!("RELEASE-ABOVE-650 statistics {name}: {distance:.2} standard errors");
    }
    assert_eq!(found.len(), 11);
    assert!(worst(&found) <= BOUND);

    // The block of the first step above the layer, which has the next value in the third word.
    let own = "counter_add(release.process_base, logical_id)";
    assert_eq!(SHADER.matches(own).count(), 1);
    let step_block = "counter_add(release.process_base + vec4<u32>(0u, 0u, 1u, 0u), logical_id)";
    let reused = draw(&SHADER.replace(own, step_block), &batch);
    assert_eq!(agreeing(&reused, &first_step), batch.len());
    assert!(agreeing(&reused, &expected) < 10);
    let distance = worst(&release_statistics(&reused, &first_step));
    println!("RELEASE-ABOVE-650 block of the first step reused: {distance:.0} standard errors");
    assert!(distance > BOUND);
}

#[test]
fn test_release_turbulence_slot_and_partition_keep_logical_state() {
    let context = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let stage = ReleaseTurbulence::new(&context).unwrap();
    let lines: Vec<_> = ORIGINAL_INPUT.lines().skip(17).take(8).collect();
    let grids = grid_buffers(&context, &lines);
    // The second one starts above the mixing height.
    let batch = [(0, 45.0), (1, 900.0), (2, 45.0)]
        .map(|(id, height_m)| particle(id, 0.5, 0.25, height_m, 2048));
    let (_, reference, status) = dispatch(
        &context,
        &stage.pipeline,
        &grids,
        &batch,
        &batch,
        params(3, 0, 3, 4, 2048),
    );
    assert_eq!(status[6 * 4], 0);
    assert_eq!(
        [0, 1, 2].map(|id| reference[id].turb_w == 0.0),
        [false, true, false]
    );
    for id in [2, 0, 1] {
        let mut continued = particle(3, 0.5, 0.25, 45.0, 0);
        continued.turb_u = 1.5;
        continued.turb_v = -2.0;
        continued.turb_w = -0.75;
        continued.cbt = -1;
        let resident = [continued, batch[id], Particle::zeroed()];
        let (particles, payload, status) = dispatch(
            &context,
            &stage.pipeline,
            &grids,
            &resident,
            &batch[id..=id],
            params(3, 1, 1, 4, 2048),
        );
        assert_eq!(status[6 * 4], 0);
        assert_eq!(velocity(&particles[0]), velocity(&continued));
        assert_eq!(
            bytemuck::bytes_of(&particles[2]),
            bytemuck::bytes_of(&resident[2])
        );
        assert_eq!(velocity(&particles[1]), velocity(&reference[id]));
        assert_eq!(velocity(&payload[0]), velocity(&reference[id]));
        assert_ne!(velocity(&particles[1]), velocity(&resident[1]));
    }
    // A continuation accidentally entered into the new range would reset its carried state.
    let mut continued = batch[0];
    continued.turb_u = 1.5;
    continued.turb_v = -2.0;
    continued.turb_w = -0.75;
    continued.cbt = -1;
    let (wrong, _, status) = dispatch(
        &context,
        &stage.pipeline,
        &grids,
        &[continued],
        &[continued],
        params(1, 0, 1, 4, 2048),
    );
    assert_eq!(status[12], 0);
    assert_ne!(
        velocity(&wrong[0]),
        velocity(&continued),
        "fault was invisible"
    );
    assert_eq!(wrong[0].cbt, 1);

    // Statistical acquisition is an explicit output of this test, after the ordinary controls.
    if let Some(path) = std::env::var_os("RELEASE_650_CAPTURE") {
        capture_registered_ensemble(&context, &std::path::PathBuf::from(path));
    }
}

/// The transport that follows a release consumes the block of its own step for each logical ID.
#[test]
fn test_release_turbulence_transport_consumes_its_own_block() {
    const N: u32 = 256;
    const SUBSTEPS: u32 = 4;
    let context = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let [plain, observing] = transport_kernels(&context);
    let stage = ReleaseTurbulence::new(&context).unwrap();
    let lane = [0.4, 0.0, 0.01, 300.0];
    let grids = uniform_grids(&context, lane);
    // Reversed slots, so an address that follows the slot would be visible.
    let batch: Vec<_> = (0..N)
        .rev()
        .map(|id| particle(u64::from(id), 0.25, 0.5, 60.0, 0))
        .collect();
    let words = params(N, 0, N, N, 0);
    let run = |kernel: &LangevinFusedDispatchKernel, key, base, n_substeps| {
        let released = release(&context, &stage.pipeline, &grids, &batch, &batch, words);
        assert!(released.status.iter().all(|word| *word == 0));
        let step = LangevinStep {
            dt_seconds: 60.0,
            rho_grad_over_rho: 0.0,
            n_substeps,
        };
        let particles = transport(
            &context,
            kernel,
            &released.particles,
            lane,
            Transport { key, base, step },
        );
        (released.payload, particles)
    };
    let population = LogicalParticlePopulation::new(u64::from(N)).unwrap();
    let layout = |process| LogicalPhiloxLayout::new(population, process).unwrap();
    let first_block = |particle: &Particle, process| {
        let id = particle.logical_identity().unwrap();
        host_numbers(layout(process).counter([0; 4], 0, id, 0).unwrap(), KEY)
    };
    let agreeing = |particles: &[Particle], vertical_substeps| {
        let process = ParticlePhiloxProcess::Turbulence { vertical_substeps };
        let agrees =
            |p: &&Particle| same_numbers([p.vel_u, p.vel_v, p.vel_w], first_block(p, process));
        particles.iter().filter(agrees).count()
    };

    let (released, seen) = run(&observing, KEY, [0; 4], SUBSTEPS);
    assert_same_transport(&seen, &run(&plain, KEY, [0; 4], SUBSTEPS).1);
    assert_eq!(agreeing(&seen, SUBSTEPS), N as usize);
    for particle in &released {
        let number = first_block(particle, ParticlePhiloxProcess::ReleaseTurbulence)[2];
        assert!((particle.turb_w - number).abs() <= NUMBER_BOUND);
    }

    // Wrong transports that the numbers must show.
    let wrong_key = run(&observing, [KEY[1], KEY[0]], [0; 4], SUBSTEPS).1;
    assert_eq!(agreeing(&wrong_key, SUBSTEPS), 0, "wrong key");
    let wrong_counter = run(&observing, KEY, [1, 0, 0, 0], SUBSTEPS).1;
    assert_eq!(agreeing(&wrong_counter, SUBSTEPS), 0, "wrong counter");
    // One block per particle, so the release base gives the block of the release.
    let release_base = layout(ParticlePhiloxProcess::ReleaseTurbulence).step_counter([0; 4], 0);
    let reused = run(&observing, KEY, release_base, 1).1;
    assert_eq!(agreeing(&reused, 1), 0, "release block");
    for (transported, released) in reused.iter().zip(&released) {
        assert_eq!(transported.logical_identity(), released.logical_identity());
        assert_eq!(
            transported.vel_w.to_bits(),
            released.turb_w.to_bits(),
            "the control does not reuse the release block"
        );
    }
}

/// Each draw of a captured ensemble has the numbers of the given random state at its own logical ID, and a
/// release that the stage refuses gives no ensemble (#744).
#[test]
fn test_release_ensemble_has_the_numbers_of_its_random_state() {
    use super::ensemble::{
        capture_release_ensemble, ReleaseEnsembleCell, ReleaseEnsembleError, ReleaseRandomState,
    };
    const N: u32 = 64;
    let context = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let cells: Vec<_> = ORIGINAL_INPUT
        .lines()
        .skip(2)
        .step_by(7)
        .take(3)
        .map(|line| {
            let values: Vec<_> = line.split_whitespace().map(float).collect();
            let [ust, wst, ol, height, z] = <[f32; 5]>::try_from(values).unwrap();
            ReleaseEnsembleCell {
                friction_velocity_m_s: ust,
                convective_velocity_scale_m_s: wst,
                obukhov_length_m: ol,
                mixing_height_m: height,
                release_height_agl_m: z,
            }
        })
        .collect();
    let random = ReleaseRandomState {
        key: [KEY[0] + 3, KEY[1]],
        base_counter: [5, 0, 0, 0],
        vertical_substeps: 2,
    };
    let population = LogicalParticlePopulation::new(3 * u64::from(N)).unwrap();
    let number = |id, process| {
        let layout = LogicalPhiloxLayout::new(population, process).unwrap();
        let counter = layout.counter(random.base_counter, 0, id, 0).unwrap();
        host_numbers(counter, random.key)
    };
    let transport = ParticlePhiloxProcess::Turbulence {
        vertical_substeps: random.vertical_substeps,
    };
    let mut received = Vec::new();
    capture_release_ensemble(&context, random, &cells, N, |cell, draws| {
        assert_eq!((cell, draws.len()), (received.len(), N as usize));
        let mut sigmas = [0.0_f32; 2];
        for (member, draw) in draws.iter().enumerate() {
            let id = LogicalParticleId::new((cell * N as usize + member) as u64).unwrap();
            let released = number(id, ParticlePhiloxProcess::ReleaseTurbulence);
            assert!((draw.turbulent_velocity[2] - released[2]).abs() <= NUMBER_BOUND);
            assert!(same_numbers(draw.first_step_numbers, number(id, transport)));
            if member == 0 {
                sigmas = std::array::from_fn(|k| draw.turbulent_velocity[k] / released[k]);
                assert!(sigmas.iter().all(|sigma| *sigma > 0.0));
            }
            for k in 0..2 {
                let expected = sigmas[k] * released[k];
                assert!((draw.turbulent_velocity[k] - expected).abs() <= 1e-4 * sigmas[k]);
            }
        }
        received.push(sigmas);
    })
    .unwrap();
    assert_eq!(received.len(), 3);

    let below = ReleaseEnsembleCell {
        release_height_agl_m: -1.0,
        ..cells[0]
    };
    let refused = capture_release_ensemble(&context, random, &[cells[0], below], N, |cell, _| {
        assert_eq!(cell, 0);
    });
    assert!(matches!(
        refused,
        Err(ReleaseEnsembleError::Cell { cell: 1, .. })
    ));
    // Every batch above checks its buffers against this size. Doubling the releases doubles all but the small parts.
    let [one, two] = [65_536, 131_072].map(super::ensemble::ReleaseEnsembleMemory::of);
    assert_eq!(one.largest_buffer_bytes, 65_536 * 96);
    assert!(one.peak_bytes > 2 * one.batch_storage_bytes);
    assert!((1.99..2.0).contains(&(two.peak_bytes as f64 / one.peak_bytes as f64)));
    for (cells, count) in [(&cells[..0], N), (&cells[..], 0)] {
        let empty = capture_release_ensemble(&context, random, cells, count, |_, _| ());
        assert!(matches!(empty, Err(ReleaseEnsembleError::Request(_))));
    }
}

/// Every invalid input of the registered rejection rule ends the run and changes no particle.
#[test]
fn test_release_turbulence_refuses_invalid_profiles_and_particles() {
    let context = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let stage = ReleaseTurbulence::new(&context).unwrap();
    let valid = [0.4, 0.5, 0.01, 300.0];
    let good = particle(0, 0.25, 0.5, 60.0, 0);
    let above = particle(0, 0.25, 0.5, 900.0, 0);
    let refuses = |grids: &[PblBuffers; 2], resident: Particle, member: Particle, words| {
        let (after, payload, status) = dispatch(
            &context,
            &stage.pipeline,
            grids,
            &[resident],
            &[member],
            words,
        );
        let refused = status[6 * 2] != 0;
        if refused {
            assert_eq!(bytemuck::bytes_of(&after[0]), bytemuck::bytes_of(&resident));
            assert_eq!(bytemuck::bytes_of(&payload[0]), bytemuck::bytes_of(&member));
        }
        refused
    };
    let words = params(1, 0, 1, 1, 0);
    let grids = uniform_grids(&context, valid);
    for valid in [good, above] {
        assert!(!refuses(&grids, valid, valid, words), "valid release");
    }

    for analysis in 0..2 {
        for (quantity, value) in [
            (0, f32::NAN),
            (0, 0.0),
            (1, f32::INFINITY),
            (1, -1.0),
            (2, f32::NAN),
            (3, 0.0),
            (3, f32::NAN),
        ] {
            // One wrong corner is enough, also in the analysis with a time weight of zero.
            let grids: [PblBuffers; 2] = std::array::from_fn(|current| {
                let mut state = PblState::new(2, 2);
                let fields = [
                    &mut state.ustar,
                    &mut state.wstar,
                    &mut state.oli,
                    &mut state.hmix,
                ];
                for (index, field) in fields.into_iter().enumerate() {
                    field.fill(valid[index]);
                    if [current, index] == [analysis, quantity] {
                        field[[1, 1]] = value;
                    }
                }
                PblBuffers::from_state(&context, &state).unwrap()
            });
            for good in [good, above] {
                assert!(
                    refuses(&grids, good, good, words),
                    "analysis {analysis}, quantity {quantity}: {value}"
                );
            }
        }
    }

    let below = particle(0, 0.25, 0.5, -1.0, 0);
    let nowhere = particle(0, 0.25, 0.5, f32::NAN, 0);
    let other = particle(1, 0.25, 0.5, 60.0, 0);
    for (name, resident, member, words) in [
        ("other release time", good, good, params(1, 0, 1, 1, 7)),
        ("other identity", good, other, params(1, 0, 1, 2, 0)),
        ("below the ground", below, below, words),
        ("height not finite", nowhere, nowhere, words),
    ] {
        assert!(refuses(&grids, resident, member, words), "{name}");
    }
}

/// One retained capture per adapter, with the original 15 cells and logical address range.
///
/// The numbers of the first transport come from the fused production kernel, as
/// `device-registration-addendum-1.json` registers.
fn capture_registered_ensemble(context: &GpuContext, path: &std::path::Path) {
    use std::io::{BufWriter, Write};

    const PER_CELL: u32 = 65_536;
    const CELLS: u32 = 15;
    let file = std::fs::OpenOptions::new()
        .create_new(true)
        .write(true)
        .open(path)
        .unwrap();
    let mut output = BufWriter::new(file);
    let capture = SHADER.replace(
        "payload[member] = particle;",
        "particle.vel_u = normal.x;
         particle.vel_v = normal.y;
         particle.vel_w = normal.z;
         payload[member] = particle;",
    );
    assert_ne!(capture, SHADER);
    let pipeline = QueryPass::new(
        context,
        "registered release capture",
        &capture,
        &[
            false, true, true, true, true, true, true, true, true, false, false, true,
        ],
    );
    let [plain, observing] = transport_kernels(context);
    let population = LogicalParticlePopulation::new(u64::from(CELLS * PER_CELL)).unwrap();
    let step = LangevinStep {
        dt_seconds: 60.0,
        rho_grad_over_rho: 0.0,
        n_substeps: 4,
    };
    let layout = LogicalPhiloxLayout::new(
        population,
        ParticlePhiloxProcess::Turbulence {
            vertical_substeps: step.n_substeps,
        },
    )
    .unwrap();
    let words = params(PER_CELL, 0, PER_CELL, population.count(), 0);
    let first_transport = Transport {
        key: KEY,
        base: layout.step_counter([0; 4], 0),
        step,
    };
    let inputs: Vec<_> = ORIGINAL_INPUT
        .lines()
        .skip(2)
        .take(CELLS as usize)
        .collect();
    assert_eq!(inputs.len(), CELLS as usize);
    let mut next_id = 0;
    for (cell, input) in (0..CELLS).zip(inputs) {
        let values: Vec<_> = input.split_whitespace().map(float).collect();
        let [ust, wst, ol, height, z] = <[f32; 5]>::try_from(values).unwrap();
        let lane = [ust, wst, 1.0 / ol, height];
        let grids = uniform_grids(context, lane);
        let batch: Vec<_> = (0..PER_CELL)
            .map(|member| particle(u64::from(cell * PER_CELL + member), 0.25, 0.5, z, 0))
            .collect();
        let [(payload, transported), (_, reference)] = [&observing, &plain].map(|kernel| {
            let released = release(context, &pipeline, &grids, &batch, &batch, words);
            let accepted = released.status.iter().all(|word| *word == 0);
            assert!(accepted, "refused cell {cell}");
            let after = transport(context, kernel, &released.particles, lane, first_transport);
            (released.payload, after)
        });
        assert_same_transport(&transported, &reference);
        for (record, after) in payload.iter().zip(&transported) {
            assert_eq!(record.cbt, 1);
            for particle in [record, after] {
                assert_eq!(particle.logical_identity().unwrap().index(), next_id);
            }
            next_id += 1;
            for value in [
                record.turb_u,
                record.turb_v,
                record.turb_w,
                record.vel_u,
                record.vel_v,
                record.vel_w,
                after.vel_u,
                after.vel_v,
                after.vel_w,
            ] {
                output.write_all(&value.to_le_bytes()).unwrap();
            }
        }
        output.flush().unwrap();
    }
    // Key and counters are the values of the dispatches above, not those of the registration.
    let metadata = serde_json::json!({
        "adapter": GpuAdapterEvidence::from_context(context),
        "particles": next_id,
        "logical_ids": [0, next_id - 1],
        "release": {
            "production_shader_sha256": text_sha256(SHADER),
            "capture_shader_sha256": text_sha256(&capture),
            "key": words[16..18],
            "process_base": words[12..16],
            "population": words[3],
        },
        "transport": {
            "route": "encode_langevin_fused_gpu",
            "production_shader_sha256": text_sha256(crate::gpu::langevin_fused::SHADER_TEMPLATE),
            "observation": OBSERVE_TRANSPORT_NUMBERS.1,
            "state_equals_production_kernel": true,
            "key": first_transport.key,
            "base_counter": first_transport.base,
            "population": population.count(),
            "vertical_substeps": step.n_substeps,
            "dt_seconds": step.dt_seconds,
            "rho_grad_over_rho": step.rho_grad_over_rho,
        },
    });
    println!("RELEASE-650 CAPTURE {metadata}");
}

#[test]
fn test_release_turbulence_rejects_wrong_profile_and_components() {
    let context = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let lines: Vec<_> = ORIGINAL_INPUT.lines().skip(17).take(32).collect();
    let profiles: Vec<_> = lines
        .chunks_exact(8)
        .map(|lines| grid_buffers(&context, lines))
        .collect();
    let production = prescribed_shader();
    // P5 is above the layer. P6 is between analyses and P8 is exactly at the maximum mixing height.
    // P46 is unstable, where changing the Obukhov length changes horizontal sigmas.
    type ProfileMutation = (&'static str, u32, &'static [(&'static str, &'static str)]);
    let controls: [ProfileMutation; 11] = [
        (
            "first_analysis_only",
            6,
            &[("release.time.xyz", "vec3<f32>(0.0, 1.0, 1.0)")],
        ),
        (
            "interpolated_mixing_height",
            8,
            &[
                ("max(max(n00.w, n10.w), max(n01.w, n11.w))", "dot(p, vec4<f32>(n00.w, n10.w, n01.w, n11.w))"),
                ("max(lower.value.w, upper.value.w)", "temporal(lower.value.www, upper.value.www, time).x"),
            ],
        ),
        (
            "nearest_point",
            6,
            &[("p.x * n00.xyz + p.y * n10.xyz + p.z * n01.xyz + p.w * n11.xyz", "n00.xyz")],
        ),
        (
            "interpolated_obukhov_length",
            46,
            &[
                ("p.x * n00.xyz + p.y * n10.xyz + p.z * n01.xyz + p.w * n11.xyz",
                 "vec3<f32>((p.x * n00 + p.y * n10 + p.z * n01 + p.w * n11).xy, dot(p, 1.0 / vec4<f32>(n00.z, n10.z, n01.z, n11.z)))"),
                ("ol = 1.0 / profile.z", "ol = profile.z"),
            ],
        ),
        (
            "layer_without_edge",
            8,
            &[("particle.pos_z <= profile.w", "particle.pos_z < profile.w")],
        ),
        (
            "wrong horizontal scale",
            6,
            &[("normal.x * hanna.sigu", "normal.x * hanna.sigw")],
        ),
        (
            "swapped noise components",
            6,
            &[("normal.x * hanna.sigu", "normal.y * hanna.sigu")],
        ),
        (
            "physical vertical state",
            6,
            &[("normal.z);", "normal.z * hanna.sigw);")],
        ),
        (
            "sigma of the layer above it",
            5,
            &[("particle.pos_z <= profile.w", "true")],
        ),
        (
            "third number as vertical velocity above the layer",
            5,
            &[("ABOVE_LAYER_VELOCITY_M_S, 0.0)", "ABOVE_LAYER_VELOCITY_M_S, normal.z)")],
        ),
        (
            "swapped noise components above the layer",
            5,
            &[("normal.xy * ABOVE", "normal.yx * ABOVE")],
        ),
    ];
    for (name, fixture_id, replacements) in controls {
        let prefix = format!("P {fixture_id} ");
        let row: Vec<_> = ORIGINAL_OUTPUT
            .lines()
            .find(|line| line.starts_with(&prefix))
            .unwrap()
            .split_whitespace()
            .collect();
        let profile = row[2].parse::<usize>().unwrap() - 1;
        let epoch = row[3].parse::<i32>().unwrap();
        let released = particle(0, float(row[4]), float(row[5]), float(row[6]), epoch);
        let words = prescribed(epoch, [16, 17, 18].map(|column| float(row[column])));
        let expected = [float(row[19]), float(row[20]), float(row[21])];
        let mut shader = production.clone();
        for (correct, wrong) in replacements {
            assert_eq!(shader.matches(correct).count(), 1, "{name}");
            shader = shader.replace(correct, wrong);
        }
        let pipeline = QueryPass::new(
            &context,
            name,
            &shader,
            &[
                false, true, true, true, true, true, true, true, true, false, false, true,
            ],
        );
        let (particles, _, status) = dispatch(
            &context,
            &pipeline,
            &profiles[profile],
            &[released],
            &[released],
            words,
        );
        assert_eq!(status[12], 0, "{name}");
        let actual = &particles[0];
        let horizontal_matches = [actual.turb_u, actual.turb_v]
            .into_iter()
            .zip(expected)
            .all(|(value, reference)| (value - reference).abs() <= 1e-4 * reference.abs());
        assert!(
            !horizontal_matches || actual.turb_w.to_bits() != expected[2].to_bits(),
            "{name}"
        );
    }
}
