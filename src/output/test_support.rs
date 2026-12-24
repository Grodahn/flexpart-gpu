//! Shared builders for focused produced-output contract tests.

use crate::gpu::{GpuAdapterClass, GpuAdapterEvidence, GpuCalculationPath};
use crate::validation::case::{OutputQuantity as RequestedQuantity, VerticalRef};

use super::geometry::FLEXPART_EARTH_RADIUS_M;
use super::schema::{
    DepositedFieldTimeReference, DomainCoverage, HorizontalCoordinateReference,
    LongitudeConvention, MeteorologyProvenance, OutputAxis, OutputDimension, OutputGridGeometry,
    OutputMode, OutputProvenance, OutputSpecies, OutputVariable, OutputWindow, PhysicalUnit,
    ProducedQuantity, RequestedOutputRef, ScientificOutputDataset, ScientificOutputFields,
    StochasticProvenance, ValueRepresentation, WindowMassBalance,
};

/// The committed one-cell airborne contract fixture consumed by #41.
pub(crate) const ONE_CELL_AIRBORNE: &str =
    include_str!("../../fixtures/output/one-cell-airborne-v1.json");

fn digest(byte: u8) -> String {
    format!("{byte:02x}").repeat(32)
}

/// Complete attribution with placeholder content hashes.
fn minimal_provenance() -> OutputProvenance {
    OutputProvenance {
        case_id: "OUT-ANA-001".to_string(),
        case_manifest_sha256: digest(0x11),
        run_id: digest(0x22),
        execution_id: digest(0x33),
        candidate_revision: "0000000000000000000000000000000000000000".to_string(),
        candidate_input_sha256: digest(0x44),
        shader_sha256: digest(0x55),
        meteorology: MeteorologyProvenance {
            source_id: "ERA5".to_string(),
            product: "analytic-uniform".to_string(),
            retrieval_sha256: digest(0x66),
        },
        stochastic: StochasticProvenance {
            candidate_identity: "philox-candidate-v1".to_string(),
            candidate_seed: 1,
        },
        adapter: GpuAdapterEvidence {
            name: "analytic".to_string(),
            backend: "vulkan".to_string(),
            device_type: "discrete_gpu".to_string(),
            vendor_id: 0,
            device_id: 0,
            driver: "analytic".to_string(),
            driver_info: "analytic".to_string(),
            adapter_class: GpuAdapterClass::HardwareGpu,
            software_fallback_requested: false,
        },
        calculation_path: GpuCalculationPath::WgslDevice,
        release_allocation_sha256: digest(0x77),
        mass_ledger_sha256: digest(0x88),
    }
}

/// A minimal valid dataset used as the base of focused rejection tests.
pub(crate) fn minimal_fields() -> ScientificOutputFields {
    ScientificOutputFields {
        mode: OutputMode::ForwardConcentrationDepositionV1,
        representation: ValueRepresentation::PhysicalBinary64V1,
        provenance: minimal_provenance(),
        requested_output: RequestedOutputRef {
            case_id: "OUT-ANA-001".to_string(),
            output_grid_sha256: digest(0x99),
            interval_s: 3600,
            averaging_window_s: 3600,
            sampling_interval_s: 900,
            requested_quantity: RequestedQuantity::TimeAveragedMassConcentrationKgM3,
        },
        grid: OutputGridGeometry {
            nx: 1,
            ny: 1,
            nz: 2,
            lon0_deg: 0.0,
            lat0_deg: 50.0,
            dlon_deg: 1.0,
            dlat_deg: 1.0,
            longitude_convention: LongitudeConvention::MinusOneEightyToOneEighty,
            horizontal_reference: HorizontalCoordinateReference::SphericalRegularLatLon,
            earth_radius_m: FLEXPART_EARTH_RADIUS_M,
            level_upper_bounds_m: vec![100.0, 500.0],
            vertical_reference: VerticalRef::Agl,
            cell_area_m2: None,
            cell_volume_m3: None,
        },
        species: vec![OutputSpecies {
            species_id: "tracer".to_string(),
            mass_slot: 0,
            decay_constant_per_s: 0.0,
            deposited_field_time_reference: DepositedFieldTimeReference::UndecayedV1,
        }],
        windows: vec![OutputWindow {
            index: 0,
            center_s: 1800,
            start_s: 0,
            end_s: 3600,
            sample_weight_total: 4.0,
            deposition_accumulation_start_s: 0,
        }],
        variables: vec![OutputVariable {
            name: "tracer_airborne_mass_residence_time".to_string(),
            quantity: ProducedQuantity::AirborneMassResidenceTime,
            unit: PhysicalUnit::KilogramSecond,
            species_id: "tracer".to_string(),
            window_index: 0,
            dimensions: vec![
                OutputDimension {
                    axis: OutputAxis::Longitude,
                    length: 1,
                },
                OutputDimension {
                    axis: OutputAxis::Latitude,
                    length: 1,
                },
                OutputDimension {
                    axis: OutputAxis::Height,
                    length: 2,
                },
            ],
            values: vec![3600.0, 0.0],
        }],
        mass_balance: vec![WindowMassBalance {
            window_index: 0,
            species_id: "tracer".to_string(),
            domain_coverage: DomainCoverage::Complete,
            ledger_airborne_window_mean_kg: 1.0,
            ledger_wet_deposited_kg: 0.0,
            ledger_dry_deposited_kg: 0.0,
            relative_tolerance: 1e-4,
        }],
    }
}

/// The committed one-cell airborne fixture parsed into contract fields.
pub(crate) fn one_cell_fields() -> ScientificOutputFields {
    let dataset: ScientificOutputDataset =
        serde_json::from_str(ONE_CELL_AIRBORNE).expect("committed one-cell airborne fixture");
    dataset.fields().clone()
}
