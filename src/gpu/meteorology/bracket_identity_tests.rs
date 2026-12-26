//! Production-driver adoption of brackets whose snapshots carry their identity (#473).
//! Required adapter. Every rejection runs for plain and for identified snapshots.

use super::{analytic_snapshot, bracket, gas_settling, prepared_vector, runtime, START_SECONDS};
use crate::{
    coords::GridDomain,
    gpu::{
        meteorology::MeteorologyCompositionError, shared_height::PreparedSharedHeightUv,
        shared_height_w::PreparedSharedHeightW,
    },
    meteorology::{
        hashes_during, validations_during, vertical::VerticalTransformResult, FieldId,
        IdentifiedSnapshot, Requirements, Snapshot, SnapshotSource, TemporalKind,
    },
    release::LegacyReleaseConfig,
    simulation::{
        CanonicalMeteorologyBracket, CanonicalMeteorologySlot, ForwardTimeLoopConfig,
        ForwardTimeLoopDriver,
    },
};
use std::sync::Arc;

const SOURCE: &str = "#473 declared synthetic geometry";
/// The hash comparison of the runtime binding, which no weaker check can replace.
const NOT_FROM_THIS_SNAPSHOT: &str = "runtime is not derived from this canonical snapshot";
/// The hash comparison of the prepared U/V owner.
const NOT_THIS_RESOURCE: &str = "shared-height U/V resource identity";

type Uv = [Arc<PreparedSharedHeightUv>; 2];
type W = [Arc<PreparedSharedHeightW>; 2];

fn driver() -> ForwardTimeLoopDriver {
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(gas_settling(1)),
        start_timestamp: "20240101000000".into(),
        end_timestamp: "20240101000002".into(),
        timestep_seconds: 1,
        ..ForwardTimeLoopConfig::default()
    };
    let releases = [LegacyReleaseConfig {
        name: "identity".into(),
        start_time: "20240101000000".into(),
        end_time: "20240101000000".into(),
        lon: 6.5,
        lat: 50.25,
        z_min: 10.0,
        z_max: 10.0,
        mass_kg: 1.0,
        species_masses_kg: None,
        particle_count: 1,
        raw: std::collections::BTreeMap::new(),
    }];
    let grid = GridDomain {
        xlon0: 6.0,
        ylat0: 50.0,
        dx: 0.25,
        dy: 0.25,
        nx: 8,
        ny: 4,
    };
    pollster::block_on(ForwardTimeLoopDriver::new_legacy_test_sources(
        config, &releases, grid, 1,
    ))
    .expect("required forward WGSL adapter")
}

