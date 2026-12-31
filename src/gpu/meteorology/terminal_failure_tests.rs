//! #511: a forward step changes the only particle population in place. A failed step ends the run.
//!
//! The faults of single quantities are in `mass_ledger_booking_tests.rs`. These tests cover what
//! follows from a failure (later steps, files, lost devices) and what the single population needs
//! to stay correct. Required adapter.
use super::mass_ledger_scale_tests::*;
use super::*;
use crate::gpu::advection_resident::{CountedPass, MissingWork, TEST_MISSING_WORK};
use crate::gpu::buffers::{GpuBufferError, TEST_REFUSE_NEXT_SUBMISSION};
use crate::particles::Particle;
use crate::simulation::timeloop::{
    LedgerFault, ProvisionalOutput, TimeLoopError, MASS_WORD, TEST_LEDGER_FAULT,
};
use crate::simulation::ForwardTimeLoopMode;

const PARTICLES: usize = 1_000;
const NEGATIVE_MASS: LedgerFault = LedgerFault::ParticleWord {
    slots: [300, 300],
    word: MASS_WORD,
    bits: 0xbf80_0000, // -1 kg
};

fn small(exits: usize, late_release: bool) -> Case {
    Case {
        particles: PARTICLES,
        exits,
        late_release,
    }
}

fn step(driver: &mut ForwardTimeLoopDriver, met: &MetTimeBracket<'_>) -> Result<(), TimeLoopError> {
    pollster::block_on(driver.run_timestep(met, &ForwardStepForcing::default())).map(drop)
}

/// The host sees the failure only at the end. Until then it submits complete steps and a release.
#[test]
fn test_terminal_failure_leaves_no_live_particle_for_later_steps() {
    // Compaction reads the verdict in every step, so the host stops at the failed step.
    let compaction = std::env::var("FLEXPART_GPU_COMPACTION").is_ok_and(|value| value == "1");
    for (failed, late_release) in [(0, true), (EXIT_STEP, true), (TERMINAL_STEP, false)] {
        with_driver(&VARIED, &small(1, late_release), |driver, met, _| {
            for index in 0..=TERMINAL_STEP {
                if index == failed {
                    TEST_LEDGER_FAULT.set(Some(NEGATIVE_MASS));
                }
                let verdict = step(driver, met);
                assert_eq!(verdict.is_err(), compaction && index == failed, "{index}");
                if verdict.is_err() {
                    break;
                }
            }
            let live = |particles: Vec<Particle>| particles.iter().filter(|p| alive(p)).count();
            let left = live(pollster::block_on(driver.test_raw_particles()));
            if failed + 1 < TERMINAL_STEP && !compaction {
                assert_eq!(left, 0, "a later transport ends every trajectory");
            }
            let error = pollster::block_on(driver.finalize()).unwrap_err();
            assert!(
                matches!(error, TimeLoopError::MassLedgerRejected { code: 2, step, lane: 1200 }
                    if step as usize == failed),
                "the first failure is reported: {error}"
            );
            assert_run_has_no_result(driver, met, "failure in the past");
        });
    }
}

