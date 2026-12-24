// Langevin update of the turbulent velocity, shared by the production and validation kernels.
//
// REFERENCE: FLEXPART 11.2 `turbulence_mod.f90`, `turbulence_pbl` (24-185), called for each
// step inside the boundary layer by `advance_mod.f90`, `adv_in_pbl` (452-662).
//
// Original semantics, with r = dt/TL:
//   u, v:  r < 0.5   u' = (1-r) u + eta sigu sqrt(2r)
//          else      u' = exp(-r) u + eta sigu sqrt(1-exp(-2r))
//   w:     `ifine` substeps with the same two forms plus the drift dsigwdz + rhograd/rho sigw
//          (Thomson 1987; density term after Stohl & Thomson 1999).
//   Each w substep runs in this order: update w, displace z, reflect at 0 and h, and, except
//   after the last substep, `hanna_short`.
//
// Candidate differences, in the functions below and in the substep loops of the kernels:
//   - `turb_w` is a velocity in m/s. With CTL >= 0.1 the original integrates w/sigw and multiplies
//     by the current sigw for the displacement. Both agree only while sigw is constant.
//   - `hanna_short` uses the height after the displacement (original: before it, 176-180), and
//     each substep uses its own TLw (original: dtf/TLw is fixed before the loop, 85).
//   - Reflection is at `min_height_m` and h, up to ten times, and flips turb_w at once. The
//     original first reduces |dz| > h by mod(dz, h), reflects once at 0 and h, and applies the
//     sign in the next update (159-174).
//   - A step has a fixed number of substeps (at most 4) instead of the adaptive `idt`.
//   - The convective closure `cbl` (CBL option and -h/L > 5) is not composed. Owner: #63.
// None of these is qualified against 11.2. Owners: #500 for the substep, #62 for the boundary.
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

fn update_vertical_component(
    previous: f32,
    hanna: HannaParams,
    dt: f32,
    rho_grad_over_rho: f32,
    eta: f32
) -> f32 {
    let sigma_w = sanitize_positive(hanna.sigw);
    let tlw = sanitize_positive(hanna.tlw);
    if (tlw == 0.0) {
        return 0.0;
    }

    let drift = sigma_w * (hanna.dsigwdz + rho_grad_over_rho * sigma_w);
    let ratio = dt / tlw;
    var next: f32;
    if (ratio < 0.5) {
        next = (1.0 - ratio) * previous + eta * sigma_w * sqrt(max(2.0 * ratio, 0.0)) + dt * drift;
    } else {
        let corr = exp(-ratio);
        next = corr * previous
            + eta * sigma_w * sqrt(max(1.0 - corr * corr, 0.0))
            + tlw * (1.0 - corr) * drift;
    }

    if (is_finite_scalar(next)) {
        return next;
    }
    return 0.0;
}