/// Build and adopt a bracket in a new slot, as a caller does for a new analysis.
fn adopt<'a, S: SnapshotSource<'a>>(
    driver: &ForwardTimeLoopDriver,
    snapshots: [S; 2],
    runtimes: [&'a VerticalTransformResult; 2],
    uv: &Uv,
    w: &W,
) -> Result<[String; 2], String> {
    let views = runtimes.map(|r| r.runtime_view().expect("runtime view"));
    let text = |error: MeteorologyCompositionError| error.to_string();
    let bracket = CanonicalMeteorologyBracket::from_shared_height_vector(
        snapshots,
        views,
        uv.clone(),
        w.clone(),
    )
    .map_err(text)?;
    let hashes = bracket.identity().source_snapshot_sha256.clone();
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver
        .prepare_canonical_meteorology(bracket, &mut slot)
        .map_err(|error| error.to_string())?;
    assert!(!prepared.reused);
    Ok(hashes)
}

/// Identify the snapshots and validate them, as the preparation of an analysis does.
fn proven(snapshots: [&Snapshot; 2]) -> [IdentifiedSnapshot; 2] {
    let none = Requirements {
        required_fields: std::collections::BTreeSet::new(),
    };
    snapshots.map(|s| {
        let identified = IdentifiedSnapshot::new(s.clone()).expect("identity");
        (&identified).require_valid(&none).expect("valid content");
        identified
    })
}

/// Require the same rejection for a plain, an identified and an already validated snapshot.
fn reject(
    name: &str,
    driver: &ForwardTimeLoopDriver,
    snapshots: [&Snapshot; 2],
    runtimes: [&VerticalTransformResult; 2],
    resources: (&Uv, &W),
    reason: &str,
) {
    let (uv, w) = resources;
    let identified = snapshots.map(|s| IdentifiedSnapshot::new(s.clone()).expect("identity"));
    let proven = proven(snapshots);
    for (kind, result) in [
        ("plain", adopt(driver, snapshots, runtimes, uv, w)),
        (
            "identified",
            adopt(driver, identified.each_ref(), runtimes, uv, w),
        ),
        (
            "validated",
            adopt(driver, proven.each_ref(), runtimes, uv, w),
        ),
    ] {
        let error = result.expect_err(name);
        assert!(error.contains(reason), "{name}, {kind}: {error}");
    }
}

fn field(snapshot: &mut Snapshot, id: FieldId) -> &mut crate::meteorology::Field {
    snapshot
        .fields
        .iter_mut()
        .find(|field| field.id == id)
        .expect("fixture field")
}

#[test]
fn test_bracket_adoption_consumes_carried_identity_and_rejects_changed_sources() {
    let driver = driver();
    let plain = [0, 1].map(|i| analytic_snapshot(START_SECONDS + i, true));
    let runtimes = plain.each_ref().map(|s| runtime(s, SOURCE));
    let runtimes = runtimes.each_ref();
    let identified = plain
        .clone()
        .map(|s| IdentifiedSnapshot::new(s).expect("identity"));

    // One preparation serves both source kinds, because their identities are equal.
    let first = bracket(driver.meteorology_context(), plain.each_ref(), runtimes);
    let mut slot = CanonicalMeteorologySlot::default();
    let (prepared, hashes) = hashes_during(|| {
        driver
            .prepare_canonical_meteorology(first.clone(), &mut slot)
            .expect("adoption")
    });
    assert_eq!(hashes, 0, "the bracket already holds both identities");
    let members = &prepared.resources().fields()[0].members;
    let uv: Uv = [0, 1].map(|i| Arc::clone(members[i].prepared_uv.as_ref().expect("U/V")));
    let w: W = [0, 1].map(|i| Arc::clone(members[i].prepared_w.as_ref().expect("W")));
    drop(prepared);

    let (known, hashes) = hashes_during(|| adopt(&driver, plain.each_ref(), runtimes, &uv, &w));
    assert_eq!(hashes, 2, "plain data are hashed once for each analysis");
    let (carried, hashes) =
        hashes_during(|| adopt(&driver, identified.each_ref(), runtimes, &uv, &w));
    assert_eq!(hashes, 0, "identified data are not hashed at adoption");
    let carried = carried.expect("identified adoption");
    assert_eq!(carried, known.expect("plain adoption"));
    assert_eq!(
        carried,
        plain
            .each_ref()
            .map(|s| super::snapshot_sha256(s).expect("hash"))
    );

    // The slot keeps its owners for the same sources, whatever carries the identity.
    let again = CanonicalMeteorologyBracket::from_shared_height_vector(
        identified.each_ref(),
        runtimes.map(|r| r.runtime_view().expect("runtime view")),
        uv.clone(),
        w.clone(),
    )
    .expect("bracket");
    assert_eq!(again.identity(), first.identity());
    assert!(
        driver
            .prepare_canonical_meteorology(again, &mut slot)
            .expect("reuse")
            .reused
    );

    let changes: [(&str, fn(&mut Snapshot)); 6] = [
        ("one wind value by one bit", |s| {
            let value = &mut field(s, FieldId::WindU).values[7];
            *value = f32::from_bits(value.to_bits() ^ 1);
        }),
        ("one level coordinate", |s| {
            let level = &mut s.vertical_coordinate.level_values[0];
            *level = f32::from_bits(level.to_bits() ^ 1);
        }),
        ("one terrain height", |s| {
            field(s, FieldId::Orography).values[3] += 0.5
        }),
        ("validity time", |s| {
            for field in &mut s.fields {
                if field.time.kind != TemporalKind::Static {
                    field.time.valid_time_epoch_seconds += 1;
                }
            }
        }),
        ("horizontal grid", |s| s.horizontal_grid.xlon0_deg += 0.25),
        ("exchanged U and V", |s| {
            let u = field(s, FieldId::WindU).values.clone();
            let v = std::mem::replace(&mut field(s, FieldId::WindV).values, u);
            field(s, FieldId::WindU).values = v;
        }),
    ];
    for (name, change) in changes {
        let mut changed = plain[1].clone();
        change(&mut changed);
        assert_ne!(changed, plain[1], "{name} is no change");
        reject(
            name,
            &driver,
            [&plain[0], &changed],
            runtimes,
            (&uv, &w),
            NOT_FROM_THIS_SNAPSHOT,
        );
        // A geometry that belongs to the changed data still cannot adopt the old resources.
        let other = runtime(&changed, SOURCE);
        reject(
            name,
            &driver,
            [&plain[0], &changed],
            [runtimes[0], &other],
            (&uv, &w),
            NOT_THIS_RESOURCE,
        );
    }

    // The lineage of a runtime cannot be edited, so a stale one comes from other data.
    let mut older = plain[1].clone();
    field(&mut older, FieldId::WindV).values[0] += 1.0;
    let stale = runtime(&older, SOURCE);
    reject(
        "stale lineage",
        &driver,
        plain.each_ref(),
        [runtimes[0], &stale],
        (&uv, &w),
        NOT_FROM_THIS_SNAPSHOT,
    );

    let swapped_uv = [Arc::clone(&uv[1]), Arc::clone(&uv[0])];
    let swapped_w = [Arc::clone(&w[1]), Arc::clone(&w[0])];
    for (name, resources, reason) in [
        (
            "other U/V and W",
            (&swapped_uv, &swapped_w),
            NOT_THIS_RESOURCE,
        ),
        ("other W", (&uv, &swapped_w), "shared-height U/V/W identity"),
    ] {
        reject(name, &driver, plain.each_ref(), runtimes, resources, reason);
    }
}

/// A proven snapshot keeps its checks against device, target, fields and other content (#586).
#[test]
fn test_bracket_adoption_validates_once_and_keeps_context_checks() {
    let driver = driver();
    let plain = [0, 1].map(|i| analytic_snapshot(START_SECONDS + i, true));
    let runtimes = plain.each_ref().map(|s| runtime(s, SOURCE));
    let runtimes = runtimes.each_ref();
    let resources = |context| prepared_vector(context, plain.each_ref(), runtimes, 0);
    let (uv, w) = resources(driver.meteorology_context());

    let identified = plain
        .clone()
        .map(|s| IdentifiedSnapshot::new(s).expect("identity"));
    for (kind, expected) in [("first adoption", 2), ("later cohort", 0)] {
        let (result, scans) =
            validations_during(|| adopt(&driver, identified.each_ref(), runtimes, &uv, &w));
        result.expect(kind);
        assert_eq!(scans, expected, "{kind}");
    }
    let (result, scans) =
        validations_during(|| adopt(&driver, plain.each_ref(), runtimes, &uv, &w));
    result.expect("plain adoption");
    assert_eq!(scans, 2, "the bracket keeps the proof of its borrowed data");

    let other = pollster::block_on(crate::gpu::GpuContext::new()).expect("second device context");
    let (foreign_uv, foreign_w) = resources(&other);
    let (second_uv, second_w) = resources(driver.meteorology_context());
    let mixed_uv = [Arc::clone(&uv[0]), Arc::clone(&second_uv[1])];
    let mixed_w = [Arc::clone(&w[0]), Arc::clone(&second_w[1])];
    reject(
        "resources of another device context",
        &driver,
        plain.each_ref(),
        runtimes,
        (&foreign_uv, &foreign_w),
        "incompatible canonical composition",
    );
    reject(
        "another height target",
        &driver,
        plain.each_ref(),
        runtimes,
        (&mixed_uv, &mixed_w),
        NOT_THIS_RESOURCE,
    );

    let mut missing = plain[1].clone();
    missing.fields.retain(|field| field.id != FieldId::WindV);
    reject(
        "missing V",
        &driver,
        [&plain[0], &missing],
        runtimes,
        (&uv, &w),
        "missing required field WindV",
    );
    reject(
        "exchanged analyses",
        &driver,
        [&plain[1], &plain[0]],
        [runtimes[1], runtimes[0]],
        (
            &[Arc::clone(&uv[1]), Arc::clone(&uv[0])],
            &[Arc::clone(&w[1]), Arc::clone(&w[0])],
        ),
        "not strictly increasing",
    );

    let mut invalid = plain[1].clone();
    field(&mut invalid, FieldId::Temperature).values[5] = f32::NAN;
    let none = Requirements {
        required_fields: std::collections::BTreeSet::new(),
    };
    let expected = invalid.validate(&none).expect_err("NaN").to_string();
    let invalid = IdentifiedSnapshot::new(invalid).expect("identity");
    let first = IdentifiedSnapshot::new(plain[0].clone()).expect("identity");
    for _ in 0..2 {
        let error = adopt(&driver, [&first, &invalid], runtimes, &uv, &w).expect_err("NaN");
        assert!(error.contains(&expected), "{error}");
    }
}
