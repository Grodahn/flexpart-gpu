//! #286 stage-local regional X scaling through the real deterministic forward driver.
//!
//! The predictor must consume each lane's current Y and the corrector the same lane's
//! placed-predictor Y. Small analytic corrections cannot distinguish the two latitudes by
//! displacement alone, so the tests inspect the actual device stage operands.

use super::*;
use crate::gpu::advection_resident::{
    PredictorStateFault, RegionalXGeometry, MAX_LATITUDE_OPERAND_RAD, PREDICTOR_STATE_REGIONS,
    TEST_PREDICTOR_STATE_FAULT,
};
use crate::gpu::meteorology::resident::ResidentQueryLane;
use crate::meteorology::{HorizontalGrid, LongitudeDomain};
use crate::reference::m1::M1Reference;
use crate::simulation::ForwardXDisplacementScaling;

/// Active lanes for the regional cases. The stratified release places lane 2 on a
/// different latitude row from lanes 0 and 1.
const ACTIVE: usize = 3;

/// Three particles released over a lon/lat box so that the lanes span two latitudes.
fn spread_releases(species: &[SpeciesConfig], z_m: f32) -> Vec<ReleaseSpec> {
    let input = format!(
        "ID=m1,START={START},END={START},LON_MIN=6.7,LON_MAX=7.2,LAT_MIN=50.1,LAT_MAX=50.6,Z1={z_m},Z2={z_m},VERTICAL_REF=agl,PARTICLES=3,MASS_SPECIES='12'"
    );
    let declarations =
        ReleaseConfig::parse_many(&input, std::path::Path::new("m1/RELEASES")).unwrap();
    ReleaseConfig::normalize_forward_mass(&declarations, species).unwrap()
}

fn regional_config(scaling: ForwardXDisplacementScaling) -> ForwardTimeLoopConfig {
    ForwardTimeLoopConfig {
        x_displacement_scaling: scaling,
        ..config()
    }
}

fn canonical_grid() -> HorizontalGrid {
    let grid = grid();
    HorizontalGrid {
        nx: grid.nx,
        ny: grid.ny,
        xlon0_deg: grid.xlon0,
        ylat0_deg: grid.ylat0,
        dx_deg: grid.dx,
        dy_deg: grid.dy,
        longitude_domain: LongitudeDomain::Minus180To180,
    }
}

/// Lane-major view of the resident predictor state read back after the step.
struct StageOperands<'a> {
    words: &'a [u32],
    capacity: usize,
}

impl StageOperands<'_> {
    fn word(&self, region: usize, lane: usize) -> u32 {
        self.words[region * self.capacity + lane]
    }
    fn float(&self, region: usize, lane: usize) -> f32 {
        f32::from_bits(self.word(region, lane))
    }
    /// (grid Y, latitude operand, X scale) of the predictor (0) or corrector (1) stage.
    fn stage(&self, stage: usize, lane: usize) -> [f32; 3] {
        let first = 6 + 3 * stage;
        [first, first + 1, first + 2].map(|region| self.float(region, lane))
    }
}

fn split_y(query: &ResidentQueryLane) -> f32 {
    #[allow(clippy::cast_precision_loss)]
    let cell = query.cell_y as f32;
    cell + query.fraction_y
}

fn split_x(cell: i32, fraction: f32) -> f64 {
    f64::from(cell) + f64::from(fraction)
}

/// Fail unless each stage used its own lane's latitude: start Y for the predictor and the
/// placed predictor Y for the corrector. Independent of the displacement budget.
fn check_stage_latitudes(
    state: &StageOperands<'_>,
    queries: &[ResidentQueryLane],
    active: usize,
) -> Result<(), String> {
    for lane in 0..active {
        let start = split_y(&queries[lane]);
        let placed = split_y(&queries[state.capacity + lane]);
        let [predictor_y, ..] = state.stage(0, lane);
        let [corrector_y, ..] = state.stage(1, lane);
        if state.word(5, lane) != lane as u32 {
            return Err(format!(
                "lane {lane}: predictor state owned by another lane"
            ));
        }
        if predictor_y.to_bits() != start.to_bits() {
            return Err(format!(
                "lane {lane}: predictor latitude is not its start Y"
            ));
        }
        if corrector_y.to_bits() != placed.to_bits() {
            return Err(format!(
                "lane {lane}: corrector latitude {corrector_y} is not its placed predictor Y {placed}"
            ));
        }
    }
    Ok(())
}

