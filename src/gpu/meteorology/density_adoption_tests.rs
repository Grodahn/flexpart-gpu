//! Adoption of density and gradient into a canonical bracket (#625, package B). Required adapter.

use super::wind_qualification_tests::driver;
use super::{analytic_snapshot, overwrite_at, prepared_vector, runtime, START_SECONDS};
use crate::{
    gpu::{
        meteorology::{CanonicalGpuField, MeteorologyCompositionError},
        shared_height::{PreparedBuffer, PreparedSharedHeightUv},
        shared_height_density::{
            PreparedSharedHeightDensity, SharedHeightDensityPreparer, SharedHeightDensitySource,
        },
        shared_height_w::PreparedSharedHeightW,
        GpuContext,
    },
    meteorology::{vertical::VerticalTransformResult, FieldId, SignConvention, Snapshot, Unit},
    simulation::{CanonicalMeteorologyBracket, CanonicalMeteorologySlot, ForwardStepForcing},
};
use std::sync::Arc;

type Density = [Arc<PreparedSharedHeightDensity>; 2];

/// Two analyses with one prepared wind bracket on one run target.
struct Weather {
    snapshots: [Snapshot; 2],
    runtimes: [VerticalTransformResult; 2],
    uv: [Arc<PreparedSharedHeightUv>; 2],
    w: [Arc<PreparedSharedHeightW>; 2],
}

impl Weather {
    fn new(ctx: &GpuContext) -> Self {
        let snapshots = [0, 1].map(|i| analytic_snapshot(START_SECONDS + i, true));
        let runtimes = snapshots
            .each_ref()
            .map(|s| runtime(s, "#625 declared synthetic geometry"));
        let (uv, w) = prepared_vector(ctx, snapshots.each_ref(), runtimes.each_ref(), 0);
        Self {
            snapshots,
            runtimes,
            uv,
            w,
        }
    }

    fn density(&self, ctx: &GpuContext) -> Density {
        let preparer = pollster::block_on(SharedHeightDensityPreparer::new(ctx)).unwrap();
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let density = [0, 1].map(|i| {
            let view = self.runtimes[i].runtime_view().unwrap();
            let uv = Arc::clone(&self.uv[i]);
            let source =
                SharedHeightDensitySource::upload(ctx, &self.snapshots[i], view, uv).unwrap();
            Arc::new(preparer.prepare(ctx, &source, &mut encoder).unwrap())
        });
        ctx.submit(encoder.finish()).unwrap();
        density
    }

    fn bracket(&self) -> CanonicalMeteorologyBracket<'_> {
        CanonicalMeteorologyBracket::from_shared_height_vector(
            self.snapshots.each_ref(),
            self.runtimes.each_ref().map(|r| r.runtime_view().unwrap()),
            self.uv.clone(),
            self.w.clone(),
        )
        .unwrap()
    }

    fn adopt(
        &self,
        ctx: &GpuContext,
        density: &[Arc<PreparedSharedHeightDensity>],
    ) -> Result<[CanonicalGpuField<'_>; 2], MeteorologyCompositionError> {
        let views = self.runtimes.each_ref().map(|r| r.runtime_view().unwrap());
        let snapshots = self.snapshots.each_ref();
        CanonicalGpuField::from_shared_height_density(ctx, &snapshots, &views, &self.uv, density)
    }
}

