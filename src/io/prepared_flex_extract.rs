//! Decoder for one prepared `flex_extract` analysis of a declared regional grid (#540).
//!
//! The file class is the `complete.grib` that `scripts/scale/prepare_m1_scale.py` assembles
//! from output of the pinned original routines:
//!
//! 1. the GRIB2 output `fort.15` of `calc_etadot`: T, U, V, q and the interface motion on all
//!    hybrid levels, and the surface pressure;
//! 2. the two GRIB1 rain members of `deacc_fluxes`;
//! 3. only if the caller declares it, the four GRIB1 surface fluxes of `deacc_fluxes` (#624);
//! 4. the five GRIB1 surface fields of the same ERA5 analysis.
//!
//! The FLEXPART 11.2 reader of this file is `readwind_ecmwf` (`windfields_mod.f90:1784-2463`).
//! It converts every value to binary32, reverses the latitude rows, stores the levels from
//! bottom to top, reads parameter 77 as the pressure velocity on the lower interface of its
//! level and sets the top interface to zero. This decoder differs in these points:
//!
//! - Levels stay in source order, top to bottom. The canonical coordinate declares that order.
//! - The original divides the geopotential by `ga` in binary32. Here the binary64 quotient is
//!   rounded once, as in the accepted `member.f32` bundles. #466 measured the difference.
//! - The original skips unknown records. Here they are an error.
//! - The original accepts a missing cell, a value that is not a number and a specific humidity
//!   above one. Here they are an error.
//!
//! Both set negative specific humidity to zero, whatever its size (`windfields_mod.f90:2080-2081`).
//! ERA5 has such values. The original does it without a message, this decoder lists the cells in
//! the provenance (#812, investigation in #614).
//!
//! Parameter 77 keeps its GRIB unit `s**-1` in this file although the pinned configuration
//! (`META=1`, `MDPDETA=1`) wrote Pa/s. The header cannot show this. Therefore the caller
//! declares the preprocessor and the file hash, and the decoder accepts only the qualified one.
//!
//! # Surface fluxes
//!
//! `deacc_fluxes` divides the hourly accumulations by 3600 s and `dapoly` (`disaggregation.py:62-103`)
//! makes a value at the analysis time from the four hourly means around it. The headers still
//! say `accum`, J/m² and N s/m². By the rule of #120 such an interior value is `Instantaneous`.
//! The caller declares it with [`SurfaceFluxes::PointValues`], because no header shows it.
//!
//! The original (`windfields_mod.f90:2175-2213`, `2371-2410`) and this decoder:
//!
//! - The original keeps the heat flux positive downward. The canonical field is positive upward,
//!   so the sign changes here.
//! - Both set negative solar radiation to zero. `dapoly` undershoots at sunrise and sunset.
//! - The original treats a heat flux, or both stress components, of zero everywhere as absent and
//!   estimates them from profiles. Here that is an error.
//! - Where both stress components are zero, the original takes the mean of the neighbours.
//!   **This decoder does not.** It counts these cells in the provenance. The PBL derivation for
//!   each analysis owns the fill (#649, `docs/research/zero-surface-stress-649.md`).

use super::eccodes_access;
use crate::content_digest::sha256_hex;
use crate::meteorology::vertical::{
    NativeVerticalMotion, NativeVerticalMotionKind, NativeVerticalMotionProvenance,
    NativeVerticalMotionSign, NativeVerticalMotionUnit,
};
use crate::meteorology::{
    Axis, Calendar, ContractError, Field, FieldId, FieldTime, HorizontalGrid, HorizontalStaggering,
    Requirements, SchemaIdentity, Snapshot, StorageOrder, TemporalKind, VerticalCoordinate,
    VerticalCoordinateKind, VerticalOrdering, VerticalReference, VerticalStaggering, FIELD_SPECS,
};
use crate::release::ReleaseTime;
use eccodes::{CodesFile, FallibleIterator, KeyRead, ProductKind, RefMessage};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::c_long;
use std::path::Path;
use thiserror::Error;

/// Version of the mapping from records to canonical data. Change it with every change of values.
///
/// v1 rejected negative specific humidity. Every file that it accepted has the same values in v3.
pub const DECODER_ID: &str = "flexpart-gpu.prepared-flex-extract-decoder.v3";
/// Version of the mapping with surface fluxes. It follows v2 in the same way.
pub const FLUX_DECODER_ID: &str = "flexpart-gpu.prepared-flex-extract-decoder.v4";
/// Largest number of changed humidity cells that the provenance lists. The count has no limit.
pub const MAX_LISTED_HUMIDITY_CELLS: usize = 64;
/// The `flex_extract` revision of `reference/flex-extract.json`.
pub const FLEX_EXTRACT_COMMIT: &str = "e0005c99ac81d12faa45a8ff799debbd592b0dc0";
/// The `calc_etadot` executable qualified in `resolute-eccodes-2.34.1` (#359).
pub const CALC_ETADOT_SHA256: &str =
    "5fc45a08bd2ef3bdce939efb3d1b5afc739f7283fd2e7b04f8128f3299f0435e";