/// Each stage scale must equal `dxconst / cos(operand)` of its own operand.
fn check_stage_scales(state: &StageOperands<'_>, geometry: RegionalXGeometry, active: usize) {
    for lane in 0..active {
        for stage in 0..2 {
            let [grid_y, operand, scale] = state.stage(stage, lane);
            let mirror = geometry.latitude_operand(grid_y);
            assert!(
                (operand - mirror).abs() <= 2.0 * f32::EPSILON * mirror.abs(),
                "lane {lane} stage {stage}: operand {operand} differs from {mirror}"
            );
            assert!(operand.abs() < MAX_LATITUDE_OPERAND_RAD);
            let expected = f64::from(geometry.dxconst) / f64::from(operand).cos();
            assert!(
                ((f64::from(scale) - expected) / expected).abs() <= 1e-6,
                "lane {lane} stage {stage}: X scale {scale} differs from {expected}"
            );
        }
    }
}

struct RegionalRun {
    initial: Vec<crate::particles::Particle>,
    particles: Vec<crate::particles::Particle>,
    status: Vec<u32>,
    values: Vec<f32>,
    queries: Vec<ResidentQueryLane>,
    state: Vec<u32>,
    result_is_err: bool,
    finalized: Result<(), TimeLoopError>,
    balance_available: bool,
}

async fn run_regional(
    scaling: ForwardXDisplacementScaling,
    fault: Option<PredictorStateFault>,
    snapshots: &[Snapshot; 2],
    runtimes: [&VerticalTransformResult; 2],
    releases: &[ReleaseSpec],
    species: &[SpeciesConfig],
) -> RegionalRun {
    let mut driver = driver(regional_config(scaling), releases, species)
        .await
        .expect("required #286 WGSL adapter");
    driver.test_set_active_prefix(ACTIVE);
    let initial = driver.test_raw_particles().await;
    let ctx = driver.meteorology_context();
    let source = bracket(ctx, snapshots.each_ref(), runtimes);
    let mut slot = CanonicalMeteorologySlot::default();
    let owners = Arc::clone(
        driver
            .prepare_canonical_meteorology(source, &mut slot)
            .unwrap()
            .resources(),
    );
    TEST_PREDICTOR_STATE_FAULT.with(|saved| saved.set(fault));
    let result = driver
        .run_timestep(owners.as_ref(), &ForwardStepForcing::default())
        .await;
    assert!(
        TEST_PREDICTOR_STATE_FAULT
            .with(std::cell::Cell::take)
            .is_none(),
        "predictor state fault hook was not consumed"
    );
    let (particles, status, _, values, queries) = driver.test_advection_state().await;
    let state = driver.test_predictor_state().await;
    let finalized = driver.finalize().await;
    let balance_available = driver.download_mass_ledger_balance().await.is_ok();
    RegionalRun {
        initial,
        particles,
        status,
        values,
        queries,
        state,
        result_is_err: result.is_err(),
        finalized,
        balance_available,
    }
}

fn assert_fatal_unpublished(run: &RegionalRun, label: &str) {
    let compaction = std::env::var("FLEXPART_GPU_COMPACTION").as_deref() == Ok("1");
    assert_eq!(run.result_is_err, compaction, "{label}: step result");
    assert_ne!(
        run.status[6 * (CAPACITY + 1)],
        0,
        "{label}: corrector fatal word not raised"
    );
    assert!(
        matches!(run.finalized, Err(TimeLoopError::MassLedgerRejected { .. })),
        "{label}: ledger accepted a fatal transport step"
    );
    assert!(!run.balance_available, "{label}: ledger balance published");
    assert_eq!(
        bytemuck::cast_slice::<_, u8>(&run.particles),
        bytemuck::cast_slice::<_, u8>(&run.initial),
        "{label}: scientific particles changed"
    );
}

