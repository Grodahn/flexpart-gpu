// Decide before the transport whether every particle has its boundary-layer values, its density pair
// and its start wind (#113 P6, #625, #757). With a start wind, also turn the turbulent velocity from
// (along, across) that wind into (x, y) for the transport of this step.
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
// The pair of the particle state stays along and across the wind, as in the original. So this gate
// keeps it in the place of the sampled U and V, and `turbulence_lane_inputs.wgsl` puts it back before
// the next update.
//
// Above the layer: `advance` compares the height at the start of the interval with the mixing height
// once and gives a particle above it to another routine (advance_mod.f90:197-234). That one takes no
// stored turbulent velocity; it makes its own ones for the step (338-447). So the transport gets no
// turbulent velocity here for such a particle, and the negative mixing height tells the turbulence
// kernels where it started, because it may be back in the layer after the transport. The velocities
// above the layer are not ported: the particle has only its mean displacement until #643. On the route
// with host winds the pair still acts, because nothing would keep it there; #117 removes that route.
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
struct Particle {
    pos_x: f32, pos_y: f32, pos_z: f32, cell_x: i32, cell_y: i32, flags: u32,
    mass: array<f32, 4>, vel_u: f32, vel_v: f32, vel_w: f32,
    turb_u: f32, turb_v: f32, turb_w: f32, time: i32, timestep: i32,
    time_mem: i32, time_split: i32, release_point: i32, class_id: i32, cbt: i32, pad0: u32,
};
// `wind_workgroups`: workgroups of a complete start-wind sample, or 0 for a run with host winds. That
// route has no sampled wind and keeps the pair as (x, y) until #117 removes it.
struct Params { capacity: u32, active_count: u32, fatal_word: u32, wind_workgroups: u32 };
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
// Regions of `capacity` words: U and V [m/s] at the start, replaced by the kept pair, then W.
@group(0) @binding(6) var<storage, read_write> winds: array<f32>;
// Status of U, V and W, each as `lane_status`, then the workgroups that the sampler finished.
@group(0) @binding(7) var<storage, read> wind_status: array<u32>;
@group(0) @binding(8) var<uniform> params: Params;

const FLAG_ACTIVE: u32 = 1u;
const LANE_VALID: u32 = 2u;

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

fn gate(lane: u32) {
    // Slots behind the prefix are not part of the step, whatever their flags say.
    if (lane >= params.capacity || lane >= params.active_count) { return; }
    var wind = vec2<f32>(0.0, 0.0);
    let pair = vec2<f32>(particles[lane].turb_u, particles[lane].turb_v);
    let is_turned = params.wind_workgroups != 0u;
    if (is_turned) {
        wind = vec2<f32>(winds[lane], winds[params.capacity + lane]);
        // Also for an inactive slot, because the pair of every slot of the prefix is put back.
        winds[lane] = pair.x;
        winds[params.capacity + lane] = pair.y;
    }
    if ((particles[lane].flags & FLAG_ACTIVE) == 0u) { return; }
    if (lane_status[0] == 0u && lane_status[lane + 1u] == LANE_VALID
        && pbl_samples[lane].w > 0.0 && density_samples[lane].x > 0.0
        && (!is_turned || has_wind(lane, wind))) {
        let starts_above = particles[lane].pos_z > pbl_samples[lane].w;
        if (starts_above) { pbl_samples[lane].w = -pbl_samples[lane].w; }
        if (is_turned) {
            let move_m_s = turned(wind, pair);
            particles[lane].turb_u = select(move_m_s.x, 0.0, starts_above);
            particles[lane].turb_v = select(move_m_s.y, 0.0, starts_above);
        }
        return;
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