/// Reference surface pressure of the hybrid level values \[Pa\]. Metadata only.
const REFERENCE_SURFACE_PRESSURE_PA: f32 = 101_325.0;
/// Gravity that converts geopotential to orography \[m/s²\] (`par_mod.f90:61`, `ga`).
const GRAVITY_M_S2: f64 = 9.81;
/// GRIB1 codes angles in millidegrees, GRIB2 in microdegrees.
const MILLIDEGREES_PER_DEGREE: f64 = 1000.0;
const MICRODEGREES_PER_MILLIDEGREE: i64 = 1000;
const FULL_CIRCLE_MILLIDEGREES: i64 = 360_000;
const SECONDS_PER_HOUR: i64 = 3600;

/// Failures at the boundary of a prepared analysis. No snapshot exists after any of them.
#[derive(Debug, Error)]
pub enum PreparedAnalysisError {
    #[error("unusable declaration: {0}")]
    Declaration(&'static str),
    #[error("cannot read the prepared analysis: {0}")]
    Io(#[from] std::io::Error),
    #[error("file SHA-256 is {actual}, declared {expected}")]
    SourceIdentity { expected: String, actual: String },
    #[error("invalid or truncated GRIB message at byte {0}")]
    Frame(usize),
    #[error("ecCodes could not decode the file: {0}")]
    Codec(#[from] eccodes::errors::CodesError),
    #[error("message {message}: {key} is {actual}, expected {expected}")]
    Key {
        message: usize,
        key: &'static str,
        expected: String,
        actual: String,
    },
    #[error("message {message}: record with parameter {parameter}, level {level} is unknown")]
    UnknownRecord {
        message: usize,
        parameter: i64,
        level: i64,
    },
    #[error("message {message}: duplicate record with parameter {parameter}, level {level}")]
    DuplicateRecord {
        message: usize,
        parameter: i64,
        level: i64,
    },
    #[error("message {message}: model, rain, flux and surface records are not in this order")]
    RecordOrder { message: usize },
    #[error("missing record with parameter {parameter}, level {level}")]
    MissingRecord { parameter: i64, level: i64 },
    #[error("message {message}: value of source cell {cell} is not a finite binary32 number")]
    Value { message: usize, cell: usize },
    #[error("parameter {0} is zero everywhere, which FLEXPART reads as an absent flux")]
    AbsentFlux(i64),
    #[error("invalid canonical meteorology: {0}")]
    Canonical(#[from] ContractError),
}

/// The preprocessor that wrote the file, as its preparation receipt records it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Preprocessor {
    pub flex_extract_commit: String,
    pub calc_etadot_sha256: String,
}

/// Surface fluxes of a file, as its producer declares them. The headers cannot show their meaning.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SurfaceFluxes {
    /// The file has no flux records. It is complete for transport, but not for PBL diagnosis.
    Absent,
    /// Provider sign, W/m² and N/m², at the analysis time, from `dapoly` with all four hourly
    /// means around it. The edge values of `deacc_fluxes` are means and must not be declared so.
    PointValues,
}

/// What the caller knows about one file. The decoder checks all of it and infers nothing.
#[derive(Debug, Clone, PartialEq)]
pub struct PreparedAnalysis {
    /// Hash of the complete file, from the preparation receipt.
    pub sha256: String,
    pub preprocessor: Preprocessor,
    pub valid_time_epoch_seconds: i64,
    /// Non-periodic grid whose angles are whole millidegrees, the resolution of GRIB1.
    pub grid: HorizontalGrid,
    /// Hybrid A \[Pa\] of all interfaces, top to bottom. One more than the model levels.
    pub hybrid_a_interface_pa: Vec<f64>,
    /// Hybrid B of the same interfaces.
    pub hybrid_b_interface: Vec<f64>,
    pub surface_fluxes: SurfaceFluxes,
}

impl PreparedAnalysis {
    /// Check the declaration alone, without its file. The decoder applies the same rules again.
    ///
    /// # Errors
    /// Rejects a preprocessor, a grid or a hybrid table that the decoder does not support.
    pub fn check(&self) -> Result<(), PreparedAnalysisError> {
        Expected::new(self).map(|_| ())
    }
}

/// Canonical data of one analysis with their lineage.
#[derive(Debug, Clone, PartialEq)]
pub struct DecodedAnalysis {
    /// Six surface fields, T, q, U and V. Then the four surface fluxes, if the file has them.
    pub snapshot: Snapshot,
    /// Pressure velocity on all interfaces, zero at the model top.
    pub interface_motion: NativeVerticalMotion,
    pub provenance: PreparedAnalysisProvenance,
}

/// Machine-readable lineage of a decoded analysis.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct PreparedAnalysisProvenance {
    pub decoder_id: &'static str,
    pub crate_version: &'static str,
    pub eccodes_api_version: c_long,
    pub schema: SchemaIdentity,
    pub file_sha256: String,
    pub file_bytes: usize,
    /// Hash of the leading GRIB2 messages, which are the complete `calc_etadot` output.
    pub fort15_sha256: String,
    pub preprocessor: Preprocessor,
    /// Every record of the file, also those without a canonical target.
    pub records: Vec<RecordSource>,
    pub negative_humidity: NegativeHumidityProvenance,
    /// Only for files with surface fluxes, so the record of all others stays as it was.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub surface_fluxes: Option<SurfaceFluxProvenance>,
}

/// Negative specific humidity of the file, which became zero as in the original reader.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct NegativeHumidityProvenance {
    pub zeroed_cells: usize,
    /// Smallest value of the file in these cells \[kg/kg\]. Absent if no cell changed.
    pub smallest_source_value: Option<f32>,
    /// The first [`MAX_LISTED_HUMIDITY_CELLS`] of them, by level, row and column.
    pub listed_cells: Vec<NegativeHumidityCell>,
}

