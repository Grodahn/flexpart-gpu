//! Prepared `flex_extract` analyses against an independent ecCodes decode (#540).
//!
//! `scripts/fixtures/prepared_flex_extract.py` writes the expected digests with the Python
//! bindings. Three evidence levels stay apart: `synthetic` has invented values,
//! `1994102321` is genuine prepared data, and one test puts real ERA5 model levels into the
//! synthetic envelope. The last one is no `calc_etadot` output either.

#![cfg(feature = "eccodes")]

use eccodes::{CodesFile, FallibleIterator, KeyWrite, ProductKind};
use flexpart_gpu::io::prepared_flex_extract::{
    decode_prepared_analysis, DecodedAnalysis, PreparedAnalysis, PreparedAnalysisError as Error,
    Preprocessor, RecordTarget, SurfaceFluxes, CALC_ETADOT_SHA256, DECODER_ID, FLEX_EXTRACT_COMMIT,
    FLUX_DECODER_ID, MAX_LISTED_HUMIDITY_CELLS,
};
use flexpart_gpu::meteorology::vertical::{
    reconstruct_vertical_geometry, NativeVerticalMotionSign, NativeVerticalMotionUnit,
};
use flexpart_gpu::meteorology::{
    ContractError, FieldId, HorizontalGrid, Requirements, SignConvention, TemporalKind, Unit,
};
use flexpart_gpu::simulation::weather::PreparedDatasetSource;
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

const FIXTURE: &str = "fixtures/meteorology/prepared-flex-extract-v1";
const NATIVE_ERA5: &str = "fixtures/etex/native-mini/era5-19941023-151821-ml.grib";
const NATIVE_ETA_DOT: &str = "fixtures/etex/native-mini/era5-19941023-151821-etadot.grib";
const NATIVE_DIGESTS: &str = "fixtures/meteorology/era5-etex-native-v1.value-digests.json";
const EPOCH: i64 = 782_946_000;
const MESSAGES: usize = 23;
/// Positions in the synthetic file: U, V, motion, T and q on three levels, then the rest.
const FIRST_WIND_U: usize = 0;
const FIRST_MOTION: usize = 6;
const FIRST_TEMPERATURE: usize = 9;
const FIRST_HUMIDITY: usize = 12;
const SURFACE_PRESSURE: usize = 15;
const FIRST_RAIN: usize = 16;
const TEMPERATURE_2M: usize = 20;

#[derive(Deserialize)]
struct Expected {
    file_sha256: String,
    fort15_sha256: String,
    bytes: usize,
    message_count: i64,
    valid_time_epoch_seconds: i64,
    grid: HorizontalGrid,
    hybrid_a_interface_pa: Vec<f64>,
    hybrid_b_interface: Vec<f64>,
    f32_le_sha256: BTreeMap<String, String>,
    member_f32_sha256: String,
}

impl Expected {
    fn declaration(&self) -> PreparedAnalysis {
        PreparedAnalysis {
            sha256: self.file_sha256.clone(),
            preprocessor: qualified_preprocessor(),
            valid_time_epoch_seconds: self.valid_time_epoch_seconds,
            grid: self.grid.clone(),
            hybrid_a_interface_pa: self.hybrid_a_interface_pa.clone(),
            hybrid_b_interface: self.hybrid_b_interface.clone(),
            surface_fluxes: SurfaceFluxes::Absent,
        }
    }
}

fn qualified_preprocessor() -> Preprocessor {
    Preprocessor {
        flex_extract_commit: FLEX_EXTRACT_COMMIT.to_string(),
        calc_etadot_sha256: CALC_ETADOT_SHA256.to_string(),
    }
}

fn fixture(name: &str) -> (PathBuf, Expected) {
    let path = Path::new(FIXTURE).join(format!("{name}.grib"));
    let json = std::fs::read(path.with_extension("json"))
        .unwrap_or_else(|error| panic!("missing fixture {}: {error}", path.display()));
    (path, serde_json::from_slice(&json).expect("digests"))
}

