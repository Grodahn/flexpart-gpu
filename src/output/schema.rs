//! Versioned scientific output contract for produced concentration and
//! deposition datasets (#40).
//!
//! This module defines what a produced FLEXPART-GPU output dataset *means*:
//! physical quantity, unit, species identity, horizontal and vertical cell
//! bounds, coordinate and AGL/ASL reference, time coordinate with its averaging
//! and sampling bounds, cell area and volume semantics, the separation of wet
//! and dry deposition, the relationship to the authoritative #38 mass ledger,
//! and the meteorological, stochastic, adapter and code provenance needed to
//! attribute the numbers.
//!
//! It deliberately does **not** define a second requested-output schema. The
//! requested grid, output window and quantity stay owned by the #51 validation
//! case manifest, which this contract references through
//! [`RequestedOutputRef`]. The layering is
//! `#51 requested output -> #41 production accumulation -> #40 produced dataset
//! -> #42 serialization`.
//!
//! # Pinned scientific reference
//!
//! Every semantic below is taken from FLEXPART 11.2 at revision
//! `d511c8cf8877a7fd1e57c48308706d0930687a62`. The anchors are frozen in
//! `fixtures/output/reference-v1.json` and checked by
//! `scripts/check_scientific_output_reference.py`.
//!
//! | Semantic | Pinned source |
//! | --- | --- |
//! | Averaging window centered on `loutnext`, half-weighted endpoints | `output_mod.f90:501-527,588-595` |
//! | Per-sample airborne accumulation `mass/rho * weight` | `output_mod.f90:805` |
//! | Vertical bin: first layer whose upper bound exceeds the AGL height | `output_mod.f90:725` |
//! | Forward concentration normalization `1e12/volume/outnum` | `binary_output_mod.f90:1035`, `netcdf_output_mod.f90:988` |
//! | Deposition normalization `1e12 * grid / area` | `binary_output_mod.f90:1199,1232` |
//! | Cell area and layer volume | `outgrid_mod.f90:214,219,228` |
//! | Accumulated deposition reset at each write | `binary_output_mod.f90:1461-1467` |
//!
//! The reference stores concentration as `ng m-3` and deposition as
//! `1e-12 kg m-2` (`netcdf_output_mod.f90:139,569,588`). This contract stores SI
//! kilograms and performs no output-side unit scaling; the factor `1e12` is a
//! presentation choice of the reference writer, not physics.

use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Serialize};
use thiserror::Error;

use super::accumulation::{AccumulationContractRef, AccumulationRole};
use crate::gpu::{GpuAdapterEvidence, GpuCalculationPath};
use crate::particles::MAX_SPECIES;
use crate::validation::case::{OutputQuantity as RequestedQuantity, VerticalRef};

use super::geometry::{cell_area_m2, cell_volume_m3};

/// Schema identity of a produced scientific output dataset.
pub const SCIENTIFIC_OUTPUT_SCHEMA_ID: &str = "flexpart-gpu.scientific-output";

/// Wire-format version of [`SCIENTIFIC_OUTPUT_SCHEMA_ID`].
pub const SCIENTIFIC_OUTPUT_SCHEMA_VERSION: u32 = 1;

/// Relative bound for recomputing stored cell area and volume metadata.
///
/// Stored geometry is the producer's own binary64 evaluation of
/// [`cell_area_m2`] and [`cell_volume_m3`], so only summation and
/// serialization rounding separate it from the recomputation. Comparing
/// against the reference's binary32 geometry is a #42 concern and needs a far
/// wider tolerance.
pub const GEOMETRY_RECONSTRUCTION_RELATIVE_BOUND: f64 = 1e-12;

/// Widest relative tolerance a dataset may declare for ledger reconciliation.
///
/// Issue #38 owns the `1e-4` closure ceiling; an output dataset cannot widen it.
pub const MASS_BALANCE_RELATIVE_CEILING: f64 = 1e-4;

/// Relative bound between a raw additive field and its normalized counterpart.
///
/// Both values are binary64 host quantities derived from the same accumulation,
/// so only division and serialization rounding separate them.
pub const DERIVATION_RELATIVE_BOUND: f64 = 1e-9;

/// Supported produced-output mode.
///
/// A mode names the complete scientific interpretation of the dataset. Modes
/// the project has not proven are absent rather than present and rejected, so
/// an unknown mode string fails at deserialization. Nested output grids
/// (`concoutput_nest`), receptors (`receptoroutput`), backward residence-time
/// output (`grid_time`), mixing-ratio output (`iout` 2 or 3), chemistry-mode
/// ratio output (`llcmoutput`) and particle-count output
/// (`lparticlecountoutput`) are therefore all unsupported in version 1.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OutputMode {
    /// Forward run, mother grid only, species-resolved airborne mass
    /// concentration plus separate wet and dry deposition, sampled with
    /// `ind_samp = 0` so no air-density division is applied
    /// (`output_mod.f90:699-702`).
    ForwardConcentrationDepositionV1,
}

/// Numerical representation of the stored field values.
///
/// This is a fail-closed extension point: a consumer that does not know a
/// variant must reject the dataset. The document grammar of version 1 is
/// unchanged by a new variant, because the accumulator contract travels inside
/// the variant rather than as a separate top-level field.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ValueRepresentation {
    /// Values are exact binary64 physical magnitudes in the declared unit.
    ///
    /// Used by analytic datasets and by any producer that assembles its fields
    /// in host binary64. It carries no accumulator contract, so a consumer must
    /// not assume that stored additive values are quantum multiples.
    PhysicalBinary64V1,
    /// Values are decoded totals of the #170 64-bit fixed-point accumulator.
    ///
    /// The payload is the accumulator contract a consumer needs to interpret
    /// the stored values: lane unit, binary scale, width, lane layout,
    /// signedness, per-cell bound and the number of merged cohorts. Additive
    /// fields are then exact multiples of one quantum, and the stored value of
    /// a cell is independent of how the population was partitioned.
    DeviceFixedPointQ64V1(AccumulationContractRef),
}

/// Longitude range convention of the stored horizontal coordinates.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LongitudeConvention {
    /// Longitudes in `[-180, 180)`.
    MinusOneEightyToOneEighty,
    /// Longitudes in `[0, 360)`.
    ZeroToThreeSixty,
}

/// Horizontal coordinate reference of the output grid.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HorizontalCoordinateReference {
    /// Regular latitude/longitude grid on a sphere of the declared radius, the
    /// geometry of `outgrid_mod.f90:180-232`.
    SphericalRegularLatLon,
}

/// Time reference of an accumulated deposition field.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DepositedFieldTimeReference {
    /// Deposited mass is stored at the time it left the airborne reservoir, with
    /// no radioactive projection.
    UndecayedV1,
    /// Deposited mass is projected onto the output reference time, the
    /// `exp(|ldeltat| * decay)` correction of `wetdepo_mod.f90:160` and
    /// `drydepo_mod.f90:350` together with the `exp(-outstep * decay)` aging of
    /// `unc_mod.f90:216-226`. #39 owns that semantic and its oracle proof, so
    /// version 1 rejects it.
    WindowCenterProjectedV1,
}

/// Whether the output grid covers the whole simulated inventory.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DomainCoverage {
    /// Every particle of the run stays inside the output domain for the whole
    /// window, so gridded totals must equal the ledger values.
    Complete,
    /// Mass may reside outside the output domain, so gridded totals are a lower
    /// bound of the ledger values. Leaving the output grid is not a model exit
    /// (`docs/mass-ledger.md`).
    Partial,
}

