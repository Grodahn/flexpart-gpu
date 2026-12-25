//! Coverage, framing, golden vectors and scheme separation of the content identities.

use super::*;
use crate::meteorology::{
    vertical::{reconstruct_vertical_geometry, VerticalTransformProvenance},
    Accumulation, FieldId, Requirements, Unit, VerticalOrdering,
};
use serde_json::{json, Value};
use std::collections::BTreeSet;
use ContentIdentityScheme::{CanonicalBinaryV1, CanonicalJsonV1};

/// Snapshots that use every part of the contract, valid or not.
fn fixtures() -> Vec<Snapshot> {
    vectors()
        .into_iter()
        .filter(|vector| vector.kind == "snapshot")
        .map(|vector| serde_json::from_str(&vector.text).expect("snapshot"))
        .collect()
}

fn binary_sha256(value: &impl Serialize) -> String {
    binary::sha256(value).expect("binary")
}

/// Content with its recorded identities. `scripts/test_meteorology_identity.py` checks the same
/// file with an encoder of its own.
#[derive(Deserialize)]
struct Vector {
    kind: String,
    text: String,
    sha256: std::collections::BTreeMap<String, String>,
}

fn vectors() -> Vec<Vector> {
    let mut document: Value = serde_json::from_str(include_str!(
        "../../../fixtures/meteorology/content-identity-v1.json"
    ))
    .expect("vectors");
    serde_json::from_value(document["cases"].take()).expect("cases")
}

/// The encoding is frozen. Another one needs another scheme, not another value here.
#[test]
fn test_golden_vectors_give_their_recorded_identities() {
    fn check<T: CanonicalContent + serde::de::DeserializeOwned>(vector: &Vector) {
        let content: T = serde_json::from_str(&vector.text).expect("content");
        assert!(serde_json::to_string(&content).expect("text") == vector.text);
        assert_eq!(vector.sha256.len(), 2);
        for scheme in [CanonicalJsonV1, CanonicalBinaryV1] {
            let recorded = &vector.sha256[scheme.as_str()];
            assert_eq!(&scheme.sha256(&content).expect("identity"), recorded);
            assert_eq!(scheme.verify(&content, recorded), Ok(()));
        }
    }
    let vectors = vectors();
    assert_eq!(vectors.len(), 5);
    for vector in &vectors {
        match vector.kind.as_str() {
            "snapshot" => check::<Snapshot>(vector),
            "motion" => check::<NativeVerticalMotion>(vector),
            other => panic!("{other}"),
        }
    }
}

#[test]
fn test_verification_rejects_other_schemes_contents_and_digests() {
    let snapshot = &fixtures()[1];
    let [json, binary] =
        [CanonicalJsonV1, CanonicalBinaryV1].map(|s| s.sha256(snapshot).expect("identity"));
    assert_ne!(json, binary);
    let mismatch = |scheme| {
        Err(ContentIdentityError::Mismatch {
            input: "canonical_snapshot",
            scheme,
        })
    };
    assert_eq!(
        CanonicalBinaryV1.verify(snapshot, &json),
        mismatch(CanonicalBinaryV1)
    );
    assert_eq!(
        CanonicalJsonV1.verify(snapshot, &binary),
        mismatch(CanonicalJsonV1)
    );
    let mut changed = snapshot.clone();
    changed.fields[0].time.valid_time_epoch_seconds += 1;
    assert_eq!(
        CanonicalBinaryV1.verify(&changed, &binary),
        mismatch(CanonicalBinaryV1)
    );
    for malformed in [
        String::new(),
        binary[1..].to_owned(),
        binary.to_uppercase(),
        format!("canonical-binary-v1:{binary}"),
        "g".repeat(64),
    ] {
        assert_eq!(
            CanonicalBinaryV1.verify(snapshot, &malformed),
            Err(ContentIdentityError::MalformedDigest),
            "{malformed}"
        );
    }
}

