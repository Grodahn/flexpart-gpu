//! Required-adapter proof that the cell index order changes no bit of a run (#618).
//!
//! The kernel tests use the random columns of the parent module on its small grid. The run tests
//! use synthetic analyses on the stage B grid, the only one that a run may select.
#![allow(clippy::cast_possible_wrap, clippy::too_many_lines)]

use super::*;
use crate::config::ReleaseConfig;
use crate::coords::GridDomain;
use crate::gpu::advection_resident::{MissingWork, ResidentAdvectionKernels};
use crate::gpu::meteorology::advection_production_tests::{bracket, gas_settling};
use crate::meteorology::{FieldId, LongitudeDomain};
use crate::physics::VelocityToGridScale;
use crate::simulation::cohort_plan::{
    CohortPlan, CohortPlanRequest, CohortRunFeatures, HostMemory, MemoryBudget,
    MeteorologyResidency, SafetyMargin,
};
use crate::simulation::cohorts::{CohortOutput, CohortRun, CohortRunSetup};
use crate::simulation::{
    CanonicalMeteorologySlot, ForwardStepForcing, ForwardTimeLoopConfig, ForwardTimeLoopDriver,
    ForwardTimeLoopMode, ForwardXDisplacementScaling, TimeLoopError, TransportSamplingOrder,
};
use cell_index_order::{OrderPass, TEST_MISSING_ORDER_WORK};
use pollster::block_on;

#[path = "../../../tests/support/allocated_bytes.rs"]
mod allocated_bytes;
use allocated_bytes::{AllocatedBytes, BufferUse, STORAGE_COPIED, UNIFORM};

/// Read the order and check that it contains every slot once and proves its own passes.
fn assert_permutation(ctx: &GpuContext, order: &CellIndexOrder, capacity: usize) -> Vec<u32> {
    let mut words = read(ctx, order.test_slot_order());
    let proof = words.split_off(capacity);
    assert_eq!(proof, [u32::try_from(capacity).unwrap(); 2]);
    let mut slots = words.clone();
    slots.sort_unstable();
    assert!(slots.iter().copied().eq(0..words.len() as u32));
    words
}

