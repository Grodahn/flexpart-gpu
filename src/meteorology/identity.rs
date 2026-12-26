//! Snapshot identities and validation proofs that stay bound to their data (#473, #586).
//!
//! The identity is the [`ContentIdentityScheme::CURRENT`] digest of the complete snapshot, the
//! same function that records `source_snapshot_sha256` in the #30 geometry lineage. One
//! ERA5 analysis encodes to tens of megabytes, so a resource with a longer life than one
//! check computes the identity once and then keeps it together with its data.
//!
//! No constructor takes an identity from the caller, and nothing here can be deserialized.
//! An identity exists only next to data that cannot change while it exists: an
//! [`IdentifiedSnapshot`] owns them, a [`SnapshotRef`] borrows them. Changed data need a new
//! value and therefore a new hash.
//!
//! The same holds for the proof that the data are valid. [`SnapshotSource::require_valid`] is
//! the only function that records it, after the complete [`Snapshot::validate`] checks have
//! passed. Later consumers of the same data check only the fields that they need. Loaded or
//! deserialized data never bring a proof with them.

use super::vertical::VerticalTransformError;
use super::{ContentIdentityScheme, ContractError, Requirements, Snapshot};
use std::borrow::Cow;
use std::ops::Deref;
use std::sync::OnceLock;

/// Set if the data next to it have passed every check that depends on the data alone.
///
/// It is private and always stored together with immutable data. A failed check records nothing.
#[derive(Debug, Clone, Default)]
struct ContentProof(OnceLock<()>);

impl ContentProof {
    /// Same result as [`Snapshot::validate`]. `snapshot` must be the data next to this proof.
    fn require_valid(
        &self,
        snapshot: &Snapshot,
        requirements: &Requirements,
    ) -> Result<(), ContractError> {
        if self.0.get().is_none() {
            snapshot.validate_content()?;
            // Another thread may have proven the same data in the meantime.
            let _ = self.0.set(());
        }
        snapshot.require_fields(requirements)
    }
}

/// Immutable canonical snapshot with the identity of exactly these data.
///
/// It lends the snapshot read-only. There is no mutable access; [`Self::into_snapshot`]
/// gives the data back and drops the identity and the validation proof.
/// Consumers validate it with [`SnapshotSource::require_valid`], which reads the values once.
///
/// ```compile_fail,E0596
/// # fn change(mut identified: flexpart_gpu::meteorology::IdentifiedSnapshot) {
/// identified.fields[0].values[0] += 1.0;
/// # }
/// ```
///
/// Neither an identity nor a proof can be supplied by the caller or by stored data:
///
/// ```compile_fail,E0277
/// let stored: flexpart_gpu::meteorology::IdentifiedSnapshot = serde_json::from_str("{}").unwrap();
/// ```
#[derive(Debug, Clone)]
pub struct IdentifiedSnapshot {
    snapshot: Snapshot,
    sha256: String,
    proof: ContentProof,
}

impl IdentifiedSnapshot {
    /// Take ownership of the data and hash them completely, once.
    ///
    /// # Errors
    /// Returns an error if the snapshot cannot be encoded.
    pub fn new(snapshot: Snapshot) -> Result<Self, VerticalTransformError> {
        let sha256 = snapshot_sha256(&snapshot)?;
        Ok(Self {
            snapshot,
            sha256,
            proof: ContentProof::default(),
        })
    }

    /// SHA-256 of the complete snapshot, computed from the owned data.
    #[must_use]
    pub fn sha256(&self) -> &str {
        &self.sha256
    }

    /// Give up the identity and the proof to get data that can change.
    #[must_use]
    pub fn into_snapshot(self) -> Snapshot {
        self.snapshot
    }
}

impl Deref for IdentifiedSnapshot {
    type Target = Snapshot;

    fn deref(&self) -> &Snapshot {
        &self.snapshot
    }
}

/// Borrowed snapshot with the identity of exactly these data.
///
/// The shared borrow prevents every change of the data for as long as the identity is used.
#[derive(Debug, Clone)]
pub struct SnapshotRef<'a> {
    snapshot: &'a Snapshot,
    sha256: Cow<'a, str>,
    proof: Cow<'a, ContentProof>,
}

