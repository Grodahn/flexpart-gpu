// D: binary32 high/low pair [m]. TwoSum (Knuth) collects the rounding error of the addition and
// Fast2Sum (Dekker) renormalizes the pair. WGSL permits reassociation, which may remove the
// error terms. Here every rounded sum passes an XOR with a zero that the compiler cannot know.
const WORDS: u32 = 2u;
fn kept(value: f32) -> f32 { return bitcast<f32>(bitcast<u32>(value) ^ opaque_zero); }
fn add(h: vec2<u32>, dz: f32) -> vec2<u32> {
    let high = bitcast<f32>(h.x);
    let sum = kept(high + dz);
    let part = kept(sum - high);
    let error = (high - kept(sum - part)) + (dz - part);
    let low = bitcast<f32>(h.y) + error;
    let new_high = kept(sum + low);
    return vec2<u32>(bitcast<u32>(new_high), bitcast<u32>(low - kept(new_high - sum)));
}
fn at_least(h: vec2<u32>, t: vec2<u32>) -> bool {
    let a = bitcast<f32>(h.x);
    let b = bitcast<f32>(t.x);
    return a > b || (a == b && bitcast<f32>(h.y) >= bitcast<f32>(t.y));
}
fn project(h: vec2<u32>) -> f32 { return bitcast<f32>(h.x) + bitcast<f32>(h.y); }
fn above(h: vec2<u32>, low: vec2<u32>) -> f32 {
    return (bitcast<f32>(h.x) - bitcast<f32>(low.x)) + (bitcast<f32>(h.y) - bitcast<f32>(low.y));
}
