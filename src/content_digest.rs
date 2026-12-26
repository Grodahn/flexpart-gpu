//! SHA-256 of large meteorological data: files, canonical identities and device lanes (#587).
//!
//! These digests are more than half of the meteorology preparation on a processor without SHA
//! instructions. `ring` has assembly for such processors (AVX or SSSE3) and for those with SHA
//! instructions, and selects it at run time. `sha2` has only portable code for the first kind.
//!
//! The function is the same, so a digest does not depend on the implementation. Digests of small
//! records and shader texts keep using `sha2`; their cost is not measurable. Measurements and
//! rejected alternatives: `docs/benchmarks/sha256-587-v1.md`.

use ring::digest::{Context, SHA256};
use std::fmt::Write;

/// SHA-256 over data that arrive in parts. The borders of the parts have no effect.
#[derive(Clone)]
pub struct ContentDigest(Context);

impl Default for ContentDigest {
    fn default() -> Self {
        Self::new()
    }
}

impl ContentDigest {
    /// Digest of no data yet.
    #[must_use]
    pub fn new() -> Self {
        Self(Context::new(&SHA256))
    }

    /// Append the next bytes.
    pub fn update(&mut self, bytes: &[u8]) {
        self.0.update(bytes);
    }

    /// Lowercase hexadecimal SHA-256 of all bytes.
    #[must_use]
    pub fn finish_hex(self) -> String {
        let digest = self.0.finish();
        let mut text = String::with_capacity(2 * digest.as_ref().len());
        for byte in digest.as_ref() {
            write!(text, "{byte:02x}").expect("a String accepts all text");
        }
        text
    }
}

/// Lowercase hexadecimal SHA-256 of `bytes`.
#[must_use]
pub fn sha256_hex(bytes: &[u8]) -> String {
    let mut digest = ContentDigest::new();
    digest.update(bytes);
    digest.finish_hex()
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

    fn data(length: u32) -> Vec<u8> {
        (0..length)
            .map(|i| (i.wrapping_mul(2_654_435_761) >> 24) as u8)
            .collect()
    }

    /// Examples of NIST for FIPS 180-4, and the empty message.
    #[test]
    fn test_content_digest_published_vectors_match() {
        let million = "a".repeat(1_000_000);
        for (message, expected) in [
            (
                "",
                "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            ),
            (
                "abc",
                "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            ),
            (
                "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
                "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
            ),
            (
                million.as_str(),
                "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0",
            ),
        ] {
            assert_eq!(sha256_hex(message.as_bytes()), expected);
        }
    }

    #[test]
    fn test_content_digest_lengths_and_chunk_borders_equal_sha2() {
        let bytes = data(70_000);
        for length in (0..=260).chain([65_535, 65_536, 65_537]) {
            // The offset of one byte also covers input without alignment.
            let part = &bytes[1..=length];
            assert_eq!(sha256_hex(part), format!("{:x}", Sha256::digest(part)));
        }
        let expected = format!("{:x}", Sha256::digest(&bytes));
        for size in (1..=130).chain([1_000, 4_096, 65_535, 65_536, 65_537]) {
            let mut digest = ContentDigest::new();
            bytes.chunks(size).for_each(|chunk| digest.update(chunk));
            assert_eq!(digest.finish_hex(), expected, "chunks of {size}");
        }
    }

    #[test]
    fn test_content_digest_damaged_input_differs() {
        let bytes = data(65_536 + 7);
        let intact = sha256_hex(&bytes);
        for position in [0, 63, 64, 65_535, 65_536, bytes.len() - 1] {
            let mut damaged = bytes.clone();
            damaged[position] ^= 1;
            assert_ne!(sha256_hex(&damaged), intact, "byte {position}");
        }
        assert_ne!(sha256_hex(&bytes[1..]), intact);
        assert_ne!(sha256_hex(&bytes[..bytes.len() - 1]), intact);
    }
}