/// Status and wind words after both stages of one step. The corrector has other queries than the
/// predictor, whose order it reuses.
fn both_stages(
    ctx: &GpuContext,
    kernels: &SharedWindKernels,
    fields: &[CanonicalGpuField<'_>; 3],
    lanes: [&[ResidentQueryLane]; 2],
    active: u32,
) -> (Vec<u32>, Vec<u32>) {
    let capacity = u32::try_from(lanes[0].len()).unwrap();
    let words = ResidentTransportStatus::words(u64::from(capacity));
    let status = storage(ctx, words, "test status").unwrap();
    let winds = storage(ctx, 6 * u64::from(capacity), "test winds").unwrap();
    let qualification = SharedWindQualification::new(ctx, fields).unwrap();
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    kernels.encode_qualification(ctx, &qualification, &mut encoder);
    for (stage, offset) in [(0, 700), (1, 1_600)] {
        let queries = transport_query_lanes(ctx, capacity).unwrap();
        let bytes = bytemuck::cast_slice(lanes[stage as usize]);
        ctx.queue.write_buffer(&queries, 0, bytes);
        let step = SharedWindStep::new([capacity, active], &queries, &status, &winds);
        let time = instant(offset);
        kernels
            .encode_sample(
                ctx,
                fields,
                &qualification,
                time,
                stage,
                &step,
                &mut encoder,
            )
            .unwrap();
    }
    ctx.queue.submit(Some(encoder.finish()));
    qualification.mark_submitted();
    (read(ctx, &status), read(ctx, &winds))
}

fn ordered(ctx: &GpuContext, capacity: usize) -> SharedWindKernels {
    let capacity = u32::try_from(capacity).unwrap();
    SharedWindKernels::new(ctx)
        .order_by_cell(ctx, capacity, [NX as u32, NY as u32])
        .unwrap()
}

#[test]
fn test_cell_index_order_is_a_permutation_with_equal_sample_bits() {
    let ctx = block_on(GpuContext::new()).expect("#618 requires WGSL execution");
    let mut random = Random(0x0618);
    let levels = 13;
    with_vector(&ctx, levels, 3_600, |fields, _| {
        let heights = random_heights(&mut random, levels);
        overwrite_vector(&ctx, fields, &mut random, &heights);
        // All rejected kinds of query, positions outside the grid and random cells.
        let all = [0, 1].map(|_| queries(&mut random, &heights, 6_000));
        let direct = SharedWindKernels::new(&ctx);
        // Around one workgroup, and with a last workgroup that is not full.
        for capacity in [1, 63, 64, 65, 200, 6_000] {
            let kernels = ordered(&ctx, capacity);
            for active in [capacity, capacity / 2, 0] {
                // As in production, the queries behind the active prefix are inactive.
                let lanes = all.each_ref().map(|lanes| {
                    let tail = lane([0, 0], [0.0; 2], 0.0, 0);
                    let mut lanes = lanes[lanes.len() - capacity..].to_vec();
                    lanes[active..].fill(tail);
                    lanes
                });
                let lanes = lanes.each_ref().map(Vec::as_slice);
                let active_count = u32::try_from(active).unwrap();
                let expected = both_stages(&ctx, &direct, fields, lanes, active_count);
                let observed = both_stages(&ctx, &kernels, fields, lanes, active_count);
                let label = format!("capacity {capacity}, active {active}");
                assert!(observed == expected, "{label}");
                let order = kernels.test_cell_order().unwrap();
                let slots = assert_permutation(&ctx, order, capacity);
                // Slots with a stencil come first, by row and column.
                let cells: Vec<_> = slots
                    .iter()
                    .map(|slot| bytemuck::cast::<_, [i32; 8]>(lanes[0][*slot as usize]))
                    .take_while(|q| {
                        q[5] != 0
                            && (0..NX as i32).contains(&q[0])
                            && (0..NY as i32).contains(&q[1])
                    })
                    .map(|q| (q[1], q[0]))
                    .collect();
                assert!(cells.is_sorted(), "{label}");
                assert!(active < 200 || cells.len() > active / 2, "{label}");
            }
        }
    });
}

/// The verdict of each region in both stages.
fn fatal_regions(status: &[u32], capacity: usize) -> [u32; 6] {
    std::array::from_fn(|region| status[region * (capacity + 1)])
}

/// Every part of the order has to run in the step that uses it. The complete order of an earlier
/// step is no substitute.
#[test]
fn test_cell_index_order_missing_pass_or_workgroup_is_fatal_in_both_stages() {
    let ctx = block_on(GpuContext::new()).expect("#618 requires WGSL execution");
    let mut random = Random(0x6180);
    let levels = 13;
    with_vector(&ctx, levels, 3_600, |fields, _| {
        let heights = random_heights(&mut random, levels);
        overwrite_vector(&ctx, fields, &mut random, &heights);
        let capacity = 200;
        let lanes: Vec<_> = (0..capacity)
            .map(|_| {
                let cell = [random.below(NX - 1) as i32, random.below(NY - 1) as i32];
                lane(cell, [0.25, 0.5], 0.5 * heights[levels - 1], 1)
            })
            .collect();
        let kernels = ordered(&ctx, capacity);
        let run = || both_stages(&ctx, &kernels, fields, [&lanes, &lanes], capacity as u32).0;
        for pass in [OrderPass::Histogram, OrderPass::Prefix, OrderPass::Scatter] {
            for missing in [MissingWork::Pass, MissingWork::Workgroup] {
                assert_eq!(fatal_regions(&run(), capacity), [0; 6]);
                TEST_MISSING_ORDER_WORK.set(Some((pass, missing)));
                let observed = fatal_regions(&run(), capacity);
                assert!(TEST_MISSING_ORDER_WORK.get().is_none(), "fault was used");
                assert_eq!(observed, [1; 6], "{pass:?} {missing:?}");
            }
        }
        // An order that no step has built is not an order.
        let unbuilt = ordered(&ctx, capacity);
        let qualification = SharedWindQualification::new(&ctx, fields).unwrap();
        let active = capacity as u32;
        let time = instant(1_200);
        let (corrector, _) = vector_step(
            &ctx,
            &unbuilt,
            fields,
            &qualification,
            &lanes,
            active,
            time,
            1,
        );
        assert!(corrector.iter().all(|(status, _)| status[0] == 1));
    });
}

#[test]
fn test_cell_index_order_of_another_population_grid_or_device_is_refused() {
    let ctx = block_on(GpuContext::new()).expect("#618 requires WGSL execution");
    let foreign = block_on(GpuContext::new()).expect("#618 requires WGSL execution");
    let small = SharedWindKernels::new(&ctx);
    assert!(small.order_by_cell(&ctx, 0, [8, 4]).is_err());
    let kernels = ResidentAdvectionKernels::new(&ctx).unwrap();
    let too_many = ctx.device.limits().max_buffer_size / 4 + 1;
    let refused = kernels.order_by_cell(&ctx, usize::try_from(too_many).unwrap(), [8, 4]);
    assert!(refused.is_err(), "a slot order beyond the device limits");

    with_vector(&ctx, 4, 3_600, |fields, _| {
        let qualification = SharedWindQualification::new(&ctx, fields).unwrap();
        let status = storage(&ctx, ResidentTransportStatus::words(3), "test status").unwrap();
        let winds = storage(&ctx, 18, "test winds").unwrap();
        let queries = transport_query_lanes(&ctx, 3).unwrap();
        let step = SharedWindStep::new([3, 3], &queries, &status, &winds);
        for (owner, capacity, grid, admitted) in [
            (&ctx, 3, [8, 4], true),
            (&ctx, 2, [8, 4], false),
            (&ctx, 4, [8, 4], false),
            (&ctx, 3, [4, 8], false),
            (&foreign, 3, [8, 4], false),
        ] {
            let kernels = SharedWindKernels::new(&ctx)
                .order_by_cell(owner, capacity, grid)
                .unwrap();
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            kernels.encode_qualification(&ctx, &qualification, &mut encoder);
            let outcome = kernels.encode_sample(
                &ctx,
                fields,
                &qualification,
                instant(600),
                0,
                &step,
                &mut encoder,
            );
            assert_eq!(outcome.is_ok(), admitted, "{capacity} slots on {grid:?}");
        }
    });
}

const STAGE_B: GridDomain = GridDomain {
    xlon0: -10.0,
    ylat0: 40.0,
    dx: 0.25,
    dy: 0.25,
    nx: 121,
    ny: 81,
};
const NATIVE_LEVELS: usize = 137;
const EARTH_RADIUS_M: f32 = 6_371_000.0;
/// One bracket of three hours with twelve steps.
const INTERVAL: i64 = 10_800;
const STEPS: usize = 12;
const PARTICLES: usize = 900;
/// The slots behind the released particles stay inactive.
const SLOTS: usize = 1_000;

/// The refined synthetic column on the stage B grid with a wind that differs in every cell.
fn stage_b_snapshot(seconds: i64, native: usize) -> Snapshot {
    let mut snapshot = column_snapshot(seconds, native);
    let (nx, ny) = (STAGE_B.nx, STAGE_B.ny);
    let grid = &mut snapshot.horizontal_grid;
    (grid.nx, grid.ny) = (nx, ny);
    (grid.xlon0_deg, grid.ylat0_deg) = (STAGE_B.xlon0, STAGE_B.ylat0);
    (grid.dx_deg, grid.dy_deg) = (STAGE_B.dx, STAGE_B.dy);
    grid.longitude_domain = LongitudeDomain::Minus180To180;
    let late = if seconds > START_SECONDS { 3.0 } else { 0.0 };
    for field in &mut snapshot.fields {
        let small = NX * NY;
        (field.shape[0], field.shape[1]) = (nx, ny);
        let id = field.id;
        field.values = field
            .values
            .chunks_exact(small)
            .enumerate()
            .flat_map(|(k, plane)| {
                (0..nx * ny).map(move |index| {
                    let (x, y) = ((index % nx) as f32, (index / nx) as f32);
                    match id {
                        FieldId::WindU => 14.0 + late + 6.0 * (0.21 * x + 0.05 * k as f32).sin(),
                        FieldId::WindV => 5.0 * (0.17 * y - 0.13 * x).cos() - late,
                        _ => plane[index % small],
                    }
                })
            })
            .collect();
    }
    snapshot
}

fn stage_b_geometry(snapshot: &Snapshot, native: usize) -> VerticalTransformResult {
    let columns = STAGE_B.nx * STAGE_B.ny;
    let motion = NativeVerticalMotion {
        kind: NativeVerticalMotionKind::PressureVelocityOmega,
        unit: NativeVerticalMotionUnit::PascalPerSecond,
        sign: NativeVerticalMotionSign::PositivePressureIncreasing,
        vertical_staggering: VerticalStaggering::LevelInterface,
        values: (0..columns * (native + 1))
            .map(|index| 0.02 * (index as f32 * 0.37).sin())
            .collect(),
        provenance: NativeVerticalMotionProvenance {
            source_id: "#618 synthetic stage B column".into(),
        },
    };
    reconstruct_vertical_geometry_with_motion(snapshot, &motion).unwrap()
}

fn stage_b_analyses(native: usize) -> ([Snapshot; 2], [VerticalTransformResult; 2]) {
    let snapshots = [START_SECONDS, START_SECONDS + INTERVAL].map(|t| stage_b_snapshot(t, native));
    let geometries = snapshots.each_ref().map(|s| stage_b_geometry(s, native));
    (snapshots, geometries)
}

/// A box release during the first hour. A part of it leaves the domain in the east.
fn stage_b_setup(order: TransportSamplingOrder) -> CohortRunSetup {
    let mut transport = gas_settling(1);
    transport.species[0].particle_density_kg_m3 = None;
    let species = transport.species.clone();
    let line = format!(
        "ID=s618,START=20240101000000,END=20240101010000,LON_MIN=16.5,LON_MAX=19.9,LAT_MIN=44,\
         LAT_MAX=55,Z1=50,Z2=1500,VERTICAL_REF=agl,PARTICLES={PARTICLES},MASS_SPECIES='1'"
    );
    let parsed = ReleaseConfig::parse_many(&line, std::path::Path::new("s618/RELEASES")).unwrap();
    CohortRunSetup {
        releases: ReleaseConfig::normalize_forward_mass(&parsed, &species).unwrap(),
        species,
        config: ForwardTimeLoopConfig {
            transport_settling: Some(transport),
            transport_sampling_order: order,
            start_timestamp: "20240101000000".into(),
            end_timestamp: "20240101030000".into(),
            timestep_seconds: 900,
            x_displacement_scaling: ForwardXDisplacementScaling::StageLocalLatitude,
            velocity_to_grid_scale: VelocityToGridScale {
                y_grid_per_meter: 1.0 / (0.25_f32.to_radians() * EARTH_RADIUS_M),
                ..VelocityToGridScale::IDENTITY
            },
            sync_particle_store_each_step: false,
            collect_deposition_probabilities_each_step: false,
            ..Default::default()
        },
        release_grid: STAGE_B,
        mode: ForwardTimeLoopMode::DeterministicAdvectionOnly,
        output: CohortOutput::FinalParticles,
    }
}

fn stage_b_driver(ctx: &Arc<GpuContext>, order: TransportSamplingOrder) -> ForwardTimeLoopDriver {
    let setup = stage_b_setup(order);
    block_on(ForwardTimeLoopDriver::new_on_context(
        Arc::clone(ctx),
        setup.config,
        &setup.releases,
        &setup.species,
        setup.release_grid,
        SLOTS,
        setup.mode,
    ))
    .expect("required forward WGSL adapter")
}

fn stage_b_plan(ctx: &GpuContext, order: TransportSamplingOrder, budget: u64) -> CohortPlanRequest {
    CohortPlanRequest {
        logical_particles: PARTICLES as u64,
        transport_intervals: STEPS as u64,
        features: CohortRunFeatures {
            sampling_order: order,
            ..CohortRunFeatures::DETERMINISTIC
        },
        meteorology: MeteorologyResidency::shared_bracket(121, 81, 138),
        device_limits: (&ctx.device.limits()).into(),
        per_buffer_margin: SafetyMargin::Bytes(0),
        gpu_budget: MemoryBudget {
            configured_bytes: budget,
            reserve: SafetyMargin::Bytes(0),
        },
        host: HostMemory::default(),
    }
}

fn unsupported_process() -> bool {
    ["FLEXPART_GPU_COMPACTION", "FLEXPART_GPU_VALIDATION"]
        .iter()
        .any(|name| std::env::var(name).as_deref() == Ok("1"))
}

/// Both orders over a run with releases, retirement and slots that no particle ever uses.
#[test]
fn test_cell_index_order_repeats_every_state_of_a_stage_b_run() {
    use TransportSamplingOrder::{CellIndex, Slot};
    if unsupported_process() {
        return;
    }
    let ctx = Arc::new(block_on(GpuContext::new()).expect("#618 requires WGSL execution"));
    let (snapshots, geometries) = stage_b_analyses(NATIVE_LEVELS);
    let source = || bracket(&ctx, snapshots.each_ref(), geometries.each_ref());

    let mut drivers = [Slot, CellIndex].map(|order| stage_b_driver(&ctx, order));
    assert!(drivers[0].test_cell_order().is_none());
    let owners = drivers.each_mut().map(|driver| {
        let mut slot = CanonicalMeteorologySlot::default();
        let prepared = driver
            .prepare_canonical_meteorology(source(), &mut slot)
            .unwrap();
        Arc::clone(prepared.resources())
    });
    let forcing = ForwardStepForcing::default();
    let mut reordered = false;
    let mut active = Vec::new();
    // The last step is the closing boundary without a transport.
    for step in 0..=STEPS {
        let states = [0, 1].map(|arm| {
            let driver = &mut drivers[arm];
            block_on(driver.run_timestep(owners[arm].as_ref(), &forcing)).unwrap();
            let (published, status, _, winds, queries) = block_on(driver.test_advection_state());
            let corrected = block_on(driver.test_corrected_advection());
            let ledger = block_on(driver.download_mass_ledger_step()).unwrap();
            active.push(published.iter().filter(|p| p.is_active()).count());
            (
                [published, corrected].map(|p| bytemuck::cast_slice::<_, u8>(&p).to_vec()),
                bytemuck::cast_slice::<_, u32>(&winds).to_vec(),
                bytemuck::cast_slice::<_, u32>(&queries).to_vec(),
                [
                    status,
                    block_on(driver.test_predictor_state()),
                    block_on(driver.test_stop_words()),
                ],
                format!("{ledger:?}"),
            )
        });
        assert!(states[0] == states[1], "step {step}");
        let slots = assert_permutation(&ctx, drivers[1].test_cell_order().unwrap(), SLOTS);
        reordered |= !slots.is_sorted();
    }
    assert!(reordered, "the particles start in another order");
    let releasing = active.windows(2).filter(|pair| pair[1] > pair[0]).count();
    let end = *active.last().unwrap();
    assert!(releasing > 2 && end > 0 && end < PARTICLES, "{active:?}");

    let [direct, indexed] = drivers.each_mut().map(|driver| {
        block_on(driver.finalize()).unwrap();
        block_on(driver.sync_particle_store()).unwrap();
        let balance = block_on(driver.download_mass_ledger_balance()).unwrap();
        (
            bytemuck::cast_slice::<_, u8>(driver.particle_store().as_slice()).to_vec(),
            format!("{balance:?}"),
        )
    });
    assert!(direct == indexed, "final output and ledger");

    // The plan contains the buffers of the driver.
    let bytes = drivers[1].test_cell_order().unwrap().test_bytes();
    let expected = [bytes.slot_order, bytes.cursors, bytes.control];
    assert_eq!(expected, [4 * 1_000 + 8, 4 * (121 * 81 + 256) + 8, 16]);
    let request = stage_b_plan(&ctx, CellIndex, 1 << 40);
    let plan = CohortPlan::new(&CohortPlanRequest {
        logical_particles: SLOTS as u64,
        ..request
    });
    let planned: Vec<_> = plan
        .unwrap()
        .resources
        .iter()
        .filter(|r| r.name.starts_with("cell_index"))
        .map(|r| r.bytes_per_buffer)
        .collect();
    assert_eq!(planned, expected);

    // Two cohorts one after the other, each with its own order.
    let setup = stage_b_setup(CellIndex);
    let mut results = Vec::new();
    for order in [Slot, CellIndex] {
        let half = CohortPlan::new(&CohortPlanRequest {
            logical_particles: PARTICLES as u64 / 2,
            ..stage_b_plan(&ctx, order, 1 << 40)
        });
        let budget = half.unwrap().gpu.batch_peak_bytes;
        let plan = CohortPlan::new(&stage_b_plan(&ctx, order, budget)).unwrap();
        assert_eq!((plan.cohort_count, plan.batch_count), (2, 2));
        let fresh = || crate::release_injection::ReleaseAllocationInput::Fresh;
        if order == Slot {
            // A plan without the buffers of the order admits no run that needs them.
            let refused = CohortRun::admit(Arc::clone(&ctx), setup.clone(), fresh(), plan.clone());
            assert!(
                matches!(refused, Err(TimeLoopError::CohortRun(reason)) if reason.contains("order"))
            );
        }
        let mut run =
            CohortRun::admit(Arc::clone(&ctx), stage_b_setup(order), fresh(), plan).unwrap();
        while let Some(mut batch) = block_on(run.next_batch()).unwrap() {
            let mut slot = CanonicalMeteorologySlot::default();
            let canonical = source();
            let owners = batch
                .prepare_canonical_meteorology(&canonical, &mut slot)
                .unwrap();
            while batch.has_remaining_steps() {
                block_on(batch.run_timestep(&owners, &forcing)).unwrap();
            }
            block_on(run.complete(batch)).unwrap();
        }
        let result = run.finish().unwrap();
        results.push((
            bytemuck::cast_slice::<_, u8>(&result.particles).to_vec(),
            format!("{:?}", result.ledger.steps),
        ));
    }
    assert!(results[0] == results[1], "cohorts");
}

/// Counted bytes of the order in a stage B driver of `SLOTS` slots: slot order, cursors and control.
fn order_bytes(allocated: &AllocatedBytes<'_>) -> u64 {
    allocated.sum(&[(STORAGE_COPIED, &[4_008, 40_236]), (UNIFORM, &[16])])
}

/// The MX150 aligned the uniform buffer to 256 bytes and the storage buffers to 16. Its campaign of
/// 2026-12-28 observed 44,512 bytes, and one granularity for all buffers expected 44,272 (#618).
#[test]
fn test_cell_index_order_bytes_depend_on_the_use_of_each_buffer() {
    let aligned = |uniform: u64| {
        AllocatedBytes::of_rule(move |usage: BufferUse, size| {
            size.next_multiple_of(if usage == UNIFORM { uniform } else { 16 })
        })
    };
    assert_eq!(order_bytes(&aligned(256)), 44_512);
    assert_eq!(order_bytes(&aligned(16)), 44_272);
}

/// The order adds three buffers for the life of the driver and nothing that begins or ends with a step.
/// So the two phases that the plan of #663 separates still exclude each other.
#[test]
fn test_cell_index_order_adds_no_buffer_with_the_lifetime_of_a_step() {
    use TransportSamplingOrder::{CellIndex, Slot};
    if unsupported_process() {
        return;
    }
    let ctx = Arc::new(block_on(GpuContext::new()).expect("#618 requires WGSL execution"));
    let (snapshots, geometries) = stage_b_analyses(NATIVE_LEVELS);
    let live = || {
        crate::gpu::buffers::wait_for_submitted_work(&ctx).unwrap();
        let hal = ctx.device.get_internal_counters().hal;
        (hal.buffer_memory.read() as i64, hal.buffers.read() as i64)
    };
    // The first submission frees what opening the device left.
    let encoder = ctx.device.create_command_encoder(&Default::default());
    ctx.submit(encoder.finish()).unwrap();
    let run = |order| {
        let before = live();
        let mut driver = stage_b_driver(&ctx, order);
        let mut slot = CanonicalMeteorologySlot::default();
        let source = bracket(&ctx, snapshots.each_ref(), geometries.each_ref());
        let prepared = driver
            .prepare_canonical_meteorology(source, &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        let forcing = ForwardStepForcing::default();
        let mut states = Vec::new();
        for _ in 0..=STEPS {
            block_on(driver.run_timestep(owners.as_ref(), &forcing)).unwrap();
            let after = live();
            states.push((after.0 - before.0, after.1 - before.1));
        }
        states
    };
    let direct = run(Slot);
    let indexed = run(CellIndex);
    let expected = i64::try_from(order_bytes(&AllocatedBytes::of_device(
        &ctx.device,
        &ctx.queue,
    )))
    .unwrap();
    let added: Vec<_> = indexed
        .iter()
        .zip(&direct)
        .map(|(indexed, direct)| (indexed.0 - direct.0, indexed.1 - direct.1))
        .collect();
    println!("CELL-ORDER-618: {added:?} bytes and buffers, {expected} bytes expected");
    assert!(added.iter().all(|added| *added == (expected, 3)));
}

/// A run without a complete order publishes nothing, and its verdict stays until the end.
#[test]
fn test_cell_index_order_missing_scatter_rejects_the_run() {
    if unsupported_process() {
        return;
    }
    let ctx = Arc::new(block_on(GpuContext::new()).expect("#618 requires WGSL execution"));
    let (snapshots, geometries) = stage_b_analyses(NATIVE_LEVELS);
    let mut driver = stage_b_driver(&ctx, TransportSamplingOrder::CellIndex);
    let mut slot = CanonicalMeteorologySlot::default();
    let source = bracket(&ctx, snapshots.each_ref(), geometries.each_ref());
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    for step in 0..=STEPS {
        if step == 1 {
            TEST_MISSING_ORDER_WORK.set(Some((OrderPass::Scatter, MissingWork::Pass)));
        }
        block_on(driver.run_timestep(owners.as_ref(), &ForwardStepForcing::default())).unwrap();
    }
    let verdict = block_on(driver.finalize());
    assert!(
        matches!(
            verdict,
            Err(TimeLoopError::MassLedgerRejected { step: 1, .. })
        ),
        "{verdict:?}"
    );
    assert!(block_on(driver.download_mass_ledger_balance()).is_err());
}

/// The number of heights is known only with the first bracket. It stops the run before encoding.
#[test]
fn test_cell_index_order_refuses_other_heights_before_encoding() {
    if unsupported_process() {
        return;
    }
    let ctx = Arc::new(block_on(GpuContext::new()).expect("#618 requires WGSL execution"));
    let mut driver = stage_b_driver(&ctx, TransportSamplingOrder::CellIndex);
    let (snapshots, geometries) = stage_b_analyses(NATIVE_LEVELS - 1);
    let source = bracket(&ctx, snapshots.each_ref(), geometries.each_ref());
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let step = block_on(driver.run_timestep(owners.as_ref(), &ForwardStepForcing::default()));
    assert!(
        matches!(step, Err(TimeLoopError::CellIndexOrder(reason)) if reason.contains("heights")),
        "{step:?}"
    );
    assert_eq!(driver.current_time_seconds(), START_SECONDS);
}
