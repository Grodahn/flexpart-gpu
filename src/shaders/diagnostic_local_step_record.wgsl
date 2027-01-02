// DIAGNOSTIC (#630): record of one particle lane in an interval with several local steps, as
// `LocalStepRecord` of `timestep_local_steps.rs`. Prepended to `diagnostic_local_steps.wgsl` and to the
// diagnostic variant of the turbulence kernel.
struct LocalStep {
    // Mean displacement east and north, turbulent displacement along and across [m].
    dx: f32, dy: f32, along: f32, across: f32,
    // Wind of the last local step [m/s], and the mixing height of the interval [m].
    u: f32, v: f32, w: f32, mixing_height_m: f32,
    // State of the layer, and the height at the start of the interval [m].
    turb_u: f32, turb_v: f32, turb_w: f32, start_height_m: f32,
    elapsed_s: u32, above_layer_s: u32, layer_steps: u32, substeps: u32,
    last_step_s: u32, progress: u32, flags: u32, pad0: u32,
};