impl<'a> SnapshotRef<'a> {
    /// Borrow the identified data.
    #[must_use]
    pub fn snapshot(&self) -> &'a Snapshot {
        self.snapshot
    }

    /// SHA-256 of the complete borrowed snapshot.
    #[must_use]
    pub fn sha256(&self) -> &str {
        &self.sha256
    }
}

/// Snapshot references that a consumer can bind to a proven identity.
///
/// `&Snapshot` has none, so binding hashes the data. `&IdentifiedSnapshot` and
/// [`SnapshotRef`] lend the identity that they already carry. The trait is sealed: no other
/// type can claim an identity.
pub trait SnapshotSource<'a>: sealed::Sealed {
    /// Borrow the data without an identity, for checks that come before the hash.
    fn snapshot(&self) -> &'a Snapshot;

    /// Bind the borrowed data to their identity.
    ///
    /// # Errors
    /// Returns an error if the snapshot has to be hashed and cannot be encoded.
    fn bind(&self) -> Result<SnapshotRef<'a>, VerticalTransformError>;

    /// Validate the data like [`Snapshot::validate`], with the same errors in the same order.
    ///
    /// `&Snapshot` has no place for a proof and is always validated completely. The other
    /// sources keep the proof, so later calls check only the required fields.
    ///
    /// # Errors
    /// Returns `ContractError` for invalid data and for a missing required field.
    fn require_valid(&self, requirements: &Requirements) -> Result<(), ContractError>;
}

impl<'a> SnapshotSource<'a> for &'a Snapshot {
    fn snapshot(&self) -> &'a Snapshot {
        self
    }

    fn bind(&self) -> Result<SnapshotRef<'a>, VerticalTransformError> {
        Ok(SnapshotRef {
            snapshot: self,
            sha256: Cow::Owned(snapshot_sha256(self)?),
            proof: Cow::Owned(ContentProof::default()),
        })
    }

    fn require_valid(&self, requirements: &Requirements) -> Result<(), ContractError> {
        self.validate(requirements)
    }
}

impl<'a> SnapshotSource<'a> for &'a IdentifiedSnapshot {
    fn snapshot(&self) -> &'a Snapshot {
        let identified: &'a IdentifiedSnapshot = self;
        &identified.snapshot
    }

    fn bind(&self) -> Result<SnapshotRef<'a>, VerticalTransformError> {
        let identified: &'a IdentifiedSnapshot = self;
        Ok(SnapshotRef {
            snapshot: &identified.snapshot,
            sha256: Cow::Borrowed(&identified.sha256),
            proof: Cow::Borrowed(&identified.proof),
        })
    }

    fn require_valid(&self, requirements: &Requirements) -> Result<(), ContractError> {
        self.proof.require_valid(&self.snapshot, requirements)
    }
}

impl<'a> SnapshotSource<'a> for SnapshotRef<'a> {
    fn snapshot(&self) -> &'a Snapshot {
        self.snapshot
    }

    fn bind(&self) -> Result<SnapshotRef<'a>, VerticalTransformError> {
        Ok(self.clone())
    }

    fn require_valid(&self, requirements: &Requirements) -> Result<(), ContractError> {
        self.proof.require_valid(self.snapshot, requirements)
    }
}

mod sealed {
    pub trait Sealed {}
    impl Sealed for &super::Snapshot {}
    impl Sealed for &super::IdentifiedSnapshot {}
    impl Sealed for super::SnapshotRef<'_> {}
}

/// The only function that computes the identity of a snapshot for a simulation.
pub(crate) fn snapshot_sha256(snapshot: &Snapshot) -> Result<String, VerticalTransformError> {
    #[cfg(test)]
    tests::count_hash();
    ContentIdentityScheme::CURRENT.sha256(snapshot)
}

#[cfg(test)]
pub(crate) mod tests {
    use super::super::{validations_during, Field, FieldId, TemporalKind, Unit};
    use super::*;
    use std::cell::Cell;

    thread_local! {
        /// Complete snapshot hashes computed by this test thread.
        static HASHED_SNAPSHOTS: Cell<usize> = const { Cell::new(0) };
    }

    /// [`snapshot_sha256`] calls this for every complete hash.
    pub(super) fn count_hash() {
        HASHED_SNAPSHOTS.with(|count| count.set(count.get() + 1));
    }