/// Contradictions between a slot and its retirement record. The masses are correct in each case.
#[test]
fn test_retirement_records_reject_a_contradiction_in_one_slot() {
    const SLOT: usize = 300;
    let record = |slot, reason, back| LedgerFault::Record { slot, reason, back };
    for (name, at, fault, (code, lane)) in [
        ("live, older exit", EXIT_STEP, record(SLOT, 4, 1), (2, SLOT)),
        ("live, exit now", EXIT_STEP, record(SLOT, 4, 0), (2, SLOT)),
        (
            "live, top stop now",
            EXIT_STEP,
            record(SLOT, 2, 0),
            (2, SLOT),
        ),
        ("live, refused release", 0, record(SLOT, 15, 0), (2, SLOT)),
        // The last slot leaves in this step, but its record names an earlier one. Its mass gets no
        // credit, so the stock lacks it.
        (
            "exit dated back",
            EXIT_STEP,
            record(PARTICLES - 1, 4, 1),
            (3, 0),
        ),
        // It has left before, and the run boundary moves nothing.
        (
            "second exit",
            TERMINAL_STEP,
            record(PARTICLES - 1, 4, 0),
            (2, PARTICLES - 1),
        ),
    ] {
        with_driver(&EQUAL, &small(1, false), |driver, met, _| {
            for _ in 0..at {
                step(driver, met).unwrap();
            }
            TEST_LEDGER_FAULT.set(Some(fault));
            let error = step(driver, met)
                .and_then(|()| pollster::block_on(driver.finalize()))
                .expect_err(name);
            assert!(
                matches!(error, TimeLoopError::MassLedgerRejected { code: found, step, lane: reported }
                    if (found, step as usize, reported as usize) == (code, at, 4 * lane)),
                "{name}: {error}"
            );
            assert_run_has_no_result(driver, met, name);
        });
    }
}

/// Output of accepted steps exists when a later step fails.
#[test]
fn test_provisional_output_of_a_failed_run_never_gets_its_final_name() {
    let folder = tempfile::tempdir().unwrap();
    let path = folder.path().join("particles.bin");
    let write = |driver: &mut ForwardTimeLoopDriver| {
        pollster::block_on(driver.sync_particle_store()).unwrap();
        let particles = driver.particle_store().as_slice();
        assert!(particles.iter().any(alive));
        ProvisionalOutput::write(&path, bytemuck::cast_slice(particles)).unwrap()
    };
    with_driver(&EQUAL, &small(1, false), |driver, met, _| {
        for _ in 0..TERMINAL_STEP {
            step(driver, met).unwrap();
        }
        let output = write(driver);
        step(driver, met).unwrap();
        assert!(!path.exists());
        pollster::block_on(output.confirm(driver)).unwrap();
        assert!(path.exists(), "a complete run confirms its output");
    });
    with_driver(&EQUAL, &small(1, false), |driver, met, _| {
        for _ in 0..TERMINAL_STEP {
            step(driver, met).unwrap();
        }
        let output = write(driver);
        let provisional = output.provisional_path();
        assert!(!path.exists(), "the result of the run before is gone");
        TEST_LEDGER_FAULT.set(Some(NEGATIVE_MASS));
        let _ = step(driver, met);
        let error = pollster::block_on(output.confirm(driver)).unwrap_err();
        assert!(matches!(error, TimeLoopError::MassLedgerRejected { .. }));
        assert!(!path.exists() && provisional.exists());
        assert_run_has_no_result(driver, met, "failure after an output");
    });
    with_driver(&EQUAL, &small(1, false), |driver, met, _| {
        step(driver, met).unwrap();
        let output = write(driver);
        let error = pollster::block_on(output.confirm(driver)).unwrap_err();
        assert!(matches!(error, TimeLoopError::RunIncomplete), "{error}");
        assert!(!path.exists(), "an incomplete run confirms nothing");
    });
}

/// Terminal step of the runs that omit readbacks. Their output is due after every second step.
const LONG_RUN: usize = 4;

