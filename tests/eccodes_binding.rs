//! Vendored ecCodes binding: C integer widths, frames in memory and the loaded library (#602).
//!
//! Windows has a C `long` of 32 bits and Linux one of 64 bits. The binding reads and writes
//! `i64` on both. Binding level only; the decoded fields have their own tests.
#![cfg(feature = "eccodes")]

use eccodes::errors::CodesInternal;
use eccodes::{
    BufMessage, CodesError, CodesFile, FallibleIterator, KeyRead, KeyWrite, KeysIteratorFlags,
    ProductKind,
};
use std::ffi::c_long;

const SYNTHETIC: &str = "fixtures/meteorology/prepared-flex-extract-v1/synthetic.grib";
const MESSAGES: usize = 23;
/// Position of the first GRIB1 message, the surface pressure is the last GRIB2 message.
const FIRST_GRIB1: usize = 16;
/// Largest magnitude of a signed GRIB2 angle that is not the code for a missing value.
const LARGEST_CODED_ANGLE: i64 = 2_147_483_646;

fn message(position: usize) -> BufMessage {
    let bytes = std::fs::read(SYNTHETIC).expect("fixture");
    let mut file = CodesFile::new_from_memory(bytes, ProductKind::GRIB).expect("GRIB");
    let mut messages = file.ref_message_iter();
    for _ in 0..position {
        messages.next().expect("read").expect("message");
    }
    let message = messages.next().expect("read").expect("message");
    message.try_clone().expect("copy")
}

fn long(message: &BufMessage, key: &str) -> i64 {
    message.read_key_unchecked(key).expect(key)
}

fn encoded(message: &BufMessage) -> Vec<u8> {
    let folder = tempfile::tempdir().expect("temporary directory");
    let path = folder.path().join("message.grib");
    message.write_to_file(&path, false).expect("write");
    std::fs::read(path).expect("message")
}

#[test]
fn test_eccodes_binding_signed_scalars_round_trip() {
    let mut grib2 = message(0);
    for value in [
        0,
        1,
        -1,
        53_000_000,
        -LARGEST_CODED_ANGLE,
        LARGEST_CODED_ANGLE,
    ] {
        grib2
            .write_key_unchecked("latitudeOfFirstGridPoint", value)
            .expect("angle");
        assert_eq!(long(&grib2, "latitudeOfFirstGridPoint"), value);
        let checked: i64 = grib2.read_key("latitudeOfFirstGridPoint").expect("native");
        assert_eq!(checked, value);
    }
    let mut grib1 = message(FIRST_GRIB1);
    for value in [-45_000, 45_000] {
        grib1
            .write_key_unchecked("latitudeOfFirstGridPoint", value)
            .expect("angle");
        assert_eq!(long(&grib1, "latitudeOfFirstGridPoint"), value);
    }
}

/// `pl`, the points of each row in a reduced grid, is an array of longs. Read as an array of
/// the wrong width, two values become one.
#[test]
fn test_eccodes_binding_long_arrays_round_trip() {
    let mut reduced = message(0);
    let rows: Vec<i64> = vec![5, 4, 3, 65_535];
    reduced
        .write_key_unchecked("gridType", "reduced_gg")
        .expect("grid");
    reduced
        .write_key_unchecked("pl", rows.as_slice())
        .expect("points of each row");
    let unchecked: Vec<i64> = reduced.read_key_unchecked("pl").expect("array");
    assert_eq!(unchecked, rows);
    let checked: Vec<i64> = reduced.read_key("pl").expect("native array");
    assert_eq!(checked, rows);
}

/// A truncating conversion would store 5 for 2^32 + 5.
#[test]
fn test_eccodes_binding_rejects_writes_outside_c_long() {
    let outside = [
        i64::from(i32::MAX) + 1,
        i64::from(i32::MIN) - 1,
        (1 << 32) + 5,
        i64::MAX,
        i64::MIN,
    ];
    for value in outside {
        if c_long::try_from(value).is_ok() {
            continue; // Linux: every i64 is a C long, and ecCodes checks the coded width.
        }
        let mut target = message(0);
        let before = encoded(&target);
        let scalar = target
            .write_key_unchecked("latitudeOfFirstGridPoint", value)
            .map(|_| ());
        assert_invalid_argument(scalar, value);
        let array = target
            .write_key_unchecked("pl", [1, value].as_slice())
            .map(|_| ());
        assert_invalid_argument(array, value);
        assert_eq!(encoded(&target), before, "{value} changed the message");
    }
    assert_eq!(c_long::BITS, if cfg!(windows) { 32 } else { 64 });
}

fn assert_invalid_argument(result: Result<(), CodesError>, value: i64) {
    let rejected = matches!(
        result,
        Err(CodesError::Internal(CodesInternal::CodesInvalidArgument))
    );
    assert!(rejected, "{value}: {result:?}");
}

/// The flags are a C `unsigned long`. Each one must reach ecCodes and change the key list.
#[test]
fn test_eccodes_binding_iterator_flags_select_keys() {
    let mut message = message(0);
    let mut keys = |flags: &[KeysIteratorFlags]| -> Vec<String> {
        let iterator = message.new_keys_iterator(flags, "").expect("iterator");
        iterator.collect().expect("keys")
    };
    let has = |keys: &[String], name: &str| keys.iter().any(|key| key == name);
    let all = keys(&[KeysIteratorFlags::AllKeys]);
    assert!(has(&all, "totalLength") && has(&all, "dataDate"));
    let coded = keys(&[KeysIteratorFlags::SkipComputed]);
    assert!(has(&coded, "totalLength") && !has(&coded, "dataDate"));
    let computed = keys(&[KeysIteratorFlags::SkipCoded]);
    assert!(!has(&computed, "totalLength") && has(&computed, "dataDate"));
    let neither = keys(&[
        KeysIteratorFlags::SkipCoded,
        KeysIteratorFlags::SkipComputed,
    ]);
    assert!(!has(&neither, "totalLength") && !has(&neither, "dataDate"));
}

