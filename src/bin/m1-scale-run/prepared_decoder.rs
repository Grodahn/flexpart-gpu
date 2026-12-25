//! The Rust decoder against the accepted Python bundles (#540).
//!
//! `read_bundle` is what the runs of #466 used, so equality here covers the values, the
//! metadata, the vertical coordinate and the lineage of the canonical input at once.

use super::{read_bundle, sha256_hex, Preparation, PreparedMember};
use flexpart_gpu::{
    io::prepared_flex_extract::{decode_prepared_analysis, PreparedAnalysis, Preprocessor},
    meteorology::{HorizontalGrid, LongitudeDomain},
};
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
    time::Instant,
};

const RECEIPT: &str = "fixtures/scale/m1-scale-b-466-v1/preparation.json";
const PREPARED: &str = "FLEXPART_GPU_540_PREPARED";
const OUTPUT: &str = "FLEXPART_GPU_540_OUTPUT";
const STAGE_B_ANALYSES: usize = 11;

fn declaration(receipt: &Value, preparation: &Preparation, stamp: &str) -> PreparedAnalysis {
    let member = &preparation.members[stamp];
    let grid = &preparation.grid;
    PreparedAnalysis {
        sha256: member.sha256["complete.grib"].clone(),
        preprocessor: serde_json::from_value::<Preprocessor>(receipt["preparation"].clone())
            .expect("preprocessor of the receipt"),
        valid_time_epoch_seconds: member.epoch_s,
        grid: HorizontalGrid {
            nx: grid.nx,
            ny: grid.ny,
            xlon0_deg: grid.xlon0_deg,
            ylat0_deg: grid.ylat0_deg,
            dx_deg: grid.dx_deg,
            dy_deg: grid.dy_deg,
            longitude_domain: LongitudeDomain::Minus180To180,
        },
        hybrid_a_interface_pa: preparation.hybrid_a_interface_pa.clone(),
        hybrid_b_interface: preparation.hybrid_b_interface.clone(),
    }
}

/// Decode one analysis and compare it with its bundle. Returns the record of the check.
fn compare(receipt: &Value, stamp: &str, grib: &Path, bundle: &Path) -> Value {
    let preparation: Preparation =
        serde_json::from_value(receipt.clone()).expect("preparation receipt");
    let start = Instant::now();
    let decoded = decode_prepared_analysis(grib, &declaration(receipt, &preparation, stamp))
        .unwrap_or_else(|error| panic!("{stamp}: {error}"));
    let decode_ms = super::milliseconds(start);

    let member: &PreparedMember = &preparation.members[stamp];
    let mut samples = Vec::new();
    for field in &decoded.snapshot.fields {
        samples.extend_from_slice(&field.values);
    }
    samples.extend_from_slice(&decoded.interface_motion.values);
    let digest = sha256_hex(bytemuck::cast_slice(&samples));
    assert_eq!(digest, member.sha256["member.f32"], "{stamp}: member.f32");
    assert_eq!(
        decoded.provenance.fort15_sha256, member.sha256["fort.15"],
        "{stamp}"
    );

    let (snapshot, motion) = read_bundle(&preparation, member, bundle).expect("accepted bundle");
    // No assert_eq: a difference would print the complete volumes.
    assert!(decoded.snapshot == snapshot, "{stamp}: snapshot differs");
    assert!(
        decoded.interface_motion == motion,
        "{stamp}: motion differs"
    );
    json!({"member_f32_sha256": digest, "snapshot_equal": true, "motion_equal": true,
        "read_and_decode_ms": decode_ms, "provenance": decoded.provenance})
}

/// Metadata and layout of both routes agree, shown on the synthetic file.
#[test]
fn test_prepared_decoder_equals_bundle_reader_on_synthetic_file() {
    let fixture = Path::new("fixtures/meteorology/prepared-flex-extract-v1");
    let expected: Value = serde_json::from_slice(
        &fs::read(fixture.join("synthetic.json")).expect("synthetic digests"),
    )
    .expect("digests");
    let accepted: Value = serde_json::from_slice(&fs::read(RECEIPT).expect("receipt")).unwrap();
    let mut receipt = accepted.clone();
    receipt["grid"] = expected["grid"].clone();
    receipt["model_levels"] = json!(3);
    for table in ["hybrid_a_interface_pa", "hybrid_b_interface"] {
        receipt[table] = expected[table].clone();
    }
    receipt["members"] = json!({"synthetic": {
        "epoch_s": expected["valid_time_epoch_seconds"],
        "sha256": {"complete.grib": expected["file_sha256"],
            "fort.15": expected["fort15_sha256"], "member.f32": expected["member_f32_sha256"]}}});

    // The bundle comes from the values of the decoder. The independent hash above binds them.
    let grib = fixture.join("synthetic.grib");
    let preparation: Preparation = serde_json::from_value(receipt.clone()).expect("receipt");
    let decoded =
        decode_prepared_analysis(&grib, &declaration(&receipt, &preparation, "synthetic"))
            .expect("synthetic analysis");
    let mut bytes = Vec::new();
    for field in &decoded.snapshot.fields {
        bytes.extend_from_slice(bytemuck::cast_slice(&field.values));
    }
    bytes.extend_from_slice(bytemuck::cast_slice(&decoded.interface_motion.values));
    let folder = tempfile::tempdir().expect("temporary directory");
    let bundle = folder.path().join("member.f32");
    fs::write(&bundle, bytes).expect("bundle");
    compare(&receipt, "synthetic", &grib, &bundle);
}

/// All eleven analyses of stage B against the committed receipt and their bundles.
#[test]
#[ignore = "needs the prepared stage B analyses: FLEXPART_GPU_540_PREPARED and _OUTPUT"]
fn test_prepared_decoder_equals_all_stage_b_bundles() {
    let path = |name: &str| PathBuf::from(std::env::var(name).unwrap_or_else(|_| panic!("{name}")));
    let (prepared, output) = (path(PREPARED), path(OUTPUT));
    let receipt_bytes = fs::read(RECEIPT).expect("committed receipt");
    let receipt: Value = serde_json::from_slice(&receipt_bytes).expect("receipt");
    let stamps: Vec<&String> = receipt["members"]
        .as_object()
        .expect("members")
        .keys()
        .collect();
    assert_eq!(stamps.len(), STAGE_B_ANALYSES);
    let mut analyses = serde_json::Map::new();
    for stamp in stamps {
        let folder = prepared.join("members").join(stamp);
        let record = compare(
            &receipt,
            stamp,
            &folder.join("complete.grib"),
            &folder.join("member.f32"),
        );
        println!("{stamp} PASS");
        analyses.insert(stamp.clone(), record);
    }
    let report = json!({
        "schema": "flexpart-gpu.prepared-decoder-stage-b.v1", "state": "PASS",
        "claim": "decoder level, bit-identical canonical input; no transport parity",
        "receipt": RECEIPT, "receipt_sha256": sha256_hex(&receipt_bytes),
        "analyses": analyses});
    super::write_new(&output, &report).expect("new report");
}