/// One cell whose negative specific humidity became zero.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct NegativeHumidityCell {
    /// Model level of the GRIB header, 1 at the top.
    pub level: usize,
    /// Column from the western edge.
    pub x: usize,
    /// Row from the southern edge.
    pub y: usize,
    /// Specific humidity of the file in binary32 \[kg/kg\].
    pub source_value: f32,
}

/// What the headers do not tell about the decoded surface fluxes.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct SurfaceFluxProvenance {
    pub declared: SurfaceFluxes,
    /// Hourly means that `dapoly` combined: their period around the analysis time \[s\].
    pub support_start_offset_seconds: i64,
    pub support_end_offset_seconds: i64,
    /// The provider heat flux is positive downward, the canonical one upward.
    pub sensible_heat_flux_negated: bool,
    /// Cells whose negative solar radiation became zero, as in the original reader.
    pub clipped_solar_radiation_cells: usize,
    /// Cells with zero in both stress components. The original fills them, this decoder does not.
    pub unfilled_zero_stress_cells: usize,
}

/// Blocks of the file in their required order.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum RecordBlock {
    CalcEtadot,
    Rain,
    SurfaceFluxes,
    Surface,
}

/// Canonical destination of a source parameter.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum RecordTarget {
    Field(FieldId),
    InterfaceMotion,
    /// Verified and listed, but no canonical field of this decoder takes it.
    NotDecoded,
}

/// One source parameter of the file class.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct RecordSource {
    pub parameter: i64,
    pub grib_edition: i64,
    pub grib_unit: &'static str,
    pub type_of_level: &'static str,
    pub first_level: i64,
    pub last_level: i64,
    pub block: RecordBlock,
    pub target: RecordTarget,
}

impl RecordSource {
    const fn surface(parameter: i64, grib_unit: &'static str, target: FieldId) -> Self {
        Self {
            parameter,
            grib_edition: 1,
            grib_unit,
            type_of_level: "surface",
            first_level: 0,
            last_level: 0,
            block: RecordBlock::Surface,
            target: RecordTarget::Field(target),
        }
    }

    const fn rain(parameter: i64) -> Self {
        Self {
            block: RecordBlock::Rain,
            target: RecordTarget::NotDecoded,
            ..Self::surface(parameter, "m", FieldId::Orography)
        }
    }

    const fn flux(parameter: i64, grib_unit: &'static str, target: FieldId) -> Self {
        Self {
            block: RecordBlock::SurfaceFluxes,
            ..Self::surface(parameter, grib_unit, target)
        }
    }

    const fn hybrid(
        parameter: i64,
        grib_unit: &'static str,
        levels: i64,
        target: RecordTarget,
    ) -> Self {
        Self {
            parameter,
            grib_edition: 2,
            grib_unit,
            type_of_level: "hybrid",
            first_level: 1,
            last_level: levels,
            block: RecordBlock::CalcEtadot,
            target,
        }
    }
}

const SPECIFIC_HUMIDITY: i64 = 133;
const SENSIBLE_HEAT_FLUX: i64 = 146;
const SOLAR_RADIATION: i64 = 176;
const STRESS_EASTWARD: i64 = 180;
const STRESS_NORTHWARD: i64 = 181;

/// The surface fluxes in canonical field order. The units are those of the headers, which
/// `deacc_fluxes` does not change. The values are in W/m² and N/m².
fn flux_inventory() -> [RecordSource; 4] {
    [
        RecordSource::flux(SENSIBLE_HEAT_FLUX, "J m**-2", FieldId::SensibleHeatFlux),
        RecordSource::flux(SOLAR_RADIATION, "J m**-2", FieldId::SurfaceSolarRadiation),
        RecordSource::flux(STRESS_EASTWARD, "N m**-2 s", FieldId::SurfaceStressEastward),
        RecordSource::flux(
            STRESS_NORTHWARD,
            "N m**-2 s",
            FieldId::SurfaceStressNorthward,
        ),
    ]
}

/// The complete record inventory for `levels` model levels, in canonical field order.
fn inventory(levels: i64, fluxes: SurfaceFluxes) -> Vec<RecordSource> {
    use RecordTarget::{Field, InterfaceMotion};
    let mut records = vec![
        RecordSource {
            type_of_level: "surface",
            ..RecordSource::hybrid(134, "Pa", 1, Field(FieldId::SurfacePressure))
        },
        RecordSource::surface(129, "m**2 s**-2", FieldId::Orography),
        RecordSource::surface(167, "K", FieldId::Temperature2m),
        RecordSource::surface(168, "K", FieldId::Dewpoint2m),
        RecordSource::surface(165, "m s**-1", FieldId::WindU10m),
        RecordSource::surface(166, "m s**-1", FieldId::WindV10m),
        RecordSource::hybrid(130, "K", levels, Field(FieldId::Temperature)),
        RecordSource::hybrid(
            SPECIFIC_HUMIDITY,
            "kg kg**-1",
            levels,
            Field(FieldId::SpecificHumidity),
        ),
        RecordSource::hybrid(131, "m s**-1", levels, Field(FieldId::WindU)),
        RecordSource::hybrid(132, "m s**-1", levels, Field(FieldId::WindV)),
        RecordSource::hybrid(77, "s**-1", levels, InterfaceMotion),
        RecordSource::rain(142),
        RecordSource::rain(143),
    ];
    if fluxes == SurfaceFluxes::PointValues {
        records.extend(flux_inventory());
    }
    records
}