/// Physical unit of a produced field. Units are explicit and never inferred.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PhysicalUnit {
    /// Kilogram [kg].
    Kilogram,
    /// Kilogram second [kg s], a mass residence-time integral.
    KilogramSecond,
    /// Kilogram per cubic meter [kg m-3].
    KilogramPerCubicMeter,
    /// Kilogram per square meter [kg m-2].
    KilogramPerSquareMeter,
}

/// How a field's values relate to its output window.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WindowSemantics {
    /// Integral over the averaging window of the half-weighted sample
    /// quadrature (`output_mod.f90:508-514`).
    AveragingWindowIntegrated,
    /// The window integral divided by the window duration.
    AveragingWindowMean,
    /// A snapshot of the state at the window's closing boundary `end_s`.
    InstantaneousAtWindowEnd,
    /// A sum over the complete output interval that ends at this window's
    /// closing boundary, reset after each write
    /// (`binary_output_mod.f90:1461-1467`).
    OutputIntervalAccumulated,
}

/// Normalization reference of a produced field.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CellReference {
    /// Values are per cell, with no geometric normalization.
    Cell,
    /// Values are divided by the horizontal cell area [m^2].
    HorizontalArea,
    /// Values are divided by the cell volume [m^3].
    CellVolume,
}

/// Removal path a deposition field belongs to.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RemovalPath {
    /// Wet scavenging (`wetdepo_mod.f90:140-145`).
    Wet,
    /// Dry deposition (`drydepo_mod.f90:342-350`).
    Dry,
}

/// Scientific quantity of a produced output field.
///
/// Each quantity fixes its unit, its geometric reference, its window semantics
/// and, for deposition, its removal path. Raw additive quantities and their
/// normalized counterparts are distinct variants so that a dataset can never
/// leave open whether a stored number is an accumulated sum or a normalized
/// field.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ProducedQuantity {
    /// Airborne mass residence-time integral per cell [kg s].
    ///
    /// The raw accumulation of `output_mod.f90:805` expressed in physical
    /// units: the reference accumulates `mass * weight` in sample units, which
    /// becomes a time integral when multiplied by the sampling interval.
    AirborneMassResidenceTime,
    /// Time-averaged airborne mass concentration per cell [kg m-3].
    ///
    /// The residence-time integral divided by the window duration and the cell
    /// volume, the forward normalization `1e12/volume/outnum`
    /// (`binary_output_mod.f90:1035`) without the reference's `ng` scaling.
    AirborneMassConcentration,
    /// Airborne mass per cell at the window's closing boundary [kg].
    ///
    /// A particle-state snapshot. It is explicitly **not** the window average
    /// and must never be published as concentration.
    AirborneMassInstant,
    /// Wet-deposited mass accumulated per cell over the output interval [kg].
    WetDepositionMass,
    /// Wet-deposited mass per unit area [kg m-2].
    WetDepositionAreaDensity,
    /// Dry-deposited mass accumulated per cell over the output interval [kg].
    DryDepositionMass,
    /// Dry-deposited mass per unit area [kg m-2].
    DryDepositionAreaDensity,
}

impl ProducedQuantity {
    /// Unit required for this quantity.
    #[must_use]
    pub const fn unit(self) -> PhysicalUnit {
        match self {
            ProducedQuantity::AirborneMassResidenceTime => PhysicalUnit::KilogramSecond,
            ProducedQuantity::AirborneMassConcentration => PhysicalUnit::KilogramPerCubicMeter,
            ProducedQuantity::AirborneMassInstant
            | ProducedQuantity::WetDepositionMass
            | ProducedQuantity::DryDepositionMass => PhysicalUnit::Kilogram,
            ProducedQuantity::WetDepositionAreaDensity
            | ProducedQuantity::DryDepositionAreaDensity => PhysicalUnit::KilogramPerSquareMeter,
        }
    }

    /// Geometric normalization reference required for this quantity.
    #[must_use]
    pub const fn cell_reference(self) -> CellReference {
        match self {
            ProducedQuantity::AirborneMassResidenceTime
            | ProducedQuantity::AirborneMassInstant
            | ProducedQuantity::WetDepositionMass
            | ProducedQuantity::DryDepositionMass => CellReference::Cell,
            ProducedQuantity::AirborneMassConcentration => CellReference::CellVolume,
            ProducedQuantity::WetDepositionAreaDensity
            | ProducedQuantity::DryDepositionAreaDensity => CellReference::HorizontalArea,
        }
    }

    /// Window semantics required for this quantity.
    #[must_use]
    pub const fn window_semantics(self) -> WindowSemantics {
        match self {
            ProducedQuantity::AirborneMassResidenceTime => {
                WindowSemantics::AveragingWindowIntegrated
            }
            ProducedQuantity::AirborneMassConcentration => WindowSemantics::AveragingWindowMean,
            ProducedQuantity::AirborneMassInstant => WindowSemantics::InstantaneousAtWindowEnd,
            ProducedQuantity::WetDepositionMass
            | ProducedQuantity::WetDepositionAreaDensity
            | ProducedQuantity::DryDepositionMass
            | ProducedQuantity::DryDepositionAreaDensity => {
                WindowSemantics::OutputIntervalAccumulated
            }
        }
    }

    /// Removal path of a deposition quantity, `None` for airborne quantities.
    #[must_use]
    pub const fn removal_path(self) -> Option<RemovalPath> {
        match self {
            ProducedQuantity::WetDepositionMass | ProducedQuantity::WetDepositionAreaDensity => {
                Some(RemovalPath::Wet)
            }
            ProducedQuantity::DryDepositionMass | ProducedQuantity::DryDepositionAreaDensity => {
                Some(RemovalPath::Dry)
            }
            _ => None,
        }
    }

    /// Whether the field resolves the vertical output levels.
    ///
    /// Deposition is a surface field on the mother grid
    /// (`unc_mod.f90:131-141`: `wetgridunc` and `drygridunc` carry no vertical
    /// dimension).
    #[must_use]
    pub const fn is_vertically_resolved(self) -> bool {
        matches!(
            self,
            ProducedQuantity::AirborneMassResidenceTime
                | ProducedQuantity::AirborneMassConcentration
                | ProducedQuantity::AirborneMassInstant
        )
    }

    /// Raw additive quantity a normalized quantity is derived from.
    #[must_use]
    pub const fn derived_from(self) -> Option<ProducedQuantity> {
        match self {
            ProducedQuantity::AirborneMassConcentration => {
                Some(ProducedQuantity::AirborneMassResidenceTime)
            }
            ProducedQuantity::WetDepositionAreaDensity => Some(ProducedQuantity::WetDepositionMass),
            ProducedQuantity::DryDepositionAreaDensity => Some(ProducedQuantity::DryDepositionMass),
            _ => None,
        }
    }
}

/// Axis of a stored field dimension.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OutputAxis {
    /// Longitude index, increasing eastward from the grid origin.
    Longitude,
    /// Latitude index, increasing northward from the grid origin.
    Latitude,
    /// Output level index, increasing upward.
    Height,
}

/// One declared dimension of a stored field.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OutputDimension {
    /// Axis this dimension represents.
    pub axis: OutputAxis,
    /// Number of indices along the axis.
    pub length: u32,
}

/// Meteorological identity behind a produced dataset.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MeteorologyProvenance {
    /// Dataset family, for example `ERA5`, `ICON-EU` or `IFS`.
    pub source_id: String,
    /// Product or stream identity inside the family.
    pub product: String,
    /// Lowercase SHA-256 over the retrieval manifest of the consumed inputs.
    pub retrieval_sha256: String,
}

/// Stochastic identity behind a produced dataset.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StochasticProvenance {
    /// Candidate stochastic identity of the #51 case manifest.
    pub candidate_identity: String,
    /// Candidate seed actually executed.
    pub candidate_seed: u64,
}