/// Records without a scheme are historical. They must not be read as new ones.
#[test]
fn test_records_need_a_known_scheme() {
    assert_eq!(ContentIdentityScheme::CURRENT, CanonicalBinaryV1);
    let snapshot: Snapshot = serde_json::from_str(include_str!(
        "../../../fixtures/vertical/synthetic-column-v1.json"
    ))
    .expect("fixture");
    let geometry = reconstruct_vertical_geometry(&snapshot).expect("geometry");
    let provenance = geometry.runtime_view().expect("view").provenance().clone();
    let digest = CanonicalBinaryV1.sha256(&snapshot).expect("identity");
    assert!(provenance.is_derived_from(&digest));
    assert!(!provenance.is_derived_from(&CanonicalJsonV1.sha256(&snapshot).expect("identity")));

    let record = serde_json::to_value(&provenance).expect("record");
    assert_eq!(record["source_identity_scheme"], "canonical-binary-v1");
    let read = |record: Value| serde_json::from_value::<VerticalTransformProvenance>(record);
    assert_eq!(read(record.clone()).expect("record"), provenance);
    for scheme in [json!("canonical-binary-v2"), json!("sha256"), json!(null)] {
        let mut other = record.clone();
        other["source_identity_scheme"] = scheme;
        assert!(read(other).is_err());
    }
    let mut historical = record.clone();
    historical
        .as_object_mut()
        .expect("record")
        .remove("source_identity_scheme");
    assert!(read(historical).is_err());
    let mut relabeled = record;
    relabeled["source_identity_scheme"] = json!("canonical-json-v1");
    assert!(!read(relabeled).expect("record").is_derived_from(&digest));
}

/// The encoder keeps such bits apart. The existing admission still rejects the data.
#[test]
fn test_nonfinite_values_are_rejected_by_validation() {
    let mut snapshot = fixtures()
        .into_iter()
        .find(|s| s.validate(&Requirements::advection()).is_ok())
        .expect("valid snapshot");
    let mut seen = BTreeSet::new();
    for value in [f32::NAN, f32::INFINITY, f32::NEG_INFINITY] {
        snapshot.fields[0].values[0] = value;
        assert!(seen.insert(binary_sha256(&snapshot)));
        assert!(snapshot.validate(&Requirements::advection()).is_err());
    }
}

/// Every single leaf of the serialized snapshot changes the binary identity.
#[test]
fn test_binary_identity_covers_every_serialized_value() {
    fn leaves(value: &Value, path: String, found: &mut Vec<String>) {
        match value {
            Value::Object(map) => map
                .iter()
                .for_each(|(k, v)| leaves(v, format!("{path}/{k}"), found)),
            // The ends of a long array stand for its elements.
            Value::Array(items) => {
                for index in BTreeSet::from([0, items.len().saturating_sub(1)]) {
                    if let Some(item) = items.get(index) {
                        leaves(item, format!("{path}/{index}"), found);
                    }
                }
            }
            _ => found.push(path),
        }
    }
    let mut changed_leaves = 0;
    for snapshot in fixtures() {
        let original = serde_json::to_value(&snapshot).expect("value");
        let expected = binary_sha256(&snapshot);
        assert_eq!(binary_sha256(&snapshot.clone()), expected, "deterministic");
        let mut paths = Vec::new();
        leaves(&original, String::new(), &mut paths);
        for path in paths {
            let mut changed = original.clone();
            let leaf = changed.pointer_mut(&path).expect("leaf");
            let candidates = match &*leaf {
                Value::Number(n) if n.is_f64() => vec![json!(-n.as_f64().expect("float") - 1.5)],
                Value::Number(n) => vec![json!(n.as_i64().expect("integer") + 1)],
                Value::Bool(b) => vec![json!(!b)],
                Value::Null => vec![
                    json!(1),
                    json!([1.0]),
                    json!("orography"),
                    json!({"reset_epoch_seconds": 1}),
                ],
                // Another variant of whichever enum it is, or free text.
                _ => [
                    "pascal",
                    "meter",
                    "y",
                    "z",
                    "wind_u",
                    "wind_v",
                    "positive_upward",
                    "non_negative",
                    "gregorian",
                    "proleptic_gregorian",
                    "static",
                    "instantaneous",
                    "pressure",
                    "geometric_height",
                    "model_native",
                    "above_ground_level",
                    "increasing",
                    "decreasing",
                    "level_center",
                    "level_interface",
                    "cell_center",
                    "x_face",
                    "zero_to360",
                    "minus180_to180",
                ]
                .map(|text| json!(text))
                .to_vec(),
            };
            let before = leaf.clone();
            let mut parsed = 0;
            for candidate in candidates.into_iter().filter(|c| *c != before) {
                *changed.pointer_mut(&path).expect("leaf") = candidate;
                let Ok(other) = serde_json::from_value::<Snapshot>(changed.clone()) else {
                    continue;
                };
                assert_ne!(binary_sha256(&other), expected, "{path}");
                assert_ne!(
                    digest_of_complete_text(&other),
                    digest_of_complete_text(&snapshot),
                    "{path}"
                );
                parsed += 1;
            }
            // `storage_order` has one variant only, so no other value exists.
            assert!(
                parsed > 0 || path.ends_with("storage_order"),
                "{path} was not changed"
            );
            changed_leaves += parsed;
        }
    }
    assert!(changed_leaves > 100, "{changed_leaves}");
}

