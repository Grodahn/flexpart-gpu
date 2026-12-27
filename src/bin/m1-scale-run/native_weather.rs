//! The `complete.grib` files of an M1-SCALE stage as a native weather source (#579).
//!
//! The dataset manifest of #578 is the input. `era5_dataset.py adopt` writes it next to the frozen
//! receipt of #466, which stays unchanged. Both must declare the same analyses, so that the native
//! files and the bundles of a stage are the same weather.

use super::Preparation;
use anyhow::{ensure, Context, Result};
use flexpart_gpu::{
    io::prepared_flex_extract::{PreparedAnalysis, Preprocessor, SurfaceFluxes},
    meteorology::{HorizontalGrid, LongitudeDomain},
    simulation::weather::PreparedDatasetSource,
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
        surface_fluxes: SurfaceFluxes::Absent,
    })
}

const MANIFEST: &str = "dataset.json";

/// The dataset of the stage, after it was compared with the receipt.
pub(super) fn source(
    receipt: &[u8],
    preparation: &Preparation,
    folder: &Path,
) -> Result<PreparedDatasetSource> {
    let receipt: Value = serde_json::from_slice(receipt)?;
    let source = PreparedDatasetSource::open(&folder.join(MANIFEST))?;
    let declared: Vec<_> = source.analyses().iter().map(|a| &a.declaration).collect();
    let accepted = preparation
        .members
        .keys()
        .map(|stamp| declaration(&receipt, preparation, stamp))
        .collect::<Result<Vec<_>>>()?;
    ensure!(
        declared.into_iter().eq(&accepted),
        "{MANIFEST} and the receipt of the stage declare other analyses"
    );
    Ok(source)
}
