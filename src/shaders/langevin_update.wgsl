// Langevin update of the turbulent velocity, shared by the production and validation kernels.
//
// REFERENCE: FLEXPART 11.2 `turbulence_mod.f90`, `turbulence_pbl` (24-185), called for each
// step inside the boundary layer by `advance_mod.f90`, `adv_in_pbl` (452-662).
//
// Original semantics, with r = dt/TL:
//   u, v:  r < 0.5   u' = (1-r) u + eta sigu sqrt(2r)
//          else      u' = exp(-r) u + eta sigu sqrt(1-exp(-2r))
//   w:     `ifine` substeps with the same two forms for w/sigw plus the drift
//          dsigwdz + rhograd/rho sigw (Thomson 1987; density term after Stohl & Thomson 1999).
//          This is the branch `turbswitch`, used when CTL >= 0.1.
//   r of the w substeps is fixed before the loop (85). TLw itself is updated.
//   Each w substep runs in this order: update w/sigw, displace z by w/sigw sigw dt, reflect at
//   0 or h, and, except after the last substep, `hanna_short` at the height before the
//   displacement (176-180). The kernels follow this order (#500).
//   A displacement with |dz| > h is first reduced to mod(dz, h) (159). It is then reflected at
//   most once, at the ground or at h (164-174). No minimum height exists, and the original does
//   not clamp (#641).
//   A reflection does not change w. It leaves the sign `icbt` = -1, a substep without one leaves
//   +1 (164-174). The sign multiplies the complete next update: memory, noise and drift (92,
//   136-146). It is particle state, so it also reaches the next call (90, 183), and it starts at
//   +1 (`initialise_mod.f90:705`). Here it is the particle word `cbt` (#640).
//
//   eta is a normal number of `random_mod.f90`, `gasdev1` (115-135): the polar form of Box-Muller,
//   each number of a pair then limited to -3 and 3 on its own. A pair of uniform numbers outside
//   the unit circle or at its centre is drawn again.
//
// `turb_w` is w/sigw and has no unit. `turb_u` and `turb_v` are velocities in m/s.
//
// Candidate differences, in the functions below and in the substep loops of the kernels:
//   - The original never enters this routine above h (`advance_mod.f90:208`). The candidate has no
//     transport above the boundary layer yet and brings such a particle back into the layer, see
//     `return_into_layer`. Owners: #642, #643.
//   - The mode without substeps has no displacement and therefore neither reads nor writes `cbt`.
//     No driver uses it.
//   - A step has a fixed number of substeps (at most 4) instead of the adaptive `idt`.
//   - The numbers come from Philox at fixed addresses, with the direct form of Box-Muller, and not
//     from a table of 6,000,000 numbers. No pair is drawn again: a uniform number 0 takes the
//     value of the next grid point (#739).
//   - The convective closure `cbl` (CBL option and -h/L > 5) is not composed. Owner: #63.
// None of these is qualified against 11.2. Owner of the vertical boundaries: #62.
//
// No function here replaces an invalid value. The kernels check the result of the step (#668).
//
// Requires `hanna_profiles.wgsl`. Has no entry point; see there.

const TWO_PI: f32 = 6.2831855;
// Largest magnitude of a normal number in the original [standard deviations].
const NORMAL_LIMIT: f32 = 3.0;
// Smallest uniform number above 0: 2^-24.
const UNIFORM_STEP: f32 = 1.0 / 16777216.0;
// WGSL allows an absolute error of 2^-21 for log near one. From this distance on, it moves the
// radius by at most 5.4e-6; closer to one the error would grow up to 7e-4.
const LOG_SERIES_DISTANCE: f32 = 1.0 / 256.0;

// log(uniform) for a multiple of 2^-24 in (0, 1). The subtraction is exact.
fn log_uniform(uniform: f32) -> f32 {
    let distance = 1.0 - uniform;
    if (distance <= LOG_SERIES_DISTANCE) {
        return -distance * (1.0 + distance * (0.5 + distance / 3.0));
    }
    return log(uniform);
}

// Two normal numbers with the limit of `gasdev1`, from two multiples of 2^-24 in [0, 1).
fn limited_normals(radius_uniform: f32, angle_uniform: f32) -> vec2<f32> {
    let radius = sqrt(-2.0 * log_uniform(max(radius_uniform, UNIFORM_STEP)));
    let theta = TWO_PI * angle_uniform;
    let normals = vec2<f32>(radius * cos(theta), radius * sin(theta));
    return clamp(normals, vec2<f32>(-NORMAL_LIMIT), vec2<f32>(NORMAL_LIMIT));
}

fn update_horizontal_component(previous: f32, sigma: f32, tl: f32, dt: f32, eta: f32) -> f32 {
    let ratio = dt / tl;
    if (ratio < 0.5) {
        return (1.0 - ratio) * previous + eta * sigma * sqrt(max(2.0 * ratio, 0.0));
    }
    let corr = exp(-ratio);
    return corr * previous + eta * sigma * sqrt(max(1.0 - corr * corr, 0.0));
}

// Returns the next w/sigw. `dt_over_tlw` is a parameter because it stays fixed over the substeps.
fn update_vertical_component(
    previous: f32,
    hanna: HannaParams,
    dt: f32,
    dt_over_tlw: f32,
    rho_grad_over_rho: f32,
    eta: f32
) -> f32 {
    let drift = hanna.dsigwdz + rho_grad_over_rho * hanna.sigw;
    if (dt_over_tlw < 0.5) {
        return (1.0 - dt_over_tlw) * previous + eta * sqrt(max(2.0 * dt_over_tlw, 0.0)) + dt * drift;
    }
    let corr = exp(-dt_over_tlw);
    return corr * previous
        + eta * sqrt(max(1.0 - corr * corr, 0.0))
        + hanna.tlw * (1.0 - corr) * drift;
}

// Height [m] after one vertical displacement, and the sign of the next vertical update.
struct LayerPosition {
    height_m: f32,
    sign: i32,
}

// Candidate-only treatment of a particle that starts a substep above h: up to ten reflections and a
// clamp. The original has no such case, see the differences at the top of this file.
fn return_into_layer(height_m: f32, h: f32) -> LayerPosition {
    var position = LayerPosition(height_m, 1);
    for (var bounce = 0; bounce < 10; bounce = bounce + 1) {
        if (position.height_m < 0.0) {
            position = LayerPosition(-position.height_m, -1);
        } else if (position.height_m > h) {
            position = LayerPosition(2.0 * h - position.height_m, -1);
        } else {
            break;
        }
    }
    position.height_m = clamp(position.height_m, 0.0, h);
    return position;
}

// One displacement in the layer between the ground and h > 0. A start in [0, h] ends in [0, h].
fn displace_in_layer(z: f32, displacement: f32, h: f32) -> LayerPosition {
    if (z > h) {
        return return_into_layer(z + displacement, h);
    }
    var delz = displacement;
    if (abs(delz) > h) {
        delz = delz % h;
    }
    if (delz < -z) {
        return LayerPosition(-z - delz, -1);
    }
    if (delz > h - z) {
        return LayerPosition(-z - delz + 2.0 * h, -1);
    }
    return LayerPosition(z + delz, 1);
}