#[test]
fn test_deterministic_forward_regional_x_stage_latitudes_per_lane() {
    pollster::block_on(async {
        let snapshots = [
            analytic_snapshot(START_SECONDS, true),
            analytic_snapshot(START_SECONDS + 4, true),
        ];
        let native = snapshots.each_ref().map(|snapshot| {
            let mut motion = native_motion(snapshot, "#286 synthetic upward motion");
            motion.values.fill(-1.0);
            motion
        });
        let runtimes = [0, 1]
            .map(|i| reconstruct_vertical_geometry_with_motion(&snapshots[i], &native[i]).unwrap());
        let refs = runtimes.each_ref();
        let top = refs[0]
            .runtime_view()
            .unwrap()
            .level(0, 0, 0)
            .unwrap()
            .height_agl_m;
        let species = config()
            .transport_settling
            .as_ref()
            .unwrap()
            .species
            .clone();
        let releases = spread_releases(&species, 0.5 * top);
        let geometry = RegionalXGeometry::from_grid(&canonical_grid()).unwrap();
        let stage_local = ForwardXDisplacementScaling::StageLocalLatitude;

        let clean = run_regional(stage_local, None, &snapshots, refs, &releases, &species).await;
        clean.finalized.as_ref().expect("clean regional step");
        assert!(!clean.result_is_err && clean.balance_available);
        assert!(clean
            .status
            .iter()
            .step_by(CAPACITY + 1)
            .all(|fatal| *fatal == 0));
        let state = StageOperands {
            words: &clean.state,
            capacity: CAPACITY,
        };
        assert_eq!(
            clean.state.len(),
            PREDICTOR_STATE_REGIONS as usize * CAPACITY
        );
        check_stage_latitudes(&state, &clean.queries, ACTIVE).unwrap();
        check_stage_scales(&state, geometry, ACTIVE);
        // Distinct active latitudes, and every predictor latitude differs from its start.
        let starts = [0, ACTIVE - 1].map(|lane| state.stage(0, lane)[0]);
        assert_ne!(starts[0].to_bits(), starts[1].to_bits());
        for lane in 0..ACTIVE {
            assert_ne!(
                state.stage(0, lane)[0].to_bits(),
                state.stage(1, lane)[0].to_bits()
            );
            assert_ne!(
                state.stage(0, lane)[2].to_bits(),
                state.stage(1, lane)[2].to_bits()
            );
        }
        // Inactive lanes keep their reset state and never acquire an owner.
        for lane in ACTIVE..CAPACITY {
            assert_eq!(state.word(5, lane), u32::MAX);
        }
        // Composed X increments: u0 * dt at the start scale, then the half wind difference
        // at the placed-predictor scale, each placed on the existing split coordinate.
        let dt = 1.0_f32;
        for lane in 0..ACTIVE {
            let (u0, u1) = (clean.values[lane], clean.values[3 * CAPACITY + lane]);
            assert_ne!(u0.to_bits(), u1.to_bits());
            let q0 = &clean.queries[lane];
            let q1 = &clean.queries[CAPACITY + lane];
            let particle = &clean.particles[lane];
            let predictor_dx =
                split_x(q1.cell_x, q1.fraction_x) - split_x(q0.cell_x, q0.fraction_x);
            let corrector_dx =
                split_x(particle.cell_x, particle.pos_x) - split_x(q1.cell_x, q1.fraction_x);
            let expected = [
                f64::from((u0 * dt) * state.stage(0, lane)[2]),
                f64::from((((u1 - u0) * 0.5) * dt) * state.stage(1, lane)[2]),
            ];
            for (observed, expected) in [predictor_dx, corrector_dx].into_iter().zip(expected) {
                assert!(
                    (observed - expected).abs() <= 2e-7,
                    "lane {lane}: X increment {observed} differs from {expected}"
                );
            }
        }

        // A start latitude substituted at correction cannot be seen in the small displacement
        // but is rejected by the stage-operand check.
        let substituted = run_regional(
            stage_local,
            Some(PredictorStateFault::SubstituteStartLatitude),
            &snapshots,
            refs,
            &releases,
            &species,
        )
        .await;
        substituted.finalized.as_ref().unwrap();
        for lane in 0..ACTIVE {
            let displaced =
                (split_x(
                    substituted.particles[lane].cell_x,
                    substituted.particles[lane].pos_x,
                ) - split_x(clean.particles[lane].cell_x, clean.particles[lane].pos_x))
                .abs();
            assert!(
                displaced <= 3e-6,
                "substitution exceeded the displacement budget"
            );
        }
        let substituted_state = StageOperands {
            words: &substituted.state,
            capacity: CAPACITY,
        };
        let error = check_stage_latitudes(&substituted_state, &substituted.queries, ACTIVE)
            .expect_err("substituted start latitude accepted");
        assert!(error.contains("corrector latitude"), "{error}");

        // Latitudes exchanged between lanes, owners intact: the operand check rejects it.
        let swapped = run_regional(
            stage_local,
            Some(PredictorStateFault::SwapLatitudes),
            &snapshots,
            refs,
            &releases,
            &species,
        )
        .await;
        let swapped_state = StageOperands {
            words: &swapped.state,
            capacity: CAPACITY,
        };
        let error = check_stage_latitudes(&swapped_state, &swapped.queries, ACTIVE)
            .expect_err("swapped lane latitudes accepted");
        assert!(error.contains("corrector latitude"), "{error}");

        // A complete predictor state handed to another lane, and non-finite predictor state,
        // raise the device fatal word before commit; status and ledger stay consistent.
        for fault in [
            PredictorStateFault::SwapLanes,
            PredictorStateFault::NonFiniteLatitude,
            PredictorStateFault::NonFiniteX,
        ] {
            let run = run_regional(
                stage_local,
                Some(fault),
                &snapshots,
                refs,
                &releases,
                &species,
            )
            .await;
            assert_fatal_unpublished(&run, &format!("{fault:?}"));
        }

        // The default fixed run scale writes no stage-local operands.
        let fixed = run_regional(
            ForwardXDisplacementScaling::FixedRunScale,
            None,
            &snapshots,
            refs,
            &releases,
            &species,
        )
        .await;
        fixed.finalized.as_ref().unwrap();
        let fixed_state = StageOperands {
            words: &fixed.state,
            capacity: CAPACITY,
        };
        for lane in 0..ACTIVE {
            assert!((6..12).all(|region| fixed_state.float(region, lane).is_nan()));
            assert_eq!(fixed_state.word(5, lane), lane as u32);
            assert_ne!(
                fixed.particles[lane].pos_x.to_bits(),
                clean.particles[lane].pos_x.to_bits()
            );
        }
        eprintln!(
            "DETERMINISTIC-FORWARD-286: stage-local predictor/corrector latitudes, lane ownership and fatal publication verified"
        );
    });
}