/// Set negative specific humidity to zero, as `readwind_ecmwf` does before any other use.
///
/// Ported from `windfields_mod.f90:2080-2081`. The original has no limit for the size, so there is
/// none here. Negative zero is not negative and keeps its bits. Values that are not finite never
/// get here, and a value above one stays for the canonical check to reject.
fn zero_negative_humidity(values: &mut [f32], grid: &CodedGrid) -> NegativeHumidityProvenance {
    let mut provenance = NegativeHumidityProvenance::default();
    let mut smallest = 0.0_f32;
    for (index, value) in values.iter_mut().enumerate() {
        if *value < 0.0 {
            if provenance.zeroed_cells < MAX_LISTED_HUMIDITY_CELLS {
                provenance.listed_cells.push(NegativeHumidityCell {
                    level: index / grid.cells() + 1,
                    x: index % grid.nx,
                    y: index % grid.cells() / grid.nx,
                    source_value: *value,
                });
            }
            provenance.zeroed_cells += 1;
            smallest = smallest.min(*value);
            *value = 0.0;
        }
    }
    provenance.smallest_source_value = (provenance.zeroed_cells > 0).then_some(smallest);
    provenance
}

/// Change prepared fluxes from the convention of the provider to the canonical one.
fn canonical_fluxes(volumes: &mut Volumes) -> Result<SurfaceFluxProvenance, PreparedAnalysisError> {
    let missing = |parameter| PreparedAnalysisError::MissingRecord {
        parameter,
        level: 0,
    };
    let is_zero = |value: &f32| *value == 0.0;
    let heat = volumes
        .get_mut(&SENSIBLE_HEAT_FLUX)
        .ok_or(missing(SENSIBLE_HEAT_FLUX))?;
    if heat.iter().all(is_zero) {
        return Err(PreparedAnalysisError::AbsentFlux(SENSIBLE_HEAT_FLUX));
    }
    for value in heat {
        *value = 0.0 - *value; // No negative zero.
    }
    let solar = volumes
        .get_mut(&SOLAR_RADIATION)
        .ok_or(missing(SOLAR_RADIATION))?;
    let mut clipped_solar_radiation_cells = 0;
    for value in solar.iter_mut().filter(|value| **value < 0.0) {
        *value = 0.0;
        clipped_solar_radiation_cells += 1;
    }
    let stress = |parameter| volumes.get(&parameter).ok_or(missing(parameter));
    let (eastward, northward) = (stress(STRESS_EASTWARD)?, stress(STRESS_NORTHWARD)?);
    let unfilled_zero_stress_cells = eastward
        .iter()
        .zip(northward)
        .filter(|(eastward, northward)| is_zero(eastward) && is_zero(northward))
        .count();
    if unfilled_zero_stress_cells == eastward.len() {
        return Err(PreparedAnalysisError::AbsentFlux(STRESS_EASTWARD));
    }
    Ok(SurfaceFluxProvenance {
        declared: SurfaceFluxes::PointValues,
        support_start_offset_seconds: -2 * SECONDS_PER_HOUR,
        support_end_offset_seconds: 2 * SECONDS_PER_HOUR,
        sensible_heat_flux_negated: true,
        clipped_solar_radiation_cells,
        unfilled_zero_stress_cells,
    })
}

/// Decode one prepared analysis.
///
/// # Errors
/// Returns a typed error if the file differs from the declaration or from the file class, or if the
/// canonical contract rejects its values.
pub fn decode_prepared_analysis(
    path: &Path,
    analysis: &PreparedAnalysis,
) -> Result<DecodedAnalysis, PreparedAnalysisError> {
    let decoded = decode_unvalidated_analysis(path, analysis)?;
    decoded
        .snapshot
        .validate(&Requirements::real_data_native_levels())?;
    Ok(decoded)
}

