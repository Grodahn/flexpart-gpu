// A: the production representation, one absolute binary32 height above ground [m].
const WORDS: u32 = 1u;
fn add(h: vec2<u32>, dz: f32) -> vec2<u32> { return vec2<u32>(bitcast<u32>(bitcast<f32>(h.x) + dz), 0u); }
fn at_least(h: vec2<u32>, t: vec2<u32>) -> bool { return bitcast<f32>(h.x) >= bitcast<f32>(t.x); }
fn project(h: vec2<u32>) -> f32 { return bitcast<f32>(h.x); }
fn above(h: vec2<u32>, low: vec2<u32>) -> f32 { return bitcast<f32>(h.x) - bitcast<f32>(low.x); }
