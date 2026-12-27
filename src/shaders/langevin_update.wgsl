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
//   0 and h, and, except after the last substep, `hanna_short` at the height before the
//   displacement (176-180). The kernels follow this order (#500).
//   A reflection does not change w. It leaves the sign `icbt` = -1, a substep without one leaves
//   +1 (164-174). The sign multiplies the complete next update: memory, noise and drift (92,
//   136-146). It is particle state, so it also reaches the next call (90, 183), and it starts at
//   +1 (`initialise_mod.f90:705`). Here it is the particle word `cbt` (#640).
//
// `turb_w` is w/sigw and has no unit. `turb_u` and `turb_v` are velocities in m/s.
//
// Candidate differences, in the functions below and in the substep loops of the kernels:
//   - Reflection is at `min_height_m` and h, up to ten times. The original first reduces
//     |dz| > h by mod(dz, h) and reflects once at 0 and h (159-174). Owner: #641.
//   - The mode without substeps has no displacement and therefore neither reads nor writes `cbt`.
//     No driver uses it.
//   - A step has a fixed number of substeps (at most 4) instead of the adaptive `idt`.
//   - The convective closure `cbl` (CBL option and -h/L > 5) is not composed. Owner: #63.
// None of these is qualified against 11.2. Owner of the other boundaries: #62.
//
// Requires `hanna_profiles.wgsl`. Has no entry point; see there.

fn sanitize_positive(value: f32) -> f32 {
    if (is_finite_scalar(value) && value > 0.0) {
        return value;
    }
    return 0.0;
}

fn update_horizontal_component(previous: f32, sigma_in: f32, tl_in: f32, dt: f32, eta: f32) -> f32 {
    let sigma = sanitize_positive(sigma_in);
    let tl = sanitize_positive(tl_in);
    if (tl == 0.0) {
        return 0.0;
    }

    let ratio = dt / tl;
    var next: f32;
    if (ratio < 0.5) {
        next = (1.0 - ratio) * previous + eta * sigma * sqrt(max(2.0 * ratio, 0.0));
    } else {
        let corr = exp(-ratio);
        next = corr * previous + eta * sigma * sqrt(max(1.0 - corr * corr, 0.0));
    }
    if (is_finite_scalar(next)) {
        return next;
    }
    return 0.0;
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
    let sigma_w = sanitize_positive(hanna.sigw);
    let tlw = sanitize_positive(hanna.tlw);
    if (tlw == 0.0) {
        return 0.0;
    }

    let drift = hanna.dsigwdz + rho_grad_over_rho * sigma_w;
    var next: f32;
    if (dt_over_tlw < 0.5) {
        next = (1.0 - dt_over_tlw) * previous + eta * sqrt(max(2.0 * dt_over_tlw, 0.0)) + dt * drift;
    } else {
        let corr = exp(-dt_over_tlw);
        next = corr * previous
            + eta * sqrt(max(1.0 - corr * corr, 0.0))
            + tlw * (1.0 - corr) * drift;
    }

    if (is_finite_scalar(next)) {
        return next;
    }
    return 0.0;
}
