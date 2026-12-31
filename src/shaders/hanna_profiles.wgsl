// Hanna (1982) boundary-layer turbulence profiles, shared by all turbulence kernels.
//
// REFERENCE: FLEXPART 11.2 `turbulence_mod.f90`, `hanna` (265-384) and `hanna_short` (525-610).
//
// Original semantics, with zeta = z/h; branches are tested in this order:
//   neutral   h/|L| < 1: sigw = 1.3 ust exp(-2e-4 z/ust) and sigv = sigw (Hanna Eq. 7.26)
//   unstable  L < 0:     sigw after Ryall & Maryon (1998), sigu = sigv after Caughey (1982)
//   stable    otherwise: sigu, sigv = sigw and the time scales after Hanna Eq. 7.19-7.24
//   The original adds 1e-2 m/s to every sigma. It then applies the minima 10, 10 and 30 s to
//   the time scales and replaces a zero dsigwdz by 1e-10.
//   `hanna_short` repeats only sigw, dsigwdz and tlw for a new height within one step.
//   Neutral dsigwdz differs between the two: `hanna` contains the factor ust, `hanna_short`
//   takes it before sigw is multiplied by ust (561-563). Both functions below follow this (#500).
//   Unstable sigw and dsigwdz are the same text in both. The exponents are the decimal constants
//   0.33333 and 0.66666, not 1/3 and 2/3. Near the height at which the unstable dsigwdz changes
//   sign the difference is relevant (#648).
//   Both raise ust to 1e-4 m/s in the neutral branch only (303-304, 559-560). The other branches use
//   it down to the 1e-8 m/s of `calcpar` (getfields_mod.f90:981). An unstable L can shrink with ust
//   cubed, and a floor there would then give a sigu that is too large by the factor 1e-4/ust (#746).
//
// Candidate differences:
//   - The candidate limits z to [0, h]. That changes nothing: no kernel arrives here with a particle
//     above h (#642), as in the original, and no transport leaves one below the ground.
//   - The original uses every input as it is. A NaN in 1/L fails both comparisons and so selects the
//     stable profile there. Here an input that is not finite, w* < 0 or h <= 0 never arrives: the
//     sampler marks the lane and the gate refuses the step (`turbulence_lane_inputs.wgsl`, #668).
//     Nothing in this file replaces an invalid value.
//   - Not ported: `hanna1` (386), used by the original when CTL < 0.1, and diffusion above h
//     (`turbulence_above_pbl` 187) and at the mesoscale (229). Owners: #62, #63.
//
// This file has no entry point. The hosts prepend it to a kernel at compile time, so the
// production and validation kernels compile the same functions.

// Lower limit of ust [m/s] in the neutral branch.
const NEUTRAL_USTAR_MIN: f32 = 1.0e-4;
const TLU_MIN: f32 = 10.0;
const TLV_MIN: f32 = 10.0;
const TLW_MIN: f32 = 30.0;
const SIGMA_FLOOR: f32 = 1.0e-2;
// Exponents exactly as the original writes them (#648).
const ONE_THIRD: f32 = 0.33333;
const TWO_THIRDS: f32 = 0.66666;
// Below this 1/L [1/m] the profile is neutral for every mixing height that occurs, so L is not formed.
const NEUTRAL_OLI_THRESHOLD: f32 = 1.0e-5;
// L [m] of a neutral 1/L (interpol_mod.f90:744-748; the original uses it for an exact zero only).
const NEUTRAL_OBUKHOV_LENGTH_M: f32 = 99999.0;

struct HannaParams {
    ust: f32,
    wst: f32,
    ol: f32,
    h: f32,
    zeta: f32,
    sigu: f32,
    sigv: f32,
    sigw: f32,
    dsigwdz: f32,
    dsigw2dz: f32,
    tlu: f32,
    tlv: f32,
    tlw: f32,
    // Zero here. `hanna_params.wgsl` stores the density quotient [1/m] of the lane for the second stage.
    density_quotient: f32,
    pad1: f32,
    pad2: f32,
};

// By the exponent bits, because a compiler may assume that no float is NaN or infinite.
fn are_finite(values: vec4<f32>) -> bool {
    return all((bitcast<vec4<u32>>(values) & vec4<u32>(0x7f800000u)) != vec4<u32>(0x7f800000u));
}

fn obukhov_length_from_inverse(oli: f32) -> f32 {
    if (abs(oli) < NEUTRAL_OLI_THRESHOLD) {
        return NEUTRAL_OBUKHOV_LENGTH_M;
    }
    return 1.0 / oli;
}

