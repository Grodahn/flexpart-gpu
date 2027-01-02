// Decide before the transport whether every particle has its boundary-layer values, its density pair
// and its start wind (#113 P6, #625, #757). With a start wind, also turn the turbulent velocity from
// (along, across) that wind into (x, y) for the transport of this step. A particle that starts above
// the layer gets the velocities of `above_layer_turbulence.wgsl` instead (#643).
//
// The decision has no counterpart in the original. If one active lane has no valid sample, the whole
// step is refused: the fatal word of the run stops the resident transport, and the cleared flags stop
// every pass that has no such check. Mass, position and memory stay.
//
// Turn: `windalign` of FLEXPART 11.2 (turbulence_mod.f90:612-663), called once per synchronisation
// step (advance_mod.f90:273) with the sums of the mean and of the turbulent displacement in metres,
// before the X scaling. A step here is one pass, so the sum of the mean displacement has the direction
// of the start wind (several passes: #630). The length of the step is positive in a backward run too
// (advance_mod.f90:483-495), so the direction is never the one of the movement. The original turns
// displacements; here the transport multiplies with the length of the step after the turn. Without
// wind the original has no horizontal turbulence (line 644); #749 owns the question of a better rule.
//
// The velocities of the particle state stay along and across the wind and w/sigw, as in the original.
// So this gate keeps them in the place of the sampled wind, and `turbulence_lane_inputs.wgsl` puts them
// back before the next update.
//
// Above the layer: `advance` compares the height at the start of the interval with the mixing height
// once and gives a particle above it to another routine (advance_mod.f90:197-234). That one takes no
// stored turbulent velocity; it makes its own ones for the step (338-447). `turb_u`, `turb_v` and
// `turb_w` then hold these three [m/s] for the transport, already along the axes of the grid. The
// negative mixing height tells `above_layer_height.wgsl` and the turbulence kernels where the particle
// started, because it may be back in the layer after the transport. Without a usable tropopause in its
// column the step is refused. A particle in the layer does not read the column.
// The route with host winds has no tropopause and no place to keep the state. There the stored pair
// still acts above the layer and no other turbulence does; #117 removes that route.
//
// Difference: below 2^-63 m/s, but not zero, the square of the wind is no normal binary32 number. A
// device may take it as zero, so the step is refused. The original gives a direction down to there
// and a wrong length far below (`docs/research/turbulence-wind-frame-757.md`). A subnormal wind may
// already arrive here as zero, because the sampler may flush it. It is then a calm wind.
//
// Two samplers write the reason "valid" into the same word, so the word alone does not show that both
// ran. The host clears the samples of each sampler before its dispatch. Every accepted sample has a
// positive mixing height (`pbl_particle_sample.wgsl`) and a positive density (the producer
// `shared_height_density.wgsl` accepts no other), so a zero here is a sampler without a result.
//
// Every workgroup adds one to the permit, so a consumer can see that the gate ran completely.
//
// Requires `above_layer_turbulence.wgsl` and its requirements.
struct Particle {
    pos_x: f32, pos_y: f32, pos_z: f32, cell_x: i32, cell_y: i32, flags: u32,
    mass: array<f32, 4>, vel_u: f32, vel_v: f32, vel_w: f32,
    turb_u: f32, turb_v: f32, turb_w: f32, time: i32, timestep: i32,
    time_mem: i32, time_split: i32, release_point: i32, class_id: i32, cbt: i32, logical_id: u32,
};
// `wind_workgroups`: workgroups of a complete start-wind sample, or 0 for a run with host winds. That
// route has no sampled wind and keeps the pair as (x, y) until #117 removes it.
struct Params {
    capacity: u32, active_count: u32, fatal_word: u32, wind_workgroups: u32,
    // Grid of the tropopause. `has_tropopause` is 0 if the run has none.
    size: vec2<u32>, has_tropopause: u32, logical_population: u32,
    // Random numbers of the step above the layer: key of the run and counter of this step.
    key: vec2<u32>,
    // Positive in both directions of time [s].
    dt_s: f32, pad0: u32,
    counter: vec4<u32>,
};
@group(0) @binding(0) var<storage, read_write> particles: array<Particle>;
// #171 status of the sampled lanes: shared fatal word, then one reason per lane.
@group(0) @binding(1) var<storage, read> lane_status: array<u32>;
// Finished workgroups, then the refusal. The host clears both in the encoder of the step.
@group(0) @binding(2) var<storage, read_write> gate_permit: array<atomic<u32>, 2>;
@group(0) @binding(3) var<storage, read_write> run_status: array<atomic<u32>>;
// u*, w*, 1/L and mixing height, then density and gradient of each lane. The gate makes the mixing
// height of a lane negative if its particle starts above it.
@group(0) @binding(4) var<storage, read_write> pbl_samples: array<vec4<f32>>;
@group(0) @binding(5) var<storage, read> density_samples: array<vec2<f32>>;
// Regions of `capacity` words: U, V and W [m/s] at the start. The kept velocities replace U and V of
// every lane, and W of a lane whose particle starts above the layer.
@group(0) @binding(6) var<storage, read_write> winds: array<f32>;
// Status of U, V and W, each as `lane_status`, then the workgroups that the sampler finished.
@group(0) @binding(7) var<storage, read> wind_status: array<u32>;
// Tropopause height [m above ground] and status of each column (`tropopause_height.wgsl`).
@group(0) @binding(8) var<storage, read> tropopause_m: array<f32>;
@group(0) @binding(9) var<storage, read> tropopause_status: array<u32>;
@group(0) @binding(10) var<uniform> params: Params;

