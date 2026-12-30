// Test-only expansion of log(1 - distance). The subtraction is exact in
// binary32 near one. At distance <= 2^-8, the omitted series contributes
// at most distance^4 / (4 * (1 - distance)) before rounding.
fn stable_log_near_one(uniform: f32) -> f32 {
    let distance = 1.0 - uniform;
    if (distance <= 1.0 / 256.0) {
        return -distance * (1.0 + distance * (0.5 + distance / 3.0));
    }
    return log(uniform);
}
