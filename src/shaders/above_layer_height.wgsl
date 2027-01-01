// Heights of the two Petterssen stages for a run with turbulence (#643).
//
// A particle that started above the boundary layer moves with the sum of mean and turbulent vertical
// velocity. Each stage then mirrors a height below the ground at the ground, at most up to h:
// `adv_above_pbl` (advance_mod.f90:438-447) and `petterssen_corr` (761-765) of FLEXPART 11.2. The
// model top follows, as for every particle. The correction uses the mean wind at the place that the
// turbulence has reached, because the original stores the position before it samples again.
//
// The original writes min(h - 1e-9, -z), so a particle mirrored up to h is in the layer at its next
// step. The largest binary32 number below h stands for h - 1e-9. With h itself the rounding of the
// correction could put the particle above h (docs/research/above-layer-transport-643.md).
//
// `pbl_sample_gate.wgsl` marks these particles by a negative mixing height and puts their vertical
// turbulent velocity [m/s] into `turb_w` for the transport. Every other particle moves as in
// `mean_wind_height.wgsl`; its turbulence acts after the transport.
@group(0) @binding(PBL_SAMPLES_BINDING) var<storage, read> pbl_samples: array<vec4<f32>>;

fn mirrored_at_ground(height_m: f32, mixing_height_m: f32) -> f32 {
    // An invalid height must not become a valid one here. Both stages refuse it.
    if (!finite(height_m) || height_m >= 0.0) { return height_m; }
    let below_mixing_height_m = bitcast<f32>(bitcast<u32>(mixing_height_m) - 1u);
    return min(below_mixing_height_m, -height_m);
}

fn predicted_height(lane: u32, start_m: f32, wind_m_s: f32) -> f32 {
    let h = pbl_samples[lane].w;
    if (h >= 0.0) { return start_m + wind_m_s * params.dt; }
    let velocity_m_s = wind_m_s + particles[lane].turb_w;
    return mirrored_at_ground(start_m + velocity_m_s * params.dt, -h);
}

fn corrected_height(lane: u32, base_m: f32, correction_m: f32) -> f32 {
    let h = pbl_samples[lane].w;
    if (h >= 0.0) { return base_m + correction_m; }
    return mirrored_at_ground(base_m + correction_m, -h);
}