const FLAG_ACTIVE: u32 = 1u;
const LANE_VALID: u32 = 2u;
const COLUMN_COMPLETE: u32 = 2u;

// Smallest wind with a direction, 2^-63 m/s. Its square is the smallest normal binary32 number.
const MIN_WIND_M_S: f32 = 0x1p-63;
// Below 2^-30 m/s a factor of 2^64 keeps the squares of both components away from the limit. It is
// exact and leaves the direction as it is.
const WEAK_WIND_M_S: f32 = 0x1p-30;
const WEAK_WIND_FACTOR: f32 = 0x1p64;

fn is_zero(value: f32) -> bool { return (bitcast<u32>(value) & 0x7fffffffu) == 0u; }

// Whether the sampler finished in this step and the wind of the lane has a direction or is zero.
fn has_wind(lane: u32, wind: vec2<f32>) -> bool {
    let region = params.capacity + 1u;
    if (wind_status[3u * region] != params.wind_workgroups
        || wind_status[0] != 0u || wind_status[region] != 0u
        || wind_status[lane + 1u] != LANE_VALID
        || wind_status[region + lane + 1u] != LANE_VALID) { return false; }
    return (is_zero(wind.x) && is_zero(wind.y)) || max(abs(wind.x), abs(wind.y)) >= MIN_WIND_M_S;
}

// (cos, sin) of the wind, (0, 0) without wind.
fn wind_direction(wind: vec2<f32>) -> vec2<f32> {
    if (is_zero(wind.x) && is_zero(wind.y)) { return vec2<f32>(0.0, 0.0); }
    let is_weak = max(abs(wind.x), abs(wind.y)) < WEAK_WIND_M_S;
    let scaled = wind * select(1.0, WEAK_WIND_FACTOR, is_weak);
    return scaled * inverseSqrt(scaled.x * scaled.x + scaled.y * scaled.y);
}

fn turned(wind: vec2<f32>, pair: vec2<f32>) -> vec2<f32> {
    let direction = wind_direction(wind);
    return vec2<f32>(direction.x * pair.x - direction.y * pair.y, direction.y * pair.x + direction.x * pair.y);
}

fn is_finite(value: f32) -> bool { return (bitcast<u32>(value) & 0x7f800000u) != 0x7f800000u; }

// Give the particle the velocities of a step above the layer. Returns false without a tropopause.
fn admit_above_layer(lane: u32) -> bool {
    if (params.has_tropopause == 0u) { return false; }
    let p = particles[lane];
    let column = tropopause_column(
        vec2<i32>(p.cell_x, p.cell_y), vec2<f32>(p.pos_x, p.pos_y), params.size);
    if (tropopause_status[column] != COLUMN_COMPLETE || !is_finite(tropopause_m[column])) { return false; }
    // Diagnostic buffers without logical identities use the slot, as the kernels of the layer do.
    let stream_index = select(lane, p.logical_id - 1u, params.logical_population != 0u);
    let numbers = above_layer_numbers(counter_add(params.counter, stream_index), params.key);
    let velocity = above_layer_velocity(p.pos_z, tropopause_m[column], params.dt_s, numbers);
    if (!is_finite(velocity.x) || !is_finite(velocity.y) || !is_finite(velocity.z)) { return false; }
    particles[lane].turb_u = velocity.x;
    particles[lane].turb_v = velocity.y;
    particles[lane].turb_w = velocity.z;
    return true;
}

fn gate(lane: u32) {
    // Slots behind the prefix are not part of the step, whatever their flags say.
    if (lane >= params.capacity || lane >= params.active_count) { return; }
    var wind = vec2<f32>(0.0, 0.0);
    let pair = vec2<f32>(particles[lane].turb_u, particles[lane].turb_v);
    let is_turned = params.wind_workgroups != 0u;
    if (is_turned) {
        wind = vec2<f32>(winds[lane], winds[params.capacity + lane]);
        // Also for an inactive slot, because the velocities of every slot of the prefix are put back.
        winds[lane] = pair.x;
        winds[params.capacity + lane] = pair.y;
    }
    if ((particles[lane].flags & FLAG_ACTIVE) == 0u) { return; }
    if (lane_status[0] == 0u && lane_status[lane + 1u] == LANE_VALID
        && pbl_samples[lane].w > 0.0 && density_samples[lane].x > 0.0
        && (!is_turned || has_wind(lane, wind))) {
        let starts_above = particles[lane].pos_z > pbl_samples[lane].w;
        if (starts_above) { pbl_samples[lane].w = -pbl_samples[lane].w; }
        if (!is_turned) { return; }
        if (!starts_above) {
            let move_m_s = turned(wind, pair);
            particles[lane].turb_u = move_m_s.x;
            particles[lane].turb_v = move_m_s.y;
            return;
        }
        winds[2u * params.capacity + lane] = particles[lane].turb_w;
        if (admit_above_layer(lane)) { return; }
    }
    atomicStore(&gate_permit[1], 1u);
    atomicStore(&run_status[params.fatal_word], 1u);
    particles[lane].flags &= ~FLAG_ACTIVE;
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>,
        @builtin(local_invocation_index) local: u32) {
    gate(gid.y * (nwg.x * 64u) + gid.x);
    if (local == 0u) { atomicAdd(&gate_permit[0], 1u); }
}