#[test]
fn test_deterministic_forward_regional_x_incompatible_selection_rejected() {
    pollster::block_on(async {
        let config = regional_config(ForwardXDisplacementScaling::StageLocalLatitude);
        let species = config.transport_settling.as_ref().unwrap().species.clone();
        let releases = releases(&species, 100.0);
        assert!(matches!(
            ForwardTimeLoopDriver::new(config.clone(), &releases, &species, grid(), CAPACITY).await,
            Err(TimeLoopError::DeterministicAdvection(_))
        ));
        let legacy = ForwardTimeLoopConfig {
            transport_settling: None,
            ..config.clone()
        };
        assert!(matches!(
            ForwardTimeLoopDriver::new_legacy_diagnostic(legacy, &[], grid(), CAPACITY).await,
            Err(TimeLoopError::DeterministicAdvection(_))
        ));
    });
}

/// Original update-xy rows of one release, admitted by that release's own receipt.
///
/// #284 binds the 11.1 observation through its provenance record; #320 regenerated
/// it on 11.2 and binds it through the reference handoff.
fn pinned_update_xy(
    reference: M1Reference,
    observations: &'static [u8],
) -> Result<Vec<serde_json::Value>, String> {
    let run = reference
        .admit_run(
            reference.select(
                include_bytes!("../../../fixtures/corpus/cases/M1-ERA5-DET-277.json"),
                include_bytes!("../../../fixtures/corpus/cases/M1-ERA5-DET-320.json"),
            ),
            reference.select(
                include_bytes!("../../../fixtures/etex/m1-petterssen-x-v1/run-manifest.json"),
                include_bytes!("../../../fixtures/etex/m1-reference-11.2-v1/run-manifest.json"),
            ),
            reference.select(
                None,
                Some(include_bytes!(
                    "../../../fixtures/etex/m1-reference-11.2-v1/handoff.json"
                )),
            ),
        )
        .map_err(|error| error.to_string())?;
    match reference {
        M1Reference::Historical11_1 => require_284_observation(observations)?,
        M1Reference::Target11_2 => run
            .require_output(
                ("trace", "update-xy.txt"),
                "petterssen-x/update-xy.txt",
                observations,
            )
            .map_err(|error| error.to_string())?,
    }
    Ok(std::str::from_utf8(observations)
        .expect("frozen observation is UTF-8")
        .lines()
        .map(|line| {
            serde_json::from_str(line.strip_prefix("M1_X ").expect("update-xy row"))
                .expect("update-xy row is JSON")
        })
        .collect())
}