    /// Run `action` and return how many complete snapshots it hashed.
    pub(crate) fn hashes_during<T>(action: impl FnOnce() -> T) -> (T, usize) {
        let before = HASHED_SNAPSHOTS.with(Cell::get);
        let result = action();
        (result, HASHED_SNAPSHOTS.with(Cell::get) - before)
    }

    fn snapshot() -> Snapshot {
        serde_json::from_str(include_str!(
            "../../fixtures/vertical/synthetic-column-v1.json"
        ))
        .expect("canonical fixture")
    }

    fn identity(snapshot: &Snapshot) -> String {
        IdentifiedSnapshot::new(snapshot.clone())
            .expect("identity")
            .sha256()
            .to_string()
    }

    #[test]
    fn test_identity_equals_recorded_snapshot_lineage() {
        let source = snapshot();
        let recorded = super::super::vertical::reconstruct_vertical_geometry(&source)
            .expect("geometry")
            .runtime_view()
            .expect("runtime view")
            .provenance()
            .source_snapshot_sha256
            .clone();
        assert_eq!(identity(&source), recorded);
        ContentIdentityScheme::CanonicalBinaryV1
            .verify(&source, &recorded)
            .expect("new identities are binary");
    }

    #[test]
    fn test_identity_changes_with_every_part_of_the_data() {
        let source = snapshot();
        let expected = identity(&source);
        let changes: [(&str, fn(&mut Snapshot)); 7] = [
            ("one field value by one bit", |s| {
                let value = s.fields[0].values.last_mut().expect("value");
                *value = f32::from_bits(value.to_bits() ^ 1);
            }),
            ("one level value", |s| {
                s.vertical_coordinate.level_values[0] += 1.0;
            }),
            ("one time stamp", |s| {
                s.fields[0].time.valid_time_epoch_seconds += 1;
            }),
            ("horizontal grid", |s| s.horizontal_grid.dx_deg *= 2.0),
            ("field identity", |s| s.fields[0].id = s.fields[1].id),
            ("field order", |s| s.fields.swap(0, 1)),
            ("missing field", |s| {
                s.fields.pop();
            }),
        ];
        for (name, change) in changes {
            let mut changed = source.clone();
            change(&mut changed);
            assert_ne!(changed, source, "{name} is no change");
            assert_ne!(identity(&changed), expected, "{name}");
        }
    }

    #[test]
    fn test_identified_snapshot_is_hashed_once_and_again_after_a_change() {
        let source = snapshot();
        let (identified, hashes) = hashes_during(|| IdentifiedSnapshot::new(source.clone()));
        let identified = identified.expect("identity");
        assert_eq!(hashes, 1);
        let ((), hashes) = hashes_during(|| {
            let bound = (&identified).bind().expect("bound");
            let again = bound.bind().expect("bound again");
            assert!(std::ptr::eq(again.snapshot(), &*identified));
            assert_eq!(again.sha256(), identified.sha256());
        });
        assert_eq!(hashes, 0, "a carried identity must not be computed again");
        let (plain, hashes) = hashes_during(|| (&source).bind().expect("bound").sha256().len());
        assert_eq!((plain, hashes), (64, 1), "plain data carry no identity");

        let stale = identified.sha256().to_string();
        let mut changed = identified.into_snapshot();
        changed.fields[0].values[0] += 1.0;
        let (changed, hashes) = hashes_during(|| IdentifiedSnapshot::new(changed));
        assert_eq!(hashes, 1, "changed data must be hashed again");
        assert_ne!(changed.expect("identity").sha256(), stale);
    }

    fn requires(fields: &[FieldId]) -> Requirements {
        Requirements {
            required_fields: fields.iter().copied().collect(),
        }
    }

