// C: i32 centimetre index and binary32 offset in [0, 0.01) m. 0.01 is not a binary32 value, so
// every conversion between metres and bands rounds.
const WORDS: u32 = 2u;
const BANDS_PER_M: f32 = 100.0;
const BAND_M: f32 = 0.01;
fn add(h: vec2<u32>, dz: f32) -> vec2<u32> {
    let whole = trunc(dz * BANDS_PER_M);
    let local = bitcast<f32>(h.y) + (dz - whole * BAND_M);
    let shift = floor(local * BANDS_PER_M);
    var offset = local - shift * BAND_M;
    var index = bitcast<i32>(h.x) + i32(whole) + i32(shift);
    // The rounded division can miss the band by one at an edge.
    if (offset < 0.0) { offset = 0.0; }
    if (offset >= BAND_M) { offset = 0.0; index += 1; }
    return vec2<u32>(bitcast<u32>(index), bitcast<u32>(offset));
}
fn at_least(h: vec2<u32>, t: vec2<u32>) -> bool {
    let a = bitcast<i32>(h.x);
    let b = bitcast<i32>(t.x);
    return a > b || (a == b && bitcast<f32>(h.y) >= bitcast<f32>(t.y));
}
fn project(h: vec2<u32>) -> f32 { return f32(bitcast<i32>(h.x)) * BAND_M + bitcast<f32>(h.y); }
fn above(h: vec2<u32>, low: vec2<u32>) -> f32 {
    return f32(bitcast<i32>(h.x) - bitcast<i32>(low.x)) * BAND_M + (bitcast<f32>(h.y) - bitcast<f32>(low.y));
}