/// [`decode_prepared_analysis`] without its last step, the canonical contract.
///
/// Only for a report on a rejected analysis (#813). The snapshot is no input of a computation.
///
/// # Errors
/// Returns a typed error if the file differs from the declaration or from the file class.
pub(crate) fn decode_unvalidated_analysis(
    path: &Path,
    analysis: &PreparedAnalysis,
) -> Result<DecodedAnalysis, PreparedAnalysisError> {
    let expected = Expected::new(analysis)?;
    let bytes = std::fs::read(path)?;
    let actual = sha256_hex(&bytes);
    if actual != analysis.sha256 {
        return Err(PreparedAnalysisError::SourceIdentity {
            expected: analysis.sha256.clone(),
            actual,
        });
    }
    let frames = frames(&bytes)?;
    let model_bytes = frames.iter().take_while(|frame| frame.edition == 2).last();
    let mut provenance = PreparedAnalysisProvenance {
        decoder_id: match analysis.surface_fluxes {
            SurfaceFluxes::Absent => DECODER_ID,
            SurfaceFluxes::PointValues => FLUX_DECODER_ID,
        },
        crate_version: env!("CARGO_PKG_VERSION"),
        // SAFETY: the function takes no arguments and returns the library version by value.
        eccodes_api_version: unsafe { eccodes_sys::codes_get_api_version() },
        schema: SchemaIdentity::v1(),
        file_sha256: actual,
        file_bytes: bytes.len(),
        fort15_sha256: sha256_hex(&bytes[..model_bytes.map_or(0, |frame| frame.end)]),
        preprocessor: analysis.preprocessor.clone(),
        records: expected.records.clone(),
        negative_humidity: NegativeHumidityProvenance::default(),
        surface_fluxes: None,
    };
    let mut volumes = expected.decode(bytes, frames.len())?;
    let humidity =
        volumes
            .get_mut(&SPECIFIC_HUMIDITY)
            .ok_or(PreparedAnalysisError::MissingRecord {
                parameter: SPECIFIC_HUMIDITY,
                level: 1,
            })?;
    provenance.negative_humidity = zero_negative_humidity(humidity, &expected.grid);
    if analysis.surface_fluxes == SurfaceFluxes::PointValues {
        provenance.surface_fluxes = Some(canonical_fluxes(&mut volumes)?);
    }
    expected.assemble(analysis, volumes, provenance)
}

/// One complete GRIB message in the file.
struct Frame {
    end: usize,
    edition: u8,
}

/// Split the file without gaps, so that ecCodes cannot skip damaged or foreign bytes.
fn frames(bytes: &[u8]) -> Result<Vec<Frame>, PreparedAnalysisError> {
    let mut frames = Vec::new();
    let mut start = 0;
    while start < bytes.len() {
        let end = frame_length(&bytes[start..]).ok_or(PreparedAnalysisError::Frame(start))? + start;
        frames.push(Frame {
            end,
            edition: bytes[start + 7],
        });
        start = end;
    }
    Ok(frames)
}

/// Length of the message at the start of `bytes`, if it is complete and holds one field.
fn frame_length(bytes: &[u8]) -> Option<usize> {
    const TRAILER: &[u8] = b"7777";
    if !bytes.starts_with(b"GRIB") {
        return None;
    }
    let length = match bytes.get(7)? {
        1 => {
            // A set high bit marks the ECMWF extension for large GRIB1 messages.
            let length = u32::from_be_bytes([0, bytes[4], bytes[5], bytes[6]]);
            usize::try_from(length).ok().filter(|_| bytes[4] < 0x80)?
        }
        2 => usize::try_from(u64::from_be_bytes(bytes.get(8..16)?.try_into().ok()?)).ok()?,
        _ => return None,
    };
    let message = bytes.get(..length)?;
    if !message.ends_with(TRAILER) || (bytes[7] == 2 && grib2_field_count(message)? != 1) {
        return None;
    }
    Some(length)
}

/// Fields of a GRIB2 message. ecCodes returns only the first one without a warning.
fn grib2_field_count(message: &[u8]) -> Option<usize> {
    const INDICATOR_BYTES: usize = 16;
    const DATA_SECTION: u8 = 7;
    let trailer = message.len().checked_sub(4)?;
    let (mut offset, mut fields) = (INDICATOR_BYTES, 0);
    while offset < trailer {
        let header = message.get(offset..offset + 5)?;
        fields += usize::from(header[4] == DATA_SECTION);
        let length = u32::from_be_bytes(header[..4].try_into().ok()?);
        offset += usize::try_from(length).ok().filter(|length| *length >= 5)?;
    }
    (offset == trailer).then_some(fields)
}

/// The declared grid in the integer units of the GRIB headers. No comparison needs a tolerance.
struct CodedGrid {
    nx: usize,
    ny: usize,
    west: i64,
    east: i64,
    south: i64,
    north: i64,
    dx: i64,
    dy: i64,
}

impl CodedGrid {
    fn new(grid: &HorizontalGrid) -> Result<Self, PreparedAnalysisError> {
        let error = PreparedAnalysisError::Declaration;
        if grid.nx < 2 || grid.ny < 2 || grid.is_periodic_x() {
            return Err(error("the grid must be regional with at least two rows"));
        }
        let coded =
            |degrees| millidegrees(degrees).ok_or(error("grid angles must be whole millidegrees"));
        let (west, south) = (coded(grid.xlon0_deg)?, coded(grid.ylat0_deg)?);
        let (dx, dy) = (coded(grid.dx_deg)?, coded(grid.dy_deg)?);
        let last = |origin: i64, step: i64, count: usize| {
            i64::try_from(count - 1)
                .ok()
                .and_then(|steps| steps.checked_mul(step))
                .and_then(|extent| extent.checked_add(origin))
                .ok_or(error("the grid extent is not representable"))
        };
        Ok(Self {
            nx: grid.nx,
            ny: grid.ny,
            west,
            east: last(west, dx, grid.nx)?,
            south,
            north: last(south, dy, grid.ny)?,
            dx,
            dy,
        })
    }

    fn cells(&self) -> usize {
        self.nx * self.ny
    }
}

