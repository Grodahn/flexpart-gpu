// Research kernel (#405), appended to one height candidate: the vertical part of one Petterssen
// update (predictor, upper placement, corrector, upper placement, ground) on the 96-byte record,
// in the order of advection_predictor_query.wgsl and advection_corrector.wgsl. SAMPLE adds the
// level search and the vertical weights of shared_height_wind_sample.wgsl.
struct Particle {
    pos_x: f32, pos_y: f32, height: u32, cell_x: i32, cell_y: i32, flags: u32,
    mass: array<f32, 4>, vel_u: f32, vel_v: f32, vel_w: f32,
    turb_u: f32, turb_v: f32, turb_w: f32, time: i32, timestep: i32,
    // The probe stores the second height word in place of `time_split`.
    time_mem: i32, height_second: u32, release_point: i32, class_id: i32, cbt: i32, logical_id: u32,
};
struct Params { top: vec2<u32>, placed: vec2<u32>, zero: vec2<u32>, dt: f32, second_stage: f32,
    count: u32, levels: u32, zero_word: u32, pad: u32 };
var<private> opaque_zero: u32;
struct Level { words: vec2<u32>, height_m: f32, value: f32 };
@group(0) @binding(0) var<storage, read_write> particles: array<Particle>;
@group(0) @binding(1) var<storage, read> levels: array<Level>;
@group(0) @binding(2) var<uniform> params: Params;

fn sample_projected(h: vec2<u32>) -> f32 {
    let z = project(h);
    var below = 0u;
    var upper = params.levels - 1u;
    if (z <= levels[0].height_m) { return levels[0].value; }
    if (z >= levels[upper].height_m) { return levels[upper].value; }
    while (upper - below > 1u) {
        let middle = (below + upper) / 2u;
        if (levels[middle].height_m <= z) { below = middle; } else { upper = middle; }
    }
    let denominator = levels[upper].height_m - levels[below].height_m;
    return levels[below].value * ((levels[upper].height_m - z) / denominator)
        + levels[upper].value * ((z - levels[below].height_m) / denominator);
}
fn sample_native(h: vec2<u32>) -> f32 {
    var below = 0u;
    var upper = params.levels - 1u;
    if (at_least(levels[0].words, h)) { return levels[0].value; }
    if (at_least(h, levels[upper].words)) { return levels[upper].value; }
    while (upper - below > 1u) {
        let middle = (below + upper) / 2u;
        if (at_least(h, levels[middle].words)) { below = middle; } else { upper = middle; }
    }
    let denominator = above(levels[upper].words, levels[below].words);
    return levels[below].value * (above(levels[upper].words, h) / denominator)
        + levels[upper].value * (above(h, levels[below].words) / denominator);
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let lane = gid.y * (nwg.x * 64u) + gid.x;
    if (lane >= params.count || (particles[lane].flags & 1u) == 0u) { return; }
    opaque_zero = params.zero_word;
    let w0 = particles[lane].vel_w;
    let w1 = w0 * params.second_stage;
    var h = vec2<u32>(particles[lane].height, 0u);
    if (WORDS == 2u) { h.y = particles[lane].height_second; }
    h = add(h, w0 * params.dt);
    if (at_least(h, params.top)) { h = params.placed; }
    h = add(h, ((w1 - w0) * 0.5) * params.dt);
    if (at_least(h, params.top)) { h = params.placed; }
    if (!at_least(h, params.zero)) { h = params.zero; }
    particles[lane].height = h.x;
    if (WORDS == 2u) { particles[lane].height_second = h.y; }
    //SAMPLE
}