fn sha256(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn f32_sha256(values: &[f32]) -> String {
    sha256(bytemuck::cast_slice(values))
}

fn values(decoded: &DecodedAnalysis, id: FieldId) -> &[f32] {
    let mut fields = decoded.snapshot.fields.iter();
    &fields.find(|field| field.id == id).expect("field").values
}

fn assert_independent_values(name: &str) -> DecodedAnalysis {
    let (path, expected) = fixture(name);
    let decoded = decode_prepared_analysis(&path, &expected.declaration()).expect("analysis");
    let mut digests = BTreeMap::new();
    let mut member = Vec::new();
    for field in &decoded.snapshot.fields {
        let id = serde_json::to_value(field.id).expect("field name");
        digests.insert(
            id.as_str().expect("text").to_string(),
            f32_sha256(&field.values),
        );
        member.extend_from_slice(&field.values);
    }
    let motion = &decoded.interface_motion;
    digests.insert("interface_motion".to_string(), f32_sha256(&motion.values));
    member.extend_from_slice(&motion.values);
    assert_eq!(digests, expected.f32_le_sha256);
    assert_eq!(
        f32_sha256(&member),
        expected.member_f32_sha256,
        "member.f32 order"
    );

    let provenance = &decoded.provenance;
    assert_eq!(provenance.file_sha256, expected.file_sha256);
    assert_eq!(provenance.file_bytes, expected.bytes);
    assert_eq!(provenance.fort15_sha256, expected.fort15_sha256);
    let count = |total, record: &flexpart_gpu::io::prepared_flex_extract::RecordSource| {
        total + record.last_level - record.first_level + 1
    };
    assert_eq!(
        provenance.records.iter().fold(0, count),
        expected.message_count
    );
    decoded
}

#[test]
fn test_prepared_flex_extract_synthetic_values_match_independent_decode() {
    let decoded = assert_independent_values("synthetic");
    // Formula of `synthetic_value` in the fixture tool: column + 8 * row + 32 * level.
    let cell = |column: usize, row: usize, level: usize| column + 5 * (row + 4 * level);
    for (id, first, scale) in [
        (FieldId::WindU, -131.0 / 8.0, 0.125_f32),
        (FieldId::WindV, -132.0 / 8.0, 0.125),
        (FieldId::Temperature, 200.0, 0.25),
    ] {
        let field = values(&decoded, id);
        assert_eq!(field[cell(0, 0, 0)], first + 32.0 * scale, "{id:?}");
        assert_eq!(field[cell(4, 0, 0)], first + 36.0 * scale, "{id:?}");
        assert_eq!(field[cell(0, 3, 0)], first + 56.0 * scale, "{id:?}");
        assert_eq!(field[cell(0, 0, 2)], first + 96.0 * scale, "{id:?}");
    }
    let orography = values(&decoded, FieldId::Orography);
    #[allow(clippy::cast_possible_truncation)]
    let southwest = (-64.0_f64 / 9.81) as f32;
    assert_eq!(orography[0], southwest);

    let motion = &decoded.interface_motion;
    assert!(motion.values[..20].iter().all(|value| value.to_bits() == 0));
    assert_eq!(motion.values[cell(0, 0, 1)], -0.5, "level 1, lower side");
    assert_eq!(motion.unit, NativeVerticalMotionUnit::PascalPerSecond);
    assert_eq!(
        motion.sign,
        NativeVerticalMotionSign::PositivePressureIncreasing
    );
    for field in &decoded.snapshot.fields {
        assert_eq!(field.time.valid_time_epoch_seconds, EPOCH);
        let fixed = field.id == FieldId::Orography;
        assert_eq!(field.time.kind == TemporalKind::Static, fixed);
    }
}

/// The acceptance test of #540 in CI. It fails while the genuine file is not installed.
#[test]
fn test_prepared_flex_extract_genuine_analysis_matches_independent_decode() {
    let decoded = assert_independent_values("1994102321");
    assert_eq!(decoded.snapshot.horizontal_grid.nx, 65);
    assert_eq!(decoded.snapshot.horizontal_grid.ny, 41);
    assert_eq!(decoded.snapshot.vertical_coordinate.level_values.len(), 137);
}

/// Callers on several threads are safe. On Windows the decoder admits one after the other,
/// because the supported ecCodes package has no thread backend (#602).
#[test]
fn test_prepared_flex_extract_concurrent_callers_get_equal_analyses() {
    let first = assert_independent_values("synthetic");
    std::thread::scope(|scope| {
        let callers: Vec<_> = (0..4)
            .map(|_| scope.spawn(|| assert_independent_values("synthetic")))
            .collect();
        for caller in callers {
            let decoded = caller.join().expect("caller");
            assert_eq!(decoded.snapshot, first.snapshot);
        }
    });
}

#[test]
fn test_prepared_flex_extract_provenance_lists_every_record() {
    let (path, expected) = fixture("synthetic");
    let decoded = decode_prepared_analysis(&path, &expected.declaration()).expect("analysis");
    let provenance = &decoded.provenance;
    let not_decoded: Vec<i64> = provenance
        .records
        .iter()
        .filter(|record| record.target == RecordTarget::NotDecoded)
        .map(|record| record.parameter)
        .collect();
    assert_eq!(not_decoded, [142, 143]);
    let json = serde_json::to_value(provenance).expect("machine-readable provenance");
    assert_eq!(json["decoder_id"], DECODER_ID);
    assert!(DECODER_ID.ends_with(".v3") && FLUX_DECODER_ID.ends_with(".v4"));
    assert_eq!(json["crate_version"], env!("CARGO_PKG_VERSION"));
    assert_eq!(json["schema"]["version"], 1);
    assert_eq!(json["file_sha256"], expected.file_sha256.as_str());
    assert_eq!(json["file_bytes"], expected.bytes);
    assert_eq!(
        json["preprocessor"]["calc_etadot_sha256"],
        CALC_ETADOT_SHA256
    );
    assert_eq!(json["records"].as_array().expect("records").len(), 13);
    assert_eq!(json["records"][6]["target"]["field"], "temperature");
    assert_eq!(json["records"][10]["parameter"], 77);
    assert_eq!(json["records"][10]["target"], "interface_motion");
    assert!(json["eccodes_api_version"].as_i64().expect("version") > 0);
    assert_eq!(
        decoded.interface_motion.provenance.source_id,
        format!("fort.15:{}", expected.fort15_sha256)
    );
    let pin = std::fs::read("reference/flex-extract.json").expect("preprocessor pin");
    let pin: serde_json::Value = serde_json::from_slice(&pin).expect("pin");
    assert_eq!(pin["pinned_commit"], FLEX_EXTRACT_COMMIT);
}

/// Complete messages of a file.
fn split(bytes: &[u8]) -> Vec<Vec<u8>> {
    let mut messages = Vec::new();
    let mut rest = bytes;
    while !rest.is_empty() {
        let length = if rest[7] == 1 {
            usize::from(rest[5]) * 256 + usize::from(rest[6])
        } else {
            usize::try_from(u64::from_be_bytes(rest[8..16].try_into().expect("length")))
                .expect("length")
        };
        messages.push(rest[..length].to_vec());
        rest = &rest[length..];
    }
    messages
}

fn synthetic_messages() -> Vec<Vec<u8>> {
    let messages = split(&std::fs::read(fixture("synthetic").0).expect("fixture"));
    assert_eq!(messages.len(), MESSAGES);
    messages
}

/// Let ecCodes change one message, so that it stays a consistent GRIB message.
fn edit(message: &[u8], change: impl FnOnce(&mut eccodes::BufMessage)) -> Vec<u8> {
    let mut file = CodesFile::new_from_memory(message.to_vec(), ProductKind::GRIB).expect("GRIB");
    let mut messages = file.ref_message_iter();
    let mut copy = messages
        .next()
        .expect("read")
        .expect("message")
        .try_clone()
        .expect("copy");
    change(&mut copy);
    let folder = tempfile::tempdir().expect("temporary directory");
    let path = folder.path().join("message.grib");
    copy.write_to_file(&path, false).expect("write");
    std::fs::read(path).expect("message")
}

fn set_long(key: &'static str, value: i64) -> impl FnOnce(&mut eccodes::BufMessage) {
    move |message| {
        message.write_key_unchecked(key, value).expect(key);
    }
}

fn set_text(key: &'static str, value: &'static str) -> impl FnOnce(&mut eccodes::BufMessage) {
    move |message| {
        message.write_key_unchecked(key, value).expect(key);
    }
}

/// Decode changed bytes. The declaration names their own hash, so only the content is wrong.
fn decode(bytes: &[u8], mut declaration: PreparedAnalysis) -> Result<DecodedAnalysis, Error> {
    let folder = tempfile::tempdir().expect("temporary directory");
    let path = folder.path().join("changed.grib");
    std::fs::write(&path, bytes).expect("changed file");
    declaration.sha256 = sha256(bytes);
    decode_prepared_analysis(&path, &declaration)
}

fn rejection(bytes: &[u8]) -> Error {
    decode(bytes, fixture("synthetic").1.declaration()).expect_err("a changed file")
}

fn rejection_of_edit(position: usize, change: impl FnOnce(&mut eccodes::BufMessage)) -> Error {
    let mut messages = synthetic_messages();
    let changed = edit(&messages[position], change);
    assert_ne!(
        changed, messages[position],
        "the mutation must change bytes"
    );
    messages[position] = changed;
    rejection(&messages.concat())
}

fn assert_key(error: &Error, position: usize, expected: &str) {
    let rejected = matches!(error, Error::Key { message, key, .. }
        if *message == position + 1 && *key == expected);
    assert!(rejected, "expected {expected} at {position}: {error}");
}

#[test]
fn test_prepared_flex_extract_unchanged_messages_still_decode() {
    // Guards the mutation helper: splitting and joining alone must not cause an error.
    let bytes = synthetic_messages().concat();
    decode(&bytes, fixture("synthetic").1.declaration()).expect("unchanged file");
}

#[test]
fn test_prepared_flex_extract_wrong_header_values_are_rejected() {
    for position in [FIRST_TEMPERATURE, FIRST_RAIN, TEMPERATURE_2M] {
        for (key, value, reported) in [
            ("dataTime", 1800, "data time"),
            ("dataDate", 19_941_024, "data time"),
            ("Ni", 4, "Ni"),
            ("scanningMode", 64, "scanningMode"),
            ("uvRelativeToGrid", 1, "uvRelativeToGrid"),
        ] {
            let error = rejection_of_edit(position, set_long(key, value));
            assert_key(&error, position, reported);
        }
        for (key, value, reported) in [
            ("marsClass", "od", "marsClass"),
            ("marsStream", "enda", "marsStream"),
        ] {
            let error = rejection_of_edit(position, set_text(key, value));
            assert_key(&error, position, reported);
        }
    }
    for (key, value) in [
        ("latitudeOfFirstGridPoint", 50_500_000),
        ("latitudeOfLastGridPoint", 50_250_000),
        ("longitudeOfFirstGridPoint", 1_000_000),
        ("longitudeOfLastGridPoint", 1_000_001),
        ("iDirectionIncrement", 250_000),
        ("jDirectionIncrement", 500_000),
    ] {
        let error = rejection_of_edit(SURFACE_PRESSURE, set_long(key, value));
        assert_key(&error, SURFACE_PRESSURE, key);
    }
    let error = rejection_of_edit(FIRST_TEMPERATURE, set_long("forecastTime", 3));
    assert_key(&error, FIRST_TEMPERATURE, "startStep");
    let error = rejection_of_edit(FIRST_RAIN, set_long("timeRangeIndicator", 0));
    assert_key(&error, FIRST_RAIN, "stepType");
}

#[test]
fn test_prepared_flex_extract_wrong_parameters_and_levels_are_rejected() {
    // Omega (135) must not pass as prepared interface motion. ecCodes derives the unit from
    // the parameter, so another unit is always another parameter.
    for (position, parameter) in [
        (FIRST_MOTION, 135),
        (FIRST_TEMPERATURE, 3),
        (FIRST_HUMIDITY, 157),
    ] {
        let error = rejection_of_edit(position, set_long("paramId", parameter));
        let rejected = matches!(error, Error::UnknownRecord { message, parameter: found, .. }
            if message == position + 1 && found == parameter);
        assert!(rejected, "{parameter}: {error}");
    }
    let error = rejection_of_edit(FIRST_WIND_U, set_long("level", 4));
    assert!(matches!(error, Error::UnknownRecord { level: 4, .. }));
    let error = rejection_of_edit(TEMPERATURE_2M, set_long("table2Version", 129));
    assert!(matches!(error, Error::UnknownRecord { .. }), "{error}");
}

#[test]
fn test_prepared_flex_extract_wrong_coefficients_and_level_count_are_rejected() {
    let declaration = fixture("synthetic").1.declaration();
    let mut table = [
        declaration.hybrid_a_interface_pa.clone(),
        declaration.hybrid_b_interface.clone(),
    ]
    .concat();
    table[2] += 0.001;
    let error = rejection_of_edit(FIRST_HUMIDITY, |message| {
        message
            .write_key_unchecked("pv", table.as_slice())
            .expect("pv");
    });
    assert_key(&error, FIRST_HUMIDITY, "pv");

    let bytes = synthetic_messages().concat();
    let mut other = declaration.clone();
    other.hybrid_b_interface[1] = other.hybrid_b_interface[1].next_up();
    assert_key(&decode(&bytes, other).expect_err("coefficients"), 0, "pv");
    let mut deeper = declaration.clone();
    deeper.hybrid_a_interface_pa.push(0.0);
    deeper.hybrid_b_interface.push(1.0);
    assert_key(&decode(&bytes, deeper).expect_err("level count"), 0, "NV");
}

#[test]
fn test_prepared_flex_extract_missing_and_duplicate_records_are_rejected() {
    for position in 0..MESSAGES {
        let mut missing = synthetic_messages();
        let removed = missing.remove(position);
        let error = rejection(&missing.concat());
        assert!(
            matches!(error, Error::MissingRecord { .. }),
            "{position}: {error}"
        );

        let mut duplicate = synthetic_messages();
        duplicate.insert(position, removed);
        let error = rejection(&duplicate.concat());
        let rejected = matches!(error, Error::DuplicateRecord { message, .. }
            if message == position + 2);
        assert!(rejected, "{position}: {error}");
    }
    let error = rejection(&[]);
    assert!(matches!(error, Error::MissingRecord { .. }), "{error}");
}

#[test]
fn test_prepared_flex_extract_wrong_block_order_is_rejected() {
    let mut messages = synthetic_messages();
    messages.rotate_right(MESSAGES - FIRST_RAIN);
    let error = rejection(&messages.concat());
    assert!(
        matches!(error, Error::RecordOrder { message: 8 }),
        "{error}"
    );
}

#[test]
fn test_prepared_flex_extract_damaged_files_are_rejected() {
    let bytes = synthetic_messages().concat();
    let last = bytes.len() - synthetic_messages()[MESSAGES - 1].len();
    for (changed, start) in [
        (bytes[..bytes.len() - 1].to_vec(), last),
        (bytes[..last + 6].to_vec(), last),
        ([bytes.as_slice(), &[0]].concat(), bytes.len()),
        ([&[0], bytes.as_slice()].concat(), 0),
    ] {
        let error = rejection(&changed);
        assert!(
            matches!(error, Error::Frame(offset) if offset == start),
            "{error}"
        );
    }

    let mut declaration = fixture("synthetic").1.declaration();
    declaration.sha256 = "0".repeat(64);
    let error = decode_prepared_analysis(&fixture("synthetic").0, &declaration);
    assert!(matches!(error, Err(Error::SourceIdentity { .. })));
    let error = decode_prepared_analysis(Path::new("does-not-exist.grib"), &declaration);
    assert!(matches!(error, Err(Error::Io(_))));
}

#[test]
fn test_prepared_flex_extract_second_field_in_one_message_is_rejected() {
    // ecCodes reads only the first field of such a message, without a warning.
    const SECTIONS_START: usize = 16;
    const TRAILER: usize = 4;
    let mut messages = synthetic_messages();
    let second = messages.remove(1);
    let mut offset = SECTIONS_START;
    while second[offset + 4] != 4 {
        let length: [u8; 4] = second[offset..offset + 4].try_into().expect("section");
        offset += u32::from_be_bytes(length) as usize;
    }
    let end = messages[0].len() - TRAILER;
    messages[0].splice(end.., second[offset..].iter().copied());
    let length = messages[0].len() as u64;
    messages[0][8..16].copy_from_slice(&length.to_be_bytes());
    let error = rejection(&messages.concat());
    assert!(matches!(error, Error::Frame(0)), "{error}");
}

#[test]
fn test_prepared_flex_extract_unphysical_values_are_rejected() {
    for (position, value, id) in [
        (FIRST_HUMIDITY, 1.5, FieldId::SpecificHumidity),
        (FIRST_TEMPERATURE, 0.0, FieldId::Temperature),
        (SURFACE_PRESSURE, 0.0, FieldId::SurfacePressure),
    ] {
        let mut samples = vec![0.5; 20];
        samples[7] = value;
        let error = rejection_of_edit(position, |message| {
            message
                .write_key_unchecked("values", samples.as_slice())
                .expect("values");
        });
        let rejected = matches!(error, Error::Canonical(ContractError::InvalidValueDomain(field))
            if field == id);
        assert!(rejected, "{id:?}: {error}");
    }
    let mut samples = vec![0.5; 20];
    samples[7] = 1.0e300;
    let error = rejection_of_edit(FIRST_WIND_U, |message| {
        message
            .write_key_unchecked("packingType", "grid_ieee")
            .expect("packing");
        message
            .write_key_unchecked("precision", 2)
            .expect("binary64");
        message
            .write_key_unchecked("values", samples.as_slice())
            .expect("values");
    });
    let rejected = matches!(
        error,
        Error::Value {
            message: 1,
            cell: 7
        }
    );
    assert!(rejected, "{error}");
}

/// Replace the humidity of one level of the synthetic file. IEEE packing keeps every binary32 bit.
/// `samples` are in source order: rows from north to south.
fn set_humidity(messages: &mut [Vec<u8>], level: usize, samples: &[f64]) {
    let message = &mut messages[FIRST_HUMIDITY + level - 1];
    *message = edit(message, |message| {
        message
            .write_key_unchecked("packingType", "grid_ieee")
            .expect("packing");
        message
            .write_key_unchecked("precision", 1)
            .expect("binary32");
        message
            .write_key_unchecked("values", samples)
            .expect("values");
    });
}

fn decode_synthetic(messages: &[Vec<u8>]) -> Result<DecodedAnalysis, Error> {
    decode(&messages.concat(), fixture("synthetic").1.declaration())
}

/// Rule of `windfields_mod.f90:2080-2081`: every negative value becomes zero, no other value changes.
#[test]
fn test_prepared_flex_extract_negative_humidity_becomes_zero_and_is_listed() {
    const SOURCE: [f32; 6] = [-1.0e-6, -0.01, 0.0, -0.0, 1.0e-9, -4.349_634_5e-7];
    let mut messages = synthetic_messages();
    // Level 2, second row from the north, which is the third one from the south.
    let mut samples = vec![0.5; 20];
    for (sample, value) in samples[5..].iter_mut().zip(SOURCE) {
        *sample = f64::from(value);
    }
    set_humidity(&mut messages, 2, &samples);
    let decoded = decode_synthetic(&messages).expect("negative humidity");

    let humidity = values(&decoded, FieldId::SpecificHumidity);
    let level = &humidity[20..40];
    let bits = |values: &[f32]| {
        values
            .iter()
            .map(|value| value.to_bits())
            .collect::<Vec<_>>()
    };
    assert_eq!(bits(&level[10..15]), bits(&[0.0, 0.0, 0.0, -0.0, 1.0e-9]));
    assert_eq!(bits(&level[5..7]), bits(&[0.0, 0.5]));
    let unchanged = |cell: &usize| ![5, 10, 11, 12, 13, 14].contains(cell);
    assert!((0..20).filter(unchanged).all(|cell| level[cell] == 0.5));

    let json = serde_json::to_value(&decoded.provenance.negative_humidity).expect("provenance");
    let cell = |x: usize, y: usize, value: f32| serde_json::json!({"level": 2, "x": x, "y": y, "source_value": value});
    assert_eq!(
        json,
        serde_json::json!({"zeroed_cells": 3, "smallest_source_value": -0.01_f32,
            "listed_cells": [cell(0, 1, SOURCE[5]), cell(0, 2, SOURCE[0]), cell(1, 2, SOURCE[1])]})
    );
    // Nothing else depends on the rule.
    let plain = decode_synthetic(&synthetic_messages()).expect("synthetic");
    for (changed, plain) in decoded.snapshot.fields.iter().zip(&plain.snapshot.fields) {
        assert_eq!(changed == plain, plain.id != FieldId::SpecificHumidity);
    }
    assert_eq!(
        decoded.interface_motion.values,
        plain.interface_motion.values
    );
}

#[test]
fn test_prepared_flex_extract_file_without_negative_humidity_reports_none() {
    let decoded = decode_synthetic(&synthetic_messages()).expect("synthetic");
    let json = serde_json::to_value(&decoded.provenance).expect("provenance");
    assert_eq!(
        json["negative_humidity"],
        serde_json::json!({"zeroed_cells": 0, "smallest_source_value": null, "listed_cells": []})
    );
}

/// The list has a limit, the count and the smallest value have none.
#[test]
fn test_prepared_flex_extract_long_list_of_negative_humidity_is_cut() {
    const CELLS: usize = 20;
    const NX: usize = 25;
    let mut messages = synthetic_messages();
    let mut declaration = fixture("synthetic").1.declaration();
    // A wider grid, so that one level has more negative cells than the list takes.
    declaration.grid.nx = NX;
    let east = declaration.grid.xlon0_deg + 24.0 * declaration.grid.dx_deg;
    for (position, message) in messages.iter_mut().enumerate() {
        let unit = if position < FIRST_RAIN { 1.0e6 } else { 1.0e3 };
        *message = edit(message, |message| {
            #[allow(clippy::cast_possible_truncation)]
            let east = (east * unit) as i64;
            set_long("Ni", 25)(message);
            set_long("longitudeOfLastGridPoint", east)(message);
            let samples = vec![0.5; CELLS / 5 * NX];
            message
                .write_key_unchecked("values", samples.as_slice())
                .expect("values");
        });
    }
    let mut samples = vec![-1.0e-6; CELLS / 5 * NX];
    samples[0] = -2.0e-6;
    set_humidity(&mut messages, 3, &samples);
    let decoded = decode(&messages.concat(), declaration).expect("negative level");
    let humidity = &decoded.provenance.negative_humidity;
    assert_eq!(humidity.zeroed_cells, samples.len());
    assert_eq!(humidity.listed_cells.len(), MAX_LISTED_HUMIDITY_CELLS);
    // The smallest value is in the northern row, behind the end of the list.
    assert_eq!(humidity.smallest_source_value, Some(-2.0e-6));
    assert!(humidity
        .listed_cells
        .iter()
        .all(|cell| cell.level == 3 && cell.source_value == -1.0e-6));
}

/// The original accepts these. The rule for negative values must not hide them.
#[test]
fn test_prepared_flex_extract_unusable_humidity_is_still_rejected() {
    let mut messages = synthetic_messages();
    let mut samples = vec![0.5; 20];
    samples[7] = 1.5;
    samples[8] = -1.0e-6;
    set_humidity(&mut messages, 1, &samples);
    let error = decode_synthetic(&messages).expect_err("humidity above one");
    let rejected = matches!(
        error,
        Error::Canonical(ContractError::InvalidValueDomain(FieldId::SpecificHumidity))
    );
    assert!(rejected, "{error}");

    // ecCodes does not pack a value that is not a number, so the bytes of a marker are replaced.
    const MARKER: f32 = 12_345.0;
    samples[7] = f64::from(MARKER);
    set_humidity(&mut messages, 1, &samples);
    let message = &mut messages[FIRST_HUMIDITY];
    let marker = MARKER.to_be_bytes();
    let found: Vec<usize> = (0..message.len() - 3)
        .filter(|&start| message[start..start + 4] == marker)
        .collect();
    assert_eq!(found.len(), 1);
    message[found[0]..][..4].copy_from_slice(&f32::NAN.to_be_bytes());
    let error = decode_synthetic(&messages).expect_err("not a number");
    let rejected =
        matches!(error, Error::Value { message, cell: 7 } if message == FIRST_HUMIDITY + 1);
    assert!(rejected, "{error}");

    let error = rejection_of_edit(FIRST_HUMIDITY, set_long("bitmapPresent", 1));
    assert_key(&error, FIRST_HUMIDITY, "bitmapPresent");
}

/// The rule belongs to this decoder. A canonical snapshot never holds negative humidity.
#[test]
fn test_prepared_flex_extract_canonical_contract_still_rejects_negative_humidity() {
    let mut snapshot = decode_synthetic(&synthetic_messages())
        .expect("synthetic")
        .snapshot;
    let mut fields = snapshot.fields.iter_mut();
    let humidity = fields.find(|field| field.id == FieldId::SpecificHumidity);
    humidity.expect("humidity").values[7] = -1.0e-9;
    let error = snapshot.validate(&Requirements::real_data_native_levels());
    assert_eq!(
        error,
        Err(ContractError::InvalidValueDomain(FieldId::SpecificHumidity))
    );
}

#[test]
fn test_prepared_flex_extract_unusable_declarations_are_rejected() {
    let changes: [fn(&mut PreparedAnalysis); 8] = [
        |a| a.preprocessor.calc_etadot_sha256 = "0".repeat(64),
        |a| a.preprocessor.flex_extract_commit = "0".repeat(40),
        |a| a.grid.dx_deg = 0.500_1,
        |a| a.grid.xlon0_deg = f64::NAN,
        |a| a.grid.nx = 720,
        |a| a.grid.ny = 1,
        |a| {
            a.hybrid_a_interface_pa.pop();
        },
        |a| {
            a.hybrid_a_interface_pa.clear();
            a.hybrid_b_interface.clear();
        },
    ];
    for (index, change) in changes.into_iter().enumerate() {
        let (path, expected) = fixture("synthetic");
        let mut declaration = expected.declaration();
        change(&mut declaration);
        let result = decode_prepared_analysis(&path, &declaration);
        assert!(matches!(result, Err(Error::Declaration(_))), "case {index}");
    }
    let bytes = synthetic_messages().concat();
    for change in [
        (|a| a.valid_time_epoch_seconds += 1) as fn(&mut PreparedAnalysis),
        |a| a.grid.xlon0_deg = -0.5,
        |a| a.grid.nx = 6,
    ] {
        let mut declaration = fixture("synthetic").1.declaration();
        change(&mut declaration);
        let result = decode(&bytes, declaration);
        assert!(matches!(result, Err(Error::Key { message: 1, .. })));
    }
}

/// Real ERA5 T, U, V and q of all 137 levels keep the values of the #237 digests. The other
/// records are the synthetic ones on the same grid, and raw eta-dot stands in for the motion.
#[test]
fn test_prepared_flex_extract_real_model_levels_match_retained_digests() {
    let evidence = std::fs::read(NATIVE_DIGESTS).expect("digests");
    let evidence: serde_json::Value = serde_json::from_slice(&evidence).expect("digests");
    let at_analysis = |path: &str| -> Vec<Vec<u8>> {
        // Octet 33 of these GRIB2 messages is the hour of section 1.
        let messages = split(&std::fs::read(path).expect("ERA5 fixture"));
        messages.into_iter().filter(|m| m[32] == 21).collect()
    };
    let is_omega = |message: &Vec<u8>| -> bool {
        let mut offset = 16;
        while message[offset + 4] != 4 {
            let length: [u8; 4] = message[offset..offset + 4].try_into().expect("section");
            offset += u32::from_be_bytes(length) as usize;
        }
        message[offset + 9..offset + 11] == [2, 8]
    };
    let mut messages = at_analysis(NATIVE_ERA5);
    messages.retain(|message| !is_omega(message));
    let motion = at_analysis(NATIVE_ETA_DOT);
    assert_eq!((messages.len(), motion.len()), (4 * 137, 137));
    messages.extend(motion);

    let mut native = CodesFile::new_from_memory(messages[0].clone(), ProductKind::GRIB).unwrap();
    let table: Vec<f64> = {
        use eccodes::KeyRead;
        let mut native = native.ref_message_iter();
        native.next().unwrap().unwrap().read_key("pv").unwrap()
    };
    for (position, message) in synthetic_messages()
        .iter()
        .enumerate()
        .skip(SURFACE_PRESSURE)
    {
        let unit = if position == SURFACE_PRESSURE {
            1000
        } else {
            1
        };
        messages.push(edit(message, |message| {
            for (key, value) in [
                ("Ni", 65),
                ("Nj", 41),
                ("latitudeOfFirstGridPoint", 53_000 * unit),
                ("latitudeOfLastGridPoint", 43_000 * unit),
                ("longitudeOfFirstGridPoint", 352_000 * unit),
                ("longitudeOfLastGridPoint", 8_000 * unit),
                ("iDirectionIncrement", 250 * unit),
                ("jDirectionIncrement", 250 * unit),
            ] {
                message.write_key_unchecked(key, value).expect(key);
            }
            if position == SURFACE_PRESSURE {
                message
                    .write_key_unchecked("pv", table.as_slice())
                    .expect("pv");
            }
            let samples = vec![100.0; 65 * 41];
            message
                .write_key_unchecked("values", samples.as_slice())
                .expect("values");
        }));
    }
    let (a, b) = table.split_at(138);
    let mut declaration = fixture("synthetic").1.declaration();
    declaration.grid = HorizontalGrid {
        nx: 65,
        ny: 41,
        xlon0_deg: -8.0,
        ylat0_deg: 43.0,
        dx_deg: 0.25,
        dy_deg: 0.25,
        ..declaration.grid
    };
    declaration.hybrid_a_interface_pa = a.to_vec();
    declaration.hybrid_b_interface = b.to_vec();
    let decoded = decode(&messages.concat(), declaration).expect("real model levels");
    let expected = &evidence["sources"][0]["volumes_by_epoch"][EPOCH.to_string()];
    for (name, id) in [
        ("temperature", FieldId::Temperature),
        ("specific_humidity", FieldId::SpecificHumidity),
        ("wind_u", FieldId::WindU),
        ("wind_v", FieldId::WindV),
    ] {
        assert_eq!(expected[name], f32_sha256(values(&decoded, id)), "{name}");
    }
}

const DATASET_MANIFEST: &str = "fixtures/meteorology/era5-dataset-v1/m1-scale-b.dataset.json";

/// The part of a `flexpart-gpu.prepared-dataset.v1` manifest that declares its analyses (#578).
#[derive(Deserialize)]
struct Dataset {
    grid: HorizontalGrid,
    hybrid_a_interface_pa: Vec<f64>,
    hybrid_b_interface: Vec<f64>,
    preprocessor: Preprocessor,
    analyses: Vec<DatasetAnalysis>,
}

#[derive(Deserialize)]
struct DatasetAnalysis {
    valid_time_epoch_seconds: i64,
    file: PathBuf,
    sha256: String,
}

impl Dataset {
    fn read(path: &Path) -> Self {
        serde_json::from_slice(&std::fs::read(path).expect("manifest")).expect("manifest fields")
    }

    fn declaration(&self, analysis: &DatasetAnalysis) -> PreparedAnalysis {
        PreparedAnalysis {
            sha256: analysis.sha256.clone(),
            preprocessor: self.preprocessor.clone(),
            valid_time_epoch_seconds: analysis.valid_time_epoch_seconds,
            grid: self.grid.clone(),
            hybrid_a_interface_pa: self.hybrid_a_interface_pa.clone(),
            hybrid_b_interface: self.hybrid_b_interface.clone(),
            surface_fluxes: SurfaceFluxes::Absent,
        }
    }
}

/// The manifest of the accepted stage B carries every field that the decoder needs. Its
/// preprocessor and its hybrid coefficients decode the genuine analysis of the smaller grid.
#[test]
fn test_prepared_dataset_manifest_declares_a_genuine_analysis() {
    let dataset = Dataset::read(Path::new(DATASET_MANIFEST));
    assert_eq!(dataset.analyses.len(), 11);
    let (path, expected) = fixture("1994102321");
    let analysis = &dataset.analyses[2];
    assert_eq!(
        analysis.valid_time_epoch_seconds,
        expected.valid_time_epoch_seconds
    );
    let declaration = PreparedAnalysis {
        sha256: expected.file_sha256.clone(),
        grid: expected.grid.clone(),
        ..dataset.declaration(analysis)
    };
    assert_eq!(declaration, expected.declaration());
    decode_prepared_analysis(&path, &declaration).expect("genuine analysis");
}

/// A dataset that `test_prepare_era5_dataset.py` made with the original routines from invented
/// values. Its `calc_etadot` is no qualified build, so the decoder must reject its manifest.
/// With the qualified identity in place, every file must decode to its `member.f32`.
#[test]
#[ignore = "needs ERA5_DATASET_OUTPUT of test_prepare_era5_dataset.py"]
fn test_prepared_dataset_of_the_configurable_preparation_decodes() {
    let folder = PathBuf::from(std::env::var_os("ERA5_DATASET_OUTPUT").expect("dataset folder"));
    let mut dataset = Dataset::read(&folder.join("dataset.json"));
    let files: Vec<_> = dataset
        .analyses
        .iter()
        .map(|a| folder.join(&a.file))
        .collect();
    assert_eq!(files.len(), 5);
    let unqualified =
        decode_prepared_analysis(&files[0], &dataset.declaration(&dataset.analyses[0]));
    assert!(matches!(unqualified, Err(Error::Declaration(_))));
    dataset.preprocessor = qualified_preprocessor();
    for (path, analysis) in files.iter().zip(&dataset.analyses) {
        let decoded = decode_prepared_analysis(path, &dataset.declaration(analysis))
            .unwrap_or_else(|error| panic!("{}: {error}", path.display()));
        let mut member = Vec::new();
        for field in &decoded.snapshot.fields {
            member.extend_from_slice(&field.values);
        }
        member.extend_from_slice(&decoded.interface_motion.values);
        let bundle = std::fs::read(path.with_file_name("member.f32")).expect("member.f32");
        assert_eq!(bytemuck::cast_slice::<f32, u8>(&member), bundle);
    }
    let mut extended = folder.into_os_string();
    extended.push("-pbl-fluxes");
    assert_extended_dataset_adds_only_fluxes(&dataset, &files, Path::new(&extended));
}

/// The dataset of #623 decodes to the same analyses with four more fields.
fn assert_extended_dataset_adds_only_fluxes(base: &Dataset, files: &[PathBuf], folder: &Path) {
    let mut extended = Dataset::read(&folder.join("dataset.json"));
    extended.preprocessor = qualified_preprocessor();
    assert_eq!(extended.analyses.len(), files.len());
    for ((path, analysis), other) in files.iter().zip(&base.analyses).zip(&extended.analyses) {
        let plain = decode_prepared_analysis(path, &base.declaration(analysis)).expect("base");
        let declaration = PreparedAnalysis {
            surface_fluxes: SurfaceFluxes::PointValues,
            ..extended.declaration(other)
        };
        let decoded = decode_prepared_analysis(&folder.join(&other.file), &declaration)
            .unwrap_or_else(|error| panic!("{}: {error}", other.file.display()));
        assert_eq!(decoded.snapshot.fields[..10], plain.snapshot.fields[..]);
        assert_eq!(decoded.interface_motion, plain.interface_motion);
        let ids: Vec<_> = decoded.snapshot.fields[10..].iter().map(|f| f.id).collect();
        assert_eq!(ids, FLUX_FIELDS);
    }
}

const FLUX_FIELDS: [FieldId; 4] = [
    FieldId::SensibleHeatFlux,
    FieldId::SurfaceSolarRadiation,
    FieldId::SurfaceStressEastward,
    FieldId::SurfaceStressNorthward,
];
/// Order of the original flux records: heat flux, both stresses, solar radiation.
const HEAT: usize = 0;
const EASTWARD: usize = 1;
const NORTHWARD: usize = 2;
const SOLAR: usize = 3;
const SUNRISE: &str = "1994102406";
const NOON: &str = "1994102412";

/// Digests of the independent decode of all stage B analyses with fluxes.
#[derive(Deserialize)]
struct FluxDigests {
    dataset_sha256: String,
    grid: HorizontalGrid,
    analyses: BTreeMap<String, FluxExpectation>,
}

#[derive(Deserialize)]
struct FluxExpectation {
    clipped_solar_radiation_cells: usize,
    unfilled_zero_stress_cells: usize,
    f32_le_sha256: BTreeMap<String, String>,
    maximum: BTreeMap<String, f32>,
    mean: BTreeMap<String, f64>,
}

impl FluxDigests {
    fn read() -> Self {
        let bytes = std::fs::read(Path::new(FIXTURE).join("stage-b-fluxes.json"));
        serde_json::from_slice(&bytes.expect("flux digests")).expect("flux digests")
    }
}

fn assert_flux_values(decoded: &DecodedAnalysis, expected: &FluxExpectation) {
    for id in FLUX_FIELDS {
        let name = serde_json::to_value(id).expect("field name");
        let name = name.as_str().expect("text");
        let digest = f32_sha256(values(decoded, id));
        assert_eq!(digest, expected.f32_le_sha256[name], "{name}");
    }
    let fluxes = decoded.provenance.surface_fluxes.as_ref().expect("lineage");
    assert_eq!(
        (
            fluxes.clipped_solar_radiation_cells,
            fluxes.unfilled_zero_stress_cells
        ),
        (
            expected.clipped_solar_radiation_cells,
            expected.unfilled_zero_stress_cells
        )
    );
}

/// The genuine flux messages of one stage B analysis inside the synthetic file, which moves to
/// their grid and time. Only the flux values are weather.
struct FluxFile {
    messages: Vec<Vec<u8>>,
    declaration: PreparedAnalysis,
}

const FIRST_FLUX: usize = FIRST_RAIN + 2;

impl FluxFile {
    fn new(stamp: &str) -> Self {
        let grid = FluxDigests::read().grid;
        let cells = grid.nx * grid.ny;
        let date: i64 = stamp[..8].parse().expect("date");
        let hour: i64 = stamp[8..].parse().expect("hour");
        let mut messages: Vec<_> = synthetic_messages()
            .iter()
            .enumerate()
            .map(|(position, message)| {
                let unit = if position < FIRST_RAIN { 1000 } else { 1 };
                edit(message, |message| {
                    for (key, value) in [
                        ("Ni", 121),
                        ("Nj", 81),
                        ("latitudeOfFirstGridPoint", 60_000 * unit),
                        ("latitudeOfLastGridPoint", 40_000 * unit),
                        ("longitudeOfFirstGridPoint", 350_000 * unit),
                        ("longitudeOfLastGridPoint", 20_000 * unit),
                        ("iDirectionIncrement", 250 * unit),
                        ("jDirectionIncrement", 250 * unit),
                        ("dataDate", date),
                        ("dataTime", hour * 100),
                    ] {
                        message.write_key_unchecked(key, value).expect(key);
                    }
                    let samples = vec![0.5; cells];
                    message
                        .write_key_unchecked("values", samples.as_slice())
                        .expect("values");
                })
            })
            .collect();
        let fluxes = Path::new(FIXTURE).join(format!("fluxes-{stamp}.grib"));
        let fluxes = split(&std::fs::read(fluxes).expect("genuine flux messages"));
        assert_eq!(fluxes.len(), FLUX_FIELDS.len());
        messages.splice(FIRST_FLUX..FIRST_FLUX, fluxes);
        let analysis = &Dataset::read(Path::new(FLUX_MANIFEST)).analyses;
        let member = format!("members/{stamp}/complete.grib");
        let analysis = analysis.iter().find(|a| a.file == Path::new(&member));
        Self {
            messages,
            declaration: PreparedAnalysis {
                grid,
                valid_time_epoch_seconds: analysis.expect("analysis").valid_time_epoch_seconds,
                surface_fluxes: SurfaceFluxes::PointValues,
                ..fixture("synthetic").1.declaration()
            },
        }
    }

    fn decode(&self) -> Result<DecodedAnalysis, Error> {
        decode(&self.messages.concat(), self.declaration.clone())
    }

    fn edit(&mut self, flux: usize, change: impl FnOnce(&mut eccodes::BufMessage)) {
        let message = &mut self.messages[FIRST_FLUX + flux];
        let changed = edit(message, change);
        assert_ne!(&changed, message, "the mutation must change bytes");
        *message = changed;
    }

    fn set_values(&mut self, flux: usize, samples: &[f64]) {
        self.edit(flux, |message| {
            message
                .write_key_unchecked("values", samples)
                .expect("values");
        });
    }

    fn cells(&self) -> usize {
        self.declaration.grid.nx * self.declaration.grid.ny
    }
}

const FLUX_MANIFEST: &str =
    "fixtures/meteorology/era5-dataset-v1/m1-scale-b-pbl-fluxes.dataset.json";

#[test]
fn test_prepared_fluxes_of_genuine_records_match_independent_decode() {
    let digests = FluxDigests::read();
    for stamp in [SUNRISE, NOON] {
        let file = FluxFile::new(stamp);
        let decoded = file.decode().unwrap_or_else(|e| panic!("{stamp}: {e}"));
        assert_flux_values(&decoded, &digests.analyses[stamp]);
    }
    assert!(digests.analyses[SUNRISE].clipped_solar_radiation_cells > 0);
}

/// At noon the land heats the air, so the canonical flux is mostly upward and positive. At midnight
/// the air heats the ground. The provider has the opposite sign.
#[test]
fn test_prepared_fluxes_have_canonical_sign_unit_and_point_time() {
    let file = FluxFile::new(NOON);
    let decoded = file.decode().expect("fluxes");
    let digests = FluxDigests::read();
    let heat = values(&decoded, FieldId::SensibleHeatFlux);
    let largest = heat.iter().copied().fold(f32::MIN, f32::max);
    assert_eq!(
        largest,
        digests.analyses[NOON].maximum["sensible_heat_flux"]
    );
    assert!(largest > 200.0, "{largest} W/m2");
    assert!(digests.analyses[NOON].mean["sensible_heat_flux"] > 30.0);
    assert!(digests.analyses["1994102400"].mean["sensible_heat_flux"] < -5.0);
    for (id, unit, sign) in [
        (
            FieldId::SensibleHeatFlux,
            Unit::WattPerSquareMeter,
            SignConvention::PositiveUpwardFlux,
        ),
        (
            FieldId::SurfaceSolarRadiation,
            Unit::WattPerSquareMeter,
            SignConvention::NonNegative,
        ),
        (
            FieldId::SurfaceStressEastward,
            Unit::NewtonPerSquareMeter,
            SignConvention::PositiveEastward,
        ),
        (
            FieldId::SurfaceStressNorthward,
            Unit::NewtonPerSquareMeter,
            SignConvention::PositiveNorthward,
        ),
    ] {
        let mut fields = decoded.snapshot.fields.iter();
        let field = fields.find(|field| field.id == id).expect("flux");
        assert_eq!((field.unit, field.sign), (unit, sign));
        let time = &field.time;
        assert_eq!(time.kind, TemporalKind::Instantaneous, "{id:?}");
        assert_eq!(
            time.valid_time_epoch_seconds,
            file.declaration.valid_time_epoch_seconds
        );
        assert!(time.interval_start_epoch_seconds.is_none() && time.accumulation.is_none());
    }
}

#[test]
fn test_prepared_flux_provenance_names_version_and_conversions() {
    let decoded = FluxFile::new(SUNRISE).decode().expect("fluxes");
    let json = serde_json::to_value(&decoded.provenance).expect("machine-readable provenance");
    assert_eq!(json["decoder_id"], FLUX_DECODER_ID);
    assert_ne!(FLUX_DECODER_ID, DECODER_ID);
    let clipped = FluxDigests::read().analyses[SUNRISE].clipped_solar_radiation_cells;
    assert_eq!(
        json["surface_fluxes"],
        serde_json::json!({"declared": "point_values", "support_start_offset_seconds": -7200,
            "support_end_offset_seconds": 7200, "sensible_heat_flux_negated": true,
            "clipped_solar_radiation_cells": clipped, "unfilled_zero_stress_cells": 0})
    );
    let records = json["records"].as_array().expect("records");
    assert_eq!(records.len(), 17);
    assert_eq!(records[13]["parameter"], 146);
    assert_eq!(records[13]["block"], "surface_fluxes");
    assert_eq!(records[13]["grib_unit"], "J m**-2");
    assert_eq!(records[13]["target"]["field"], "sensible_heat_flux");

    let (path, expected) = fixture("synthetic");
    let plain = decode_prepared_analysis(&path, &expected.declaration()).expect("analysis");
    let json = serde_json::to_value(&plain.provenance).expect("provenance");
    assert!(json.get("surface_fluxes").is_none(), "unchanged lineage");
}

/// Decoded weather with fluxes lacks only the diagnosed fields of the PBL set. Without fluxes
/// it stays valid for transport, but the set names the absent fluxes.
#[test]
fn test_prepared_fluxes_satisfy_the_input_part_of_the_pbl_requirements() {
    let derived_or_static = |id: &FieldId| {
        !FLUX_FIELDS.contains(id) && {
            let (path, expected) = fixture("synthetic");
            let plain = decode_prepared_analysis(&path, &expected.declaration()).expect("plain");
            plain.snapshot.fields.iter().all(|field| field.id != *id)
        }
    };
    let pbl = Requirements::pbl_turbulence();
    let with_fluxes = FluxFile::new(NOON).decode().expect("fluxes").snapshot;
    let missing = with_fluxes.missing_fields(&pbl);
    assert!(missing.iter().all(derived_or_static), "{missing:?}");
    for id in [
        FieldId::FrictionVelocity,
        FieldId::InverseObukhovLength,
        FieldId::MixingHeight,
    ] {
        assert!(missing.contains(&id), "decoding diagnoses nothing: {id:?}");
    }

    let (path, expected) = fixture("synthetic");
    let plain = decode_prepared_analysis(&path, &expected.declaration()).expect("analysis");
    let plain = plain.snapshot;
    let transport = Requirements::real_data_native_levels();
    plain.validate(&transport).expect("valid without fluxes");
    let absent = plain.missing_fields(&pbl);
    let fluxes: Vec<_> = absent.difference(&missing).copied().collect();
    assert_eq!(
        fluxes,
        [
            FieldId::SensibleHeatFlux,
            FieldId::SurfaceStressEastward,
            FieldId::SurfaceStressNorthward
        ]
    );
    assert!(matches!(
        plain.validate(&pbl),
        Err(ContractError::MissingRequiredField(_))
    ));
    let dry = Requirements::dry_deposition();
    assert!(plain
        .missing_fields(&dry)
        .contains(&FieldId::SurfaceSolarRadiation));
    assert!(!with_fluxes
        .missing_fields(&dry)
        .contains(&FieldId::SurfaceSolarRadiation));
}

/// The declaration decides whether a file has fluxes. A file that disagrees is an error.
#[test]
fn test_prepared_fluxes_that_contradict_the_declaration_are_rejected() {
    let mut undeclared = FluxFile::new(NOON);
    undeclared.declaration.surface_fluxes = SurfaceFluxes::Absent;
    let error = undeclared.decode().expect_err("undeclared fluxes");
    assert!(
        matches!(error, Error::UnknownRecord { parameter: 146, .. }),
        "{error}"
    );
    for (flux, parameter) in [(HEAT, 146), (EASTWARD, 180), (NORTHWARD, 181), (SOLAR, 176)] {
        let mut file = FluxFile::new(NOON);
        let removed = file.messages.remove(FIRST_FLUX + flux);
        let error = file.decode().expect_err("missing flux");
        assert!(
            matches!(error, Error::MissingRecord { parameter: found, .. } if found == parameter),
            "{error}"
        );
        file.messages.insert(FIRST_FLUX, removed.clone());
        file.messages.insert(FIRST_FLUX, removed);
        let error = file.decode().expect_err("repeated flux");
        assert!(matches!(error, Error::DuplicateRecord { .. }), "{error}");
    }
    let mut early = FluxFile::new(NOON);
    let flux = early.messages.remove(FIRST_FLUX);
    early.messages.insert(FIRST_RAIN, flux);
    let error = early.decode().expect_err("flux before rain");
    assert!(matches!(error, Error::RecordOrder { .. }), "{error}");
}

#[test]
fn test_prepared_fluxes_with_wrong_headers_are_rejected() {
    for (key, value, reported) in [
        ("dataTime", 900, "data time"),
        ("Ni", 120, "Ni"),
        (
            "longitudeOfFirstGridPoint",
            351_000,
            "longitudeOfFirstGridPoint",
        ),
        ("P2", 1, "endStep"),
        // An instantaneous field of the archive is no prepared accumulation.
        ("timeRangeIndicator", 0, "stepType"),
    ] {
        for flux in [HEAT, NORTHWARD, SOLAR] {
            let mut file = FluxFile::new(NOON);
            file.edit(flux, set_long(key, value));
            let error = file.decode().expect_err(key);
            assert_key(&error, FIRST_FLUX + flux, reported);
        }
    }
    let mut file = FluxFile::new(NOON);
    file.edit(EASTWARD, set_text("marsType", "an"));
    let error = file.decode().expect_err("analysis type");
    assert_key(&error, FIRST_FLUX + EASTWARD, "marsType");
    // Latent heat has the same unit and is no sensible heat.
    let mut file = FluxFile::new(NOON);
    file.edit(HEAT, set_long("indicatorOfParameter", 147));
    let error = file.decode().expect_err("latent heat");
    assert!(
        matches!(error, Error::UnknownRecord { parameter: 147, .. }),
        "{error}"
    );
}

/// Cells without stress stay zero and are counted. A flux of zero everywhere is an absent one.
#[test]
fn test_prepared_fluxes_of_zero_are_counted_or_rejected_but_never_invented() {
    let mut file = FluxFile::new(NOON);
    let mut samples = vec![0.25; file.cells()];
    samples[..3].fill(0.0);
    file.set_values(EASTWARD, &samples);
    samples[2] = -0.5;
    file.set_values(NORTHWARD, &samples);
    let decoded = file.decode().expect("two cells without stress");
    let fluxes = decoded.provenance.surface_fluxes.as_ref().expect("lineage");
    assert_eq!(fluxes.unfilled_zero_stress_cells, 2);
    let eastward = values(&decoded, FieldId::SurfaceStressEastward);
    // The first source row is the northern one, which is the last canonical row.
    let north = eastward.len() - file.declaration.grid.nx;
    assert_eq!(eastward[north..north + 4], [0.0, 0.0, 0.0, 0.25]);

    let zeros = vec![0.0; file.cells()];
    file.set_values(EASTWARD, &zeros);
    file.decode().expect("one component may be zero");
    file.set_values(NORTHWARD, &zeros);
    let error = file.decode().expect_err("no stress");
    assert!(matches!(error, Error::AbsentFlux(180)), "{error}");
    let mut file = FluxFile::new(NOON);
    file.set_values(HEAT, &zeros);
    let error = file.decode().expect_err("no heat flux");
    assert!(matches!(error, Error::AbsentFlux(146)), "{error}");
}

/// All eleven real files of #623: the fluxes equal the independent decode, and everything else
/// equals the accepted bundles of stage B.
#[test]
#[ignore = "needs the prepared stage B with fluxes: FLEXPART_GPU_624_PREPARED"]
fn test_prepared_fluxes_of_all_stage_b_analyses_match_independent_decode() {
    const RECEIPT: &str = "fixtures/scale/m1-scale-b-466-v1/preparation.json";
    let folder = std::env::var_os("FLEXPART_GPU_624_PREPARED").expect("prepared folder");
    let receipt = std::fs::read(RECEIPT).expect("stage B receipt");
    let receipt: serde_json::Value = serde_json::from_slice(&receipt).expect("receipt");
    let source = PreparedDatasetSource::open(&Path::new(&folder).join("dataset.json"));
    let source = source.expect("published dataset");
    let digests = FluxDigests::read();
    let identity = source.identity().expect("identity");
    assert_eq!(identity.dataset_sha256, digests.dataset_sha256);
    assert_eq!(source.analyses().len(), 11);
    for (analysis, (stamp, expected)) in source.analyses().iter().zip(&digests.analyses) {
        let decoded = decode_prepared_analysis(&analysis.path, &analysis.declaration)
            .unwrap_or_else(|error| panic!("{stamp}: {error}"));
        assert_flux_values(&decoded, expected);
        let mut member = Vec::new();
        for field in &decoded.snapshot.fields[..10] {
            member.extend_from_slice(&field.values);
        }
        member.extend_from_slice(&decoded.interface_motion.values);
        let accepted = &receipt["members"][stamp]["sha256"]["member.f32"];
        assert_eq!(accepted, &f32_sha256(&member), "{stamp}");
        println!("{stamp} PASS");
    }
}

/// The three Europe analyses with negative ERA5 humidity (#614), in both datasets. All fields and
/// the changed cells equal the independent decode. The heights of the affected columns have the
/// bits that `verttransform_ecmwf` of FLEXPART 11.2 gives for the same files.
#[test]
#[ignore = "needs both prepared Europe datasets: FLEXPART_GPU_812_PREPARED"]
fn test_prepared_europe_negative_humidity_matches_independent_decode_and_original() {
    #[derive(Deserialize)]
    struct Digests {
        datasets: BTreeMap<String, DatasetDigests>,
        original_heights: BTreeMap<String, Vec<Column>>,
    }
    #[derive(Deserialize)]
    struct DatasetDigests {
        dataset_sha256: String,
        analyses: BTreeMap<String, AnalysisDigests>,
    }
    #[derive(Deserialize)]
    struct AnalysisDigests {
        file_sha256: String,
        zeroed_cells: Vec<Cell>,
        f32_le_sha256: BTreeMap<String, String>,
    }
    #[derive(Deserialize)]
    struct Cell {
        level: usize,
        x: usize,
        y: usize,
        source_value: f64,
    }
    #[derive(Deserialize)]
    struct Column {
        x: usize,
        y: usize,
        f32_le_sha256: String,
    }
    let folder = std::env::var_os("FLEXPART_GPU_812_PREPARED").expect("prepared folder");
    let digests = std::fs::read(Path::new(FIXTURE).join("europe-negative-humidity.json"));
    let digests: Digests = serde_json::from_slice(&digests.expect("digests")).expect("digests");
    for (name, expected) in &digests.datasets {
        let source =
            PreparedDatasetSource::open(&Path::new(&folder).join(name).join("dataset.json"));
        let source = source.expect("prepared dataset");
        assert_eq!(
            source.identity().expect("identity").dataset_sha256,
            expected.dataset_sha256
        );
        for (stamp, expected) in &expected.analyses {
            let mut analyses = source.analyses().iter();
            let analysis = analyses.find(|a| a.declaration.sha256 == expected.file_sha256);
            let analysis = analysis.expect("declared analysis");
            let decoded = decode_prepared_analysis(&analysis.path, &analysis.declaration)
                .unwrap_or_else(|error| panic!("{name} {stamp}: {error}"));

            let mut actual = BTreeMap::new();
            for field in &decoded.snapshot.fields {
                let id = serde_json::to_value(field.id).expect("field name");
                actual.insert(
                    id.as_str().expect("text").to_string(),
                    f32_sha256(&field.values),
                );
            }
            actual.insert(
                "interface_motion".to_string(),
                f32_sha256(&decoded.interface_motion.values),
            );
            assert_eq!(actual, expected.f32_le_sha256, "{name} {stamp}");

            let humidity = &decoded.provenance.negative_humidity;
            assert_eq!(humidity.zeroed_cells, expected.zeroed_cells.len());
            let listed: Vec<_> = humidity
                .listed_cells
                .iter()
                .map(|cell| (cell.level, cell.x, cell.y, f64::from(cell.source_value)))
                .collect();
            let wanted: Vec<_> = expected
                .zeroed_cells
                .iter()
                .map(|cell| (cell.level, cell.x, cell.y, cell.source_value))
                .collect();
            assert_eq!(listed, wanted, "{name} {stamp}");

            let geometry = reconstruct_vertical_geometry(&decoded.snapshot).expect("geometry");
            let view = geometry.runtime_view().expect("heights");
            for column in &digests.original_heights[stamp] {
                let cell = column.y * decoded.snapshot.horizontal_grid.nx + column.x;
                let heights: Vec<f32> = (0..137)
                    .map(|z| view.level_heights_agl_m(z).expect("level")[cell])
                    .collect();
                assert_eq!(
                    f32_sha256(&heights),
                    column.f32_le_sha256,
                    "{name} {stamp} {cell}"
                );
            }
            println!("{name} {stamp} PASS, {} cells", humidity.zeroed_cells);
        }
    }
}
