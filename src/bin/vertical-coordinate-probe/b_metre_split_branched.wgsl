// B with an explicit conditional carry: same values, used to measure branch divergence.
// x = signed band index, y = binary32 offset in [0, 1) band units. The whole bands of dz move
// the index as an integer, so the absolute height is never formed. A borrow by less than 2^-25
// band rounds to offset 1.0 (the #538 case); it is normalized to the next band.
const WORDS: u32 = 2u;
const BANDS_PER_M: f32 = 1.0;
const BAND_M: f32 = 1.0;
fn add(h: vec2<u32>, dz: f32) -> vec2<u32> {
    let bands = dz * BANDS_PER_M;
    let whole = trunc(bands);
    let local = bitcast<f32>(h.y) + (bands - whole);
    var index = bitcast<i32>(h.x) + i32(whole);
    var offset = local;
    if (local < 0.0) {
        index -= 1;
        offset = local + 1.0;
        if (offset >= 1.0) { index += 1; offset = 0.0; }
    } else if (local >= 1.0) {
        index += 1;
        offset = local - 1.0;
    }
    return vec2<u32>(bitcast<u32>(index), bitcast<u32>(offset));
}
fn at_least(h: vec2<u32>, t: vec2<u32>) -> bool {
    let a = bitcast<i32>(h.x);
    let b = bitcast<i32>(t.x);
    return a > b || (a == b && bitcast<f32>(h.y) >= bitcast<f32>(t.y));
}
fn project(h: vec2<u32>) -> f32 { return (f32(bitcast<i32>(h.x)) + bitcast<f32>(h.y)) * BAND_M; }
fn above(h: vec2<u32>, low: vec2<u32>) -> f32 {
    return (f32(bitcast<i32>(h.x) - bitcast<i32>(low.x)) + (bitcast<f32>(h.y) - bitcast<f32>(low.y))) * BAND_M;
}
