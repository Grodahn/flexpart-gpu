//! The `complete.grib` files of an M1-SCALE stage as a native weather source (#579).
//!
//! Reads the declarations from the frozen receipt of `scripts/scale/prepare_m1_scale.py`. It is an
//! adapter for this one historical receipt and no dataset manifest; #578 owns that.

use super::{Preparation, ANALYSIS_INTERVAL_SECONDS};
use anyhow::{Context, Result};
use flexpart_gpu::{
    io::prepared_flex_extract::{PreparedAnalysis, Preprocessor},
    meteorology::{HorizontalGrid, LongitudeDomain},
    simulation::weather::{DeclaredAnalysis, PreparedDatasetSource},
};
use serde_json::Value;
use std::path::Path;

/// What the receipt declares about the `complete.grib` of one analysis.
pub(super) fn declaration(
    receipt: &Value,
    preparation: &Preparation,
    stamp: &str,
) -> Result<PreparedAnalysis> {
    let member = preparation.members.get(stamp).context("analysis")?;
    let hash = member.sha256.get("complete.grib");
    let grid = &preparation.grid;
    Ok(PreparedAnalysis {
        sha256: hash.context("hash of complete.grib")?.clone(),
        preprocessor: serde_json::from_value::<Preprocessor>(receipt["preparation"].clone())
            .context("preprocessor of the receipt")?,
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
    })
}

/// All analyses of the stage, in the order of their times.
pub(super) fn source(
    receipt: &[u8],
    preparation: &Preparation,
    folder: &Path,
) -> Result<PreparedDatasetSource> {
    let receipt: Value = serde_json::from_slice(receipt)?;
    let analyses = preparation
        .members
        .keys()
        .map(|stamp| {
            Ok(DeclaredAnalysis {
                path: folder.join("members").join(stamp).join("complete.grib"),
                declaration: declaration(&receipt, preparation, stamp)?,
            })
        })
        .collect::<Result<_>>()?;
    Ok(PreparedDatasetSource::new(
        analyses,
        ANALYSIS_INTERVAL_SECONDS,
    )?)
}
