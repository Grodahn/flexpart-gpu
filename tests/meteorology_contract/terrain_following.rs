//! Schema-v2 source geometry and fail-closed checks backed by pinned #231 columns.

use super::icon_eu_columns::{snapshot, SourceColumn, HALF_LEVELS, VERTICAL_GRID_ID};
use flexpart_gpu::meteorology::{
    vertical::{reconstruct_hybrid_pressure, VerticalTransformError},
    Axis, Calendar, ContractError, FieldId, HorizontalStaggering, Requirements, SchemaIdentity,
    Snapshot, TemporalKind, TerrainFollowingComponent, TerrainFollowingGeometry, Unit,
    VerticalCoordinateKind, VerticalOrdering, VerticalReference, VerticalStaggering,
};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

const DECODED_EVIDENCE: &str =
    include_str!("../../fixtures/meteorology/icon-eu-vertical-231-v1/decoded-evidence.json");
const EVIDENCE_SHA256_LF: &str = "6547e77ea8a33a3aecc7028934ae5e76359e22aadc661037c57b4155a5f3ace9";
const MODEL_LEVELS: usize = 74;

#[derive(Deserialize)]
struct Evidence {
    columns: Vec<SourceColumn>,
    messages: Vec<SourceMessage>,
}

#[derive(Deserialize)]
struct SourceMessage {
    variable: String,
    uuid_of_vgrid: Option<String>,
}

fn source_grid<'a>(evidence: &'a Evidence, variable: &str, count: usize) -> &'a str {
    let mut messages = evidence
        .messages
        .iter()
        .filter(|message| message.variable == variable);
    let first = messages.next().expect("retained grid identity");
    let identity = first.uuid_of_vgrid.as_deref().expect("uuidOfVGrid");
    assert_eq!(identity, VERTICAL_GRID_ID);
    assert_eq!(messages.clone().count() + 1, count);
    assert!(messages.all(|message| message.uuid_of_vgrid.as_deref() == Some(identity)));
    identity
}

fn no_consumer_requirements() -> Requirements {
    Requirements {
        required_fields: BTreeSet::new(),
    }
}

fn geometry_mut(snapshot: &mut Snapshot) -> &mut TerrainFollowingGeometry {
    snapshot
        .vertical_coordinate
        .terrain_following
        .as_mut()
        .expect("source geometry")
}

fn assert_bits(actual: &[f64], source: &[f64]) {
    assert_eq!(actual.len(), source.len());
    for (level, (actual, expected)) in actual.iter().zip(source).enumerate() {
        assert_eq!(actual.to_bits(), expected.to_bits(), "level {level}");
    }
}

#[test]
fn test_terrain_following_pinned_icon_columns_roundtrip_bit_identically() {
    let evidence = DECODED_EVIDENCE.replace("\r\n", "\n");
    assert_eq!(
        format!("{:x}", Sha256::digest(evidence.as_bytes())),
        EVIDENCE_SHA256_LF
    );
    let evidence: Evidence = serde_json::from_str(&evidence).expect("pinned #231 evidence");
    let height_grid = source_grid(&evidence, "HHL", HALF_LEVELS);
    let pressure_grid = source_grid(&evidence, "P", MODEL_LEVELS);
    assert_eq!(evidence.columns.len(), 7);
    for column in &evidence.columns {
        let source = snapshot(column, height_grid, pressure_grid);
        source
            .validate(&no_consumer_requirements())
            .expect("native column contract");
        let encoded = serde_json::to_string(&source).expect("serialize schema v2");
        let roundtrip: Snapshot = serde_json::from_str(&encoded).expect("deserialize schema v2");
        roundtrip
            .validate(&no_consumer_requirements())
            .expect("roundtrip contract");
        assert_eq!(roundtrip, source);
        assert_eq!(roundtrip.provenance().schema_version, 2);
        let geometry = roundtrip
            .vertical_coordinate
            .terrain_following
            .as_ref()
            .expect("source geometry");
        assert_bits(&geometry.half_level_height.values, &column.hhl_m);
        assert_bits(&geometry.model_level_pressure.values, &column.p_pa);
        assert!(matches!(
            reconstruct_hybrid_pressure(&roundtrip),
            Err(VerticalTransformError::UnsupportedVerticalCoordinate)
        ));
    }
}