/// The nearest search passes the other unsigned flag argument of the binding.
#[test]
fn test_eccodes_binding_nearest_flags_find_the_grid_point() {
    let message = message(FIRST_GRIB1);
    let values: Vec<f64> = message.read_key("values").expect("values");
    let latitude =
        1e-3 * f64::from(i32::try_from(long(&message, "latitudeOfFirstGridPoint")).unwrap());
    let longitude =
        1e-3 * f64::from(i32::try_from(long(&message, "longitudeOfFirstGridPoint")).unwrap());
    let mut nearest = message.codes_nearest().expect("nearest");
    let points = nearest.find_nearest(latitude, longitude).expect("points");
    let closest = points
        .iter()
        .min_by(|a, b| a.distance.total_cmp(&b.distance))
        .expect("four points");
    assert_eq!((closest.index, closest.value), (0, values[0]));
}

#[test]
fn test_eccodes_binding_memory_and_file_give_the_same_messages() {
    let bytes = std::fs::read(SYNTHETIC).expect("fixture");
    let mut memory = CodesFile::new_from_memory(bytes.clone(), ProductKind::GRIB).expect("GRIB");
    let mut file = CodesFile::new_from_file(SYNTHETIC, ProductKind::GRIB).expect("GRIB file");
    let (mut memory, mut file) = (memory.ref_message_iter(), file.ref_message_iter());
    let mut joined = Vec::new();
    for _ in 0..MESSAGES {
        let copy = |message: eccodes::RefMessage| encoded(&message.try_clone().expect("copy"));
        let from_memory = copy(memory.next().expect("read").expect("message"));
        let from_file = copy(file.next().expect("read").expect("message"));
        assert_eq!(from_memory, from_file);
        joined.extend(from_memory);
    }
    assert!(memory.next().expect("end").is_none() && file.next().expect("end").is_none());
    assert_eq!(joined, bytes);
}

/// The Windows reader has no resynchronization: damage is an error and never a shorter file.
#[cfg(windows)]
#[test]
fn test_eccodes_binding_damaged_frames_are_errors() {
    let bytes = std::fs::read(SYNTHETIC).expect("fixture");
    let mut foreign = bytes.clone();
    foreign.extend_from_slice(b"foreign");
    let mut edition = bytes.clone();
    edition[7] = 3;
    let mut huge = bytes.clone();
    huge[8..16].copy_from_slice(&u64::MAX.to_be_bytes());
    for damaged in [
        bytes[..bytes.len() - 1].to_vec(),
        bytes[..6].to_vec(),
        foreign,
        edition,
        huge,
    ] {
        let mut file = CodesFile::new_from_memory(damaged, ProductKind::GRIB).expect("buffer");
        let count = file.ref_message_iter().count();
        assert!(count.is_err(), "{count:?}");
    }
}

/// Only the package that `scripts/windows/provision_eccodes.ps1` installs is supported.
#[cfg(windows)]
#[test]
fn test_eccodes_binding_loads_the_pinned_windows_libraries() {
    use sha2::{Digest, Sha256};

    let package: serde_json::Value =
        serde_json::from_str(include_str!("../scripts/windows/eccodes-win-64.json"))
            .expect("package identity");
    // The first message makes ecCodes read its definitions.
    assert_eq!(long(&message(0), "edition"), 2);
    // SAFETY: the function takes no arguments and returns the library version by value.
    let api_version = unsafe { eccodes_sys::codes_get_api_version() };
    assert_eq!(package["eccodes_api_version"], api_version);
    let mut loaded = serde_json::Map::new();
    for (name, expected) in package["libraries_sha256"].as_object().expect("libraries") {
        let path = loaded_module(name);
        let sha256 = format!("{:x}", Sha256::digest(std::fs::read(&path).expect("DLL")));
        assert_eq!(*expected, sha256.as_str(), "{}", path.display());
        loaded.insert(
            name.clone(),
            serde_json::json!({"path": path, "sha256": sha256}),
        );
    }
    if let Some(output) = std::env::var_os("FLEXPART_ECCODES_IDENTITY_OUTPUT") {
        let report = serde_json::json!({
            "eccodes_api_version": api_version,
            "loaded_libraries": loaded,
        });
        std::fs::write(output, report.to_string()).expect("identity report");
    }
}

/// File of a DLL that this process has loaded.
#[cfg(windows)]
fn loaded_module(name: &str) -> std::path::PathBuf {
    use std::ffi::{c_void, OsString};
    use std::os::windows::ffi::OsStringExt;

    #[link(name = "kernel32")]
    extern "system" {
        fn GetModuleHandleW(name: *const u16) -> *mut c_void;
        fn GetModuleFileNameW(module: *mut c_void, path: *mut u16, capacity: u32) -> u32;
    }
    const CAPACITY: u32 = 32_768;
    let wide: Vec<u16> = name.encode_utf16().chain([0]).collect();
    let mut path = vec![0_u16; CAPACITY as usize];
    // SAFETY: `wide` ends with zero, and `path` has the stated capacity. The handle belongs to
    // a library that stays loaded until the process ends.
    let length = unsafe {
        let module = GetModuleHandleW(wide.as_ptr());
        assert!(!module.is_null(), "{name} is not loaded");
        GetModuleFileNameW(module, path.as_mut_ptr(), CAPACITY)
    };
    assert!(length > 0 && length < CAPACITY, "path of {name}");
    OsString::from_wide(&path[..length as usize]).into()
}
