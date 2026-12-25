//! Existing provenance regressions, preserved from the pre-decomposition module.

use super::super::motion::normalize_vertical_motion;
use super::super::test_support::geometry_snapshot;
use super::super::{
    reconstruct_vertical_geometry, NativeVerticalMotion, NativeVerticalMotionKind,
    NativeVerticalMotionProvenance, NativeVerticalMotionSign, NativeVerticalMotionUnit,
};
use super::*;
use crate::meteorology::{FieldId, Snapshot, VerticalStaggering};

#[test]
fn vertical_motion_provenance_records_source_and_output_staggering() {
    let snapshot = geometry_snapshot(VerticalOrdering::Increasing);
    let geometry = reconstruct_vertical_geometry(&snapshot).expect("geometry");
    let native = NativeVerticalMotion {
        kind: NativeVerticalMotionKind::PressureVelocityOmega,
        unit: NativeVerticalMotionUnit::PascalPerSecond,
        sign: NativeVerticalMotionSign::PositivePressureIncreasing,
        vertical_staggering: VerticalStaggering::LevelInterface,
        values: vec![0.0, 0.0, -1.0, 0.0, -2.0, 0.0],
        provenance: NativeVerticalMotionProvenance {
            source_id: "provenance-test".to_string(),
        },
    };

    let normalized = normalize_vertical_motion(&snapshot, &geometry, &native).expect("normalize");
    assert_eq!(
        normalized.provenance.source_vertical_staggering,
        VerticalStaggering::LevelInterface
    );
    assert_eq!(
        normalized.provenance.output_vertical_staggering,
        VerticalStaggering::LevelInterface
    );
    assert_eq!(
        normalized.provenance.algorithm_id,
        "omega_interface_flexpart11_pinmconv_v1"
    );
    assert_eq!(normalized.provenance.source_native_motion_sha256.len(), 64);
    assert!(normalized
        .provenance
        .source_native_motion_sha256
        .chars()
        .all(|character| character.is_ascii_hexdigit()));

    assert_eq!(geometry.provenance.source_snapshot_sha256.len(), 64);
    assert!(geometry
        .provenance
        .source_snapshot_sha256
        .chars()
        .all(|character| character.is_ascii_hexdigit()));
}

#[test]
fn provenance_hashes_change_when_transform_inputs_change() {
    let snapshot = geometry_snapshot(VerticalOrdering::Increasing);
    let geometry = reconstruct_vertical_geometry(&snapshot).expect("geometry");

    let mut changed_snapshot = snapshot.clone();
    changed_snapshot
        .fields
        .iter_mut()
        .find(|field| field.id == FieldId::Temperature2m)
        .expect("temperature2m")
        .values[0] += 0.25;
    let changed_geometry =
        reconstruct_vertical_geometry(&changed_snapshot).expect("changed geometry");
    assert_ne!(
        geometry.provenance.source_snapshot_sha256,
        changed_geometry.provenance.source_snapshot_sha256
    );

    let native = NativeVerticalMotion {
        kind: NativeVerticalMotionKind::PressureVelocityOmega,
        unit: NativeVerticalMotionUnit::PascalPerSecond,
        sign: NativeVerticalMotionSign::PositivePressureIncreasing,
        vertical_staggering: VerticalStaggering::LevelInterface,
        values: vec![0.0, 0.0, -1.0, 0.0, -2.0, 0.0],
        provenance: NativeVerticalMotionProvenance {
            source_id: "hash-binding".to_string(),
        },
    };
    let first = normalize_vertical_motion(&snapshot, &geometry, &native).expect("normalize");
    let mut changed_native = native.clone();
    changed_native.values[2] = -1.25;
    let second =
        normalize_vertical_motion(&snapshot, &geometry, &changed_native).expect("normalize");
    assert_ne!(
        first.provenance.source_native_motion_sha256,
        second.provenance.source_native_motion_sha256
    );
}

/// The recorded identity: SHA-256 of the complete compact JSON text in one piece.
fn digest_of_complete_text<T: Serialize>(value: &T) -> String {
    format!(
        "{:x}",
        Sha256::digest(serde_json::to_vec(value).expect("complete text"))
    )
}

#[test]
fn test_streamed_identity_equals_recorded_fixture_identities() {
    // Compact identities that `tests/meteorology_contract.rs` pins for the same fixtures.
    for (source, recorded) in [
        (
            include_str!("../../../../fixtures/meteorology/synthetic-v1.json"),
            "d3584487f6c2b955dac1d0eb58b39524249083444da6cfd2107c222330d6a536",
        ),
        (
            include_str!("../../../../fixtures/meteorology/era5-etex-native-v1.json"),
            "2449300fac3b81ba27c25ba535add96949f24a8d00c0eb4d5ee2ed15bb55e44c",
        ),
    ] {
        let snapshot: Snapshot = serde_json::from_str(source).expect("fixture");
        assert_eq!(
            sha256_serialized(&snapshot, "canonical_snapshot").expect("identity"),
            recorded
        );
    }
}

#[test]
fn test_streamed_identity_equals_complete_text_for_special_values_and_block_borders() {
    let special = [
        0.0,
        -0.0,
        f32::from_bits(1),
        f32::MIN_POSITIVE,
        f32::MAX,
        f32::MIN,
        f32::EPSILON,
        0.1,
        16_777_216.0,
        1.0e-7,
        f32::NAN,
        f32::INFINITY,
        f32::NEG_INFINITY,
    ];
    assert_eq!(
        sha256_serialized(&special, "special").expect("identity"),
        digest_of_complete_text(&special)
    );
    // Texts that end just before, on and after a full buffer, and several buffers long.
    for length in [
        0,
        ENCODING_BUFFER_BYTES - 3,
        ENCODING_BUFFER_BYTES - 2,
        ENCODING_BUFFER_BYTES - 1,
        3 * ENCODING_BUFFER_BYTES + 7,
    ] {
        let text = "x".repeat(length);
        assert_eq!(
            sha256_serialized(&text, "text").expect("identity"),
            digest_of_complete_text(&text),
            "{length}"
        );
        let values: Vec<f32> = special.iter().copied().cycle().take(length).collect();
        assert_eq!(
            sha256_serialized(&values, "values").expect("identity"),
            digest_of_complete_text(&values),
            "{length}"
        );
    }
}

/// Fails after it has already written more than one block of text.
struct FailsLate;

impl Serialize for FailsLate {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        use serde::ser::{Error, SerializeSeq};
        let mut sequence = serializer.serialize_seq(None)?;
        for value in 0..ENCODING_BUFFER_BYTES {
            sequence.serialize_element(&value)?;
        }
        Err(S::Error::custom("late failure"))
    }
}

#[test]
fn test_failed_encoding_gives_the_provenance_error_and_no_identity() {
    assert_eq!(
        sha256_serialized(&FailsLate, "late_input"),
        Err(VerticalTransformError::ProvenanceSerialization {
            input: "late_input"
        })
    );
}