/// Complete attribution of a produced dataset.
///
/// Every hash is a lowercase 64-character SHA-256 digest. The dataset binds the
/// validated inputs (#51 case, #169 allocation), the execution identity (#53
/// run and execution), the executed code and adapter, and the authoritative
/// #38 mass-ledger artifact it reconciles against.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OutputProvenance {
    /// Stable validation case identity.
    pub case_id: String,
    /// Lowercase SHA-256 of the exact #51 case manifest bytes.
    pub case_manifest_sha256: String,
    /// #53 run identity.
    pub run_id: String,
    /// #53 execution identity of the candidate run that produced the dataset.
    pub execution_id: String,
    /// Candidate source revision.
    pub candidate_revision: String,
    /// Lowercase SHA-256 of the normalized candidate input document.
    pub candidate_input_sha256: String,
    /// Lowercase SHA-256 of the executed WGSL shader bundle.
    pub shader_sha256: String,
    /// Meteorological inputs.
    pub meteorology: MeteorologyProvenance,
    /// Stochastic identity.
    pub stochastic: StochasticProvenance,
    /// Adapter the production calculation ran on.
    pub adapter: GpuAdapterEvidence,
    /// Calculation path of the production accumulation.
    pub calculation_path: GpuCalculationPath,
    /// Lowercase SHA-256 of the #169 release-allocation document.
    pub release_allocation_sha256: String,
    /// Lowercase SHA-256 of the #38 mass-ledger artifact reconciled against.
    pub mass_ledger_sha256: String,
}

/// Reference to the #51 requested output this dataset answers.
///
/// The requested grid, timing and quantity remain owned by the case manifest.
/// This block only records which request the dataset belongs to and repeats the
/// timing values the produced time coordinate must be consistent with.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RequestedOutputRef {
    /// Case identity, which must equal [`OutputProvenance::case_id`].
    pub case_id: String,
    /// Lowercase SHA-256 of the requested `output_grid` block of that manifest.
    pub output_grid_sha256: String,
    /// Requested output interval, FLEXPART `LOUTSTEP` [s].
    pub interval_s: u32,
    /// Requested averaging window, FLEXPART `LOUTAVER` [s].
    pub averaging_window_s: u32,
    /// Requested sampling interval, FLEXPART `LOUTSAMPLE` [s].
    pub sampling_interval_s: u32,
    /// Requested quantity, owned by the #51 contract.
    pub requested_quantity: RequestedQuantity,
}

/// Geometry of the produced output grid.
///
/// Cell area and volume are reconstructible from these fields alone through
/// [`super::geometry`]. Stored arrays, when present, are audited against that
/// reconstruction rather than trusted.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OutputGridGeometry {
    /// Number of longitude cells.
    pub nx: u32,
    /// Number of latitude cells.
    pub ny: u32,
    /// Number of output levels.
    pub nz: u32,
    /// Western edge of the first cell [degrees].
    pub lon0_deg: f64,
    /// Southern edge of the first cell [degrees].
    pub lat0_deg: f64,
    /// Longitudinal cell extent [degrees].
    pub dlon_deg: f64,
    /// Latitudinal cell extent [degrees].
    pub dlat_deg: f64,
    /// Longitude range convention of the stored coordinates.
    pub longitude_convention: LongitudeConvention,
    /// Horizontal coordinate reference.
    pub horizontal_reference: HorizontalCoordinateReference,
    /// Sphere radius used for area and volume [m].
    pub earth_radius_m: f64,
    /// Upper bound of each output level [m], strictly increasing.
    ///
    /// The lowest level spans the vertical reference surface to
    /// `level_upper_bounds_m[0]` (`outgrid_mod.f90:219`).
    pub level_upper_bounds_m: Vec<f64>,
    /// Vertical reference of the level bounds.
    pub vertical_reference: VerticalRef,
    /// Optional stored horizontal cell area per latitude row [m^2].
    pub cell_area_m2: Option<Vec<f64>>,
    /// Optional stored cell volume [m^3], row-major `(latitude, level)`.
    pub cell_volume_m3: Option<Vec<f64>>,
}

impl OutputGridGeometry {
    /// Lower and upper bound of output level `level` [m].
    #[must_use]
    pub fn level_bounds_m(&self, level: usize) -> Option<(f64, f64)> {
        let upper = *self.level_upper_bounds_m.get(level)?;
        let lower = if level == 0 {
            0.0
        } else {
            self.level_upper_bounds_m[level - 1]
        };
        Some((lower, upper))
    }

    /// Southern and northern edge of latitude row `row` [degrees].
    #[must_use]
    pub fn row_bounds_deg(&self, row: usize) -> (f64, f64) {
        let south = row_edge_deg(self.lat0_deg, self.dlat_deg, row);
        (south, south + self.dlat_deg)
    }

    /// Reconstructed horizontal area of any cell in latitude row `row` [m^2].
    #[must_use]
    pub fn reconstructed_cell_area_m2(&self, row: usize) -> f64 {
        let (south, north) = self.row_bounds_deg(row);
        cell_area_m2(south, north, self.dlon_deg, self.earth_radius_m)
    }

    /// Reconstructed volume of a cell in row `row` and level `level` [m^3].
    #[must_use]
    pub fn reconstructed_cell_volume_m3(&self, row: usize, level: usize) -> Option<f64> {
        let (lower, upper) = self.level_bounds_m(level)?;
        Some(cell_volume_m3(
            self.reconstructed_cell_area_m2(row),
            lower,
            upper,
        ))
    }
}

/// Species identity of produced fields, bound to the #10 particle mass slots.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OutputSpecies {
    /// Run-owned species identifier from the species table.
    pub species_id: String,
    /// Zero-based particle mass lane carrying this species.
    pub mass_slot: u8,
    /// Radioactive decay constant [1/s]; version 1 requires zero.
    pub decay_constant_per_s: f64,
    /// Time reference of this species' deposited fields.
    pub deposited_field_time_reference: DepositedFieldTimeReference,
}

/// One produced output window.
///
/// The averaging window is centered on the output instant, FLEXPART
/// `loutstart = loutnext - loutaver/2` and `loutend = loutnext + loutaver/2`
/// (`output_mod.f90:588-590`). Deposition fields accumulate over the complete
/// output interval that ends at the same boundary, because the reference resets
/// them only after a write.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OutputWindow {
    /// Zero-based position of this window, equal to its index in the list.
    pub index: u32,
    /// Averaging-window center, FLEXPART `loutnext` [s since model start].
    pub center_s: i64,
    /// First sampled boundary, FLEXPART `loutstart` [s since model start].
    pub start_s: i64,
    /// Last sampled boundary and write instant, FLEXPART `loutend` [s].
    pub end_s: i64,
    /// Sum of the sample weights, FLEXPART `outnum` (`output_mod.f90:514`).
    pub sample_weight_total: f64,
    /// Start of the deposition accumulation interval [s since model start].
    pub deposition_accumulation_start_s: i64,
}

impl OutputWindow {
    /// Duration of the averaging window [s].
    #[must_use]
    pub const fn averaging_duration_s(&self) -> i64 {
        self.end_s - self.start_s
    }
}

/// One produced field for a single species and window.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OutputVariable {
    /// Dataset-unique variable name.
    pub name: String,
    /// Scientific quantity, which fixes unit, reference and window semantics.
    pub quantity: ProducedQuantity,
    /// Declared unit; it must equal [`ProducedQuantity::unit`].
    pub unit: PhysicalUnit,
    /// Species this field belongs to.
    pub species_id: String,
    /// Window this field belongs to.
    pub window_index: u32,
    /// Declared dimensions in storage order; values are row-major over them.
    pub dimensions: Vec<OutputDimension>,
    /// Field values in the declared unit and layout.
    pub values: Vec<f64>,
}

