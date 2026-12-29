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
//
// Candidate differences:
//   - The candidate limits ust in every branch (original: neutral only), limits h to 1 m and
//     z to [0, h], and replaces non-finite results. L = +inf stands for a neutral 1/L.
//   - Not ported: `hanna1` (386), used by the original when CTL < 0.1, and diffusion above h
//     (`turbulence_above_pbl` 187) and at the mesoscale (229). Owners: #62, #63.
//
// This file has no entry point. The hosts prepend it to a kernel at compile time, so the
// production and validation kernels compile the same functions.

const USTAR_MIN: f32 = 1.0e-4;
const TLU_MIN: f32 = 10.0;
const TLV_MIN: f32 = 10.0;
const TLW_MIN: f32 = 30.0;
const SIGMA_FLOOR: f32 = 1.0e-2;
const H_MIN: f32 = 1.0;
// Exponents exactly as the original writes them (#648).
const ONE_THIRD: f32 = 0.33333;
const TWO_THIRDS: f32 = 0.66666;
const NEUTRAL_OLI_THRESHOLD: f32 = 1.0e-5;
const F32_MAX_FINITE: f32 = 3.4028235e38;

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
    pad0: f32,
    pad1: f32,
    pad2: f32,
};

fn is_finite_scalar(value: f32) -> bool {
    return (value == value) && (abs(value) <= F32_MAX_FINITE);
}

fn obukhov_length_from_inverse(oli: f32) -> f32 {
    if (abs(oli) < NEUTRAL_OLI_THRESHOLD) {
        // WGSL/Naga rejects `inf` as a compile-time constant on some toolchains.
        // Materialize +inf from IEEE-754 bits at runtime.
        return bitcast<f32>(0x7f800000u);
    }
    return 1.0 / oli;
}

fn compute_hanna(ust_in: f32, wst_in: f32, ol_in: f32, h_in: f32, z_in: f32) -> HannaParams {
    var ust = max(ust_in, USTAR_MIN);
    var wst = max(wst_in, 0.0);
    var h = max(h_in, H_MIN);
    var z = clamp(z_in, 0.0, h);
    let ol = ol_in;
    let zeta = clamp(z / h, 0.0, 1.0);

    var sigu: f32;
    var sigv: f32;
    var sigw: f32;
    var dsigwdz: f32;
    var tlu: f32;
    var tlv: f32;
    var tlw: f32;

    if (!is_finite_scalar(ol) || ol == 0.0 || h / abs(ol) < 1.0) {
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

    if (!is_finite_scalar(sigu) || sigu <= 0.0) {
        sigu = SIGMA_FLOOR;
    }
    if (!is_finite_scalar(sigv) || sigv <= 0.0) {
        sigv = SIGMA_FLOOR;
    }
    if (!is_finite_scalar(sigw) || sigw <= 0.0) {
        sigw = SIGMA_FLOOR;
    }
    if (!is_finite_scalar(tlu)) {
        tlu = TLU_MIN;
    }
    if (!is_finite_scalar(tlv)) {
        tlv = TLV_MIN;
    }
    if (!is_finite_scalar(tlw)) {
        tlw = TLW_MIN;
    }
    if (!is_finite_scalar(dsigwdz)) {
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
fn hanna_short_w(ust_in: f32, wst_in: f32, ol: f32, h_in: f32, z_in: f32,
                 out_sigw: ptr<function, f32>,
                 out_dsigwdz: ptr<function, f32>,
                 out_tlw: ptr<function, f32>) {
    let ust = max(ust_in, USTAR_MIN);
    let wst = max(wst_in, 0.0);
    let h = max(h_in, H_MIN);
    let z = clamp(z_in, 0.0, h);
    let zeta = clamp(z / h, 0.0, 1.0);

    var sigw: f32;
    var dsigwdz: f32;
    var tlw: f32;

    if (!is_finite_scalar(ol) || ol == 0.0 || h / abs(ol) < 1.0) {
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
    if (!is_finite_scalar(sigw) || sigw <= 0.0) { sigw = SIGMA_FLOOR; }
    if (!is_finite_scalar(tlw)) { tlw = TLW_MIN; }
    if (!is_finite_scalar(dsigwdz)) { dsigwdz = 1.0e-10; }

    *out_sigw = sigw;
    *out_dsigwdz = dsigwdz;
    *out_tlw = tlw;
}