// The round trip checks both casts. Only an exact match is usable, so nothing is approximated.
#[allow(
    clippy::cast_possible_truncation,
    clippy::cast_precision_loss,
    clippy::float_cmp
)]
fn millidegrees(degrees: f64) -> Option<i64> {
    let coded = (degrees * MILLIDEGREES_PER_DEGREE).round() as i64;
    let exact = coded as f64 / MILLIDEGREES_PER_DEGREE == degrees;
    (exact && coded.abs() <= FULL_CIRCLE_MILLIDEGREES).then_some(coded)
}

/// Decoded binary32 values per parameter, x-fastest, south to north, first level first.
type Volumes = BTreeMap<i64, Vec<f32>>;

/// Everything that the records of one file must agree with.
struct Expected {
    grid: CodedGrid,
    epoch: i64,
    hybrid: Vec<f64>,
    records: Vec<RecordSource>,
}

impl Expected {
    fn new(analysis: &PreparedAnalysis) -> Result<Self, PreparedAnalysisError> {
        let error = |text| Err(PreparedAnalysisError::Declaration(text));
        if analysis.preprocessor.flex_extract_commit != FLEX_EXTRACT_COMMIT
            || analysis.preprocessor.calc_etadot_sha256 != CALC_ETADOT_SHA256
        {
            return error("the preprocessor is not the qualified one");
        }
        let (a, b) = (
            &analysis.hybrid_a_interface_pa,
            &analysis.hybrid_b_interface,
        );
        if a.len() != b.len() || a.len() < 2 {
            return error("hybrid A and B need the same number of interfaces, at least two");
        }
        let Ok(levels) = i64::try_from(a.len() - 1) else {
            return error("too many model levels");
        };
        Ok(Self {
            grid: CodedGrid::new(&analysis.grid)?,
            epoch: analysis.valid_time_epoch_seconds,
            hybrid: [a.as_slice(), b.as_slice()].concat(),
            records: inventory(levels, analysis.surface_fluxes),
        })
    }

    fn decode(&self, bytes: Vec<u8>, frames: usize) -> Result<Volumes, PreparedAnalysisError> {
        let _access = eccodes_access::serialize();
        let mut file = CodesFile::new_from_memory(bytes, ProductKind::GRIB)?;
        let mut messages = file.ref_message_iter();
        let mut volumes = Volumes::new();
        let mut seen = BTreeSet::new();
        let mut block = RecordBlock::CalcEtadot;
        let mut ordinal = 0;
        while let Some(message) = messages.next()? {
            ordinal += 1;
            let header = Header {
                message: &message,
                ordinal,
            };
            let (record, level) = self.identify(&header)?;
            if !seen.insert((record.parameter, level)) {
                return Err(PreparedAnalysisError::DuplicateRecord {
                    message: ordinal,
                    parameter: record.parameter,
                    level,
                });
            }
            if record.block < block {
                return Err(PreparedAnalysisError::RecordOrder { message: ordinal });
            }
            block = record.block;
            self.check_header(&header, record)?;
            self.store(&header, record, level, &mut volumes)?;
        }
        header_check(ordinal, "message count", &ordinal, &frames)?;
        for record in &self.records {
            for level in record.first_level..=record.last_level {
                if !seen.contains(&(record.parameter, level)) {
                    return Err(PreparedAnalysisError::MissingRecord {
                        parameter: record.parameter,
                        level,
                    });
                }
            }
        }
        Ok(volumes)
    }

    fn identify(&self, header: &Header) -> Result<(&RecordSource, i64), PreparedAnalysisError> {
        let (parameter, level) = (header.long("paramId")?, header.long("level")?);
        self.records
            .iter()
            .find(|record| {
                record.parameter == parameter
                    && (record.first_level..=record.last_level).contains(&level)
            })
            .map(|record| (record, level))
            .ok_or(PreparedAnalysisError::UnknownRecord {
                message: header.ordinal,
                parameter,
                level,
            })
    }

    fn check_header(
        &self,
        header: &Header,
        record: &RecordSource,
    ) -> Result<(), PreparedAnalysisError> {
        let (mars_type, step_type) = match record.block {
            RecordBlock::Rain | RecordBlock::SurfaceFluxes => ("fc", "accum"),
            RecordBlock::CalcEtadot | RecordBlock::Surface => ("an", "instant"),
        };
        for (key, expected) in [
            ("centre", "ecmf"),
            ("marsClass", "ea"),
            ("marsStream", "oper"),
            ("marsType", mars_type),
            ("stepType", step_type),
            ("units", record.grib_unit),
            ("typeOfLevel", record.type_of_level),
            ("gridType", "regular_ll"),
        ] {
            header.check_text(key, expected)?;
        }
        header.check_long("edition", record.grib_edition)?;
        // The two editions code the experiment as text of different length.
        let experiment = header.text("experimentVersionNumber")?;
        let experiment = experiment.trim_start_matches('0');
        header_check(header.ordinal, "experimentVersionNumber", &experiment, &"1")?;
        if record.grib_edition == 1 {
            header.check_long("table2Version", 128)?;
            header.check_long("indicatorOfParameter", record.parameter)?;
        }
        self.check_time(header)?;
        self.check_grid(header, record)?;
        if record.block == RecordBlock::CalcEtadot {
            self.check_hybrid(header)?;
        }
        Ok(())
    }