impl OutputVariable {
    /// Number of values the declared dimensions require.
    #[must_use]
    pub fn declared_len(&self) -> usize {
        self.dimensions
            .iter()
            .try_fold(1usize, |product, dimension| {
                usize::try_from(dimension.length)
                    .ok()
                    .and_then(|length| product.checked_mul(length))
            })
            .unwrap_or(usize::MAX)
    }

    /// Sum of all stored values in the declared unit.
    #[must_use]
    pub fn total(&self) -> f64 {
        self.values.iter().sum()
    }
}

/// Ledger reconciliation of one window and species, referencing #38.
///
/// The ledger values are read from the authoritative mass-ledger artifact named
/// by [`OutputProvenance::mass_ledger_sha256`]; they are not recomputed from
/// gridded fields. `Complete` coverage requires equality within the declared
/// tolerance, `Partial` coverage requires the gridded totals not to exceed the
/// ledger values, because mass outside the output grid is still airborne.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WindowMassBalance {
    /// Window this reconciliation belongs to.
    pub window_index: u32,
    /// Species this reconciliation belongs to.
    pub species_id: String,
    /// Whether the output domain holds the complete inventory.
    pub domain_coverage: DomainCoverage,
    /// Half-weighted window mean of the airborne stock [kg].
    pub ledger_airborne_window_mean_kg: f64,
    /// Wet-deposited mass credited over the deposition interval [kg].
    pub ledger_wet_deposited_kg: f64,
    /// Dry-deposited mass credited over the deposition interval [kg].
    pub ledger_dry_deposited_kg: f64,
    /// Relative tolerance of this reconciliation, at most
    /// [`MASS_BALANCE_RELATIVE_CEILING`].
    pub relative_tolerance: f64,
}

/// Serializable body of a produced scientific output dataset.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ScientificOutputFields {
    /// Complete scientific interpretation of the dataset.
    pub mode: OutputMode,
    /// Numerical representation of the stored values.
    pub representation: ValueRepresentation,
    /// Attribution of inputs, code, adapter and reconciled ledger.
    pub provenance: OutputProvenance,
    /// The #51 request this dataset answers.
    pub requested_output: RequestedOutputRef,
    /// Produced grid geometry.
    pub grid: OutputGridGeometry,
    /// Species in mass-slot order.
    pub species: Vec<OutputSpecies>,
    /// Output windows in chronological order.
    pub windows: Vec<OutputWindow>,
    /// Produced fields.
    pub variables: Vec<OutputVariable>,
    /// One reconciliation per window and species.
    pub mass_balance: Vec<WindowMassBalance>,
}

#[derive(Serialize, Deserialize)]
enum ScientificOutputSchema {
    #[serde(rename = "flexpart-gpu.scientific-output")]
    ScientificOutput,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct ScientificOutputDocument {
    schema: ScientificOutputSchema,
    schema_version: u32,
    dataset: ScientificOutputFields,
}

/// A produced scientific output dataset whose contract has been checked.
///
/// Deserialization validates the complete contract, so an invalid document can
/// never be observed as a dataset.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(
    try_from = "ScientificOutputDocument",
    into = "ScientificOutputDocument"
)]
pub struct ScientificOutputDataset(ScientificOutputFields);

impl std::ops::Deref for ScientificOutputDataset {
    type Target = ScientificOutputFields;

    fn deref(&self) -> &Self::Target {
        &self.0
    }
}

impl From<ScientificOutputDataset> for ScientificOutputDocument {
    fn from(value: ScientificOutputDataset) -> Self {
        Self {
            schema: ScientificOutputSchema::ScientificOutput,
            schema_version: SCIENTIFIC_OUTPUT_SCHEMA_VERSION,
            dataset: value.0,
        }
    }
}

impl TryFrom<ScientificOutputDocument> for ScientificOutputDataset {
    type Error = ScientificOutputError;

    fn try_from(document: ScientificOutputDocument) -> Result<Self, Self::Error> {
        if document.schema_version != SCIENTIFIC_OUTPUT_SCHEMA_VERSION {
            return Err(ScientificOutputError::SchemaVersion(
                document.schema_version,
            ));
        }
        ScientificOutputDataset::new(document.dataset)
    }
}

/// Deterministic rejection of an invalid produced-output dataset.
#[derive(Debug, Error, PartialEq, Eq)]
pub enum ScientificOutputError {
    /// The document uses an unsupported wire-format version.
    #[error("unsupported scientific output schema version {0}")]
    SchemaVersion(u32),
    /// A provenance field is missing, malformed or inconsistent.
    #[error("scientific output provenance field `{field}`: {message}")]
    Provenance {
        /// Field that failed.
        field: &'static str,
        /// Reason.
        message: String,
    },
    /// The declared value representation contradicts the stored fields.
    #[error("scientific output representation: {message}")]
    Representation {
        /// Reason.
        message: String,
    },
    /// The produced dataset contradicts the #51 request it references.
    #[error("scientific output request reference `{field}`: {message}")]
    RequestedOutput {
        /// Field that failed.
        field: &'static str,
        /// Reason.
        message: String,
    },
    /// Grid geometry or its reconstruction failed.
    #[error("scientific output grid: {message}")]
    Grid {
        /// Reason.
        message: String,
    },
    /// Species identity, binding or supported envelope failed.
    #[error("scientific output species `{species_id}`: {message}")]
    Species {
        /// Species identity that failed.
        species_id: String,
        /// Reason.
        message: String,
    },
    /// A window's time coordinate or sampling metadata failed.
    #[error("scientific output window {index}: {message}")]
    Window {
        /// Window index that failed.
        index: u32,
        /// Reason.
        message: String,
    },
    /// A variable's identity, unit, layout or values failed.
    #[error("scientific output variable `{name}`: {message}")]
    Variable {
        /// Variable name that failed.
        name: String,
        /// Reason.
        message: String,
    },
    /// A normalized field disagrees with the raw field it derives from.
    #[error("scientific output variable `{name}`: {message}")]
    Derivation {
        /// Normalized variable that failed.
        name: String,
        /// Reason.
        message: String,
    },
    /// A ledger reconciliation entry is missing or failed.
    #[error("scientific output mass balance (window {index}, species `{species_id}`): {message}")]
    MassBalance {
        /// Window index.
        index: u32,
        /// Species identity.
        species_id: String,
        /// Reason.
        message: String,
    },
}

fn is_sha256(value: &str) -> bool {
    value.len() == 64 && value.chars().all(|c| matches!(c, '0'..='9' | 'a'..='f'))
}

fn is_identity(value: &str) -> bool {
    !value.is_empty() && value == value.trim() && !value.chars().any(char::is_control)
}

fn row_edge_deg(lat0_deg: f64, dlat_deg: f64, row: usize) -> f64 {
    let index = u32::try_from(row).map_or(f64::INFINITY, f64::from);
    dlat_deg.mul_add(index, lat0_deg)
}

/// Relative difference of two magnitudes, zero when both are zero.
fn relative_difference(left: f64, right: f64) -> f64 {
    let scale = left.abs().max(right.abs());
    if scale == 0.0 {
        0.0
    } else {
        (left - right).abs() / scale
    }
}

