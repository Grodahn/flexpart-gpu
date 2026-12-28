// Bucket of one query slot for the cell index order (#618). This file has no entry point; the host
// prepends it to the three kernels of the order.
//
// A bucket is the horizontal grid cell whose winds the slot reads. FLEXPART 11.2 has no such order:
// it changes only which invocation samples a slot, never a result, because the sampler publishes
// by the original slot.
struct Query {
    cell_x: i32, cell_y: i32, fraction_x: f32, fraction_y: f32,
    height_agl_m: f32, is_active: u32, pad0: u32, pad1: u32,
};
struct Params { capacity: u32, nx: u32, ny: u32, buckets: u32 };
const WORKGROUP_SIZE: u32 = 64u;
// Buckets for the slots without a wind stencil. One bucket would be a single contended atomic.
const INACTIVE_BUCKETS: u32 = 256u;

// The buffer of the cursors has two more words after its buckets.
fn counted_lanes_word(p: Params) -> u32 { return p.buckets; }
fn scattered_lanes_word(p: Params) -> u32 { return p.buckets + 1u; }

// The query producer writes inactive queries beyond the active prefix, so the tail needs no test.
fn bucket_of(query: Query, lane: u32, p: Params) -> u32 {
    if (query.is_active == 0u || query.cell_x < 0 || query.cell_y < 0
        || u32(query.cell_x) >= p.nx || u32(query.cell_y) >= p.ny) {
        return p.nx * p.ny + lane % INACTIVE_BUCKETS;
    }
    return u32(query.cell_x) + p.nx * u32(query.cell_y);
}