/// One run as `m1-scale-run` performs it (#549): particles leave the device when an output is due,
/// and `every_ledger` tells whether each step also reads its ledger.
///
/// Returns the first error, the accepted outputs and the last one of them, still unconfirmed.
fn run_with_due_outputs(
    driver: &mut ForwardTimeLoopDriver,
    met: &MetTimeBracket<'_>,
    path: &std::path::Path,
    every_ledger: bool,
    fault: Option<(usize, &dyn Fn())>,
) -> (
    Result<(), TimeLoopError>,
    Vec<Vec<u8>>,
    Option<ProvisionalOutput>,
) {
    let (mut outputs, mut provisional) = (Vec::new(), None);
    let mut run = || {
        for index in 0..=LONG_RUN {
            if let Some((_, inject)) = fault.filter(|(at, _)| *at == index) {
                inject();
            }
            step(driver, met)?;
            if every_ledger {
                pollster::block_on(driver.download_mass_ledger_step())?;
            }
            if index < LONG_RUN && index % 2 == 1 {
                pollster::block_on(driver.sync_particle_store())?;
                let bytes = bytemuck::cast_slice(driver.particle_store().as_slice()).to_vec();
                provisional = Some(ProvisionalOutput::write(path, &bytes)?);
                outputs.push(bytes);
            }
        }
        pollster::block_on(driver.finalize())
    };
    let verdict = run();
    (verdict, outputs, provisional)
}

fn long_run<R>(check: impl FnOnce(&mut ForwardTimeLoopDriver, &MetTimeBracket<'_>) -> R) -> R {
    let releases = release_lines(&EQUAL, &small(0, false));
    with_releases(EQUAL.species, releases, LONG_RUN, |driver, met, _| {
        check(driver, met)
    })
}

/// #549: a step that nobody reads can still fail. The run then confirms no output, also none that
/// it wrote from accepted steps before.
#[test]
fn test_failure_after_an_output_is_refused_without_step_readbacks() {
    let folder = tempfile::tempdir().unwrap();
    let path = folder.path().join("particles.bin");
    let negative_mass = || TEST_LEDGER_FAULT.set(Some(NEGATIVE_MASS));
    let missing_pass = || TEST_MISSING_WORK.set(Some((CountedPass::Corrector, MissingWork::Pass)));
    // After the first output, in the step of the second output, and at the end after both.
    for (name, code, at, accepted, inject) in [
        ("mass", 2, 2, 1, &negative_mass as &dyn Fn()),
        ("mass", 2, 3, 1, &negative_mass),
        ("mass", 2, LONG_RUN, 2, &negative_mass),
        ("pass", 5, 2, 1, &missing_pass),
        ("pass", 5, 3, 1, &missing_pass),
    ] {
        for every_ledger in [true, false] {
            let label = format!("{name} in step {at}, every ledger: {every_ledger}");
            long_run(|driver, met| {
                let (verdict, outputs, provisional) =
                    run_with_due_outputs(driver, met, &path, every_ledger, Some((at, inject)));
                let error = verdict.expect_err(&label);
                assert!(
                    matches!(error, TimeLoopError::MassLedgerRejected { code: found, step, .. }
                        if (found, step as usize) == (code, at)),
                    "{label}: {error}"
                );
                assert_eq!(
                    outputs.len(),
                    accepted,
                    "{label}: outputs before the failure"
                );
                let output = provisional.expect("an accepted output");
                let file = output.provisional_path();
                assert!(pollster::block_on(output.confirm(driver)).is_err());
                assert!(!path.exists(), "{label}: confirmed output of a failed run");
                assert_eq!(std::fs::read(file).unwrap(), outputs[accepted - 1]);
                assert_run_has_no_result(driver, met, &label);
            });
        }
    }
}

/// #549: which readbacks a run omits changes no output, no final particle and no final balance.
#[test]
fn test_omitted_readbacks_change_no_output_and_no_final_balance() {
    let folder = tempfile::tempdir().unwrap();
    let path = folder.path().join("particles.bin");
    let [strict, resident] = [true, false].map(|every_ledger| {
        long_run(|driver, met| {
            let (verdict, outputs, provisional) =
                run_with_due_outputs(driver, met, &path, every_ledger, None);
            verdict.unwrap();
            pollster::block_on(provisional.unwrap().confirm(driver)).unwrap();
            assert_eq!(std::fs::read(&path).unwrap(), outputs[1]);
            let balance = pollster::block_on(driver.download_mass_ledger_balance()).unwrap();
            let particles = pollster::block_on(driver.test_raw_particles());
            let particles = bytemuck::cast_slice::<Particle, u8>(&particles).to_vec();
            (outputs, particles, serde_json::to_string(&balance).unwrap())
        })
    });
    assert_ne!(strict.0[0], strict.0[1], "the particles move");
    assert!(strict == resident, "omitted readbacks changed a result");
}

/// A lost device answers nothing, or reports the loss. Neither may look like a complete step.
#[test]
fn test_lost_device_never_completes_a_run() {
    with_driver(&EQUAL, &small(1, false), |driver, met, _| {
        step(driver, met).unwrap();
        pollster::block_on(driver.sync_particle_store()).unwrap();
        driver.meteorology_context().device.destroy();
        // wgpu reports the use of a lost device as an error or as a panic. Both end a program.
        let mut succeeds =
            |name: &str, call: &mut dyn FnMut(&mut ForwardTimeLoopDriver) -> bool| {
                let outcome =
                    std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| call(driver)));
                eprintln!("{name} after the loss: {outcome:?}");
                assert!(!matches!(outcome, Ok(true)), "{name} after the loss");
            };
        let mut submitted = false;
        let mut run = |driver: &mut ForwardTimeLoopDriver| {
            submitted = step(driver, met).is_ok();
            submitted && pollster::block_on(driver.finalize()).is_ok()
        };
        succeeds("step", &mut run);
        succeeds("finalize", &mut |d| {
            pollster::block_on(d.finalize()).is_ok()
        });
        succeeds("sync", &mut |d| {
            pollster::block_on(d.sync_particle_store()).is_ok()
        });
        succeeds("ledger", &mut |d| {
            pollster::block_on(d.download_mass_ledger_balance()).is_ok()
        });
    });
}

