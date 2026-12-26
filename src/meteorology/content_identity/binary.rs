//! Encoder of [`CanonicalBinaryV1`](super::ContentIdentityScheme::CanonicalBinaryV1).
//!
//! It walks the serde data model, as the recorded JSON identity does. Every field that the JSON
//! covers is therefore covered here too, by its name, and a new field cannot be forgotten.
//!
//! The format is frozen. `docs/meteorology-content-identity.md` is its normative description,
//! and `scripts/meteorology_identity.py` an encoder that follows only that description. Another
//! encoding needs another scheme with another [`DOMAIN`] or [`FORMAT_VERSION`].
//!
//! Encoding, all integers little-endian:
//! * prefix: [`DOMAIN`], then [`FORMAT_VERSION`] as `u32`;
//! * each value: one type tag, then its payload. Integers have 8 bytes. Floats have their raw IEEE
//!   754 bits, without normalization, so `-0.0` and `0.0` differ as they do in JSON;
//! * strings and unit variants: byte length as `u64`, then UTF-8;
//! * sequences: element count as `u64`, then the type tag once and the payloads. A sequence with
//!   elements of different types is an error, because its single tag would be ambiguous;
//! * structs: number of present fields as `u64`, then name and value of each in declaration order.
//!
//! Types that the canonical data do not use are errors, not guesses. The encoder keeps NaN and
//! infinite bits; the admission of a snapshot or motion rejects such values.

use crate::content_digest::ContentDigest;
use serde::ser::{self, Impossible, Serialize};
use std::fmt::{self, Display};

const DOMAIN: &[u8] = b"flexpart-gpu.canonical-binary-identity\0";
const FORMAT_VERSION: u32 = 1;
/// Bytes collected before one digest update.
const BLOCK_BYTES: usize = 64 * 1024;

#[derive(Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
enum Tag {
    Bool = 1,
    Signed,
    Unsigned,
    Binary32,
    Binary64,
    Text,
    Variant,
    None,
    Some,
    Sequence,
    Struct,
}

/// Position of the next value. Only a sequence shares one tag between its elements.
#[derive(Clone, Copy)]
enum Position {
    Single,
    FirstElement,
    LaterElement(Tag),
}

#[derive(Debug)]
pub(super) struct EncodingError(String);

impl Display for EncodingError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for EncodingError {}

impl ser::Error for EncodingError {
    fn custom<T: Display>(message: T) -> Self {
        Self(message.to_string())
    }
}

type Encoded<T = ()> = Result<T, EncodingError>;

fn unsupported<T>(name: &str) -> Encoded<T> {
    Err(EncodingError(format!("{name} has no canonical encoding")))
}

pub(super) struct Encoder {
    block: Vec<u8>,
    digest: ContentDigest,
    position: Position,
}

/// SHA-256 of the prefix and the encoded value. An error leaves no digest.
pub(super) fn sha256<T: Serialize>(value: &T) -> Encoded<String> {
    let mut encoder = Encoder {
        block: Vec::with_capacity(BLOCK_BYTES),
        digest: ContentDigest::new(),
        position: Position::Single,
    };
    encoder.put(DOMAIN);
    encoder.put(&FORMAT_VERSION.to_le_bytes());
    value.serialize(&mut encoder)?;
    encoder.digest.update(&encoder.block);
    Ok(encoder.digest.finish_hex())
}

impl Encoder {
    #[inline]
    fn put(&mut self, bytes: &[u8]) {
        if self.block.len() + bytes.len() > BLOCK_BYTES {
            self.digest.update(&self.block);
            self.block.clear();
        }
        self.block.extend_from_slice(bytes);
    }

    /// Write the type, except for later elements of a sequence, which must repeat it.
    #[inline]
    fn tag(&mut self, tag: Tag) -> Encoded {
        match self.position {
            Position::LaterElement(first) if first == tag => return Ok(()),
            Position::LaterElement(_) => return unsupported("a sequence of different types"),
            Position::FirstElement => self.position = Position::LaterElement(tag),
            Position::Single => {}
        }
        self.put(&[tag as u8]);
        Ok(())
    }

    #[inline]
    fn scalar(&mut self, tag: Tag, payload: &[u8]) -> Encoded {
        self.tag(tag)?;
        self.put(payload);
        Ok(())
    }

    fn framed(&mut self, text: &str) {
        self.put(&(text.len() as u64).to_le_bytes());
        self.put(text.as_bytes());
    }

    fn compound(&mut self, tag: Tag, count: usize, elements: Position) -> Encoded<Compound<'_>> {
        self.tag(tag)?;
        self.put(&(count as u64).to_le_bytes());
        let outer = std::mem::replace(&mut self.position, elements);
        Ok(Compound {
            encoder: self,
            outer,
            missing: count,
        })
    }
}

/// Open sequence or struct. It restores the state of the enclosing value at its end.
pub(super) struct Compound<'a> {
    encoder: &'a mut Encoder,
    outer: Position,
    missing: usize,
}

impl Compound<'_> {
    #[inline]
    fn count(&mut self) -> Encoded {
        self.missing = self
            .missing
            .checked_sub(1)
            .ok_or_else(|| EncodingError("more elements than declared".into()))?;
        Ok(())
    }

    fn close(self) -> Encoded {
        self.encoder.position = self.outer;
        if self.missing == 0 {
            Ok(())
        } else {
            Err(EncodingError("fewer elements than declared".into()))
        }
    }
}

