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
    Preprocessor, RecordTarget, CALC_ETADOT_SHA256, DECODER_ID, FLEX_EXTRACT_COMMIT,
};
use flexpart_gpu::meteorology::vertical::{NativeVerticalMotionSign, NativeVerticalMotionUnit};
use flexpart_gpu::meteorology::{ContractError, FieldId, HorizontalGrid, TemporalKind};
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
        (FIRST_HUMIDITY, -1.0e-6, FieldId::SpecificHumidity),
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
}