impl ScientificOutputDataset {
    /// Validate a produced dataset against the complete #40 contract.
    ///
    /// # Errors
    ///
    /// Returns the first [`ScientificOutputError`] in provenance, request,
    /// grid, species, window, variable, derivation and mass-balance order. A
    /// dataset that is missing physics-relevant metadata, declares a unit that
    /// contradicts its quantity, truncates or over-declares its grid, or
    /// cannot be reconciled with its ledger is rejected rather than reported as
    /// a usable scientific result.
    pub fn new(fields: ScientificOutputFields) -> Result<Self, ScientificOutputError> {
        validate_provenance(&fields)?;
        validate_requested_output(&fields)?;
        validate_grid(&fields.grid)?;
        validate_species(&fields.species)?;
        validate_windows(&fields)?;
        validate_variables(&fields)?;
        validate_representation(&fields)?;
        validate_derivations(&fields)?;
        validate_mass_balance(&fields)?;
        Ok(Self(fields))
    }

    /// The validated dataset body.
    #[must_use]
    pub fn fields(&self) -> &ScientificOutputFields {
        &self.0
    }

    /// Find a produced field by quantity, species and window.
    #[must_use]
    pub fn variable(
        &self,
        quantity: ProducedQuantity,
        species_id: &str,
        window_index: u32,
    ) -> Option<&OutputVariable> {
        self.0.variables.iter().find(|variable| {
            variable.quantity == quantity
                && variable.species_id == species_id
                && variable.window_index == window_index
        })
    }

    /// Find a window by its index.
    #[must_use]
    pub fn window(&self, index: u32) -> Option<&OutputWindow> {
        self.0.windows.iter().find(|window| window.index == index)
    }
}

fn validate_provenance(fields: &ScientificOutputFields) -> Result<(), ScientificOutputError> {
    let provenance = &fields.provenance;
    for (field, value) in [
        ("case_id", provenance.case_id.as_str()),
        ("candidate_revision", provenance.candidate_revision.as_str()),
        (
            "meteorology.source_id",
            provenance.meteorology.source_id.as_str(),
        ),
        (
            "meteorology.product",
            provenance.meteorology.product.as_str(),
        ),
        (
            "stochastic.candidate_identity",
            provenance.stochastic.candidate_identity.as_str(),
        ),
        ("adapter.name", provenance.adapter.name.as_str()),
        ("adapter.backend", provenance.adapter.backend.as_str()),
    ] {
        if !is_identity(value) {
            return Err(ScientificOutputError::Provenance {
                field,
                message: "must be a non-empty trimmed identity".to_string(),
            });
        }
    }
    for (field, value) in [
        (
            "case_manifest_sha256",
            provenance.case_manifest_sha256.as_str(),
        ),
        ("run_id", provenance.run_id.as_str()),
        ("execution_id", provenance.execution_id.as_str()),
        (
            "candidate_input_sha256",
            provenance.candidate_input_sha256.as_str(),
        ),
        ("shader_sha256", provenance.shader_sha256.as_str()),
        (
            "meteorology.retrieval_sha256",
            provenance.meteorology.retrieval_sha256.as_str(),
        ),
        (
            "release_allocation_sha256",
            provenance.release_allocation_sha256.as_str(),
        ),
        ("mass_ledger_sha256", provenance.mass_ledger_sha256.as_str()),
    ] {
        if !is_sha256(value) {
            return Err(ScientificOutputError::Provenance {
                field,
                message: "must be a lowercase 64-character SHA-256 digest".to_string(),
            });
        }
    }
    if provenance.calculation_path != GpuCalculationPath::WgslDevice {
        return Err(ScientificOutputError::Provenance {
            field: "calculation_path",
            message: format!(
                "produced scientific output requires device execution, got {:?}",
                provenance.calculation_path
            ),
        });
    }
    Ok(())
}

fn validate_requested_output(fields: &ScientificOutputFields) -> Result<(), ScientificOutputError> {
    let request = &fields.requested_output;
    if request.case_id != fields.provenance.case_id {
        return Err(ScientificOutputError::RequestedOutput {
            field: "case_id",
            message: format!(
                "request case `{}` differs from provenance case `{}`",
                request.case_id, fields.provenance.case_id
            ),
        });
    }
    if !is_sha256(&request.output_grid_sha256) {
        return Err(ScientificOutputError::RequestedOutput {
            field: "output_grid_sha256",
            message: "must be a lowercase 64-character SHA-256 digest".to_string(),
        });
    }
    for (field, value) in [
        ("interval_s", request.interval_s),
        ("averaging_window_s", request.averaging_window_s),
        ("sampling_interval_s", request.sampling_interval_s),
    ] {
        if value == 0 {
            return Err(ScientificOutputError::RequestedOutput {
                field,
                message: "must be positive".to_string(),
            });
        }
    }
    if request.sampling_interval_s > request.averaging_window_s {
        return Err(ScientificOutputError::RequestedOutput {
            field: "sampling_interval_s",
            message: "FLEXPART requires LOUTSAMPLE <= LOUTAVER".to_string(),
        });
    }
    if request.averaging_window_s > request.interval_s {
        return Err(ScientificOutputError::RequestedOutput {
            field: "averaging_window_s",
            message: "FLEXPART requires LOUTAVER <= LOUTSTEP".to_string(),
        });
    }
    if !request
        .averaging_window_s
        .is_multiple_of(request.sampling_interval_s)
    {
        return Err(ScientificOutputError::RequestedOutput {
            field: "sampling_interval_s",
            message: "the averaging window must be a whole number of samples".to_string(),
        });
    }
    match request.requested_quantity {
        RequestedQuantity::TimeAveragedMassConcentrationKgM3 => Ok(()),
    }
}

fn validate_grid(grid: &OutputGridGeometry) -> Result<(), ScientificOutputError> {
    if grid.nx == 0 || grid.ny == 0 || grid.nz == 0 {
        return Err(ScientificOutputError::Grid {
            message: format!(
                "nx/ny/nz must be positive, got {}/{}/{}",
                grid.nx, grid.ny, grid.nz
            ),
        });
    }
    if grid.vertical_reference != VerticalRef::Agl {
        return Err(ScientificOutputError::Grid {
            message: "version 1 produces above-ground-level output levels only; \
                      above-sea-level conversion semantics are not implemented"
                .to_string(),
        });
    }
    for (name, value) in [
        ("dlon_deg", grid.dlon_deg),
        ("dlat_deg", grid.dlat_deg),
        ("earth_radius_m", grid.earth_radius_m),
    ] {
        if !value.is_finite() || value <= 0.0 {
            return Err(ScientificOutputError::Grid {
                message: format!("{name} must be finite and positive, got {value}"),
            });
        }
    }
    let longitude_range = match grid.longitude_convention {
        LongitudeConvention::MinusOneEightyToOneEighty => (-180.0, 180.0),
        LongitudeConvention::ZeroToThreeSixty => (0.0, 360.0),
    };
    if !grid.lon0_deg.is_finite()
        || grid.lon0_deg < longitude_range.0
        || grid.lon0_deg >= longitude_range.1
    {
        return Err(ScientificOutputError::Grid {
            message: format!(
                "lon0_deg {} is outside the declared convention [{}, {})",
                grid.lon0_deg, longitude_range.0, longitude_range.1
            ),
        });
    }
    if !grid.lat0_deg.is_finite() || !(-90.0..90.0).contains(&grid.lat0_deg) {
        return Err(ScientificOutputError::Grid {
            message: format!(
                "lat0_deg must be finite and in [-90, 90), got {}",
                grid.lat0_deg
            ),
        });
    }
    let rows = usize::try_from(grid.ny).unwrap_or(usize::MAX);
    let northern_edge = row_edge_deg(grid.lat0_deg, grid.dlat_deg, rows);
    if northern_edge > 90.0 {
        return Err(ScientificOutputError::Grid {
            message: format!("the northern grid edge {northern_edge} exceeds the pole"),
        });
    }
    let levels = usize::try_from(grid.nz).unwrap_or(usize::MAX);
    if grid.level_upper_bounds_m.len() != levels {
        return Err(ScientificOutputError::Grid {
            message: format!(
                "level_upper_bounds_m has {} entries but nz is {}",
                grid.level_upper_bounds_m.len(),
                grid.nz
            ),
        });
    }
    if grid
        .level_upper_bounds_m
        .first()
        .is_some_and(|first| !first.is_finite() || *first <= 0.0)
    {
        return Err(ScientificOutputError::Grid {
            message: "the lowest output level must have a finite positive upper bound".to_string(),
        });
    }
    if grid
        .level_upper_bounds_m
        .windows(2)
        .any(|pair| !pair[1].is_finite() || pair[1] <= pair[0])
    {
        return Err(ScientificOutputError::Grid {
            message: "level_upper_bounds_m must be finite and strictly increasing".to_string(),
        });
    }
    validate_stored_geometry(grid, levels)
}

