// Put the admitted release of a forward step into the particle population (#511).
//
// Ported semantics: initialise_mod.f90:249-281 fills a free particle slot. A reserved slot is
// free if it is dead and has an empty retirement record (docs/mass-ledger.md, "Retired slots on
// one population"). Any other slot keeps its content and gets a record that no transport writes,
// so the mass audit of the same step refuses it. A run that has failed releases nothing.
struct Params { capacity: u32, first_release: u32, release_count: u32, pad: u32 };
@group(0) @binding(0) var<storage, read> payload: array<u32>;
@group(0) @binding(1) var<storage, read> status: array<u32>;
@group(0) @binding(2) var<storage, read_write> particles: array<u32>;
@group(0) @binding(3) var<storage, read_write> records: array<u32>;
@group(0) @binding(4) var<uniform> params: Params;
const PARTICLE_WORDS: u32 = 24u;
const FLAGS_WORD: u32 = 5u;
const OCCUPIED_SLOT: u32 = 15u;

fn failed() -> bool {
    // The six sampling regions and the word after them (ResidentTransportStatus).
    for (var region = 0u; region < 7u; region++) {
        if (status[region * (params.capacity + 1u)] != 0u) { return true; }
    }
    return false;
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let member = gid.y * (nwg.x * 64u) + gid.x;
    if (member >= params.release_count || failed()) { return; }
    let slot = params.first_release + member;
    let first_word = slot * PARTICLE_WORDS;
    if ((particles[first_word + FLAGS_WORD] & 1u) != 0u || records[slot] != 0u) {
        records[slot] = OCCUPIED_SLOT;
        return;
    }
    for (var word = 0u; word < PARTICLE_WORDS; word++) {
        particles[first_word + word] = payload[member * PARTICLE_WORDS + word];
    }
}