/// The device accepts every later submission, but the refused step is missing from the run.
#[test]
fn test_refused_submission_ends_the_run_in_every_step() {
    for refused in [0, EXIT_STEP, TERMINAL_STEP] {
        with_driver(&EQUAL, &small(1, false), |driver, met, _| {
            for _ in 0..refused {
                step(driver, met).unwrap();
            }
            TEST_REFUSE_NEXT_SUBMISSION.set(true);
            for _ in 0..2 {
                let error = step(driver, met).expect_err("refused submission");
                assert!(
                    matches!(
                        error,
                        TimeLoopError::GpuBuffer(GpuBufferError::SubmissionFailed)
                    ),
                    "step {refused}: {error}"
                );
            }
            assert!(!TEST_REFUSE_NEXT_SUBMISSION.get(), "the step has submitted");
            assert_run_has_no_result(driver, met, "refused submission");
        });
    }
}

/// Bytes per particle of every buffer with one entry per particle after a step.
///
/// A second population would add 96 bytes. Without one, no step can copy or publish a population.
const BYTES_PER_PARTICLE: [u64; 9] = [
    96, // particles
    24, // transport status of the run
    4,  // retirement records of the run
    32, 48, 24, // query lanes, predictor state and sampled winds, reused by every step (#548)
    64, 96, // evidence of the last step in test builds: queries and corrected particles
    3,  // partial sums
];
/// Further buffers of a run with turbulence. A deterministic run has none of them.
const STANDARD_BYTES_PER_PARTICLE: [u64; 11] = [
    16, 16, 16, 16, 4, // deposition rates, probabilities and fraction (#546)
    32, 4, 16, // query lanes, their status and the boundary-layer samples (#113)
    8, 12, 12, // density pairs (#625), start winds and their status (#757)
];