impl ser::SerializeSeq for Compound<'_> {
    type Ok = ();
    type Error = EncodingError;
    #[inline]
    fn serialize_element<T: Serialize + ?Sized>(&mut self, value: &T) -> Encoded {
        self.count()?;
        value.serialize(&mut *self.encoder)
    }
    fn end(self) -> Encoded {
        self.close()
    }
}

impl ser::SerializeTuple for Compound<'_> {
    type Ok = ();
    type Error = EncodingError;
    fn serialize_element<T: Serialize + ?Sized>(&mut self, value: &T) -> Encoded {
        ser::SerializeSeq::serialize_element(self, value)
    }
    fn end(self) -> Encoded {
        self.close()
    }
}

impl ser::SerializeStruct for Compound<'_> {
    type Ok = ();
    type Error = EncodingError;
    fn serialize_field<T: Serialize + ?Sized>(&mut self, name: &'static str, value: &T) -> Encoded {
        self.count()?;
        self.encoder.framed(name);
        value.serialize(&mut *self.encoder)
    }
    fn end(self) -> Encoded {
        self.close()
    }
}

macro_rules! scalars {
    ($($method:ident: $source:ty => $tag:ident as $target:ty;)*) => {$(
        #[inline]
        fn $method(self, value: $source) -> Encoded {
            self.scalar(Tag::$tag, &<$target>::from(value).to_le_bytes())
        }
    )*};
}

impl<'a> ser::Serializer for &'a mut Encoder {
    type Ok = ();
    type Error = EncodingError;
    type SerializeSeq = Compound<'a>;
    type SerializeTuple = Compound<'a>;
    type SerializeStruct = Compound<'a>;
    type SerializeTupleStruct = Impossible<(), EncodingError>;
    type SerializeTupleVariant = Impossible<(), EncodingError>;
    type SerializeMap = Impossible<(), EncodingError>;
    type SerializeStructVariant = Impossible<(), EncodingError>;

    scalars! {
        serialize_bool: bool => Bool as u8;
        serialize_i8: i8 => Signed as i64;
        serialize_i16: i16 => Signed as i64;
        serialize_i32: i32 => Signed as i64;
        serialize_i64: i64 => Signed as i64;
        serialize_u8: u8 => Unsigned as u64;
        serialize_u16: u16 => Unsigned as u64;
        serialize_u32: u32 => Unsigned as u64;
        serialize_u64: u64 => Unsigned as u64;
        serialize_f32: f32 => Binary32 as f32;
        serialize_f64: f64 => Binary64 as f64;
    }

    fn serialize_str(self, value: &str) -> Encoded {
        self.tag(Tag::Text)?;
        self.framed(value);
        Ok(())
    }
    fn serialize_unit_variant(self, _: &'static str, _: u32, variant: &'static str) -> Encoded {
        self.tag(Tag::Variant)?;
        self.framed(variant);
        Ok(())
    }
    fn serialize_none(self) -> Encoded {
        self.tag(Tag::None)
    }
    fn serialize_some<T: Serialize + ?Sized>(self, value: &T) -> Encoded {
        self.tag(Tag::Some)?;
        let outer = std::mem::replace(&mut self.position, Position::Single);
        value.serialize(&mut *self)?;
        self.position = outer;
        Ok(())
    }
    fn serialize_newtype_struct<T: Serialize + ?Sized>(
        self,
        _: &'static str,
        value: &T,
    ) -> Encoded {
        value.serialize(self)
    }
    fn serialize_seq(self, count: Option<usize>) -> Encoded<Compound<'a>> {
        let Some(count) = count else {
            return unsupported("a sequence of unknown length");
        };
        self.compound(Tag::Sequence, count, Position::FirstElement)
    }
    fn serialize_tuple(self, count: usize) -> Encoded<Compound<'a>> {
        self.compound(Tag::Sequence, count, Position::FirstElement)
    }
    fn serialize_struct(self, _: &'static str, count: usize) -> Encoded<Compound<'a>> {
        self.compound(Tag::Struct, count, Position::Single)
    }

    fn serialize_char(self, _: char) -> Encoded {
        unsupported("char")
    }
    fn serialize_bytes(self, _: &[u8]) -> Encoded {
        unsupported("bytes")
    }
    fn serialize_unit(self) -> Encoded {
        unsupported("unit")
    }
    fn serialize_unit_struct(self, _: &'static str) -> Encoded {
        unsupported("unit struct")
    }
    fn serialize_newtype_variant<T: Serialize + ?Sized>(
        self,
        _: &'static str,
        _: u32,
        _: &'static str,
        _: &T,
    ) -> Encoded {
        unsupported("newtype variant")
    }
    fn serialize_tuple_struct(
        self,
        _: &'static str,
        _: usize,
    ) -> Encoded<Self::SerializeTupleStruct> {
        unsupported("tuple struct")
    }
    fn serialize_tuple_variant(
        self,
        _: &'static str,
        _: u32,
        _: &'static str,
        _: usize,
    ) -> Encoded<Self::SerializeTupleVariant> {
        unsupported("tuple variant")
    }
    fn serialize_map(self, _: Option<usize>) -> Encoded<Self::SerializeMap> {
        unsupported("map")
    }
    fn serialize_struct_variant(
        self,
        _: &'static str,
        _: u32,
        _: &'static str,
        _: usize,
    ) -> Encoded<Self::SerializeStructVariant> {
        unsupported("struct variant")
    }
}