fn validate_stored_geometry(
    grid: &OutputGridGeometry,
    levels: usize,
) -> Result<(), ScientificOutputError> {
    let rows = usize::try_from(grid.ny).unwrap_or(usize::MAX);
    if let Some(areas) = &grid.cell_area_m2 {
        if areas.len() != rows {
            return Err(ScientificOutputError::Grid {
                message: format!(
                    "cell_area_m2 has {} entries but ny is {}",
                    areas.len(),
                    grid.ny
                ),
            });
        }
        for (row, stored) in areas.iter().enumerate() {
            let expected = grid.reconstructed_cell_area_m2(row);
            if !stored.is_finite()
                || relative_difference(*stored, expected) > GEOMETRY_RECONSTRUCTION_RELATIVE_BOUND
            {
                return Err(ScientificOutputError::Grid {
                    message: format!(
                        "stored cell_area_m2[{row}] = {stored} disagrees with the \
                         metadata reconstruction {expected}"
                    ),
                });
            }
        }
    }
    if let Some(volumes) = &grid.cell_volume_m3 {
        let expected_len = rows.saturating_mul(levels);
        if volumes.len() != expected_len {
            return Err(ScientificOutputError::Grid {
                message: format!(
                    "cell_volume_m3 has {} entries but ny*nz is {expected_len}",
                    volumes.len()
                ),
            });
        }
        for row in 0..rows {
            for level in 0..levels {
                let stored = volumes[row * levels + level];
                let expected = grid
                    .reconstructed_cell_volume_m3(row, level)
                    .unwrap_or(f64::NAN);
                if !stored.is_finite()
                    || relative_difference(stored, expected)
                        > GEOMETRY_RECONSTRUCTION_RELATIVE_BOUND
                {
                    return Err(ScientificOutputError::Grid {
                        message: format!(
                            "stored cell_volume_m3[{row}][{level}] = {stored} disagrees \
                             with the metadata reconstruction {expected}"
                        ),
                    });
                }
            }
        }
    }
    Ok(())
}

fn validate_species(species: &[OutputSpecies]) -> Result<(), ScientificOutputError> {
    if species.is_empty() {
        return Err(ScientificOutputError::Species {
            species_id: String::new(),
            message: "at least one species is required".to_string(),
        });
    }
    let mut identities = BTreeSet::new();
    let mut slots = BTreeSet::new();
    for entry in species {
        if !is_identity(&entry.species_id) {
            return Err(ScientificOutputError::Species {
                species_id: entry.species_id.clone(),
                message: "must be a non-empty trimmed identity".to_string(),
            });
        }
        if !identities.insert(entry.species_id.to_ascii_lowercase()) {
            return Err(ScientificOutputError::Species {
                species_id: entry.species_id.clone(),
                message: "species identities must be unique".to_string(),
            });
        }
        if usize::from(entry.mass_slot) >= MAX_SPECIES {
            return Err(ScientificOutputError::Species {
                species_id: entry.species_id.clone(),
                message: format!(
                    "mass slot {} is outside the {MAX_SPECIES} particle lanes",
                    entry.mass_slot
                ),
            });
        }
        if !slots.insert(entry.mass_slot) {
            return Err(ScientificOutputError::Species {
                species_id: entry.species_id.clone(),
                message: "mass slots must be unique".to_string(),
            });
        }
        if !entry.decay_constant_per_s.is_finite() || entry.decay_constant_per_s < 0.0 {
            return Err(ScientificOutputError::Species {
                species_id: entry.species_id.clone(),
                message: "decay_constant_per_s must be finite and nonnegative".to_string(),
            });
        }
        if entry.decay_constant_per_s > 0.0 {
            return Err(ScientificOutputError::Species {
                species_id: entry.species_id.clone(),
                message: "radioactive species need the #39 deposited-stock lifetime and \
                          decay projection before their fields can be interpreted"
                    .to_string(),
            });
        }
        if entry.deposited_field_time_reference != DepositedFieldTimeReference::UndecayedV1 {
            return Err(ScientificOutputError::Species {
                species_id: entry.species_id.clone(),
                message: "version 1 stores undecayed deposited mass; the output-reference \
                          projection is owned by #39"
                    .to_string(),
            });
        }
    }
    Ok(())
}

fn validate_windows(fields: &ScientificOutputFields) -> Result<(), ScientificOutputError> {
    let request = &fields.requested_output;
    if fields.windows.is_empty() {
        return Err(ScientificOutputError::Window {
            index: 0,
            message: "at least one output window is required".to_string(),
        });
    }
    let averaging = i64::from(request.averaging_window_s);
    let interval = i64::from(request.interval_s);
    let samples = f64::from(request.averaging_window_s / request.sampling_interval_s);
    for (position, window) in fields.windows.iter().enumerate() {
        let index = u32::try_from(position).unwrap_or(u32::MAX);
        if window.index != index {
            return Err(ScientificOutputError::Window {
                index: window.index,
                message: format!("window index must equal its position {index}"),
            });
        }
        if window.averaging_duration_s() != averaging {
            return Err(ScientificOutputError::Window {
                index,
                message: format!(
                    "window spans {} s but the request declares an averaging window of {averaging} s",
                    window.averaging_duration_s()
                ),
            });
        }
        if window.start_s + window.end_s != 2 * window.center_s {
            return Err(ScientificOutputError::Window {
                index,
                message: "the averaging window must be centered on the output instant".to_string(),
            });
        }
        if relative_difference(window.sample_weight_total, samples) != 0.0 {
            return Err(ScientificOutputError::Window {
                index,
                message: format!(
                    "sample_weight_total {} must equal the half-weighted quadrature total {samples}",
                    window.sample_weight_total
                ),
            });
        }
        if window.deposition_accumulation_start_s >= window.end_s {
            return Err(ScientificOutputError::Window {
                index,
                message: "the deposition interval must end at the window's write instant"
                    .to_string(),
            });
        }
        if position > 0 {
            let previous = &fields.windows[position - 1];
            if window.center_s - previous.center_s != interval {
                return Err(ScientificOutputError::Window {
                    index,
                    message: format!(
                        "consecutive window centers must differ by the output interval {interval} s"
                    ),
                });
            }
            if window.deposition_accumulation_start_s != previous.end_s {
                return Err(ScientificOutputError::Window {
                    index,
                    message: "the deposition interval must start where the previous one ended"
                        .to_string(),
                });
            }
        } else if window.end_s - window.deposition_accumulation_start_s > interval {
            return Err(ScientificOutputError::Window {
                index,
                message: format!(
                    "the first deposition interval cannot exceed the output interval {interval} s"
                ),
            });
        }
    }
    Ok(())
}

