// F: one signed 32-bit word in units of 2^-14 m, i.e. a packed 18-bit signed metre index and a
// 14-bit fraction. Range +-131072 m, resolution 61 um at every height, no second word. A 16-bit
// metre index is too small: the highest M1 level is 76551 m.
const WORDS: u32 = 1u;
const UNITS_PER_M: f32 = 16384.0;
const UNIT_M: f32 = 0.00006103515625;
fn add(h: vec2<u32>, dz: f32) -> vec2<u32> {
    return vec2<u32>(bitcast<u32>(bitcast<i32>(h.x) + i32(round(dz * UNITS_PER_M))), 0u);
}
fn at_least(h: vec2<u32>, t: vec2<u32>) -> bool { return bitcast<i32>(h.x) >= bitcast<i32>(t.x); }
fn project(h: vec2<u32>) -> f32 { return f32(bitcast<i32>(h.x)) * UNIT_M; }
fn above(h: vec2<u32>, low: vec2<u32>) -> f32 { return f32(bitcast<i32>(h.x) - bitcast<i32>(low.x)) * UNIT_M; }
