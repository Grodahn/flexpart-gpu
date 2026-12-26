//! Digests of every implementation against vectors that come from none of them.

use super::*;

fn hashing() -> impl Iterator<Item = &'static Implementation> {
    available().filter(|one| one.name != NO_HASH)
}

/// FIPS 180-4 examples of NIST, and the empty message.
#[test]
fn test_published_vectors() {
    let million = "a".repeat(1_000_000);
    let vectors = [
        ("", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
        ("abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
        ("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
            "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"),
        ("abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu",
            "cf5b16a778af8380036ce59e7b0492370b249b11e8f07a51afac45037afee9d1"),
        (&million, "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0"),
    ];
    for one in hashing() {
        for (message, expected) in vectors {
            assert_eq!(
                format!("{:x}", (one.contiguous)(message.as_bytes())),
                expected,
                "{}",
                one.name
            );
        }
    }
}

/// The recorded vectors of #553 under both schemes, through the production encoder.
#[test]
fn test_recorded_content_identities() {
    let text = include_str!("../../../../fixtures/meteorology/content-identity-v1.json");
    let fixture: Value = serde_json::from_str(text).expect("fixture");
    let cases = fixture["cases"].as_array().expect("cases");
    assert_eq!(cases.len(), 5);
    for one in hashing() {
        for case in cases {
            let word = |key: &str| case[key].as_str().expect("text");
            let [json, binary] = (one.vector)(word("kind"), word("text"));
            assert_eq!(case["sha256"]["canonical-json-v1"], json, "{}", one.name);
            assert_eq!(
                case["sha256"]["canonical-binary-v1"], binary,
                "{}",
                one.name
            );
        }
    }
}

/// Every length around the padding borders and every split of a message, against `sha2` 0.10.
#[test]
fn test_lengths_chunk_borders_and_unaligned_input() {
    let bytes: Vec<u8> = (0..70_000_u32)
        .map(|i| (i.wrapping_mul(2_654_435_761) >> 24) as u8)
        .collect();
    let reference = &ALL[0];
    assert_eq!(reference.name, "sha2_010");
    for one in hashing() {
        for length in (0..=260).chain([65_535, 65_536, 65_537]) {
            let expected = (reference.contiguous)(&bytes[1..=length]);
            assert_eq!(
                (one.contiguous)(&bytes[1..=length]),
                expected,
                "{} {length}",
                one.name
            );
        }
        let expected = (reference.contiguous)(&bytes);
        for size in (1..=130).chain([1_000, 4_096, 65_535, 65_536, 65_537]) {
            assert_eq!((one.chunked)(&bytes, size), expected, "{} {size}", one.name);
        }
    }
}

/// One changed bit, a missing byte or an additional byte gives another digest.
#[test]
fn test_damaged_input_is_found() {
    let bytes = vec![0x5a_u8; 65_536 + 7];
    for one in hashing() {
        let intact = (one.contiguous)(&bytes);
        for position in [0, 63, 64, 65_535, 65_536, bytes.len() - 1] {
            let mut damaged = bytes.clone();
            damaged[position] ^= 1;
            assert_ne!(
                (one.contiguous)(&damaged),
                intact,
                "{} {position}",
                one.name
            );
        }
        assert_ne!(
            (one.contiguous)(&bytes[..bytes.len() - 1]),
            intact,
            "{}",
            one.name
        );
        assert_ne!(
            (one.contiguous)(&[bytes.as_slice(), &[0]].concat()),
            intact,
            "{}",
            one.name
        );
    }
}