#[test]
fn test_forward_run_keeps_one_particle_population_on_the_device() {
    let is_set = |name| std::env::var(name).is_ok_and(|value| value == "1");
    if is_set("FLEXPART_GPU_COMPACTION") || is_set("FLEXPART_GPU_VALIDATION") {
        eprintln!("the optional operators have buffers of their own; the default route is checked");
        return;
    }
    let standard = [&BYTES_PER_PARTICLE[..], &STANDARD_BYTES_PER_PARTICLE].concat();
    for (mode, sizes_of_mode) in [
        (ForwardTimeLoopMode::Standard, standard.as_slice()),
        (
            ForwardTimeLoopMode::DeterministicAdvectionOnly,
            &BYTES_PER_PARTICLE,
        ),
    ] {
        check_bytes_per_particle(mode, sizes_of_mode);
    }
}

fn check_bytes_per_particle(mode: ForwardTimeLoopMode, sizes_of_mode: &[u64]) {
    let sizes = [100_000, 200_000];
    let bytes = sizes.map(|particles| {
        let case = Case {
            particles,
            exits: 0,
            late_release: false,
        };
        with_driver_in(mode, &EQUAL, &case, |driver, met, _| {
            let allocated = |driver: &ForwardTimeLoopDriver| {
                let context = driver.meteorology_context();
                crate::gpu::buffers::wait_for_submitted_work(context)
                    .expect("completed device work");
                context
                    .device
                    .get_internal_counters()
                    .hal
                    .buffer_memory
                    .read()
            };
            let [release_step, later_step] = [0, 1].map(|_| {
                step(driver, met).unwrap();
                pollster::block_on(driver.finalize()).unwrap();
                allocated(driver)
            });
            // Allocators round sizes up. Equal buffers on the same device show by how much.
            let device = &driver.meteorology_context().device;
            let mut expected = later_step;
            let mut buffers = Vec::new();
            for size in sizes_of_mode {
                let buffer = device.create_buffer(&wgpu::BufferDescriptor {
                    label: Some("expected buffer"),
                    size: size * particles as u64,
                    usage: wgpu::BufferUsages::STORAGE
                        | wgpu::BufferUsages::COPY_SRC
                        | wgpu::BufferUsages::COPY_DST,
                    mapped_at_creation: false,
                });
                let before = expected;
                expected = allocated(driver);
                buffers.push((buffer, expected - before));
            }
            let batch = buffers[0].1;
            [
                release_step - later_step - batch,
                later_step,
                expected - later_step,
            ]
        })
    });
    let growth =
        [0, 1, 2].map(|at| (bytes[1][at] - bytes[0][at]) as f64 / (sizes[1] - sizes[0]) as f64);
    eprintln!("{mode:?}: allocated bytes per particle {growth:?}");
    assert!(growth[1] > 0.0, "the device counts its buffers");
    assert!((growth[1] - growth[2]).abs() < 8.0, "{growth:?}");
    assert!(
        growth[0].abs() < 8.0,
        "a release step also holds its batch: {growth:?}"
    );
}