#[test]
fn test_binary_identity_keeps_float_bits_and_structure() {
    let snapshot = fixtures().pop().expect("snapshot");
    let expected = binary_sha256(&snapshot);
    let with = |change: &dyn Fn(&mut Snapshot)| {
        let mut changed = snapshot.clone();
        change(&mut changed);
        binary_sha256(&changed)
    };
    let changes: [&dyn Fn(&mut Snapshot); 8] = [
        &|s| s.fields[0].values[0] = f32::from_bits(s.fields[0].values[0].to_bits() ^ 1),
        &|s| s.fields.swap(0, 1),
        &|s| drop(s.fields.pop()),
        &|s| s.fields[0].shape.push(1),
        &|s| s.fields[0].unit = Unit::PerMeter,
        &|s| s.schema.version += 1,
        &|s| {
            s.vertical_coordinate.ordering = match s.vertical_coordinate.ordering {
                VerticalOrdering::Increasing => VerticalOrdering::Decreasing,
                VerticalOrdering::Decreasing => VerticalOrdering::Increasing,
            }
        },
        &|s| {
            s.fields[0].time.accumulation = Some(Accumulation {
                reset_epoch_seconds: 0,
            });
        },
    ];
    let mut seen = BTreeSet::from([expected]);
    for (index, change) in changes.iter().enumerate() {
        assert!(seen.insert(with(*change)), "change {index} is not covered");
    }
    // One value may move over a boundary without changing the plain byte sequence.
    let pairs = [
        (
            binary_sha256(&(vec![1.0_f32], vec![2.0_f32, 3.0])),
            binary_sha256(&(vec![1.0_f32, 2.0], vec![3.0_f32])),
        ),
        (binary_sha256(&["ab", "c"]), binary_sha256(&["a", "bc"])),
        (binary_sha256(&0.0_f32), binary_sha256(&-0.0_f32)),
        (binary_sha256(&1.0_f32), binary_sha256(&1.0_f64)),
        (binary_sha256(&1_u64), binary_sha256(&1_i64)),
        (binary_sha256(&None::<f32>), binary_sha256(&Some(0.0_f32))),
    ];
    for (index, (left, right)) in pairs.iter().enumerate() {
        assert_ne!(left, right, "pair {index}");
    }
    // JSON writes both as null. Validation rejects them, but the binary form keeps them apart.
    assert_eq!(
        digest_of_complete_text(&f32::NAN),
        digest_of_complete_text(&f32::INFINITY)
    );
    assert_ne!(binary_sha256(&f32::NAN), binary_sha256(&f32::INFINITY));
    assert!(binary::sha256(&[Some(1), None]).is_err(), "mixed sequence");
    assert!(binary::sha256(&'x').is_err(), "type outside the contract");
}

/// The recorded identity: SHA-256 of the complete compact JSON text in one piece.
fn digest_of_complete_text<T: Serialize>(value: &T) -> String {
    format!(
        "{:x}",
        Sha256::digest(serde_json::to_vec(value).expect("complete text"))
    )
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
        json_sha256(&special).expect("identity"),
        digest_of_complete_text(&special)
    );
    // Texts that end just before, on and after a full buffer, and several buffers long.
    for length in [
        0,
        JSON_BUFFER_BYTES - 3,
        JSON_BUFFER_BYTES - 2,
        JSON_BUFFER_BYTES - 1,
        3 * JSON_BUFFER_BYTES + 7,
    ] {
        let text = "x".repeat(length);
        assert_eq!(
            json_sha256(&text).expect("identity"),
            digest_of_complete_text(&text),
            "{length}"
        );
        let values: Vec<f32> = special.iter().copied().cycle().take(length).collect();
        assert_eq!(
            json_sha256(&values).expect("identity"),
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
        let mut sequence = serializer.serialize_seq(Some(2 * JSON_BUFFER_BYTES))?;
        for value in 0..JSON_BUFFER_BYTES {
            sequence.serialize_element(&value)?;
        }
        Err(S::Error::custom("late failure"))
    }
}

#[test]
fn test_failed_encoding_gives_no_digest() {
    assert_eq!(json_sha256(&FailsLate), None);
    assert!(binary::sha256(&FailsLate).is_err());
}
