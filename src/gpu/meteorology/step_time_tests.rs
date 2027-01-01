//! Production steps resolve their times without reading the wind values again (#475).
//! Required adapter. Both drivers integrate a complete bracket.

use super::{
    analytic_snapshot, bracket_with_density, gas_settling, native_motion, runtime, START_SECONDS,
};
use crate::{
    coords::GridDomain,
    gpu::meteorology::resident::ResidentSampleMetadata,
    meteorology::{
        scans_during,
        temporal::{
            resolve_temporal_bracket, RequestedSampleTime, TemporalApplication, TemporalError,
        },
        vertical::reconstruct_vertical_geometry_with_motion,
        FieldId, Snapshot,
    },
    release::LegacyReleaseConfig,
    simulation::{
        BackwardReceptorConfig, BackwardTimeLoopConfig, BackwardTimeLoopDriver,
        CanonicalMeteorologyBracket, CanonicalMeteorologySlot, ForwardStepForcing,
        ForwardTimeLoopConfig, ForwardTimeLoopDriver, MetTimeBracket,
    },
    wind::{uniform_wind_field, SurfaceFields, WindFieldGrid},
};
use std::sync::Arc;

const SOURCE: &str = "#475 declared synthetic geometry";
const STEPS: i64 = 4;
const GRID: GridDomain = GridDomain {
    xlon0: 6.0,
    ylat0: 50.0,
    dx: 0.25,
    dy: 0.25,
    nx: 8,
    ny: 4,
};

#[allow(clippy::large_enum_variant)] // One driver at a time, held on the stack of one test.
enum Driver {
    Forward(ForwardTimeLoopDriver),
    Backward(BackwardTimeLoopDriver),
}

/// Run `$body` for the driver of either direction.
macro_rules! with_driver {
    ($driver:expr, $name:ident => $body:expr) => {
        match $driver {
            Driver::Forward($name) => $body,
            Driver::Backward($name) => $body,
        }
    };
}

fn driver(backward: bool) -> Driver {
    // One step more than the bracket covers, so the bracket and not the run end rejects it.
    if backward {
        let config = BackwardTimeLoopConfig {
            transport_settling: Some(gas_settling(1)),
            start_timestamp: "20240101000004".into(),
            end_timestamp: "20231231235958".into(),
            timestep_seconds: 1,
            receptors: vec![BackwardReceptorConfig {
                species_masses_kg: None,
                name: "probe".into(),
                lon: 6.5625,
                lat: 50.25,
                z_m: 100.0,
                particle_count: 1,
                mass_kg: 1.0,
            }],
            ..BackwardTimeLoopConfig::default()
        };
        return Driver::Backward(
            pollster::block_on(BackwardTimeLoopDriver::new_with_prescribed_test_receptors(
                config, GRID, 1,
            ))
            .expect("required backward WGSL adapter"),
        );
    }
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(gas_settling(1)),
        start_timestamp: "20240101000000".into(),
        end_timestamp: "20240101000006".into(),
        timestep_seconds: 1,
        ..ForwardTimeLoopConfig::default()
    };
    let releases = [LegacyReleaseConfig {
        name: "probe".into(),
        start_time: "20240101000000".into(),
        end_time: "20240101000000".into(),
        lon: 6.6875,
        lat: 50.25,
        z_min: 100.0,
        z_max: 100.0,
        mass_kg: 1.0,
        species_masses_kg: None,
        particle_count: 1,
        raw: std::collections::BTreeMap::new(),
    }];
    Driver::Forward(
        pollster::block_on(ForwardTimeLoopDriver::new_legacy_test_sources(
            config, &releases, GRID, 1,
        ))
        .expect("required forward WGSL adapter"),
    )
}

/// The recorded bracket of every sample must be the one of the checking public interface.
fn assert_public_bracket(
    samples: &[ResidentSampleMetadata],
    snapshots: [&Snapshot; 2],
    current: i64,
    predicted: i64,
) -> Vec<TemporalApplication> {
    assert_eq!(samples.len(), 6, "three components in two stages");
    let calendar = snapshots[0].fields[0].time.calendar;
    samples
        .iter()
        .enumerate()
        .map(|(index, sample)| {
            let time = if index < 3 { current } else { predicted };
            let id = [FieldId::WindU, FieldId::WindV, FieldId::WindU][index % 3];
            let request = RequestedSampleTime::new(calendar, time);
            let expected = resolve_temporal_bracket(id, &snapshots, request).expect("bracket");
            let used = sample.temporal_bracket.as_ref().expect("temporal bracket");
            assert_eq!(used.weights, expected.weights);
            assert_eq!(used.application, expected.application);
            assert_eq!(used.source_timestamps, expected.source_timestamps);
            assert_eq!(
                (used.lower_index, used.upper_index),
                (expected.lower_index, expected.upper_index)
            );
            used.application
        })
        .collect()
}

