//! Device controls reusing the phase-1 FLEXPART 11.2 records.

use super::*;
use crate::gpu::{download_buffer_typed, evidence::GpuAdapterEvidence, PblBuffers};
use crate::particle_identity::{LogicalParticleId, LogicalParticlePopulation};
use crate::particles::{Particle, ParticleInit};
use crate::pbl::PblState;
use bytemuck::Zeroable;
use wgpu::util::DeviceExt;

const ORIGINAL_INPUT: &str =
    include_str!("../../fixtures/turbulence/release-ensemble-650-v1/input.txt");
const ORIGINAL_OUTPUT: &str =
    include_str!("../../fixtures/turbulence/release-ensemble-650-v1/output.txt");
const KEY: PhiloxKey = [3737180555, 305419896];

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

fn dispatch(
    context: &GpuContext,
    kernel: &QueryPass,
    grids: &[PblBuffers; 2],
    resident: &[Particle],
    releases: &[Particle],
    words: [u32; 20],
) -> (Vec<Particle>, Vec<Particle>, Vec<u32>) {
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
    pollster::block_on(async {
        (
            particles.download_particles(context).await.unwrap(),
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
    })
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
    let shader = SHADER.replace(
        "release_normals(particle.logical_id - 1u)",
        "bitcast<vec3<f32>>(vec3<u32>(release.key, release.process_base.x))",
    );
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
        let mut words = params(1, 0, 1, 1, u32::try_from(epoch).unwrap());
        [words[16], words[17], words[12]] =
            [float(row[16]), float(row[17]), float(row[18])].map(f32::to_bits);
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
        assert_eq!(status[6 * 2] == 0, inside, "{line}");
        if inside {
            let state = &particles[0];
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
            assert_eq!(velocity(state), velocity(&payload[0]));
        }
    }
    assert_eq!(counts, [32, 48]);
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
        let mut words = params(1, 0, 1, 1, 0);
        [words[16], words[17], words[12]] =
            [value(state[4]), value(state[5]), value(state[6])].map(f32::to_bits);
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
            shader_sha256: sha256_hex(shader.as_bytes()),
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

#[test]
fn test_release_turbulence_slot_and_partition_keep_logical_state() {
    let context = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let stage = ReleaseTurbulence::new(&context).unwrap();
    let lines: Vec<_> = ORIGINAL_INPUT.lines().skip(17).take(8).collect();
    let grids = grid_buffers(&context, &lines);
    let batch = [0, 1, 2].map(|id| particle(id, 0.5, 0.25, 45.0, 2048));
    let (_, reference, status) = dispatch(
        &context,
        &stage.pipeline,
        &grids,
        &batch,
        &batch,
        params(3, 0, 3, 4, 2048),
    );
    assert_eq!(status[6 * 4], 0);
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

/// One retained capture per adapter, with the original 15 cells and logical address range.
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
        "let initial = normal;
         let first = philox4x32_10(counter_add(vec4<u32>(0u), 2u * (particle.logical_id - 1u)), release.key);
         let first_uv = limited_normals(u32_to_uniform01(first.x), u32_to_uniform01(first.y));
         let first_w = limited_normals(u32_to_uniform01(first.z), u32_to_uniform01(first.w)).x;
         particle.vel_u = initial.x;
         particle.vel_v = initial.y;
         particle.vel_w = initial.z;
         particle.mass[0] = first_uv.x;
         particle.mass[1] = first_uv.y;
         particle.mass[2] = first_w;
         payload[member] = particle;",
    );
    let pipeline = QueryPass::new(
        context,
        "registered release capture",
        &capture,
        &[
            false, true, true, true, true, true, true, true, true, false, false, true,
        ],
    );
    let inputs: Vec<_> = ORIGINAL_INPUT
        .lines()
        .skip(2)
        .take(CELLS as usize)
        .collect();
    assert_eq!(inputs.len(), CELLS as usize);
    for (cell, input) in (0..CELLS).zip(inputs) {
        let values: Vec<_> = input.split_whitespace().map(float).collect();
        let [ust, wst, ol, height, z] = <[f32; 5]>::try_from(values).unwrap();
        let mut state = PblState::new(2, 2);
        state.ustar.fill(ust);
        state.wstar.fill(wst);
        state.oli.fill(1.0 / ol);
        state.hmix.fill(height);
        let grids = std::array::from_fn(|_| PblBuffers::from_state(context, &state).unwrap());
        let batch: Vec<_> = (0..PER_CELL)
            .map(|member| particle(u64::from(cell * PER_CELL + member), 0.25, 0.5, z, 0))
            .collect();
        let words = params(PER_CELL, 0, PER_CELL, CELLS * PER_CELL, 0);
        let (_, payload, status) = dispatch(context, &pipeline, &grids, &batch, &batch, words);
        assert!(status.iter().all(|word| *word == 0), "refused cell {cell}");
        for record in payload {
            assert_eq!(record.cbt, 1);
            let floats = [
                record.turb_u,
                record.turb_v,
                record.turb_w,
                record.vel_u,
                record.vel_v,
                record.vel_w,
                record.mass[0],
                record.mass[1],
                record.mass[2],
            ];
            for value in floats {
                output.write_all(&value.to_le_bytes()).unwrap();
            }
        }
        output.flush().unwrap();
    }
    let metadata = serde_json::json!({
        "adapter": GpuAdapterEvidence::from_context(context),
        "production_shader_sha256": crate::content_digest::sha256_hex(SHADER.as_bytes()),
        "capture_shader_sha256": crate::content_digest::sha256_hex(capture.as_bytes()),
        "particles": CELLS * PER_CELL,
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
    let prescribed = SHADER.replace(
        "release_normals(particle.logical_id - 1u)",
        "bitcast<vec3<f32>>(vec3<u32>(release.key, release.process_base.x))",
    );
    // P6 is between analyses and P8 is exactly at the maximum mixing height.
    // P46 is unstable, where changing the Obukhov length changes horizontal sigmas.
    type ProfileMutation = (
        &'static str,
        u32,
        bool,
        &'static [(&'static str, &'static str)],
    );
    let controls: [ProfileMutation; 8] = [
        (
            "first_analysis_only",
            6,
            false,
            &[("release.time.xyz", "vec3<f32>(0.0, 1.0, 1.0)")],
        ),
        (
            "interpolated_mixing_height",
            8,
            true,
            &[
                ("max(max(n00.w, n10.w), max(n01.w, n11.w))", "dot(p, vec4<f32>(n00.w, n10.w, n01.w, n11.w))"),
                ("max(lower.value.w, upper.value.w)", "temporal(lower.value.www, upper.value.www, time).x"),
            ],
        ),
        (
            "nearest_point",
            6,
            false,
            &[("p.x * n00.xyz + p.y * n10.xyz + p.z * n01.xyz + p.w * n11.xyz", "n00.xyz")],
        ),
        (
            "interpolated_obukhov_length",
            46,
            false,
            &[
                ("p.x * n00.xyz + p.y * n10.xyz + p.z * n01.xyz + p.w * n11.xyz",
                 "vec3<f32>((p.x * n00 + p.y * n10 + p.z * n01 + p.w * n11).xy, dot(p, 1.0 / vec4<f32>(n00.z, n10.z, n01.z, n11.z)))"),
                ("ol = 1.0 / profile.z", "ol = profile.z"),
            ],
        ),
        (
            "layer_without_edge",
            8,
            true,
            &[("particle.pos_z > profile.w", "particle.pos_z >= profile.w")],
        ),
        (
            "wrong horizontal scale",
            6,
            false,
            &[("normal.x * hanna.sigu", "normal.x * hanna.sigw")],
        ),
        (
            "swapped noise components",
            6,
            false,
            &[("normal.x * hanna.sigu", "normal.y * hanna.sigu")],
        ),
        (
            "physical vertical state",
            6,
            false,
            &[("normal.z);", "normal.z * hanna.sigw);")],
        ),
    ];
    for (name, fixture_id, refuses_release, replacements) in controls {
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
        let mut words = params(1, 0, 1, 1, u32::try_from(epoch).unwrap());
        [words[16], words[17], words[12]] =
            [float(row[16]), float(row[17]), float(row[18])].map(f32::to_bits);
        let expected = [float(row[19]), float(row[20]), float(row[21])];
        let mut shader = prescribed.clone();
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
        assert_eq!(status[12], u32::from(refuses_release), "{name}");
        if refuses_release {
            continue;
        }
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
