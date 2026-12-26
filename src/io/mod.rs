//! I/O modules for meteorological data and model output.
//!
//! - Decoders for canonical snapshots (feature `eccodes`): the native ERA5/ETEX fixture
//!   and prepared `flex_extract` analyses.
//! - Preparation of surface fields and PBL parameters.
//! - Temporal interpolation between two meteorological snapshots (IO-04).
//! - NetCDF output writer for concentration/deposition grids (I-03, feature `netcdf`).
//!
//! A new meteorology reader must produce a validated [`crate::meteorology::Snapshot`].

#[cfg(feature = "eccodes")]
mod eccodes_access;
/// Bounded canonical model-level ingestion for the native ERA5/ETEX fixture.
#[cfg(feature = "eccodes")]
pub mod era5_etex;
#[cfg(feature = "netcdf")]
pub mod netcdf_output;
pub mod pbl_params;
/// Prepared `flex_extract` analyses of a declared regional grid (#540).
#[cfg(feature = "eccodes")]
pub mod prepared_flex_extract;
pub mod temporal;

/// Compatibility path for the shared PBL diagnostic options.
pub use crate::pbl::PblComputationOptions;
#[cfg(feature = "netcdf")]
pub use netcdf_output::{
    write_gridded_output_netcdf, DepositionGridOutput, DepositionGridShape, GriddedOutputMetadata,
    GriddedOutputSnapshot, NetcdfOutputError,
};
pub use pbl_params::{
    bulk_richardson_number, compute_pbl_cell_parameters, compute_pbl_parameters_from_met,
    estimate_friction_velocity_m_s, gradient_richardson_number, inverse_obukhov_length_per_m,
    obukhov_length_from_surface_flux_m, BulkRichardsonInput, ComputedPblFields,
    FrictionVelocityInput, GradientRichardsonInput, ObukhovInput, PblBulkProfilePoint,
    PblCellInput, PblCellOutput, PblMetInputGrids, PblParameterError, PblProfileInputs,
};
pub use temporal::{
    interpolate_surface_fields_linear, interpolate_wind_field_linear, TemporalInterpolationError,
    TimeBoundsBehavior,
};
