// Diagnostic part of the #630 timestep route. Validation only; no production kernel uses it.
//
// `timestep_route.rs` appends this file to the unchanged text of the production turbulence kernel and
// puts a loop over the local steps of one outer interval around its body. The physics, its FLEXPART
// origin and its differences stay in `hanna_profiles.wgsl`, `langevin_update.wgsl` and
// `langevin_fused.wgsl`.
//
// Time levels, as in FLEXPART 11.2 `advance_mod.f90` (adv_in_pbl, 498-656):
//   outer interval   one dispatch: horizontal cell and boundary-layer fields are read once
//   local step       min(local step, remaining time): complete Hanna profile at the new height,
//                    one horizontal update with two new random numbers
//   substep          one vertical update with one new random number, then `hanna_short`
//
// Random number address: Philox counter [(ID - 1) * blocks + block, counter1 + local step,
// counter2, counter3]. Draw 0 and 1 are u and v; draw 2 + k is substep k; four draws use one block.

const ROUTE_PRESCRIBED: u32 = 1u;
const ROUTE_TRACE: u32 = 2u;
const ROUTE_COMPLETE: u32 = 1u;
const ROUTE_EVENT_WORDS: u32 = 16u;
const ROUTE_LEDGER_WORDS: u32 = 8u;
const ROUTE_LOCAL_EVENT: u32 = 0xffffffffu;

struct RouteParams {
    outer_interval_s: u32,
    local_step_s: u32,
    outer_index: u32,
    flags: u32,
};

@group(0) @binding(7)
var<uniform> route: RouteParams;

// Random numbers of a control: [slot][local step][u, v, substep 0, ...].
@group(0) @binding(8)
var<storage, read> route_prescribed: array<f32>;

// ID, outer interval, elapsed time [s], local steps, substeps, vertical numbers, status, 0.
@group(0) @binding(9)
var<storage, read_write> route_ledger: array<u32>;

@group(0) @binding(10)
var<storage, read_write> route_events: array<u32>;

struct RouteDraw {
    normal: f32,
    component: u32,
    counter: vec4<u32>,
    words: vec2<u32>,
};

// Index of one local step in the arrays that hold every local step of the interval.
fn route_local_slot(slot: u32, local_index: u32) -> u32 {
    let local_steps = (route.outer_interval_s + route.local_step_s - 1u) / route.local_step_s;
    return slot * local_steps + local_index;
}

fn route_draw(slot: u32, stream: u32, local_index: u32, draw: u32) -> RouteDraw {
    let draws = 2u + params.n_substeps;
    if ((route.flags & ROUTE_PRESCRIBED) != 0u) {
        let value = route_prescribed[route_local_slot(slot, local_index) * draws + draw];
        return RouteDraw(value, draw & 1u, vec4<u32>(0u), vec2<u32>(0u));
    }
    let base = vec4<u32>(params.counter0, params.counter1 + local_index, params.counter2, params.counter3);
    let counter = counter_add(base, stream * ((draws + 3u) / 4u) + draw / 4u);
    let block = philox4x32_10(counter, vec2<u32>(params.key0, params.key1));
    let words = select(block.xy, block.zw, (draw & 2u) != 0u);
    let normals = box_muller_normals(u32_to_uniform01(words.x), u32_to_uniform01(words.y));
    return RouteDraw(select(normals.x, normals.y, (draw & 1u) != 0u), draw & 1u, counter, words);
}

fn route_record(slot: u32, local_index: u32, event: u32, words: array<u32, ROUTE_EVENT_WORDS>) {
    if ((route.flags & ROUTE_TRACE) == 0u) {
        return;
    }
    var values = words;
    let start = (route_local_slot(slot, local_index) * (1u + params.n_substeps) + event) * ROUTE_EVENT_WORDS;
    for (var word = 0u; word < ROUTE_EVENT_WORDS; word = word + 1u) {
        route_events[start + word] = values[word];
    }
}
