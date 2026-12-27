//! Boundary-layer inputs that the candidate resolves for the revised PBL corpus cases (#151).
//!
//! The case declares u*, 1/L, w* and the mixing height that FLEXPART 11.2 `getfields_mod::calcpar`
//! derives from the same surface fields (`fixtures/corpus/pbl-inputs-151-v1`). This test runs the
//! production PBL diagnostics on the device with the surface fields of the case and reads them back.
//!
//! It proves inputs, not transport. w* of the unstable case is a known difference, owned by #667.

#[path = "support/gpu_context.rs"]
mod gpu_context;

use std::path::Path;

use flexpart_gpu::gpu::{dispatch_pbl_diagnostics_gpu, PblBuffers, SurfaceFieldBuffer};
use flexpart_gpu::pbl::PblState;
use flexpart_gpu::validation::candidate_physics::CandidatePhysicsProfile;
use flexpart_gpu::validation::case::{SurfaceSpec, ValidationCaseManifest};
use flexpart_gpu::wind::SurfaceFields;

const CASES: [(&str, Regime); 3] = [
    ("PBL-STABLE-004-R2", Regime::Stable),
    ("PBL-NEUTRAL-005-R2", Regime::Neutral),
    ("PBL-UNSTABLE-006-R2", Regime::Unstable),
];

#[derive(Debug, PartialEq, Eq)]
enum Regime {
    Stable,
    Neutral,
    Unstable,
}

/// Selection of `turbulence_mod::hanna`: neutral below h/|L| = 1, else the sign of L.
fn hanna_regime(mixing_height_m: f32, inv_obukhov_length_per_m: f32) -> Regime {
    if mixing_height_m * inv_obukhov_length_per_m.abs() < 1.0 {
        Regime::Neutral
    } else if inv_obukhov_length_per_m < 0.0 {
        Regime::Unstable
    } else {
        Regime::Stable
    }
}

fn load_cases() -> Vec<ValidationCaseManifest> {
    let directory = Path::new(env!("CARGO_MANIFEST_DIR")).join("fixtures/corpus/cases");
    CASES
        .iter()
        .map(|(id, _)| {
            ValidationCaseManifest::load_from_file(&directory.join(format!("{id}.json")))
                .unwrap_or_else(|error| panic!("{id}: {error}"))
        })
        .collect()
}

/// One grid cell per case, with the fields that `corpus-run` gives to the driver.
fn surface_fields(cases: &[&SurfaceSpec]) -> SurfaceFields {
    let mut fields = SurfaceFields::zeros(cases.len(), 1);
    for (cell, spec) in cases.iter().enumerate() {
        let index = [cell, 0];
        fields.surface_pressure_pa[index] = spec.surface_pressure_pa;
        fields.u10_ms[index] = spec.u10_m_s;
        fields.v10_ms[index] = spec.v10_m_s;
        fields.temperature_2m_k[index] = spec.temperature_2m_k;
        fields.dewpoint_2m_k[index] = spec.dewpoint_2m_k;
        fields.sensible_heat_flux_w_m2[index] = spec.sensible_heat_flux_w_m2;
        fields.solar_radiation_w_m2[index] = spec.solar_radiation_w_m2;
        fields.surface_stress_n_m2[index] = spec.surface_stress_n_m2;
        fields.friction_velocity_ms[index] = spec.friction_velocity_m_s;
        fields.convective_velocity_scale_ms[index] = spec.convective_velocity_scale_m_s;
        fields.mixing_height_m[index] = spec.mixing_height_m;
        fields.tropopause_height_m[index] = spec.tropopause_height_m;
        fields.inv_obukhov_length_per_m[index] = spec.inv_obukhov_length_per_m;
    }
    fields
}

#[test]
fn test_revised_pbl_cases_resolve_the_original_inputs_on_the_device() {
    let ctx = gpu_context::open().expect("device execution required");
    let cases = load_cases();
    let surfaces: Vec<&SurfaceSpec> = cases
        .iter()
        .map(|case| case.surface.as_ref().expect("surface fields"))
        .collect();
    let options = CandidatePhysicsProfile::load(&cases[0].candidate_physics_profile)
        .expect("candidate physics profile")
        .pbl_options();

    let input = SurfaceFieldBuffer::from_surface_fields(&ctx, &surface_fields(&surfaces));
    let output =
        PblBuffers::from_state(&ctx, &PblState::new(cases.len(), 1)).expect("PBL output buffers");
    dispatch_pbl_diagnostics_gpu(&ctx, &input, &output, &options).expect("PBL dispatch");
    let resolved = pollster::block_on(output.download_state(&ctx)).expect("PBL readback");

    println!(
        "PBL-INPUTS-151: adapter={:?} backend={:?} software_adapter={}",
        ctx.adapter_info().name,
        ctx.adapter_info().backend,
        ctx.is_software_adapter()
    );
    for (cell, ((id, regime), surface)) in CASES.iter().zip(&surfaces).enumerate() {
        let index = [cell, 0];
        println!(
            "PBL-INPUTS-151: {id} ustar={} oli={} hmix={} wstar={} original_wstar={}",
            resolved.ustar[index],
            resolved.oli[index],
            resolved.hmix[index],
            resolved.wstar[index],
            surface.convective_velocity_scale_m_s
        );
        for (name, device, original) in [
            (
                "ustar",
                resolved.ustar[index],
                surface.friction_velocity_m_s,
            ),
            ("oli", resolved.oli[index], surface.inv_obukhov_length_per_m),
            ("hmix", resolved.hmix[index], surface.mixing_height_m),
        ] {
            assert_eq!(device.to_bits(), original.to_bits(), "{id}: {name}");
        }
        assert_eq!(
            hanna_regime(resolved.hmix[index], resolved.oli[index]),
            *regime,
            "{id}"
        );
        if *regime != Regime::Unstable {
            assert_eq!(resolved.wstar[index], 0.0, "{id}: wstar");
        }
    }
}
