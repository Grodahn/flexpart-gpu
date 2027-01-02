// Heights of the two Petterssen stages for a run without turbulence: the mean wind alone.
//
// The host prepends this file or `above_layer_height.wgsl` to `advection_predictor_query.wgsl` and
// `advection_corrector.wgsl`.

// Height of the predictor [m], not yet limited by the boundaries.
fn predicted_height(lane: u32, start_m: f32, wind_m_s: f32) -> f32 {
    return start_m + wind_m_s * params.dt;
}

// Height after the correction [m], not yet limited by the boundaries.
fn corrected_height(lane: u32, base_m: f32, correction_m: f32) -> f32 {
    return base_m + correction_m;
}
