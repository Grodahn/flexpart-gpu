// Boundary-layer values, density pair and kept turbulent velocity of a particle lane, and the
// condition for their use (#113 P6, #625, #757).
//
// Prepended to `langevin_fused.wgsl` and `hanna_params.wgsl`, which share these six bindings and
// declare `particles` at binding 0.
// `pbl_particle_sample.wgsl` and `shared_height_density_sample.wgsl` own the values,
// `pbl_sample_gate.wgsl` decides about the step.
//
// A lane may be used only if the gate finished in this step without a refusal and the samplers
// marked the lane as valid. A pass that did not run therefore refuses the step as well. The
// original has no such check: `interpol_pbl` (interpol_mod.f90:719-750) always gives a value.
//
// Density term of the drift: the original samples `rho` and `drhodz` separately once for each pass of
// its PBL loop, at the start of that pass (interpol_mod.f90:782-820, 909-924), and forms
// `rhograd/rhoa` once before the substeps (turbulence_mod.f90:82). A step here is one pass, so one
// sample at the start of the step is the same rule. Several passes in a step belong to #630.

// Regime: the original runs `turbulence_pbl` only for a particle in the layer. One that starts the
// interval above h, or that its mean wind carries above h, gets no further substep, and its velocity
// and sign stay as they are (advance_mod.f90:208-234, 630-637). h is the value at the start of the
// step in both decisions (198). See `is_in_layer`.
// Differences: the wind moves a particle here before its turbulence. So one that leaves the layer gets
// no turbulent update in this step, while the original has made that of the pass already. The original
// tests the height before the correction of the wind step, here it is the one after it. #630 owns the
// order and the time that is left. The step above h is in `above_layer_turbulence.wgsl` (#643); it
// leaves the state of the layer as it is.

// u*, w*, 1/L and mixing height of each lane, at the start of the step. The mixing height is negative
// if the particle started above it (`pbl_sample_gate.wgsl`).
@group(0) @binding(1) var<storage, read> pbl_samples: array<vec4<f32>>;
// #171 status of the lanes: shared fatal word, then one reason per lane.
@group(0) @binding(2) var<storage, read> lane_status: array<u32>;
// Finished workgroups of the gate, then its refusal.
@group(0) @binding(3) var<storage, read> gate_permit: array<u32, 2>;
// Status words of the run. This file only raises the word that it is given.
@group(0) @binding(4) var<storage, read_write> run_status: array<atomic<u32>>;
// Air density [kg/m3] and its vertical gradient [kg/m4] of each lane, at the start of the step.
// (1, 0) without canonical weather; the drift is then the prescribed value of the host alone.
@group(0) @binding(5) var<storage, read> density_samples: array<vec2<f32>>;
// Turbulent velocity (along, across) [m/s] and w/sigw of a lane before `pbl_sample_gate.wgsl` replaced
// the ones in the particle for the transport: three regions, as long as the stride that the host gives.
// The gate replaces w/sigw only if the particle starts above the layer. The third region of any other
// lane still holds the sampled vertical wind.
@group(0) @binding(6) var<storage, read> kept_velocities: array<f32>;

const LANE_VALID: u32 = 2u;

// Fail the run. The caller must return without a result for its lane.
fn refuse_step(fatal_word: u32) {
    atomicStore(&run_status[fatal_word], 1u);
}

// Whether this active lane may be used. If not, the run has failed and the caller must return.
fn admit_lane(lane: u32, gate_workgroups: u32, fatal_word: u32) -> bool {
    if (gate_permit[0] == gate_workgroups && gate_permit[1] == 0u
        && lane_status[0] == 0u && lane_status[lane + 1u] == LANE_VALID) { return true; }
    refuse_step(fatal_word);
    return false;
}

// Give the particle its own velocities again. The original never turns the stored pair
// (turbulence_mod.f90:67-76, 612-663) and stores no velocity of a step above the layer. For every slot
// of the dispatch, also if the transport or a refusal ended its particle. A stride of 0 means that the
// particle holds these velocities already.
fn restore_velocities(lane: u32, stride: u32, gate_workgroups: u32) {
    // An incomplete gate kept no velocity of the lanes that it left out. The run has failed then.
    if (stride == 0u || gate_permit[0] != gate_workgroups) { return; }
    particles[lane].turb_u = kept_velocities[lane];
    particles[lane].turb_v = kept_velocities[stride + lane];
    if (pbl_samples[lane].w < 0.0) { particles[lane].turb_w = kept_velocities[2u * stride + lane]; }
}

// Whether the turbulence of the layer acts on a particle at this height after the transport. Never for
// one that started above the layer. The height must be finite.
fn is_in_layer(lane: u32, height_m: f32) -> bool {
    return height_m <= pbl_samples[lane].w;
}

// Density gradient over density [1/m] at the particle. Never formed on the weather grid.
fn density_quotient(lane: u32) -> f32 {
    let pair = density_samples[lane];
    return pair.y / pair.x;
}