fn validate_variables(fields: &ScientificOutputFields) -> Result<(), ScientificOutputError> {
    if fields.variables.is_empty() {
        return Err(ScientificOutputError::Variable {
            name: String::new(),
            message: "at least one produced field is required".to_string(),
        });
    }
    let species: BTreeSet<&str> = fields
        .species
        .iter()
        .map(|entry| entry.species_id.as_str())
        .collect();
    let mut names = BTreeSet::new();
    let mut identities = BTreeSet::new();
    for variable in &fields.variables {
        let name = variable.name.clone();
        if !is_identity(&variable.name) {
            return Err(ScientificOutputError::Variable {
                name,
                message: "must be a non-empty trimmed identity".to_string(),
            });
        }
        if !names.insert(variable.name.as_str()) {
            return Err(ScientificOutputError::Variable {
                name,
                message: "variable names must be unique".to_string(),
            });
        }
        if !species.contains(variable.species_id.as_str()) {
            return Err(ScientificOutputError::Variable {
                name,
                message: format!("unknown species `{}`", variable.species_id),
            });
        }
        if !fields
            .windows
            .iter()
            .any(|window| window.index == variable.window_index)
        {
            return Err(ScientificOutputError::Variable {
                name,
                message: format!("unknown window {}", variable.window_index),
            });
        }
        if !identities.insert((
            variable.quantity,
            variable.species_id.clone(),
            variable.window_index,
        )) {
            return Err(ScientificOutputError::Variable {
                name,
                message: "a quantity may appear once per species and window".to_string(),
            });
        }
        if variable.unit != variable.quantity.unit() {
            return Err(ScientificOutputError::Variable {
                name,
                message: format!(
                    "declared unit {:?} contradicts the unit {:?} of quantity {:?}",
                    variable.unit,
                    variable.quantity.unit(),
                    variable.quantity
                ),
            });
        }
        validate_layout(variable, &fields.grid)?;
    }
    Ok(())
}

/// Check the declared value representation against the stored fields.
///
/// A fixed-point dataset must declare one lane per accumulated unit it stores,
/// and every additive field must be a decoded quantum total inside the declared
/// per-cell bound. A value that is not a quantum multiple cannot have come from
/// the declared accumulator, so the dataset is rejected instead of being read
/// as if the accumulator contract held.
fn validate_representation(fields: &ScientificOutputFields) -> Result<(), ScientificOutputError> {
    let ValueRepresentation::DeviceFixedPointQ64V1(contract) = &fields.representation else {
        return Ok(());
    };
    let reject = |message: String| ScientificOutputError::Representation { message };
    contract
        .validate()
        .map_err(|error| reject(error.to_string()))?;
    for variable in &fields.variables {
        if variable.quantity.accumulation_role() != AccumulationRole::AdditiveQuanta {
            continue;
        }
        let unit = variable.quantity.accumulated_unit();
        let Some(lane) = contract.lane(unit) else {
            return Err(reject(format!(
                "field `{}` is accumulated in {unit:?}, which the contract does not declare",
                variable.name
            )));
        };
        let format = lane.format().map_err(|error| reject(error.to_string()))?;
        let max_value = lane
            .max_value()
            .map_err(|error| reject(error.to_string()))?;
        for (index, value) in variable.values.iter().enumerate() {
            if !format.is_exact_multiple(*value) {
                return Err(reject(format!(
                    "field `{}` value {index} = {value} is not a multiple of the declared quantum {}",
                    variable.name,
                    format.quantum()
                )));
            }
            if *value > max_value {
                return Err(reject(format!(
                    "field `{}` value {index} = {value} exceeds the declared per-cell bound {max_value}",
                    variable.name
                )));
            }
        }
    }
    Ok(())
}

fn validate_layout(
    variable: &OutputVariable,
    grid: &OutputGridGeometry,
) -> Result<(), ScientificOutputError> {
    let mut expected = vec![
        OutputDimension {
            axis: OutputAxis::Longitude,
            length: grid.nx,
        },
        OutputDimension {
            axis: OutputAxis::Latitude,
            length: grid.ny,
        },
    ];
    if variable.quantity.is_vertically_resolved() {
        expected.push(OutputDimension {
            axis: OutputAxis::Height,
            length: grid.nz,
        });
    }
    if variable.dimensions != expected {
        return Err(ScientificOutputError::Variable {
            name: variable.name.clone(),
            message: format!(
                "declared dimensions {:?} contradict the grid layout {expected:?}; \
                 a surface field must not claim output levels and a volume field \
                 must not truncate them",
                variable.dimensions
            ),
        });
    }
    if variable.values.len() != variable.declared_len() {
        return Err(ScientificOutputError::Variable {
            name: variable.name.clone(),
            message: format!(
                "{} values do not fill the declared layout of {} cells",
                variable.values.len(),
                variable.declared_len()
            ),
        });
    }
    if let Some(position) = variable
        .values
        .iter()
        .position(|value| !value.is_finite() || *value < 0.0)
    {
        return Err(ScientificOutputError::Variable {
            name: variable.name.clone(),
            message: format!(
                "value at index {position} is {} but produced fields are finite and nonnegative",
                variable.values[position]
            ),
        });
    }
    Ok(())
}

fn validate_derivations(fields: &ScientificOutputFields) -> Result<(), ScientificOutputError> {
    for variable in &fields.variables {
        let Some(source_quantity) = variable.quantity.derived_from() else {
            continue;
        };
        let Some(source) = fields.variables.iter().find(|candidate| {
            candidate.quantity == source_quantity
                && candidate.species_id == variable.species_id
                && candidate.window_index == variable.window_index
        }) else {
            continue;
        };
        let window = fields
            .windows
            .iter()
            .find(|window| window.index == variable.window_index)
            .ok_or_else(|| ScientificOutputError::Derivation {
                name: variable.name.clone(),
                message: "the derived field references an unknown window".to_string(),
            })?;
        let duration_s = window.averaging_duration_s();
        let rows = usize::try_from(fields.grid.ny).unwrap_or(usize::MAX);
        let levels = usize::try_from(fields.grid.nz).unwrap_or(usize::MAX);
        let columns = usize::try_from(fields.grid.nx).unwrap_or(usize::MAX);
        for column in 0..columns {
            for row in 0..rows {
                let span = if variable.quantity.is_vertically_resolved() {
                    levels
                } else {
                    1
                };
                for level in 0..span {
                    let flat = (column * rows + row) * span + level;
                    let normalization = match variable.quantity.cell_reference() {
                        CellReference::CellVolume => {
                            let volume = fields
                                .grid
                                .reconstructed_cell_volume_m3(row, level)
                                .unwrap_or(f64::NAN);
                            volume * duration_s_as_f64(duration_s)
                        }
                        CellReference::HorizontalArea => {
                            fields.grid.reconstructed_cell_area_m2(row)
                        }
                        CellReference::Cell => 1.0,
                    };
                    let expected = source.values[flat] / normalization;
                    if relative_difference(variable.values[flat], expected)
                        > DERIVATION_RELATIVE_BOUND
                    {
                        return Err(ScientificOutputError::Derivation {
                            name: variable.name.clone(),
                            message: format!(
                                "value {} at flat index {flat} disagrees with {expected} \
                                 derived from `{}`",
                                variable.values[flat], source.name
                            ),
                        });
                    }
                }
            }
        }
    }
    Ok(())
}

#[allow(clippy::cast_precision_loss)] // Window durations are far below 2^53 s.
fn duration_s_as_f64(duration_s: i64) -> f64 {
    duration_s as f64
}