/// Require the #284 provenance record to own exactly these 11.1 observation bytes.
fn require_284_observation(observations: &[u8]) -> Result<(), String> {
    let provenance: serde_json::Value = serde_json::from_slice(include_bytes!(
        "../../../fixtures/etex/m1-petterssen-x-v1/observation-provenance.json"
    ))
    .map_err(|error| error.to_string())?;
    let digest = crate::gpu::vertical::sha256_hex(observations);
    (provenance["oracle_revision"] == M1Reference::Historical11_1.pinned_commit()
        && provenance["observation_sha256"] == digest)
        .then_some(())
        .ok_or_else(|| "update-xy bytes are not the #284 observation".to_owned())
}

/// Every original row must reproduce the host grid constant and latitude operand bits.
fn assert_original_operands(geometry: &RegionalXGeometry, rows: &[serde_json::Value]) {
    assert_eq!(rows.len(), 8);
    let number = |row: &serde_json::Value, key: &str| row[key].as_f64().expect("finite operand");
    for row in rows {
        assert_eq!(
            geometry.dxconst.to_bits(),
            (number(row, "dxconst") as f32).to_bits()
        );
        assert_eq!(
            geometry
                .latitude_operand(number(row, "y_before") as f32)
                .to_bits(),
            (number(row, "latitude_operand_radians") as f32).to_bits()
        );
    }
}

#[test]
fn test_deterministic_forward_regional_x_geometry_admission() {
    // The pinned grid reproduces the original binary32 dxconst bits of both releases.
    let etex = HorizontalGrid {
        nx: 65,
        ny: 41,
        xlon0_deg: -8.0,
        ylat0_deg: 43.0,
        dx_deg: 0.25,
        dy_deg: 0.25,
        longitude_domain: LongitudeDomain::Minus180To180,
    };
    let geometry = RegionalXGeometry::from_grid(&etex).unwrap();
    assert_eq!(geometry.dxconst.to_bits(), 3.597_286_2e-5_f32.to_bits());
    let historical =
        include_bytes!("../../../fixtures/etex/m1-petterssen-x-v1/update-xy.txt").as_slice();
    let target =
        include_bytes!("../../../fixtures/etex/m1-reference-11.2-v1/petterssen-x/update-xy.txt")
            .as_slice();
    let selected = M1Reference::from_env().unwrap();
    for reference in [
        selected,
        M1Reference::Historical11_1,
        M1Reference::Target11_2,
    ] {
        let observations = reference.select(historical, target);
        let rows = pinned_update_xy(reference, observations).unwrap();
        assert_original_operands(&geometry, &rows);
        assert!(pinned_update_xy(reference, &observations[1..]).is_err());
    }
    // update-xy.txt row 1: y_before 20.23199462890625 gives the operand 0.83877032995224.
    assert_eq!(
        geometry
            .latitude_operand(f32::from_bits(0x41a1_db20))
            .to_bits(),
        0x3f56_b9a7
    );
    // The WGSL literal is the same binary32 bound as the host admission constant.
    #[allow(clippy::excessive_precision, clippy::approx_constant)]
    let wgsl_bound = 1.570_796_3_f32;
    assert_eq!(wgsl_bound.to_bits(), MAX_LATITUDE_OPERAND_RAD.to_bits());
    RegionalXGeometry::from_grid(&canonical_grid()).unwrap();
    let rejected = [
        HorizontalGrid {
            dx_deg: 45.0,
            ..canonical_grid()
        },
        HorizontalGrid {
            ylat0_deg: 89.5,
            dy_deg: 0.25,
            ..canonical_grid()
        },
        HorizontalGrid {
            ylat0_deg: -90.0,
            ..canonical_grid()
        },
        HorizontalGrid {
            dy_deg: f64::NAN,
            ..canonical_grid()
        },
        HorizontalGrid {
            dx_deg: 0.0,
            ..canonical_grid()
        },
        HorizontalGrid {
            ylat0_deg: 89.999_999_9,
            dy_deg: 1e-8,
            ..canonical_grid()
        },
        HorizontalGrid {
            ny: 1,
            ..canonical_grid()
        },
    ];
    for grid in rejected {
        assert!(
            matches!(
                RegionalXGeometry::from_grid(&grid),
                Err(MeteorologyCompositionError::Incompatible(_))
            ),
            "admitted {grid:?}"
        );
    }
}
