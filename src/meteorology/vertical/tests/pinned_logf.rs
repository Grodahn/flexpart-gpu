//! Word-for-word comparison with the `logf` of the pinned FLEXPART 11.2 environment.

use super::pinned_logf;
#[cfg(not(debug_assertions))]
use sha2::{Digest, Sha256};

/// Argument and `logf` words, little endian; `scripts/vertical/pinned_logf.py` writes them.
const M1_WORDS: &[u8] =
    include_bytes!("../../../../fixtures/vertical/pinned-logf-424-v1/m1-ratios.bin");
const INTERVAL_WORDS: &[u8] =
    include_bytes!("../../../../fixtures/vertical/pinned-logf-424-v1/table-intervals.bin");
const REPORT: &str = include_str!("../../../../fixtures/vertical/pinned-logf-424-v1/report.json");

/// Compare every stored pair and return the number of pairs.
fn assert_same_words(pairs: &[u8]) -> usize {
    let words = |bytes: &[u8]| u32::from_le_bytes(bytes.try_into().expect("four bytes"));
    let (pairs, rest) = pairs.as_chunks::<8>();
    assert!(rest.is_empty(), "incomplete pair");
    for pair in pairs {
        let (argument, expected) = (f32::from_bits(words(&pair[..4])), words(&pair[4..]));
        let actual = pinned_logf(argument).to_bits();
        assert_eq!(actual, expected, "logf({argument:e})");
    }
    pairs.len()
}

#[test]
fn test_pinned_logf_m1_ratios_match_every_original_word() {
    assert_eq!(assert_same_words(M1_WORDS), 9_864);
}

#[test]
fn test_pinned_logf_table_intervals_match_every_library_word() {
    let report: serde_json::Value = serde_json::from_str(REPORT).expect("report");
    let expected = report["lists"]["table-intervals.bin"]["pairs"].as_u64();
    assert_eq!(Some(assert_same_words(INTERVAL_WORDS) as u64), expected);
}

#[test]
fn test_pinned_logf_unsupported_arguments_return_nan() {
    let subnormal = f32::from_bits(f32::MIN_POSITIVE.to_bits() - 1);
    for argument in [0.0, -0.0, -1.0, subnormal, f32::INFINITY, f32::NAN] {
        assert!(pinned_logf(argument).is_nan(), "{argument:e}");
    }
}

/// About 2.1 billion words, so only an optimized build has this test:
/// `cargo test --release --lib pinned_logf`.
#[cfg(not(debug_assertions))]
#[test]
fn test_pinned_logf_every_positive_normal_word_matches_library_digest() {
    const CHUNK_WORDS: usize = 1 << 16;
    let report: serde_json::Value = serde_json::from_str(REPORT).expect("report");
    let mut digest = Sha256::new();
    let mut words = Vec::with_capacity(CHUNK_WORDS * 4);
    for bits in f32::MIN_POSITIVE.to_bits()..f32::INFINITY.to_bits() {
        words.extend(pinned_logf(f32::from_bits(bits)).to_bits().to_le_bytes());
        if words.len() == words.capacity() {
            digest.update(&words);
            words.clear();
        }
    }
    digest.update(&words);
    let actual: String = digest
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    assert_eq!(
        Some(actual.as_str()),
        report["every_positive_normal_word"]["output_sha256"].as_str()
    );
}