#[test]
fn test_production_steps_resolve_times_without_reading_wind_values() {
    let snapshots = [0, STEPS].map(|offset| analytic_snapshot(START_SECONDS + offset, true));
    let snapshots = snapshots.each_ref();
    let runtimes = snapshots.map(|s| runtime(s, SOURCE));
    let legacy_wind = uniform_wind_field(
        &WindFieldGrid::new(
            8,
            4,
            3,
            3,
            3,
            0.25,
            0.25,
            6.0,
            50.0,
            ndarray::Array1::from_vec(vec![0.0, 1.0, 2.0]),
        ),
        1000.0,
        1000.0,
        1000.0,
    );
    let mut surface = SurfaceFields::zeros(8, 4);
    surface.surface_pressure_pa.fill(101_325.0);
    surface.temperature_2m_k.fill(290.0);
    surface.dewpoint_2m_k.fill(285.0);
    surface.mixing_height_m.fill(1000.0);
    let forcing = ForwardStepForcing::default();
    for backward in [false, true] {
        let mut driver = driver(backward);
        let mut slot = CanonicalMeteorologySlot::default();
        let (owners, scans) = scans_during(|| {
            with_driver!(&driver, d => {
                let source = bracket_with_density(d.meteorology_context(), snapshots, runtimes.each_ref());
                let prepared = d
                    .prepare_canonical_meteorology(source, &mut slot)
                    .expect("adoption");
                Arc::clone(prepared.resources())
            })
        });
        // U and V in the bracket, then the owners of U, V, W, density and gradient, each for two snapshots.
        assert_eq!(scans, 14, "the adoption reads the values");
        let met = MetTimeBracket {
            canonical: Some(&owners),
            wind_t0: &legacy_wind,
            wind_t1: &legacy_wind,
            surface_t0: &surface,
            surface_t1: &surface,
            time_t0_seconds: START_SECONDS,
            time_t1_seconds: START_SECONDS + STEPS,
        };
        let (start, sign) = if backward {
            (START_SECONDS + STEPS, -1)
        } else {
            (START_SECONDS, 1)
        };
        let mut applications = Vec::new();
        for step in 0..STEPS {
            let ((), scans) = scans_during(|| {
                with_driver!(&mut driver, d => {
                    pollster::block_on(d.run_timestep(&met, &forcing)).expect("step");
                });
            });
            assert_eq!(scans, 0, "step {step}, backward {backward}");
            let samples =
                with_driver!(&driver, d => pollster::block_on(d.test_advection_state()).2);
            let current = start + sign * step;
            applications.extend(assert_public_bracket(
                &samples,
                snapshots,
                current,
                current + sign,
            ));
        }
        for application in [
            TemporalApplication::FirstEndpoint,
            TemporalApplication::LinearInterior,
            TemporalApplication::LastEndpoint,
        ] {
            assert!(applications.contains(&application), "{application:?}");
        }
        let error = with_driver!(&mut driver, d => {
            pollster::block_on(d.run_timestep(&met, &forcing)).map(|_| ())
        })
        .expect_err("a step beyond the bracket")
        .to_string();
        let expected = if backward {
            TemporalError::BeforeFirstCoverage {
                requested: START_SECONDS - 1,
                first: START_SECONDS,
            }
        } else {
            TemporalError::AfterLastCoverage {
                requested: START_SECONDS + STEPS + 1,
                last: START_SECONDS + STEPS,
            }
        };
        assert!(error.contains(&expected.to_string()), "{error}");
    }
}

#[test]
fn test_bracket_construction_rejects_nonfinite_wind_values() {
    let Driver::Forward(driver) = driver(false) else {
        unreachable!("forward driver requested")
    };
    let valid = [0, STEPS].map(|offset| analytic_snapshot(START_SECONDS + offset, true));
    let runtimes = valid.each_ref().map(|s| runtime(s, SOURCE));
    let views = || {
        runtimes
            .each_ref()
            .map(|r| r.runtime_view().expect("runtime view"))
    };
    let mut slot = CanonicalMeteorologySlot::default();
    let source = bracket_with_density(
        driver.meteorology_context(),
        valid.each_ref(),
        runtimes.each_ref(),
    );
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .expect("valid adoption");
    let members = &prepared.resources().fields()[0].members;
    let uv = [0, 1].map(|i| Arc::clone(members[i].prepared_uv.as_ref().expect("U/V")));
    let w = [0, 1].map(|i| Arc::clone(members[i].prepared_w.as_ref().expect("W")));
    for index in 0..2 {
        for value in [f32::NAN, f32::INFINITY, f32::NEG_INFINITY] {
            for id in [FieldId::WindU, FieldId::WindV] {
                let mut snapshots = valid.clone();
                let field = snapshots[index].fields.iter_mut().find(|f| f.id == id);
                *field.expect("wind field").values.last_mut().expect("value") = value;
                let result = CanonicalMeteorologyBracket::from_shared_height_vector(
                    snapshots.each_ref(),
                    views(),
                    uv.clone(),
                    w.clone(),
                );
                assert!(result.is_err(), "{id:?} {value} in snapshot {index}");
            }
            // W of a prepared vector is the native motion, which its geometry must accept first.
            let mut motion = native_motion(&valid[index], SOURCE);
            *motion.values.last_mut().expect("value") = value;
            assert!(
                reconstruct_vertical_geometry_with_motion(&valid[index], &motion).is_err(),
                "W {value} in snapshot {index}"
            );
        }
    }
}