fn compute_hanna(ust_in: f32, wst: f32, ol: f32, h: f32, z_in: f32) -> HannaParams {
    var ust = ust_in;
    let z = clamp(z_in, 0.0, h);
    let zeta = clamp(z / h, 0.0, 1.0);

    var sigu: f32;
    var sigv: f32;
    var sigw: f32;
    var dsigwdz: f32;
    var tlu: f32;
    var tlv: f32;
    var tlw: f32;

    if (h / abs(ol) < 1.0) {
        ust = max(ust, NEUTRAL_USTAR_MIN);
        let corr = z / ust;
        sigu = SIGMA_FLOOR + 2.0 * ust * exp(-3.0e-4 * corr);
        sigw = 1.3 * ust * exp(-2.0e-4 * corr);
        dsigwdz = -2.0e-4 * sigw;
        sigw = sigw + SIGMA_FLOOR;
        sigv = sigw;

        tlu = 0.5 * z / sigw / (1.0 + 1.5e-3 * corr);
        tlv = tlu;
        tlw = tlu;
    } else if (ol < 0.0) {
        sigu = SIGMA_FLOOR + ust * pow(12.0 - 0.5 * h / ol, ONE_THIRD);
        sigv = sigu;

        let sigw_sq = 1.2 * wst * wst * (1.0 - 0.9 * zeta) * pow(zeta, TWO_THIRDS)
            + (1.8 - 1.4 * zeta) * ust * ust;
        sigw = sqrt(sigw_sq) + SIGMA_FLOOR;

        dsigwdz = 0.5 / sigw / h
            * (-1.4 * ust * ust
                + wst * wst * (0.8 * pow(max(zeta, 1.0e-3), -ONE_THIRD) - 1.8 * pow(zeta, TWO_THIRDS)));

        tlu = 0.15 * h / sigu;
        tlv = tlu;
        if (z < abs(ol)) {
            tlw = 0.1 * z / (sigw * (0.55 - 0.38 * abs(z / ol)));
        } else if (zeta < 0.1) {
            tlw = 0.59 * z / sigw;
        } else {
            tlw = 0.15 * h / sigw * (1.0 - exp(-5.0 * zeta));
        }
    } else {
        sigu = SIGMA_FLOOR + 2.0 * ust * (1.0 - zeta);
        sigv = SIGMA_FLOOR + 1.3 * ust * (1.0 - zeta);
        sigw = sigv;
        dsigwdz = -1.3 * ust / h;

        tlu = 0.15 * h / sigu * sqrt(zeta);
        tlv = 0.467 * tlu;
        tlw = 0.1 * h / sigw * pow(zeta, 0.8);
    }

    tlu = max(tlu, TLU_MIN);
    tlv = max(tlv, TLV_MIN);
    tlw = max(tlw, TLW_MIN);

    if (dsigwdz == 0.0) {
        dsigwdz = 1.0e-10;
    }

    let dsigw2dz = 2.0 * sigw * dsigwdz;
    return HannaParams(
        ust, wst, ol, h,
        zeta, sigu, sigv, sigw,
        dsigwdz, dsigw2dz, tlu, tlv,
        tlw, 0.0, 0.0, 0.0
    );
}

// Vertical profile only, at a new height inside the current step.
fn hanna_short_w(ust_in: f32, wst: f32, ol: f32, h: f32, z_in: f32,
                 out_sigw: ptr<function, f32>,
                 out_dsigwdz: ptr<function, f32>,
                 out_tlw: ptr<function, f32>) {
    var ust = ust_in;
    let z = clamp(z_in, 0.0, h);
    let zeta = clamp(z / h, 0.0, 1.0);

    var sigw: f32;
    var dsigwdz: f32;
    var tlw: f32;

    if (h / abs(ol) < 1.0) {
        ust = max(ust, NEUTRAL_USTAR_MIN);
        let corr = z / ust;
        let sigw_over_ust = 1.3 * exp(-2.0e-4 * corr);
        dsigwdz = -2.0e-4 * sigw_over_ust;
        sigw = sigw_over_ust * ust + SIGMA_FLOOR;
        tlw = 0.5 * z / sigw / (1.0 + 1.5e-3 * corr);
    } else if (ol < 0.0) {
        let sigw_sq = 1.2 * wst * wst * (1.0 - 0.9 * zeta) * pow(zeta, TWO_THIRDS)
            + (1.8 - 1.4 * zeta) * ust * ust;
        sigw = sqrt(sigw_sq) + SIGMA_FLOOR;
        dsigwdz = 0.5 / sigw / h
            * (-1.4 * ust * ust
                + wst * wst * (0.8 * pow(max(zeta, 1.0e-3), -ONE_THIRD)
                    - 1.8 * pow(zeta, TWO_THIRDS)));
        if (z < abs(ol)) {
            tlw = 0.1 * z / (sigw * (0.55 - 0.38 * abs(z / ol)));
        } else if (zeta < 0.1) {
            tlw = 0.59 * z / sigw;
        } else {
            tlw = 0.15 * h / sigw * (1.0 - exp(-5.0 * zeta));
        }
    } else {
        sigw = SIGMA_FLOOR + 1.3 * ust * (1.0 - zeta);
        dsigwdz = -1.3 * ust / h;
        tlw = 0.1 * h / sigw * pow(zeta, 0.8);
    }

    tlw = max(tlw, TLW_MIN);
    if (dsigwdz == 0.0) { dsigwdz = 1.0e-10; }

    *out_sigw = sigw;
    *out_dsigwdz = dsigwdz;
    *out_tlw = tlw;
}