#[test]
fn test_density_bracket_carries_the_complete_provenance_of_both_fields() {
    let driver = driver();
    let ctx = driver.meteorology_context();
    let weather = Weather::new(ctx);
    let density = weather.density(ctx);
    let bracket = weather.bracket().with_air_density(density.clone()).unwrap();
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver
        .prepare_canonical_meteorology(bracket.clone(), &mut slot)
        .unwrap();
    assert!(!prepared.reused);

    let lineage = bracket.identity().density.as_ref().expect("lineage");
    assert_ne!(lineage[0].prepared_uv_sha256, lineage[1].prepared_uv_sha256);
    let fields = prepared.resources().density_fields().unwrap();
    for (index, field) in fields.iter().enumerate() {
        let expected = [
            (
                FieldId::AirDensity,
                Unit::KilogramPerCubicMeter,
                SignConvention::NonNegative,
            ),
            (
                FieldId::DensityGradient,
                Unit::KilogramPerQuarticMeter,
                SignConvention::SignedScalar,
            ),
        ][index];
        assert_eq!(field.field_id, expected.0);
        for (i, member) in field.members.iter().enumerate() {
            let descriptor = &member.field;
            assert_eq!(
                (descriptor.id, descriptor.unit, descriptor.sign),
                expected,
                "member {i}"
            );
            let levels = weather.uv[i].source_identity().levels as usize;
            assert_eq!(descriptor.shape, [8, 4, levels]);
            assert!(descriptor.values.is_empty(), "no host copy");
            let own = &density[i].resident()[index].read_only();
            assert_eq!(member.prepared_values().unwrap(), *own, "no device copy");
        }
        let identity = field.shared_height_identity(&[0, 1]).unwrap();
        assert_eq!(identity.preparation, "shared_height_density_625");
        assert!(identity.corrected_w.is_empty());
        let target = weather.uv[0].target().identity();
        assert_eq!(identity.target_identity_sha256, target.identity_sha256);
        for (query, prepared) in identity.density.iter().zip(&density) {
            let own = prepared.source_identity();
            assert_eq!(query.thermodynamics_sha256, own.thermodynamics_sha256);
            assert_eq!(query.coefficients_sha256, own.coefficients_sha256);
            assert_eq!(query.prepared_uv_sha256, own.prepared_uv_sha256);
            assert_eq!(query.algorithm, own.algorithm);
        }
        let text = serde_json::to_string(&identity).unwrap();
        assert_eq!(identity, serde_json::from_str(&text).unwrap());
    }
    drop(prepared);

    // The same owners are reused. A repeated preparation with equal bytes is another owner.
    let again = driver.prepare_canonical_meteorology(bracket, &mut slot);
    assert!(again.unwrap().reused);
    let repeated = weather.bracket().with_air_density(weather.density(ctx));
    let repeated = driver.prepare_canonical_meteorology(repeated.unwrap(), &mut slot);
    assert!(!repeated.unwrap().reused);
    let without = driver
        .prepare_canonical_meteorology(weather.bracket(), &mut slot)
        .unwrap();
    assert!(!without.reused);
    assert!(without.resources().density_fields().is_err());
}

#[test]
fn test_stale_mixed_and_foreign_density_is_rejected() {
    let driver = driver();
    let ctx = driver.meteorology_context();
    let weather = Weather::new(ctx);
    let own = weather.density(ctx);
    assert!(weather.adopt(ctx, &own).is_ok());
    // Equal bytes and equal digests, but another preparation with another run target.
    let other_run = Weather::new(ctx);
    let stale = other_run.density(ctx);
    assert_eq!(stale[0].source_identity(), own[0].source_identity());
    let elsewhere = pollster::block_on(GpuContext::new()).unwrap();
    let foreign = Weather::new(&elsewhere).density(&elsewhere);
    let [first, second] = &own;
    for (name, density) in [
        ("exchanged", [second, first]),
        ("one analysis twice", [first, first]),
        ("other run", [&stale[0], &stale[1]]),
        ("mixed runs", [first, &stale[1]]),
        ("other device", [&foreign[0], &foreign[1]]),
    ] {
        let density = density.map(Arc::clone);
        let error = weather.adopt(ctx, &density).err().expect(name).to_string();
        assert!(error.contains("another prepared U/V"), "{name}: {error}");
        let bracket = weather.bracket().with_air_density(density);
        assert!(bracket.is_err(), "{name}");
    }
    assert!(weather.adopt(ctx, &own[..1]).is_err(), "one member");
    assert!(weather.adopt(ctx, &[]).is_err(), "no member");
    assert!(weather.adopt(&elsewhere, &own).is_err(), "other context");
    // The winds are right, but the snapshots are not those of the preparation.
    let views = weather
        .runtimes
        .each_ref()
        .map(|r| r.runtime_view().unwrap());
    let mut changed = weather.snapshots.clone();
    let humidity = changed[1]
        .fields
        .iter_mut()
        .find(|f| f.id == FieldId::SpecificHumidity);
    humidity.unwrap().values[0] += 1e-4;
    let changed = changed.each_ref();
    let result =
        CanonicalGpuField::from_shared_height_density(ctx, &changed, &views, &weather.uv, &own);
    assert!(result.is_err(), "changed snapshot");
}