    fn check_time(&self, header: &Header) -> Result<(), PreparedAnalysisError> {
        header.check_long("startStep", 0)?;
        header.check_long("endStep", 0)?;
        for (key, date, time) in [
            ("data time", "dataDate", "dataTime"),
            ("validity time", "validityDate", "validityTime"),
        ] {
            let text = format!("{:08}{:04}00", header.long(date)?, header.long(time)?);
            let epoch = ReleaseTime::parse_utc(&text).ok().map(i64::from);
            if epoch != Some(self.epoch) {
                return Err(PreparedAnalysisError::Key {
                    message: header.ordinal,
                    key,
                    expected: format!("{} s since 1970", self.epoch),
                    actual: text,
                });
            }
        }
        Ok(())
    }

    fn check_grid(
        &self,
        header: &Header,
        record: &RecordSource,
    ) -> Result<(), PreparedAnalysisError> {
        let grid = &self.grid;
        let unit = if record.grib_edition == 1 {
            1
        } else {
            header.check_long("basicAngleOfTheInitialProductionDomain", 0)?;
            MICRODEGREES_PER_MILLIDEGREE
        };
        header_check(header.ordinal, "Ni", &header.size("Ni")?, &grid.nx)?;
        header_check(header.ordinal, "Nj", &header.size("Nj")?, &grid.ny)?;
        // Scan mode 0 runs eastward in rows from north to south.
        for (key, expected) in [
            ("scanningMode", 0),
            ("latitudeOfFirstGridPoint", grid.north * unit),
            ("latitudeOfLastGridPoint", grid.south * unit),
            ("iDirectionIncrement", grid.dx * unit),
            ("jDirectionIncrement", grid.dy * unit),
            // A set flag would change the sign convention of the wind components.
            ("uvRelativeToGrid", 0),
            ("bitmapPresent", 0),
            ("numberOfMissing", 0),
        ] {
            header.check_long(key, expected)?;
        }
        let circle = FULL_CIRCLE_MILLIDEGREES * unit;
        for (key, expected) in [
            ("longitudeOfFirstGridPoint", grid.west),
            ("longitudeOfLastGridPoint", grid.east),
        ] {
            let actual = header.long(key)?.rem_euclid(circle);
            let expected = (expected * unit).rem_euclid(circle);
            header_check(header.ordinal, key, &actual, &expected)?;
        }
        Ok(())
    }

    fn check_hybrid(&self, header: &Header) -> Result<(), PreparedAnalysisError> {
        let count = self.hybrid.len();
        header_check(header.ordinal, "NV", &header.size("NV")?, &count)?;
        let table: Vec<f64> = header.message.read_key("pv")?;
        let first_difference = table
            .iter()
            .zip(&self.hybrid)
            .position(|(actual, expected)| actual.to_bits() != expected.to_bits());
        if table.len() == count && first_difference.is_none() {
            return Ok(());
        }
        Err(PreparedAnalysisError::Key {
            message: header.ordinal,
            key: "pv",
            expected: "the declared hybrid coefficients".to_string(),
            actual: format!("another table, first difference at {first_difference:?}"),
        })
    }

    /// Write one message to its place in the volume of its parameter.
    fn store(
        &self,
        header: &Header,
        record: &RecordSource,
        level: i64,
        volumes: &mut Volumes,
    ) -> Result<(), PreparedAnalysisError> {
        let cells = self.grid.cells();
        let source: Vec<f64> = header.message.read_key("values")?;
        header_check(header.ordinal, "values", &source.len(), &cells)?;
        let divisor = if record.target == RecordTarget::Field(FieldId::Orography) {
            GRAVITY_M_S2
        } else {
            1.0
        };
        let mut values = Vec::with_capacity(cells);
        for (row, samples) in source.chunks_exact(self.grid.nx).enumerate().rev() {
            for (column, sample) in samples.iter().enumerate() {
                let value = narrow(sample / divisor);
                if !value.is_finite() {
                    return Err(PreparedAnalysisError::Value {
                        message: header.ordinal,
                        cell: row * self.grid.nx + column,
                    });
                }
                values.push(value);
            }
        }
        if record.target == RecordTarget::NotDecoded {
            return Ok(());
        }
        let slots = usize::try_from(record.last_level - record.first_level + 1);
        let slot = usize::try_from(level - record.first_level);
        let (Ok(slots), Ok(slot)) = (slots, slot) else {
            return Err(PreparedAnalysisError::Declaration("too many model levels"));
        };
        let volume = volumes
            .entry(record.parameter)
            .or_insert_with(|| vec![0.0; cells * slots]);
        volume[slot * cells..][..cells].copy_from_slice(&values);
        Ok(())
    }

