//! Frozen #232 ICON-EU controls and genuine rows as production records (#240).
//!
//! Every record key is taken from `decision-v1.json`, whose generator read it from the
//! message octets. Test provider only; #32 owns operational GRIB2 decoding.
#![allow(dead_code)]

use super::grib202;
use flexpart_gpu::meteorology::accumulation::{AccumulatedObservation, IconEuObservation};
use flexpart_gpu::meteorology::{IconEuComponentSum, Snapshot, SourceQuantization};
use serde_json::Value;

const DECISION: &str =
    include_str!("../../fixtures/meteorology/icon-eu-precipitation-232/decision-v1.json");
/// Pinned digest of the frozen #232 artifact (as `tests/icon_eu_precipitation_decision.rs`).
pub const DECISION_SHA256: &str =
    "46344ee5f88e6fd8099ccc447aee4133f8d70f8c29bc70cf4b7d70f92e072286";
/// Ordinary growing values of the cells beside a genuine row, in kg/m2.
pub const NEIGHBOUR_VALUES: [f32; 2] = [1.0, 2.0];

/// The artifact with correctly rounded numbers.
pub fn decision() -> Value {
    let text = DECISION.replace("\r\n", "\n");
    assert_eq!(
        grib202::sha256_hex(text.as_bytes()),
        DECISION_SHA256,
        "#232 artifact drifted"
    );
    grib202::exact_json(&text)
}

pub fn rows(decision: &Value, key: &str) -> Vec<Value> {
    decision[key].as_array().expect("cases").clone()
}

/// One frozen observation.
#[derive(Debug, Clone)]
pub struct Side {
    pub canonical_value: Option<f64>,
    pub valid_time_s: Option<i64>,
    pub reset_s: Option<i64>,
    pub source: Option<IconEuComponentSum>,
}

impl Side {
    pub fn new(side: &Value) -> Self {
        Self {
            canonical_value: match &side["canonical_value"] {
                Value::Null => None,
                Value::String(text) => {
                    assert_eq!(text, "NaN");
                    Some(f64::NAN)
                }
                number => Some(number.as_f64().expect("canonical value")),
            },
            valid_time_s: side["valid_time_s"].as_i64(),
            reset_s: side["reset_s"].as_i64(),
            source: (!side["components"].is_null()).then(|| {
                // The rule treats a closure result that is no boolean as absent. The typed
                // record cannot hold one, and its JSON form is rejected.
                let closure = side["closure_verified"].as_bool();
                serde_json::from_value(serde_json::json!({
                    "components": side["components"], "closure_verified": closure}))
                .expect("frozen keys deserialize into the production carrier")
            }),
        }
    }

    pub fn pair(case: &Value) -> [Self; 2] {
        [Self::new(&case["previous"]), Self::new(&case["current"])]
    }

    pub fn observation(&self) -> IconEuObservation<'_> {
        IconEuObservation {
            canonical_value: self.canonical_value,
            valid_time_epoch_seconds: self.valid_time_s,
            reset_epoch_seconds: self.reset_s,
            source: self.source.as_ref(),
        }
    }

    /// The #75 observation, unless a value or time is absent.
    pub fn accumulated(&self) -> Option<AccumulatedObservation> {
        Some(AccumulatedObservation {
            valid_time_epoch_seconds: self.valid_time_s?,
            reset_epoch_seconds: self.reset_s?,
            accumulated_amount_kg_per_square_meter: self.canonical_value?,
        })
    }

    pub fn record(&self) -> Option<SourceQuantization> {
        self.source
            .clone()
            .map(SourceQuantization::IconEuComponentSum)
    }
}

/// Two 3 x 3 snapshots of one step pair. Cell 0 holds the given LSP and CP pairs.
#[allow(clippy::cast_possible_truncation)]
pub fn snapshots(large_scale: &[Side; 2], convective: &[Side; 2]) -> Vec<Snapshot> {
    let observations: Vec<_> = (0..2)
        .map(|index| {
            let parameter = |side: &Side| {
                let mut values = vec![NEIGHBOUR_VALUES[index]; grib202::NX * grib202::NY];
                values[0] = side.canonical_value.expect("value") as f32;
                (values, side.record().expect("record"))
            };
            let (lsp, cp) = (&large_scale[index], &convective[index]);
            assert_eq!(
                (lsp.valid_time_s, lsp.reset_s),
                (cp.valid_time_s, cp.reset_s),
                "both fields belong to one step"
            );
            grib202::Observation {
                reset_s: lsp.reset_s.expect("reset"),
                valid_s: lsp.valid_time_s.expect("valid time"),
                parameters: [parameter(lsp), parameter(cp)],
            }
        })
        .collect();
    grib202::snapshots(&observations)
}