/// Every pass that changes a live particle between release and audit. The audit therefore needs
/// no copy of the masses from before the step.
#[test]
fn test_transport_kernels_never_write_a_particle_mass() {
    use wgpu::naga::{self, Expression, Handle, Statement, TypeInner};

    /// Member of the particle record that a pointer selects, or `None` for a complete record.
    fn member(
        function: &naga::Function,
        module: &naga::Module,
        mut pointer: Handle<Expression>,
    ) -> Option<(String, Option<u32>)> {
        let mut path = Vec::new();
        loop {
            match function.expressions[pointer] {
                Expression::Access { base, .. } => {
                    path.push(None);
                    pointer = base;
                }
                Expression::AccessIndex { base, index } => {
                    path.push(Some(index));
                    pointer = base;
                }
                Expression::GlobalVariable(global) => {
                    let global = &module.global_variables[global];
                    if !matches!(global.space, naga::AddressSpace::Storage { .. }) {
                        return None;
                    }
                    // The path from the array: element, then member.
                    path.reverse();
                    let name = global.name.clone().unwrap();
                    return Some((name, path.get(1).copied().flatten()));
                }
                _ => return None,
            }
        }
    }
    fn stores(block: &naga::Block, found: &mut Vec<Handle<Expression>>) {
        for statement in block {
            match statement {
                Statement::Store { pointer, .. } | Statement::Atomic { pointer, .. } => {
                    found.push(*pointer);
                }
                Statement::Block(inner) => stores(inner, found),
                Statement::If { accept, reject, .. } => {
                    stores(accept, found);
                    stores(reject, found);
                }
                Statement::Switch { cases, .. } => {
                    for case in cases {
                        stores(&case.body, found);
                    }
                }
                Statement::Loop {
                    body, continuing, ..
                } => {
                    stores(body, found);
                    stores(continuing, found);
                }
                _ => {}
            }
        }
    }
    /// Names of the particle members that a kernel writes.
    fn written_members(source: &str) -> std::collections::BTreeSet<String> {
        let module = naga::front::wgsl::parse_str(source).unwrap();
        let (_, record) = module
            .types
            .iter()
            .find(|(_, ty)| ty.name.as_deref() == Some("Particle"))
            .expect("a particle record");
        let TypeInner::Struct { members, .. } = &record.inner else {
            panic!("no record")
        };
        let entries = module.entry_points.iter().map(|entry| &entry.function);
        let functions = module.functions.iter().map(|(_, function)| function);
        let mut written = std::collections::BTreeSet::new();
        for function in functions.chain(entries) {
            let mut pointers = Vec::new();
            stores(&function.body, &mut pointers);
            for pointer in pointers {
                if let Some((name, field)) = member(function, &module, pointer) {
                    if name == "particles" {
                        let field = field.expect("a store of a complete record");
                        written.insert(members[field as usize].name.clone().unwrap());
                    }
                }
            }
        }
        written
    }
    let render = |template| crate::gpu::render_shader_with_workgroup_size(template, 64);
    let names = |list: &[&str]| list.iter().map(|name| (*name).to_owned()).collect();
    let langevin = names(&["pos_z", "turb_u", "turb_v", "turb_w", "cbt"]);
    let cases: [(&str, String, std::collections::BTreeSet<String>); 5] = [
        (
            "corrector",
            concat!(
                include_str!("../../shaders/pass_completion.wgsl"),
                include_str!("../../shaders/advection_corrector.wgsl")
            )
            .into(),
            names(&[
                "cell_x", "cell_y", "pos_x", "pos_y", "pos_z", "vel_u", "vel_v", "vel_w",
            ]),
        ),
        (
            "guard",
            concat!(
                include_str!("../../shaders/pass_completion.wgsl"),
                include_str!("../../shaders/advection_step_guard.wgsl")
            )
            .into(),
            names(&["flags"]),
        ),
        (
            "langevin",
            render(crate::gpu::langevin::SHADER_TEMPLATE),
            langevin.clone(),
        ),
        (
            "fused langevin",
            render(crate::gpu::langevin_fused::SHADER_TEMPLATE),
            langevin,
        ),
        (
            "turbulence model top",
            include_str!("../../shaders/turbulence_model_top.wgsl").into(),
            names(&["pos_z", "flags"]),
        ),
    ];
    for (name, source, expected) in cases {
        assert_eq!(written_members(&source), expected, "{name}");
    }
    // The check itself finds a mass and a complete record.
    let head = "struct Particle { flags: u32, mass: array<f32, 4> };
        @group(0) @binding(0) var<storage, read_write> particles: array<Particle>;
        @compute @workgroup_size(1) fn main(@builtin(global_invocation_id) id: vec3<u32>) {";
    let mass = format!("{head} if (id.y == 0u) {{ particles[id.x].mass[1] = 0.0; }} }}");
    assert_eq!(written_members(&mass), names(&["mass"]));
    let record = format!("{head} var p = particles[0]; particles[id.x] = p; }}");
    assert!(std::panic::catch_unwind(|| written_members(&record)).is_err());
}
