// Boundary-layer values of a particle lane and the condition for their use (#113 P6).
//
// Prepended to `langevin_fused.wgsl` and `hanna_params.wgsl`, which share these four bindings.
// `pbl_particle_sample.wgsl` owns the values, `pbl_sample_gate.wgsl` decides about the step.
//
// A lane may be used only if the gate finished in this step without a refusal and the sampler
// marked the lane as valid. A pass that did not run therefore refuses the step as well. The
// original has no such check: `interpol_pbl` (interpol_mod.f90:719-750) always gives a value.

// u*, w*, 1/L and mixing height of each lane, at the start of the step.
@group(0) @binding(1) var<storage, read> pbl_samples: array<vec4<f32>>;
// #171 status of the lanes: shared fatal word, then one reason per lane.
@group(0) @binding(2) var<storage, read> lane_status: array<u32>;
// Finished workgroups of the gate, then its refusal.
@group(0) @binding(3) var<storage, read> gate_permit: array<u32, 2>;
// Status words of the run. This file only raises the word that it is given.
@group(0) @binding(4) var<storage, read_write> run_status: array<atomic<u32>>;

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
