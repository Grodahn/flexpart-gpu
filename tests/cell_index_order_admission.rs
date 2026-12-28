//! Admission of the opt-in cell index order without any device (#618).
//!
//! One test in its own process, because the selected backend comes from the process environment.

#[path = "support/gpu_context.rs"]
mod gpu_context;

use flexpart_gpu::config::{ReleaseConfig, SpeciesConfig};
use flexpart_gpu::coords::GridDomain;
use flexpart_gpu::gpu::GpuError;
use flexpart_gpu::simulation::{
    ForwardTimeLoopConfig, ForwardTimeLoopDriver, ForwardTimeLoopMode, TimeLoopError,
    TransportSamplingOrder, TransportSettlingConfig,
};

/// A backend that no adapter of this host offers.
const ABSENT_BACKEND: &str = if cfg!(target_os = "macos") {
    "dx12"
} else {
    "metal"
};

#[test]
fn test_cell_index_order_is_refused_before_a_device_and_never_falls_back() {
    std::env::set_var("WGPU_BACKEND", ABSENT_BACKEND);
    std::env::remove_var("FLEXPART_GPU_COMPACTION");
    let species: Vec<SpeciesConfig> = vec![serde_json::from_value(serde_json::json!({
        "name": "gas", "particle_density_kg_m3": null, "raw": { "pdensity": "-1" }
    }))
    .expect("species")];
    let line = "ID=s618,START=20240101000000,END=20240101000000,LON_MIN=2,LON_MAX=3,LAT_MIN=48,\
                LAT_MAX=49,Z1=50,Z2=150,VERTICAL_REF=agl,PARTICLES=8,MASS_SPECIES='1'";
    let parsed = ReleaseConfig::parse_many(line, std::path::Path::new("s618/RELEASES"))
        .expect("declaration");
    let releases = ReleaseConfig::normalize_forward_mass(&parsed, &species).expect("release");
    let build = |timestep_seconds, nx, ny| {
        let config = ForwardTimeLoopConfig {
            transport_sampling_order: TransportSamplingOrder::CellIndex,
            transport_settling: Some(TransportSettlingConfig {
                species: species.clone(),
                ..TransportSettlingConfig::default()
            }),
            start_timestamp: "20240101000000".into(),
            end_timestamp: "20240102000000".into(),
            timestep_seconds,
            collect_deposition_probabilities_each_step: false,
            ..ForwardTimeLoopConfig::default()
        };
        let grid = GridDomain {
            xlon0: -10.0,
            ylat0: 40.0,
            dx: 0.25,
            dy: 0.25,
            nx,
            ny,
        };
        gpu_context::open_owner(
            ForwardTimeLoopDriver::new_with_mode(
                config,
                &releases,
                &species,
                grid,
                8,
                ForwardTimeLoopMode::DeterministicAdvectionOnly,
            ),
            ForwardTimeLoopDriver::meteorology_context,
        )
        .err()
        .expect("no adapter")
    };
    for (timestep, nx, ny, reason) in [
        (900, 65, 41, "only the stage B grid"),
        (900, 241, 161, "only the stage B grid"),
        (600, 121, 81, "only time steps of 900 s"),
    ] {
        let error = build(timestep, nx, ny);
        assert!(
            matches!(error, TimeLoopError::CellIndexOrder(found) if found == reason),
            "{error}"
        );
    }
    // The supported run needs the adapter. No other order or processor takes its place.
    let error = build(900, 121, 81);
    assert!(
        matches!(
            error,
            TimeLoopError::Gpu(GpuError::NoAdapter | GpuError::BackendUnavailable { .. })
        ),
        "{error:?}"
    );
}