fn two_columns() -> Snapshot {
    let evidence: Evidence = serde_json::from_str(DECODED_EVIDENCE).expect("pinned #231 evidence");
    let mut snapshot = snapshot(&evidence.columns[0], VERTICAL_GRID_ID, VERTICAL_GRID_ID);
    // Synthetic layout exercises distinct columns without presenting them as an ICON grid slice.
    snapshot.horizontal_grid.nx = 2;
    for field in &mut snapshot.fields {
        field.shape[0] = 2;
        field.values.push(field.values[0]);
    }
    let geometry = geometry_mut(&mut snapshot);
    for volume in [
        &mut geometry.half_level_height,
        &mut geometry.model_level_pressure,
    ] {
        volume.shape[0] = 2;
        volume.values = volume
            .values
            .iter()
            .flat_map(|&value| [value, value])
            .collect();
    }
    geometry.half_level_height.values[3] -= 0.5;
    geometry.model_level_pressure.values[3] += 0.5;
    snapshot
        .validate(&no_consumer_requirements())
        .expect("distinct X-fastest columns");
    snapshot
}

#[test]
fn test_terrain_following_bottom_first_columns_validate() {
    let mut snapshot = two_columns();
    snapshot.vertical_coordinate.ordering = VerticalOrdering::Increasing;
    let geometry = geometry_mut(&mut snapshot);
    for volume in [
        &mut geometry.half_level_height,
        &mut geometry.model_level_pressure,
    ] {
        volume.values = volume
            .values
            .chunks_exact(2)
            .rev()
            .flatten()
            .copied()
            .collect();
    }
    snapshot
        .validate(&no_consumer_requirements())
        .expect("valid increasing heights");
    assert_rejected(
        &snapshot,
        |s| geometry_mut(s).half_level_height.values[1] = -0.01,
        ContractError::HalfLevelOrographyMismatch { column: 1 },
    );
}

#[test]
fn test_terrain_following_wire_payload_requires_both_native_volumes() {
    let original = serde_json::to_value(two_columns()).expect("serialize source geometry");
    for field in ["half_level_height", "model_level_pressure"] {
        let mut invalid = original.clone();
        invalid["vertical_coordinate"]["terrain_following"]
            .as_object_mut()
            .expect("source geometry")
            .remove(field);
        let error = serde_json::from_value::<Snapshot>(invalid).expect_err("missing volume");
        assert!(error.to_string().contains(field));
    }
}

fn assert_rejected(source: &Snapshot, mutate: impl FnOnce(&mut Snapshot), error: ContractError) {
    let mut invalid = source.clone();
    mutate(&mut invalid);
    assert_eq!(invalid.validate(&no_consumer_requirements()), Err(error));
}

#[test]
fn test_terrain_following_invalid_coordinates_rejected() {
    let source = two_columns();
    assert_rejected(
        &source,
        |s| s.schema = SchemaIdentity::v1(),
        ContractError::TerrainFollowingRequiresSchemaV2,
    );
    assert_rejected(
        &source,
        |s| s.schema.version = 3,
        ContractError::UnsupportedSchema,
    );
    assert_rejected(
        &source,
        |s| s.vertical_coordinate.terrain_following = None,
        ContractError::MissingTerrainFollowingGeometry,
    );
    assert_rejected(
        &source,
        |s| s.vertical_coordinate.kind = VerticalCoordinateKind::GeometricHeight,
        ContractError::UnexpectedTerrainFollowingGeometry,
    );
    assert_rejected(
        &source,
        |s| s.vertical_coordinate.reference = VerticalReference::AboveGroundLevel,
        ContractError::InvalidTerrainFollowingReference,
    );
    assert_rejected(
        &source,
        |s| s.vertical_coordinate.level_values.push(0.0),
        ContractError::ConflictingTerrainFollowingCoordinates,
    );
    assert_rejected(
        &source,
        |s| s.vertical_coordinate.hybrid_a_interface_pa = Some(vec![0.0]),
        ContractError::ConflictingTerrainFollowingCoordinates,
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).half_level_count = 1,
        ContractError::InvalidHalfLevelCount,
    );
}

#[test]
fn test_terrain_following_invalid_volumes_rejected() {
    use TerrainFollowingComponent::{HalfLevelHeight, ModelLevelPressure};
    let source = two_columns();
    assert_rejected(
        &source,
        |s| geometry_mut(s).half_level_height.shape[2] -= 1,
        ContractError::TerrainFollowingShape(HalfLevelHeight),
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).model_level_pressure.shape[2] += 1,
        ContractError::TerrainFollowingShape(ModelLevelPressure),
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).half_level_height.axis_order.swap(0, 1),
        ContractError::TerrainFollowingShape(HalfLevelHeight),
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).half_level_height.vertical_staggering = VerticalStaggering::LevelCenter,
        ContractError::TerrainFollowingStaggering(HalfLevelHeight),
    );
    assert_rejected(
        &source,
        |s| {
            geometry_mut(s).model_level_pressure.vertical_staggering =
                VerticalStaggering::LevelInterface
        },
        ContractError::TerrainFollowingStaggering(ModelLevelPressure),
    );
    assert_rejected(
        &source,
        |s| {
            geometry_mut(s).model_level_pressure.horizontal_staggering = HorizontalStaggering::XFace
        },
        ContractError::TerrainFollowingStaggering(ModelLevelPressure),
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).half_level_height.unit = Unit::Pascal,
        ContractError::TerrainFollowingUnit(HalfLevelHeight),
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).model_level_pressure.unit = Unit::Meter,
        ContractError::TerrainFollowingUnit(ModelLevelPressure),
    );
    assert_rejected(
        &source,
        |s| {
            geometry_mut(s).half_level_height.values.pop();
        },
        ContractError::TerrainFollowingValueCount(HalfLevelHeight),
    );
    assert_rejected(
        &source,
        |s| {
            geometry_mut(s).model_level_pressure.values.pop();
        },
        ContractError::TerrainFollowingValueCount(ModelLevelPressure),
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).half_level_height.values[1] = f64::NAN,
        ContractError::TerrainFollowingNonFinite(HalfLevelHeight),
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).model_level_pressure.values[1] = f64::INFINITY,
        ContractError::TerrainFollowingNonFinite(ModelLevelPressure),
    );
}

