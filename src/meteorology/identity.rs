//! Snapshot identities that stay bound to the data they were computed from (#473).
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

use super::vertical::VerticalTransformError;
use super::{ContentIdentityScheme, Snapshot};
use std::borrow::Cow;
use std::ops::Deref;

/// Immutable canonical snapshot with the identity of exactly these data.
///
/// It lends the snapshot read-only. There is no mutable access; [`Self::into_snapshot`]
/// gives the data back and drops the identity.
///
/// ```compile_fail,E0596
/// # fn change(mut identified: flexpart_gpu::meteorology::IdentifiedSnapshot) {
/// identified.fields[0].values[0] += 1.0;
/// # }
/// ```
#[derive(Debug, Clone)]
pub struct IdentifiedSnapshot {
    snapshot: Snapshot,
    sha256: String,
}

impl IdentifiedSnapshot {
    /// Take ownership of the data and hash them completely, once.
    ///
    /// # Errors
    /// Returns an error if the snapshot cannot be encoded.
    pub fn new(snapshot: Snapshot) -> Result<Self, VerticalTransformError> {
        let sha256 = snapshot_sha256(&snapshot)?;
        Ok(Self { snapshot, sha256 })
    }

    /// SHA-256 of the complete snapshot, computed from the owned data.
    #[must_use]
    pub fn sha256(&self) -> &str {
        &self.sha256
    }

    /// Give up the identity to get data that can change.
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
}

impl<'a> SnapshotSource<'a> for &'a Snapshot {
    fn snapshot(&self) -> &'a Snapshot {
        self
    }

    fn bind(&self) -> Result<SnapshotRef<'a>, VerticalTransformError> {
        Ok(SnapshotRef {
            snapshot: self,
            sha256: Cow::Owned(snapshot_sha256(self)?),
        })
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
        })
    }
}

impl<'a> SnapshotSource<'a> for SnapshotRef<'a> {
    fn snapshot(&self) -> &'a Snapshot {
        self.snapshot
    }

    fn bind(&self) -> Result<SnapshotRef<'a>, VerticalTransformError> {
        Ok(self.clone())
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
}