    fn assemble(
        &self,
        analysis: &PreparedAnalysis,
        mut volumes: Volumes,
        provenance: PreparedAnalysisProvenance,
    ) -> Result<DecodedAnalysis, PreparedAnalysisError> {
        let mut fields = Vec::new();
        // The top interface is zero, as in the original reader. The rest is appended below.
        let mut motion = vec![0.0; self.grid.cells()];
        for record in &self.records {
            let Some(values) = volumes.remove(&record.parameter) else {
                continue;
            };
            match record.target {
                RecordTarget::Field(id) => fields.push(self.field(id, record, values)?),
                RecordTarget::InterfaceMotion => motion.extend(values),
                RecordTarget::NotDecoded => {}
            }
        }
        let snapshot = Snapshot {
            schema: SchemaIdentity::v1(),
            horizontal_grid: analysis.grid.clone(),
            vertical_coordinate: vertical_coordinate(analysis),
            fields,
        };
        let interface_motion = NativeVerticalMotion {
            kind: NativeVerticalMotionKind::PressureVelocityOmega,
            unit: NativeVerticalMotionUnit::PascalPerSecond,
            sign: NativeVerticalMotionSign::PositivePressureIncreasing,
            vertical_staggering: VerticalStaggering::LevelInterface,
            values: motion,
            provenance: NativeVerticalMotionProvenance {
                source_id: format!("fort.15:{}", provenance.fort15_sha256),
            },
        };
        Ok(DecodedAnalysis {
            snapshot,
            interface_motion,
            provenance,
        })
    }

    fn field(
        &self,
        id: FieldId,
        record: &RecordSource,
        values: Vec<f32>,
    ) -> Result<Field, ContractError> {
        let spec = FIELD_SPECS
            .iter()
            .find(|spec| spec.id == id)
            .ok_or(ContractError::MissingRequiredField(id))?;
        let mut shape = vec![self.grid.nx, self.grid.ny];
        let mut axis_order = vec![Axis::X, Axis::Y];
        let vertical_staggering = if record.type_of_level == "hybrid" {
            shape.push(values.len() / self.grid.cells());
            axis_order.push(Axis::Z);
            VerticalStaggering::LevelCenter
        } else {
            VerticalStaggering::NotApplicable
        };
        let kind = if id == FieldId::Orography {
            TemporalKind::Static
        } else {
            TemporalKind::Instantaneous
        };
        Ok(Field {
            id,
            shape,
            axis_order,
            storage_order: StorageOrder::XFastest,
            unit: spec.unit,
            sign: spec.sign,
            horizontal_staggering: HorizontalStaggering::CellCenter,
            vertical_staggering,
            time: FieldTime {
                calendar: Calendar::Gregorian,
                kind,
                valid_time_epoch_seconds: self.epoch,
                interval_start_epoch_seconds: None,
                interval_end_epoch_seconds: None,
                accumulation: None,
            },
            values,
            source_quantization: None,
        })
    }
}

/// Hybrid coordinate in the binary32 arithmetic of the accepted bundles (`m1-scale-run`).
fn vertical_coordinate(analysis: &PreparedAnalysis) -> VerticalCoordinate {
    let single = |table: &[f64]| table.iter().copied().map(narrow).collect::<Vec<f32>>();
    let a = single(&analysis.hybrid_a_interface_pa);
    let b = single(&analysis.hybrid_b_interface);
    let interfaces: Vec<f32> = a
        .iter()
        .zip(&b)
        .map(|(a, b)| a + b * REFERENCE_SURFACE_PRESSURE_PA)
        .collect();
    VerticalCoordinate {
        kind: VerticalCoordinateKind::HybridSigmaPressure,
        reference: VerticalReference::ModelNative,
        ordering: VerticalOrdering::Increasing,
        level_values: interfaces
            .windows(2)
            .map(|pair| f32::midpoint(pair[0], pair[1]))
            .collect(),
        interface_values: Some(interfaces),
        hybrid_a_interface_pa: Some(a),
        hybrid_b_interface: Some(b),
        reference_surface_pressure_pa: Some(REFERENCE_SURFACE_PRESSURE_PA),
        surface_pressure_dependency: Some(FieldId::SurfacePressure),
        terrain_following: None,
    }
}

/// Round to the nearest binary32 number, the precision of the canonical schema.
#[allow(clippy::cast_possible_truncation)]
fn narrow(value: f64) -> f32 {
    value as f32
}

/// Typed access to the keys of one message.
struct Header<'m, 'f> {
    message: &'m RefMessage<'f>,
    ordinal: usize,
}

impl Header<'_, '_> {
    /// Unchecked, because ecCodes labels some coded table values as text.
    fn long(&self, key: &str) -> Result<i64, PreparedAnalysisError> {
        Ok(self.message.read_key_unchecked(key)?)
    }

    /// A count. A negative one never equals a declared size.
    fn size(&self, key: &str) -> Result<usize, PreparedAnalysisError> {
        Ok(usize::try_from(self.long(key)?).unwrap_or(usize::MAX))
    }

    fn text(&self, key: &str) -> Result<String, PreparedAnalysisError> {
        Ok(self.message.read_key_unchecked(key)?)
    }

    fn check_long(&self, key: &'static str, expected: i64) -> Result<(), PreparedAnalysisError> {
        header_check(self.ordinal, key, &self.long(key)?, &expected)
    }

    fn check_text(&self, key: &'static str, expected: &str) -> Result<(), PreparedAnalysisError> {
        header_check(self.ordinal, key, &self.text(key)?.as_str(), &expected)
    }
}

fn header_check<T: PartialEq + ToString>(
    message: usize,
    key: &'static str,
    actual: &T,
    expected: &T,
) -> Result<(), PreparedAnalysisError> {
    if actual == expected {
        return Ok(());
    }
    Err(PreparedAnalysisError::Key {
        message,
        key,
        expected: expected.to_string(),
        actual: actual.to_string(),
    })
}