#[test]
fn test_terrain_following_inconsistent_bindings_rejected() {
    use TerrainFollowingComponent::{HalfLevelHeight, ModelLevelPressure};
    let source = two_columns();
    assert_rejected(
        &source,
        |s| geometry_mut(s).half_level_height.vertical_grid_id.clear(),
        ContractError::InvalidVerticalGridIdentity(HalfLevelHeight),
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).model_level_pressure.vertical_grid_id = "0".repeat(32),
        ContractError::InvalidVerticalGridIdentity(ModelLevelPressure),
    );
    assert_rejected(
        &source,
        |s| {
            geometry_mut(s)
                .model_level_pressure
                .vertical_grid_id
                .replace_range(..1, "0")
        },
        ContractError::InconsistentVerticalGridIdentity,
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).half_level_height.time.kind = TemporalKind::Instantaneous,
        ContractError::TerrainFollowingTime(HalfLevelHeight),
    );
    assert_rejected(
        &source,
        |s| {
            geometry_mut(s)
                .model_level_pressure
                .time
                .interval_start_epoch_seconds = Some(0)
        },
        ContractError::TerrainFollowingTime(ModelLevelPressure),
    );
    assert_rejected(
        &source,
        |s| {
            geometry_mut(s)
                .model_level_pressure
                .time
                .valid_time_epoch_seconds += 1
        },
        ContractError::InconsistentSnapshotTime(FieldId::Pressure),
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).model_level_pressure.time.calendar = Calendar::ProlepticGregorian,
        ContractError::InconsistentSnapshotTime(FieldId::Pressure),
    );
    for id in [FieldId::Orography, FieldId::SurfacePressure] {
        assert_rejected(
            &source,
            |s| s.fields.retain(|field| field.id != id),
            ContractError::MissingRequiredField(id),
        );
    }
    assert_rejected(
        &source,
        |s| {
            let mut duplicate = s.fields[1].clone();
            duplicate.id = FieldId::Pressure;
            duplicate.shape = vec![2, 1, MODEL_LEVELS];
            duplicate.axis_order.push(Axis::Z);
            duplicate.vertical_staggering = VerticalStaggering::LevelCenter;
            duplicate.values = vec![1.0; 2 * MODEL_LEVELS];
            s.fields.push(duplicate);
        },
        ContractError::ConflictingTerrainFollowingPressure,
    );
}

#[test]
fn test_terrain_following_invalid_columns_rejected() {
    let source = two_columns();
    assert_rejected(
        &source,
        |s| {
            let values = &mut geometry_mut(s).half_level_height.values;
            values[3] = values[1];
        },
        ContractError::NonMonotonicHalfLevelHeights {
            column: 1,
            level: 1,
        },
    );
    assert_rejected(
        &source,
        |s| {
            let values = &mut geometry_mut(s).half_level_height.values;
            *values.last_mut().expect("surface half level") = f64::from_bits(1);
        },
        ContractError::HalfLevelOrographyMismatch { column: 1 },
    );
    assert_rejected(
        &source,
        |s| geometry_mut(s).model_level_pressure.values[1] = 0.0,
        ContractError::NonPositiveModelLevelPressure {
            column: 1,
            level: 0,
        },
    );
    assert_rejected(
        &source,
        |s| {
            let values = &mut geometry_mut(s).model_level_pressure.values;
            values[3] = values[1];
        },
        ContractError::NonMonotonicModelLevelPressure {
            column: 1,
            level: 1,
        },
    );
    assert_rejected(
        &source,
        |s| {
            let pressure = f64::from(s.fields[1].values[1]);
            *geometry_mut(s)
                .model_level_pressure
                .values
                .last_mut()
                .expect("lowest full level") = pressure;
        },
        ContractError::ModelLevelPressureAtOrAboveSurface { column: 1 },
    );
}