/// Transport in the same weather, with and without the density pair: same stages, same particles.
#[test]
fn test_deterministic_transport_is_independent_of_the_density_pair() {
    let run = |with_density: bool| {
        let mut driver = driver();
        let weather = Weather::new(driver.meteorology_context());
        let mut bracket = weather.bracket();
        if with_density {
            let density = weather.density(driver.meteorology_context());
            // Transport must not even check these fields.
            let gradient = density[1].resident()[1];
            let context = driver.meteorology_context();
            overwrite_at(context, gradient.read_only(), f32::NAN.to_bits(), 1, 0);
            bracket = bracket.with_air_density(density).unwrap();
        }
        let mut slot = CanonicalMeteorologySlot::default();
        let prepared = driver.prepare_canonical_meteorology(bracket, &mut slot);
        let owners = Arc::clone(prepared.unwrap().resources());
        let forcing = ForwardStepForcing::default();
        let step = driver.run_timestep(owners.as_ref(), &forcing);
        pollster::block_on(step).unwrap();
        let particles = pollster::block_on(driver.test_raw_particles());
        let bytes = bytemuck::cast_slice::<_, u8>(&particles).to_vec();
        let identity = serde_json::to_value(owners.bracket().identity()).unwrap();
        let query = owners.fields()[0].shared_height_identity(&[0, 1]).unwrap();
        let records = [identity, serde_json::to_value(query).unwrap()];
        (driver.test_operator_trace(), bytes, records)
    };
    let (trace, particles, [identity, query]) = run(false);
    let (density_trace, density_particles, _) = run(true);
    assert!(!trace.is_empty());
    assert_eq!(trace, density_trace);
    assert!(particles == density_particles);
    // The identity of a run without density has no new key.
    let keys: Vec<_> = identity.as_object().unwrap().keys().cloned().collect();
    let expected = [
        "field_ids",
        "geometry_identity",
        "geometry_provenance",
        "motion_provenance",
        "source_snapshot_sha256",
        "source_times",
    ];
    assert_eq!(
        keys.iter().collect::<std::collections::BTreeSet<_>>(),
        expected.map(String::from).iter().collect()
    );
    assert!(query.get("density").is_none());
}

/// Releasing the upload needs the complete status and ends further preparations from it.
#[test]
fn test_density_upload_is_released_only_after_a_complete_preparation() {
    let ctx = pollster::block_on(GpuContext::new()).unwrap();
    let weather = Weather::new(&ctx);
    let preparer = pollster::block_on(SharedHeightDensityPreparer::new(&ctx)).unwrap();
    let view = weather.runtimes[0].runtime_view().unwrap();
    let uv = Arc::clone(&weather.uv[0]);
    let source = SharedHeightDensitySource::upload(&ctx, &weather.snapshots[0], view, uv).unwrap();
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let prepared = preparer.prepare(&ctx, &source, &mut encoder).unwrap();
    let early = pollster::block_on(prepared.release_native_uploads(&ctx));
    assert!(matches!(
        early,
        Err(MeteorologyCompositionError::IncompletePreparation(_))
    ));
    ctx.submit(encoder.finish()).unwrap();
    pollster::block_on(prepared.release_native_uploads(&ctx)).unwrap();
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    assert!(matches!(
        preparer.prepare(&ctx, &source, &mut encoder),
        Err(MeteorologyCompositionError::NativeUploadReleased(_))
    ));
    let status = prepared.resident().map(PreparedBuffer::is_immutable);
    assert_eq!(status, [true; 3]);
}
