//! The prepared analyses of stage B, read and packed by the production sources.

use anyhow::{ensure, Context, Result};
use flexpart_gpu::meteorology::{
    vertical::{
        reconstruct_vertical_geometry_with_motion, NativeVerticalMotion, NativeVerticalMotionKind,
        NativeVerticalMotionProvenance, NativeVerticalMotionSign, NativeVerticalMotionUnit,
        VerticalRuntimeView,
    },
    Axis, Calendar, Field, FieldId, FieldTime, HorizontalGrid, HorizontalStaggering,
    LongitudeDomain, SchemaIdentity, Snapshot, StorageOrder, TemporalKind, VerticalCoordinate,
    VerticalCoordinateKind, VerticalOrdering, VerticalReference, VerticalStaggering, FIELD_SPECS,
};
use std::{collections::BTreeMap, fs, path::Path};

const REFERENCE_SURFACE_PRESSURE_PA: f32 = 101_325.0;
/// The analyses of the 24 h run of stage B.
const FIRST_AND_LAST: [&str; 2] = ["1994102318", "1994102418"];

fn sha256_hex(bytes: &[u8]) -> String {
    use sha2_010::{Digest, Sha256};
    format!("{:x}", Sha256::digest(bytes))
}

include!(concat!(env!("OUT_DIR"), "/workload.rs"));

/// Everything that production hashes for one analysis.
pub struct Analysis {
    pub stamp: String,
    pub recorded_file_sha256: String,
    pub file: Vec<u8>,
    pub snapshot: Snapshot,
    pub motion: NativeVerticalMotion,
    pub uv_lanes: Vec<[f32; 4]>,
    pub w_lanes: Vec<[f32; 2]>,
}

/// Payload of the binary32 samples in the canonical encoding [bytes]. Names and metadata add less
/// than 0.1 % and are not counted.
pub fn encoded_bytes(samples: usize) -> usize {
    samples * size_of::<f32>()
}

pub fn load(prepared: &Path) -> Result<Vec<Analysis>> {
    let text = fs::read(prepared.join("preparation.json"))?;
    let preparation: Preparation = serde_json::from_slice(&text)?;
    let used = |stamp: &str| (FIRST_AND_LAST[0]..=FIRST_AND_LAST[1]).contains(&stamp);
    let members = preparation.members.iter().filter(|(stamp, _)| used(stamp));
    members
        .map(|(stamp, member)| {
            let folder = prepared.join("members").join(stamp);
            let path = folder.join(&preparation.bundle.file);
            let (snapshot, motion) = read_bundle(&preparation, member, &path)?;
            let geometry = reconstruct_vertical_geometry_with_motion(&snapshot, &motion)?;
            let (uv_lanes, w_lanes) = {
                let view = geometry.runtime_view()?;
                (uv_lanes_in_storage_order(&snapshot, view), w_lanes(view))
            };
            Ok(Analysis {
                stamp: stamp.clone(),
                recorded_file_sha256: member.sha256[&preparation.bundle.file].clone(),
                file: fs::read(&path)?,
                snapshot,
                motion,
                uv_lanes,
                w_lanes,
            })
        })
        .collect()
}
