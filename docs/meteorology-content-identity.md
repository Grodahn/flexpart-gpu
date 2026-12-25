# Content identity of canonical meteorology

One SHA-256 names the complete content of a `Snapshot` or a `NativeVerticalMotion`. This document is the normative description of the format (#553). It is no storage format.

- **Implementation:** [`content_identity.rs`](../src/meteorology/content_identity.rs) with its [encoder](../src/meteorology/content_identity/binary.rs).
- **Independent encoder:** [`meteorology_identity.py`](../scripts/meteorology_identity.py), written from this text only.
- **Test vectors:** [`content-identity-v1.json`](../fixtures/meteorology/content-identity-v1.json), both schemes for the same content.

## Schemes

| Name in records | Digest of | Use |
| --- | --- | --- |
| `canonical-binary-v1` | the binary encoding below | every new identity |
| `canonical-json-v1` | the compact serde JSON text | only to verify evidence from before #553 |

The digest has 64 lowercase hexadecimal digits in both schemes and does not show its scheme. Therefore:

- A new record names the scheme in `source_identity_scheme`, next to the digest. A `geometry_identity` text ends with `:identity=canonical-binary-v1`.
- A record without a scheme, or with an unknown one, is rejected.
- Old evidence has no scheme. Only a reader that knows its schema may select `canonical-json-v1`, and it does so by name.
- No code tries one scheme after the other, and no code converts a digest.
- A simulation computes the binary identity only.

## Format `canonical-binary-v1`

SHA-256 of the prefix, followed by the encoded value. All numbers are little-endian.

**Prefix:** the ASCII text `flexpart-gpu.canonical-binary-identity`, one zero byte, then the format version 1 as `u32`.

**Value:** one tag byte, then the payload:

| Tag | Type | Payload |
| ---: | --- | --- |
| 1 | boolean | one byte, 0 or 1 |
| 2 | signed integer of any width | 8 bytes, two's complement |
| 3 | unsigned integer of any width | 8 bytes |
| 4 | binary32 | 4 bytes, the IEEE 754 bits |
| 5 | binary64 | 8 bytes, the IEEE 754 bits |
| 6 | text | length in bytes as `u64`, then UTF-8 |
| 7 | enum value without data | its serialized name, as for text |
| 8 | absent optional value | none |
| 9 | present optional value | the encoded inner value with its tag |
| 10 | sequence | number of elements as `u64`; then the tag of the elements **once** and all payloads |
| 11 | struct | number of present fields as `u64`; then for each field its name (length and UTF-8, no tag) and its encoded value |

- An empty sequence ends after its count and has no element tag.
- All elements of a sequence have the same tag. A mixed sequence is an error.
- Fields are in the declared order of the Rust type, under their serialized names. A field that serde leaves out is not counted.
- Floats are not normalized: `-0.0` and `0.0` differ.
- Other types (maps, bytes, characters, enum values with data) are errors. An error gives no digest.

**Example:** a struct with `a`, a binary32 sequence `[1.0, -0.0]`, and `b`, an absent optional value. Without the prefix:

```text
0b 02 00 00 00 00 00 00 00        struct, 2 fields
01 00 00 00 00 00 00 00 61        name "a"
0a 02 00 00 00 00 00 00 00 04     sequence, 2 elements, binary32
00 00 80 3f 00 00 00 80           1.0, -0.0
01 00 00 00 00 00 00 00 62        name "b"
08                                absent
```

**Coverage:** the encoder walks the same serde data as the JSON text. A new field of the Rust types is therefore covered without another step.

**Nonfinite values:** the encoder keeps the bits of NaN and infinity, while JSON writes `null`. Neither can become valid input, because the validation of snapshots and motion rejects them as before. The Python encoder rejects them too.

## Changing the format

The format is frozen. A change of tags, order, widths, prefix or hash function needs a new scheme name, a new format version, new vectors and a new decision. The old scheme then stays for verification, as JSON does now.

A new field in `Snapshot` changes the digests of the data that serialize it. This is intended and needs no new scheme. The Python layouts must learn the field, otherwise they reject it.

## Who uses it

| Consumer | State |
| --- | --- |
| Snapshots, brackets, adoption (`IdentifiedSnapshot`) | binary, one hash for each analysis |
| Native vertical motion, geometry provenance | binary, with scheme |
| Prepared U/V and W, resident samples, precipitation members | carry the same digest and scheme |
| Diagnostic upload of native fields | the same function; its own JSON hash is gone |
| Evidence tests and their Python checks | recompute the binary identity from the serialized inputs |
| [`m1_regression.py`](../scripts/corpus/m1_regression.py) | relates new digests to the accepted JSON digests of #446 through a run that computes both |

**Unchanged on purpose:**

- File checksums, for example those of members, GRIB envelopes and handoffs. They name bytes of a file.
- Hashes of the bytes sent to the device (`input_sha256`, `interface_input_sha256`), and of small metadata records (`identity_sha256` of a target, `coordinate_sha256`, `horizontal_sha256`, `prepared_uv_sha256`).
- The [run manifests of #53](run-provenance.md) and the bound input reports of #108. They hash files and their own JSON records, and no field of them is a snapshot or motion identity. Their contracts need no change.
- All fixtures, receipts, run IDs and verdicts from before #553.

## Registration of M1

The registration of #292 and the evidence of #446 stay valid for their revision and are not edited. Two of its bound sources change here, so a registered run stays blocked, as it already was. The successor needs a new registration text that

1. binds the changed sources, and
2. names `canonical-binary-v1` for the snapshot, motion and geometry identities of its records.

This needs the acceptance of the maintainer (#499). See the [list of changed sources](research/m1-trajectory-registration-292.md#bound-sources-that-changed-after-the-execution).

## Handoff to the cache (#167) and the decoder (#540)

- `ContentIdentityScheme::CURRENT.sha256(&content)` gives the identity, and `scheme.verify(&content, digest)` checks a stored one.
- Store the scheme name beside the digest. An unknown scheme is a cache miss or an error, never a match.
- **A stored digest is a claim.** Only a hash of the loaded content proves it. `IdentifiedSnapshot::new` does this and is the only way into a run without a second hash.
- The identity names content, not its origin. A cache key also needs the provider files, the decoder and transformation versions, the storage format and the options.
- Two decoders with bit-equal output have the same identity. One different bit, also the sign of a zero, gives another one.
- No JSON digest is needed in new entries.

Measured costs are in the [report of #553](benchmarks/meteorology-identity-553-v1.md).