    #[test]
    fn test_identified_snapshot_is_validated_once_for_all_consumers() {
        fn assert_shared<T: Send + Sync>(_: &T) {}
        let temperature = requires(&[FieldId::Temperature]);
        let humidity = requires(&[FieldId::SpecificHumidity]);
        let absent = requires(&[FieldId::Temperature, FieldId::WindU10m]);
        let missing = Err(ContractError::MissingRequiredField(FieldId::WindU10m));
        let mut source = snapshot();
        source.fields.retain(|field| field.id != FieldId::WindU10m);

        let identified = IdentifiedSnapshot::new(source.clone()).expect("identity");
        assert_shared(&identified);
        let ((), scans) = validations_during(|| {
            // A reference that was bound before the check shares the proof.
            let early = (&identified).bind().expect("bound");
            assert_eq!(early.require_valid(&temperature), Ok(()));
            assert_eq!((&identified).require_valid(&humidity), Ok(()));
            assert_eq!(early.require_valid(&absent), missing);
            assert_eq!((&identified).require_valid(&absent), missing);
            let copy = identified.clone();
            assert_eq!((&copy).require_valid(&humidity), Ok(()));
        });
        assert_eq!(scans, 1, "one complete validation of immutable data");
        let scans = std::thread::scope(|scope| {
            let consumer = scope.spawn(|| {
                validations_during(|| (&identified).require_valid(&temperature).expect("valid")).1
            });
            consumer.join().expect("consumer")
        });
        assert_eq!(scans, 0, "another thread uses the same proof");

        let ((), scans) = validations_during(|| {
            assert_eq!((&source).require_valid(&temperature), Ok(()));
            assert_eq!((&source).require_valid(&temperature), Ok(()));
        });
        assert_eq!(scans, 2, "plain data can change and carry no proof");
        let ((), scans) = validations_during(|| {
            let bound = (&source).bind().expect("bound");
            assert_eq!(bound.require_valid(&temperature), Ok(()));
            assert_eq!(
                bound.bind().expect("again").require_valid(&humidity),
                Ok(())
            );
        });
        assert_eq!(scans, 1, "the borrow of a bound reference prevents changes");
    }

    #[test]
    fn test_proof_never_covers_invalid_changed_or_loaded_data() {
        type Change = fn(&mut Snapshot);
        let source = snapshot();
        let none = requires(&[]);
        let proven = IdentifiedSnapshot::new(source.clone()).expect("identity");
        assert_eq!((&proven).require_valid(&none), Ok(()));
        let changes: [(&str, Change); 8] = [
            ("schema", |s| s.schema.version += 100),
            ("horizontal grid", |s| s.horizontal_grid.dx_deg = -1.0),
            ("level value", |s| {
                s.vertical_coordinate.level_values[0] = f32::NAN
            }),
            ("unit", |s| s.fields[0].unit = Unit::Fraction),
            ("not a number", |s| {
                *s.fields[0].values.last_mut().expect("value") = f32::NAN;
            }),
            ("value count", |s| {
                s.fields[0].values.pop();
            }),
            ("second field of one kind", |s| {
                let copy = s.fields[0].clone();
                s.fields.push(copy);
            }),
            ("two validity times", |s| {
                let dynamic = |f: &&mut Field| f.time.kind != TemporalKind::Static;
                let field = s.fields.iter_mut().find(dynamic).expect("dynamic field");
                field.time.valid_time_epoch_seconds += 1;
            }),
        ];
        for (name, change) in changes {
            // The data leave a proven value, so a stale proof would accept them.
            let mut changed = proven.clone().into_snapshot();
            change(&mut changed);
            let expected = changed.validate(&none);
            assert!(expected.is_err(), "{name} is valid");
            let identified = IdentifiedSnapshot::new(changed.clone()).expect("identity");
            let bound = (&identified).bind().expect("bound");
            let ((), scans) = validations_during(|| {
                assert_eq!((&identified).require_valid(&none), expected, "{name}");
                assert_eq!(bound.require_valid(&none), expected, "{name}, bound");
                assert_eq!((&changed).require_valid(&none), expected, "{name}, plain");
            });
            assert_eq!(scans, 3, "{name}: a failure is not recorded as a proof");
        }

        // Stored data are plain, whatever the file says about their validation.
        let mut stored = serde_json::to_value(&*proven).expect("stored");
        stored["sha256"] = proven.sha256().into();
        stored["proof"] = true.into();
        if let Ok(loaded) = serde_json::from_value::<Snapshot>(stored) {
            let loaded = IdentifiedSnapshot::new(loaded).expect("identity");
            let (valid, scans) = validations_during(|| (&loaded).require_valid(&none));
            assert_eq!((valid, scans), (Ok(()), 1), "loaded data need a validation");
        }
    }
}