fn validate_mass_balance(fields: &ScientificOutputFields) -> Result<(), ScientificOutputError> {
    let mut seen = BTreeMap::new();
    for entry in &fields.mass_balance {
        if !fields
            .windows
            .iter()
            .any(|window| window.index == entry.window_index)
        {
            return Err(ScientificOutputError::MassBalance {
                index: entry.window_index,
                species_id: entry.species_id.clone(),
                message: "unknown window".to_string(),
            });
        }
        if !fields
            .species
            .iter()
            .any(|species| species.species_id == entry.species_id)
        {
            return Err(ScientificOutputError::MassBalance {
                index: entry.window_index,
                species_id: entry.species_id.clone(),
                message: "unknown species".to_string(),
            });
        }
        if seen
            .insert((entry.window_index, entry.species_id.clone()), entry)
            .is_some()
        {
            return Err(ScientificOutputError::MassBalance {
                index: entry.window_index,
                species_id: entry.species_id.clone(),
                message: "duplicate reconciliation entry".to_string(),
            });
        }
        if !entry.relative_tolerance.is_finite()
            || entry.relative_tolerance <= 0.0
            || entry.relative_tolerance > MASS_BALANCE_RELATIVE_CEILING
        {
            return Err(ScientificOutputError::MassBalance {
                index: entry.window_index,
                species_id: entry.species_id.clone(),
                message: format!(
                    "relative_tolerance must be in (0, {MASS_BALANCE_RELATIVE_CEILING}]"
                ),
            });
        }
        for (name, value) in [
            (
                "ledger_airborne_window_mean_kg",
                entry.ledger_airborne_window_mean_kg,
            ),
            ("ledger_wet_deposited_kg", entry.ledger_wet_deposited_kg),
            ("ledger_dry_deposited_kg", entry.ledger_dry_deposited_kg),
        ] {
            if !value.is_finite() || value < 0.0 {
                return Err(ScientificOutputError::MassBalance {
                    index: entry.window_index,
                    species_id: entry.species_id.clone(),
                    message: format!("{name} must be finite and nonnegative"),
                });
            }
        }
        reconcile_window_species(fields, entry)?;
    }
    for window in &fields.windows {
        for species in &fields.species {
            if !seen.contains_key(&(window.index, species.species_id.clone())) {
                return Err(ScientificOutputError::MassBalance {
                    index: window.index,
                    species_id: species.species_id.clone(),
                    message: "every window and species needs a ledger reconciliation".to_string(),
                });
            }
        }
    }
    Ok(())
}

fn reconcile_window_species(
    fields: &ScientificOutputFields,
    entry: &WindowMassBalance,
) -> Result<(), ScientificOutputError> {
    let window = fields
        .windows
        .iter()
        .find(|window| window.index == entry.window_index)
        .ok_or_else(|| ScientificOutputError::MassBalance {
            index: entry.window_index,
            species_id: entry.species_id.clone(),
            message: "unknown window".to_string(),
        })?;
    let find = |quantity: ProducedQuantity| {
        fields.variables.iter().find(|variable| {
            variable.quantity == quantity
                && variable.species_id == entry.species_id
                && variable.window_index == entry.window_index
        })
    };
    let duration_s = duration_s_as_f64(window.averaging_duration_s());
    let checks = [
        (
            "airborne window mean",
            find(ProducedQuantity::AirborneMassResidenceTime)
                .map(|variable| variable.total() / duration_s),
            entry.ledger_airborne_window_mean_kg,
        ),
        (
            "wet deposition",
            find(ProducedQuantity::WetDepositionMass).map(OutputVariable::total),
            entry.ledger_wet_deposited_kg,
        ),
        (
            "dry deposition",
            find(ProducedQuantity::DryDepositionMass).map(OutputVariable::total),
            entry.ledger_dry_deposited_kg,
        ),
    ];
    for (label, gridded, ledger) in checks {
        let Some(gridded) = gridded else {
            continue;
        };
        match entry.domain_coverage {
            DomainCoverage::Complete => {
                if relative_difference(gridded, ledger) > entry.relative_tolerance {
                    return Err(ScientificOutputError::MassBalance {
                        index: entry.window_index,
                        species_id: entry.species_id.clone(),
                        message: format!(
                            "gridded {label} {gridded} kg does not close against the ledger \
                             value {ledger} kg within {}",
                            entry.relative_tolerance
                        ),
                    });
                }
            }
            DomainCoverage::Partial => {
                let allowance = ledger * (1.0 + entry.relative_tolerance);
                if gridded > allowance {
                    return Err(ScientificOutputError::MassBalance {
                        index: entry.window_index,
                        species_id: entry.species_id.clone(),
                        message: format!(
                            "gridded {label} {gridded} kg exceeds the ledger value {ledger} kg; \
                             partial coverage can only lose mass from the output domain"
                        ),
                    });
                }
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::output::test_support::{minimal_fields, one_cell_fields};

    #[test]
    fn test_output_schema_quantities_fix_unit_reference_and_window_semantics() {
        assert_eq!(
            ProducedQuantity::AirborneMassConcentration.unit(),
            PhysicalUnit::KilogramPerCubicMeter
        );
        assert_eq!(
            ProducedQuantity::AirborneMassConcentration.window_semantics(),
            WindowSemantics::AveragingWindowMean
        );
        assert_eq!(
            ProducedQuantity::AirborneMassInstant.window_semantics(),
            WindowSemantics::InstantaneousAtWindowEnd
        );
        assert_eq!(
            ProducedQuantity::WetDepositionMass.removal_path(),
            Some(RemovalPath::Wet)
        );
        assert_eq!(
            ProducedQuantity::DryDepositionAreaDensity.removal_path(),
            Some(RemovalPath::Dry)
        );
        assert!(!ProducedQuantity::WetDepositionMass.is_vertically_resolved());
        assert!(ProducedQuantity::AirborneMassResidenceTime.is_vertically_resolved());
    }

    #[test]
    fn test_output_schema_rejects_unit_that_contradicts_the_quantity() {
        let mut fields = minimal_fields();
        fields.variables[0].unit = PhysicalUnit::Kilogram;
        let error = ScientificOutputDataset::new(fields).expect_err("unit mismatch");
        assert!(
            error.to_string().contains("contradicts the unit"),
            "unexpected: {error}"
        );
    }

    #[test]
    fn test_output_schema_rejects_cpu_replacement_production_path() {
        let mut fields = minimal_fields();
        fields.provenance.calculation_path = GpuCalculationPath::CpuReplacement;
        let error = ScientificOutputDataset::new(fields).expect_err("cpu replacement");
        assert!(
            error.to_string().contains("requires device execution"),
            "unexpected: {error}"
        );
    }

    #[test]
    fn test_output_schema_rejects_truncated_vertical_layout() {
        let mut fields = minimal_fields();
        fields.variables[0].dimensions.pop();
        fields.variables[0].values.truncate(1);
        let error = ScientificOutputDataset::new(fields).expect_err("truncated levels");
        assert!(
            error.to_string().contains("contradict the grid layout"),
            "unexpected: {error}"
        );
    }

    #[test]
    fn test_output_schema_rejects_missing_ledger_reconciliation() {
        let mut fields = minimal_fields();
        fields.mass_balance.clear();
        let error = ScientificOutputDataset::new(fields).expect_err("missing balance");
        assert!(
            error.to_string().contains("needs a ledger reconciliation"),
            "unexpected: {error}"
        );
    }

    #[test]
    fn test_output_schema_one_cell_dataset_validates() {
        let dataset = ScientificOutputDataset::new(one_cell_fields()).expect("valid dataset");
        assert_eq!(dataset.windows.len(), 1);
        assert!(dataset
            .variable(ProducedQuantity::AirborneMassConcentration, "tracer", 0)
            .is_some());
    }
}
