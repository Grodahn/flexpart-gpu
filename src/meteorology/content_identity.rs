//! Versioned content identities of canonical meteorology (#553).
//!
//! One digest names the complete content of a [`Snapshot`] or a [`NativeVerticalMotion`]. The
//! digest alone does not say how the content was encoded, so every record also carries its
//! [`ContentIdentityScheme`]. New data get [`ContentIdentityScheme::CURRENT`] only. The older JSON
//! scheme stays for the verification of recorded evidence, and nothing in a simulation uses it.
//!
//! Raw file checksums and the hashes of small metadata records are no content identities.
//! See `docs/meteorology-content-identity.md`.

use super::vertical::{NativeVerticalMotion, VerticalTransformError};
use super::Snapshot;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{fmt, io::BufWriter};

mod binary;

/// JSON text collected before one digest update [bytes]. It has no effect on the digest.
const JSON_BUFFER_BYTES: usize = 64 * 1024;
const SHA256_HEX_LENGTH: usize = 64;

/// Encoding and hash function behind a recorded content identity.
///
/// A record without a scheme, or with an unknown one, does not deserialize. Evidence from before
/// #553 has none; its reader must select [`Self::CanonicalJsonV1`] explicitly.
#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq, Hash)]
pub enum ContentIdentityScheme {
    /// SHA-256 of the compact serde JSON text. Historical evidence only.
    #[serde(rename = "canonical-json-v1")]
    CanonicalJsonV1,
    /// SHA-256 of the frozen binary encoding with exact IEEE 754 bits.
    #[serde(rename = "canonical-binary-v1")]
    CanonicalBinaryV1,
}

impl ContentIdentityScheme {
    /// The one scheme of all new identities.
    pub const CURRENT: Self = Self::CanonicalBinaryV1;

    /// Name in records, equal to the serialized form.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::CanonicalJsonV1 => "canonical-json-v1",
            Self::CanonicalBinaryV1 => "canonical-binary-v1",
        }
    }

    /// Lowercase hexadecimal identity of the complete content under this scheme.
    ///
    /// # Errors
    /// Returns [`VerticalTransformError::ProvenanceSerialization`] if the content has no encoding.
    pub fn sha256<T: CanonicalContent>(
        self,
        content: &T,
    ) -> Result<String, VerticalTransformError> {
        match self {
            Self::CanonicalJsonV1 => json_sha256(content),
            Self::CanonicalBinaryV1 => binary::sha256(content).ok(),
        }
        .ok_or(VerticalTransformError::ProvenanceSerialization { input: T::NAME })
    }

    /// Check a recorded digest against the content that it claims to name.
    ///
    /// # Errors
    /// Rejects a malformed digest, a digest of other content and a digest of another scheme.
    pub fn verify<T: CanonicalContent>(
        self,
        content: &T,
        recorded_sha256: &str,
    ) -> Result<(), ContentIdentityError> {
        let hexadecimal = |byte: u8| matches!(byte, b'0'..=b'9' | b'a'..=b'f');
        if recorded_sha256.len() != SHA256_HEX_LENGTH || !recorded_sha256.bytes().all(hexadecimal) {
            return Err(ContentIdentityError::MalformedDigest);
        }
        if self.sha256(content)? == recorded_sha256 {
            Ok(())
        } else {
            Err(ContentIdentityError::Mismatch {
                input: T::NAME,
                scheme: self,
            })
        }
    }
}

impl fmt::Display for ContentIdentityScheme {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Rejected verification of a recorded content identity.
#[derive(Debug, PartialEq, thiserror::Error)]
pub enum ContentIdentityError {
    /// The record holds no lowercase hexadecimal SHA-256.
    #[error("recorded content identity is no lowercase hexadecimal SHA-256")]
    MalformedDigest,
    /// The digest names other content or belongs to another scheme.
    #[error("{input} does not have the recorded {scheme} identity")]
    Mismatch {
        /// Kind of the checked content.
        input: &'static str,
        /// Scheme that the caller selected.
        scheme: ContentIdentityScheme,
    },
    /// The content could not be encoded.
    #[error(transparent)]
    Encoding(#[from] VerticalTransformError),
}

/// Complete canonical data that own a content identity. The trait is sealed.
pub trait CanonicalContent: sealed::Sealed + Serialize {
    /// Name of the content in errors.
    const NAME: &'static str;
}

impl CanonicalContent for Snapshot {
    const NAME: &'static str = "canonical_snapshot";
}

impl CanonicalContent for NativeVerticalMotion {
    const NAME: &'static str = "native_vertical_motion";
}

mod sealed {
    pub trait Sealed {}
    impl Sealed for super::Snapshot {}
    impl Sealed for super::NativeVerticalMotion {}
}

/// The text goes to the digest in blocks, because one analysis encodes to about 60 MB (#547).
/// An error leaves no digest of the partial text.
fn json_sha256<T: Serialize>(value: &T) -> Option<String> {
    let mut text = BufWriter::with_capacity(JSON_BUFFER_BYTES, Sha256::new());
    serde_json::to_writer(&mut text, value).ok()?;
    Some(format!("{:x}", text.into_inner().ok()?.finalize()))
}

#[cfg(test)]
mod tests;
