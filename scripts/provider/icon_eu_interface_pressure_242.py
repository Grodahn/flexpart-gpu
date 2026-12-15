#!/usr/bin/env python3
"""Offline evidence for the #242 ICON-EU interface-pressure research decision.

The tool reads the seven complete columns retained by #231
(fixtures/meteorology/icon-eu-vertical-231-v1/decoded-evidence.json), verifies
that artifact's pinned LF SHA-256, and evaluates every candidate interface
(half-level) pressure derivation on the real HHL geometry. It downloads and
decodes nothing, builds no canonical snapshot, and is not imported by
production code.

The ICON reference relations come from ICON `mo_nh_diagnose_pres_temp.f90`
`diag_pres` (public tag icon-2024.10-public, commit a1324166, lines 260-306):

    pres_ifc(nlev+1) = pres_sfc
    pres_ifc(k) = pres_ifc(k+1) * exp(-grav/rd * ddqz_z_full(k) / tempv(k))
    pres(k)     = sqrt(pres_ifc(k) * pres_ifc(k+1))

Indices here are 0-based and top-down: half level i = 0..74 (HHL[i]); full
level k = 0..73 is the layer between half levels k and k+1. The 1-based ICON /
GRIB level number is index + 1.

No candidate is used as a reference for another. Pairwise differences are
reported as spreads, never as errors.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path("fixtures/meteorology/icon-eu-interface-pressure-242-v1")
EVIDENCE_PATH = FIXTURE / "evidence.json"
DECISION_PATH = FIXTURE / "decision.json"
SOURCE_PATH = Path("fixtures/meteorology/icon-eu-vertical-231-v1/decoded-evidence.json")
# Pinned by fixtures/meteorology/icon-eu-vertical-231-v1/decision.json.
SOURCE_SHA256_LF = "6547e77ea8a33a3aecc7028934ae5e76359e22aadc661037c57b4155a5f3ace9"

HALF_LEVELS = 75
FULL_LEVELS = 74
COLUMN_COUNT = 7

# ICON icon-2024.10-public src/shared/mo_physical_constants.f90:96,108,121,148.
GRAV_M_S2 = 9.80665
RD_J_KG_K = 287.04
RV_J_KG_K = 461.51
VTMPC1 = RV_J_KG_K / RD_J_KG_K - 1.0
# FLEXPART 11.1 conv_mod.f90:125-126 (set_conv_top): convection stops at the
# first level whose standard-atmosphere pressure is below 50 hPa.
FLEXPART_CONVECTION_TOP_PA = 5000.0
# Plausibility ceiling for total condensate (qc+qi+qr+qs+qg) used only to
# label residuals that condensate loading cannot explain; 20 g/kg exceeds
# observed column maxima of cloud plus precipitation water.
CONDENSATE_CEILING_KG_KG = 0.02

CANDIDATES = (
    "arithmetic_mean_adjacent_p",
    "geometric_mean_adjacent_p",
    "log_p_linear_in_height",
    "icon_half_layer_from_below",
    "icon_half_layer_from_above",
    "icon_integration_from_ps_tv_from_t_qv",
    "icon_geometric_mean_inverse_from_ps",
)


def sha256_lf(path):
    """SHA-256 of a text artifact after CRLF -> LF normalisation."""
    data = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, indent=1, sort_keys=False)
        handle.write("\n")


def load_source(root=ROOT):
    """Load the #231 evidence, failing closed on any hash or shape drift."""
    path = Path(root) / SOURCE_PATH
    digest = sha256_lf(path)
    if digest != SOURCE_SHA256_LF:
        raise ValueError(f"{SOURCE_PATH.as_posix()}: sha256_lf {digest} != pinned {SOURCE_SHA256_LF}")
    data = json.loads(path.read_text(encoding="utf-8"))
    columns = data.get("columns")
    if not isinstance(columns, list) or len(columns) != COLUMN_COUNT:
        raise ValueError("source must retain exactly 7 complete columns")
    for column in columns:
        validate_column(column)
    return data


def validate_column(column):
    shapes = {"hhl_m": HALF_LEVELS, "p_pa": FULL_LEVELS, "t_k": FULL_LEVELS, "qv_kg_kg": FULL_LEVELS}
    for key, size in shapes.items():
        values = column.get(key)
        if not isinstance(values, list) or len(values) != size:
            raise ValueError(f"column {column.get('rule')}: {key} must have {size} values")
    hhl, pressure = column["hhl_m"], column["p_pa"]
    if any(hhl[i] <= hhl[i + 1] for i in range(FULL_LEVELS)):
        raise ValueError(f"column {column['rule']}: HHL must strictly decrease with level index")
    if any(pressure[k] >= pressure[k + 1] for k in range(FULL_LEVELS - 1)):
        raise ValueError(f"column {column['rule']}: P must strictly increase with level index")
    if not pressure[-1] < column["ps_pa"]:
        raise ValueError(f"column {column['rule']}: P(74) must be below PS")
    if hhl[-1] != column["hsurf_m"]:
        raise ValueError(f"column {column['rule']}: HHL(75) must equal HSURF exactly (#231)")


def packing_steps(messages):
    """GRIB2 simple-packing quantisation step 2^E * 10^-D per variable/level."""
    steps = {}
    for message in messages:
        packing = message["packing"]
        step = 2.0 ** packing["binary_scale_factor"] * 10.0 ** (-packing["decimal_scale_factor"])
        if packing["bits_per_value"] == 0:
            step = 0.0  # constant field: every value is the reference value
        steps[(message["variable"], message["level"])] = step
    required = [("PS", None)] + [(name, level) for name in ("P", "T", "QV")
                                 for level in range(1, FULL_LEVELS + 1)]
    required += [("HHL", level) for level in range(1, HALF_LEVELS + 1)]
    missing = [key for key in required if key not in steps]
    if missing:
        raise ValueError(f"missing packing metadata for {missing[:3]}")
    return steps


def virtual_temperature(temperature_k, qv_kg_kg):
    """ICON tempv without condensate loading (QR/QS/QG are not published)."""
    return temperature_k * (1.0 + VTMPC1 * qv_kg_kg)


def half_layer_factor(thickness_m, tv_k):
    """ln(p_full / p_upper_interface) = g dz / (2 Rd Tv) under diag_pres."""
    return GRAV_M_S2 * thickness_m / (2.0 * RD_J_KG_K * tv_k)


def column_geometry(column):
    hhl = column["hhl_m"]
    thickness = [hhl[k] - hhl[k + 1] for k in range(FULL_LEVELS)]
    full_height = [0.5 * (hhl[k] + hhl[k + 1]) for k in range(FULL_LEVELS)]
    tv = [virtual_temperature(column["t_k"][k], column["qv_kg_kg"][k]) for k in range(FULL_LEVELS)]
    return thickness, full_height, tv


def candidate_profiles(column):
    """Every candidate on the 75 half levels; None where a method is undefined."""
    pressure, ps, hhl = column["p_pa"], column["ps_pa"], column["hhl_m"]
    thickness, full_height, tv = column_geometry(column)
    empty = lambda: [None] * HALF_LEVELS  # noqa: E731
    out = {name: empty() for name in CANDIDATES}
    for i in range(1, FULL_LEVELS):
        upper, lower = pressure[i - 1], pressure[i]
        out["arithmetic_mean_adjacent_p"][i] = 0.5 * (upper + lower)
        out["geometric_mean_adjacent_p"][i] = math.sqrt(upper * lower)
    for i in range(HALF_LEVELS):
        # ln P linear in height between the two nearest full levels;
        # extrapolated at the top (levels 1/2) and the surface (73/74).
        k = min(max(i - 1, 0), FULL_LEVELS - 2)
        slope = (math.log(pressure[k + 1]) - math.log(pressure[k])) / (full_height[k + 1] - full_height[k])
        out["log_p_linear_in_height"][i] = math.exp(math.log(pressure[k]) + slope * (hhl[i] - full_height[k]))
    for i in range(FULL_LEVELS):
        out["icon_half_layer_from_below"][i] = pressure[i] * math.exp(-half_layer_factor(thickness[i], tv[i]))
    for i in range(1, HALF_LEVELS):
        k = i - 1
        out["icon_half_layer_from_above"][i] = pressure[k] * math.exp(half_layer_factor(thickness[k], tv[k]))
    integrated, inverse = empty(), empty()
    integrated[-1] = inverse[-1] = ps
    for k in range(FULL_LEVELS - 1, -1, -1):
        integrated[k] = integrated[k + 1] * math.exp(-2.0 * half_layer_factor(thickness[k], tv[k]))
        inverse[k] = pressure[k] ** 2 / inverse[k + 1]
    out["icon_integration_from_ps_tv_from_t_qv"] = integrated
    out["icon_geometric_mean_inverse_from_ps"] = inverse
    return out


def quantile(values, q):
    """Linear-interpolation quantile (numpy default), deterministic."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def stats(values):
    values = list(values)
    if not values:
        raise ValueError("statistics of an empty sample")
    return {
        "count": len(values),
        "min": min(values),
        "p01": quantile(values, 0.01),
        "p50": quantile(values, 0.50),
        "p99": quantile(values, 0.99),
        "max": max(values),
        "max_abs": max(abs(value) for value in values),
    }


def identity_residuals(column, steps):
    """diag_pres self-consistency of the published fields, per interior interface.

    Natively, `from_above(i) == from_below(i)` exactly; their difference uses
    no PS and no candidate. The bound is the first-order effect of GRIB2
    quantisation of P, T, QV and HHL (half a packing step each).
    """
    pressure, hhl = column["p_pa"], column["hhl_m"]
    temperature, qv = column["t_k"], column["qv_kg_kg"]
    thickness, _, tv = column_geometry(column)
    profiles = candidate_profiles(column)

    def ln_bound(k):
        level = k + 1
        factor = half_layer_factor(thickness[k], tv[k])
        d_tv = ((1.0 + VTMPC1 * qv[k]) * steps[("T", level)] / 2.0
                + temperature[k] * VTMPC1 * steps[("QV", level)] / 2.0)
        d_dz = (steps[("HHL", level)] + steps[("HHL", level + 1)]) / 2.0
        return (steps[("P", level)] / 2.0 / pressure[k] + factor * d_tv / tv[k]
                + factor * d_dz / thickness[k])

    rows = []
    for i in range(1, FULL_LEVELS):
        above = profiles["icon_half_layer_from_above"][i]
        below = profiles["icon_half_layer_from_below"][i]
        reference_scale = math.sqrt(above * below)
        residual_ln = math.log(above) - math.log(below)
        bound_ln = ln_bound(i - 1) + ln_bound(i)
        loading = half_layer_factor(thickness[i - 1], tv[i - 1]) + half_layer_factor(thickness[i], tv[i])
        rows.append({
            "half_level": i + 1,
            "height_asl_m": hhl[i],
            "residual_pa": above - below,
            "residual_relative": residual_ln,
            "packing_bound_relative": bound_ln,
            "within_packing_bound": abs(residual_ln) <= bound_ln,
            "condensate_equivalent_kg_kg": abs(residual_ln) / loading,
            "scale_pa": reference_scale,
        })
    k = FULL_LEVELS - 1
    surface_ln = math.log(column["ps_pa"]) - math.log(profiles["icon_half_layer_from_above"][-1])
    surface_bound = steps[("PS", None)] / 2.0 / column["ps_pa"] + ln_bound(k)
    surface = {
        "estimate_minus_ps_pa": profiles["icon_half_layer_from_above"][-1] - column["ps_pa"],
        "residual_relative": -surface_ln,
        "packing_bound_relative": surface_bound,
        "within_packing_bound": abs(surface_ln) <= surface_bound,
    }
    return rows, surface


def inverse_amplification_bound(column, steps):
    """Worst-case first-order packing error of the geometric-mean inverse.

    d A(i) = 2 (P/A(i+1)) dP(i) - (P/A(i+1))^2 d A(i+1); errors alternate in
    sign and accumulate upwards from PS. Returned per half level in Pa.
    """
    pressure = column["p_pa"]
    inverse = candidate_profiles(column)["icon_geometric_mean_inverse_from_ps"]
    bound = [0.0] * HALF_LEVELS
    bound[-1] = steps[("PS", None)] / 2.0
    for k in range(FULL_LEVELS - 1, -1, -1):
        ratio = pressure[k] / inverse[k + 1]
        bound[k] = 2.0 * ratio * steps[("P", k + 1)] / 2.0 + ratio * ratio * bound[k + 1]
    return bound


def layer_pressure_thickness(profile, ps):
    """Delta p of each full layer (Pa); None where a bounding interface is undefined."""
    filled = list(profile)
    filled[-1] = ps  # the surface interface is PS for every consumer (#231)
    return [None if filled[k] is None or filled[k + 1] is None else filled[k + 1] - filled[k]
            for k in range(FULL_LEVELS)]


def convection_requirement(column):
    """Analogue of the levels a FLEXPART convection call reads (conv_mod.f90:116-133, 626-656).

    set_conv_top loops over akz(i), whose index 1 is FLEXPART's artificial
    surface level, so nconvlev = m* + 1 for the first real model level m*
    (bottom-up) below 50 hPa. calcmatrix then reads pconv(1..nconvlev+1)
    (real levels 1..m*+2) and phconv(1..nconvlev+1), whose last entry is the
    upper interface of real level m*+1. Pinned FLEXPART evaluates the 50 hPa
    cut once with akz+bkz*101325; ICON has no A/B, so the column's own P is
    used here. This is an analogue for scoping, not a FLEXPART invocation.
    """
    bottom_up = list(reversed(column["p_pa"]))
    first_below = next((index for index, value in enumerate(bottom_up, start=1)
                        if value < FLEXPART_CONVECTION_TOP_PA), None)
    if first_below is None:
        raise ValueError(f"column {column['rule']}: no full level below the 50 hPa convection cut")
    highest_full_level_icon = max(FULL_LEVELS + 1 - (first_below + 2), 1)
    highest_interface_icon = max(FULL_LEVELS + 1 - (first_below + 1), 1)
    return {
        "first_level_below_50hpa_bottom_up": first_below,
        "nconvlev": first_below + 1,
        "highest_full_level_read_icon": highest_full_level_icon,
        "highest_interface_read_icon": highest_interface_icon,
        "top_interface_1_read": highest_interface_icon == 1,
    }


def analyze_column(column, steps):
    profiles = candidate_profiles(column)
    identity, surface = identity_residuals(column, steps)
    ps = column["ps_pa"]
    monotone = {}
    positive = {}
    for name, profile in profiles.items():
        defined = [value for value in profile if value is not None]
        positive[name] = all(value > 0.0 for value in defined)
        pairs = [(profile[i], profile[i + 1]) for i in range(FULL_LEVELS)
                 if profile[i] is not None and profile[i + 1] is not None]
        monotone[name] = all(upper < lower for upper, lower in pairs)
    # Interleaving with the published full levels: P(k) must lie between its
    # bounding interfaces; a violation is a physically impossible profile.
    interleaved = {}
    for name, profile in profiles.items():
        checks = []
        for k in range(FULL_LEVELS):
            upper = profile[k]
            lower = ps if k == FULL_LEVELS - 1 else profile[k + 1]
            if upper is not None and lower is not None:
                checks.append(upper < column["p_pa"][k] < lower)
        interleaved[name] = all(checks)
    thickness = {name: layer_pressure_thickness(profile, ps) for name, profile in profiles.items()}
    inverse = profiles["icon_geometric_mean_inverse_from_ps"]
    integrated = profiles["icon_integration_from_ps_tv_from_t_qv"]
    alternations = sum(
        1 for k in range(1, FULL_LEVELS)
        if (inverse[k] - integrated[k]) * (inverse[k + 1] - integrated[k + 1]) < 0.0)
    return {
        "rule": column["rule"],
        "index": column["index"],
        "lat_deg": column["lat_deg"],
        "lon_deg": column["lon_deg"],
        "hsurf_m": column["hsurf_m"],
        "ps_pa": ps,
        "candidates_pa": profiles,
        "layer_pressure_thickness_pa": thickness,
        "positive": positive,
        "monotone": monotone,
        "interleaves_full_level_p": interleaved,
        "diag_pres_identity": {
            "interior": identity,
            "fraction_within_packing_bound": sum(row["within_packing_bound"] for row in identity) / len(identity),
            "max_abs_residual_pa": max(abs(row["residual_pa"]) for row in identity),
            "max_condensate_equivalent_kg_kg": max(row["condensate_equivalent_kg_kg"] for row in identity),
            "surface": surface,
        },
        "inverse_packing_amplification_bound_pa": inverse_amplification_bound(column, steps),
        "inverse_minus_integration_sign_alternations": alternations,
        "convection_requirement": convection_requirement(column),
    }


def pairwise_spreads(columns):
    """Signed differences a-b over all defined interior/top interfaces; spreads, not errors."""
    result = {}
    for a_index, a_name in enumerate(CANDIDATES):
        for b_name in CANDIDATES[a_index + 1:]:
            signed, relative, top = [], [], []
            for column in columns:
                a_profile, b_profile = column["candidates_pa"][a_name], column["candidates_pa"][b_name]
                for i in range(HALF_LEVELS - 1):
                    a_value, b_value = a_profile[i], b_profile[i]
                    if a_value is None or b_value is None:
                        continue
                    signed.append(a_value - b_value)
                    relative.append((a_value - b_value) / b_value)
                    if i == 0:
                        top.append(a_value - b_value)
            if not signed:
                continue
            entry = {"signed_pa": stats(signed), "relative": stats(relative)}
            if top:
                entry["top_interface_signed_pa"] = stats(top)
            result[f"{a_name}__minus__{b_name}"] = entry
    return result


def layer_mass_spreads(columns):
    """Relative layer Delta p (= layer mass g^-1) spread per candidate pair."""
    result = {}
    for a_index, a_name in enumerate(CANDIDATES):
        for b_name in CANDIDATES[a_index + 1:]:
            relative, lowest = [], []
            for column in columns:
                a_dp = column["layer_pressure_thickness_pa"][a_name]
                b_dp = column["layer_pressure_thickness_pa"][b_name]
                for k in range(FULL_LEVELS):
                    if a_dp[k] is None or b_dp[k] is None:
                        continue
                    relative.append((a_dp[k] - b_dp[k]) / b_dp[k])
                    if k == FULL_LEVELS - 1:
                        lowest.append((a_dp[k] - b_dp[k]) / b_dp[k])
            if relative:
                result[f"{a_name}__minus__{b_name}"] = {
                    "relative_all_layers": stats(relative),
                    "relative_lowest_layer": stats(lowest),
                }
    return result


ICON_RELATION_CANDIDATES = (
    "icon_half_layer_from_below",
    "icon_half_layer_from_above",
    "icon_integration_from_ps_tv_from_t_qv",
    "icon_geometric_mean_inverse_from_ps",
)
# 1-based half-level bands: horizontally constant HHL (2-13, #231), free
# troposphere, and the lowest 24 terrain-following interfaces.
HEIGHT_BANDS = (("flat_upper_2_13", 2, 13), ("middle_14_50", 14, 50), ("lower_51_74", 51, 74))


def band_summary(columns):
    result = {}
    for name, first, last in HEIGHT_BANDS:
        rows = [row for column in columns for row in column["diag_pres_identity"]["interior"]
                if first <= row["half_level"] <= last]
        result[name] = {
            "samples": len(rows),
            "within_packing_bound": sum(row["within_packing_bound"] for row in rows),
            "residual_pa": stats(row["residual_pa"] for row in rows),
        }
    return result


def column_table(columns):
    """Orography dependence: per-column consistency and candidate envelope."""
    table = []
    for column in columns:
        envelope_icon, envelope_all = [], []
        for i in range(HALF_LEVELS - 1):
            icon = [column["candidates_pa"][name][i] for name in ICON_RELATION_CANDIDATES
                    if column["candidates_pa"][name][i] is not None]
            every = [column["candidates_pa"][name][i] for name in CANDIDATES
                     if column["candidates_pa"][name][i] is not None]
            envelope_icon.append(max(icon) - min(icon))
            envelope_all.append(max(every) - min(every))
        identity = column["diag_pres_identity"]
        table.append({
            "rule": column["rule"],
            "hsurf_m": column["hsurf_m"],
            "fraction_within_packing_bound": identity["fraction_within_packing_bound"],
            "max_abs_identity_residual_pa": identity["max_abs_residual_pa"],
            "surface_identity_minus_ps_pa": identity["surface"]["estimate_minus_ps_pa"],
            "icon_relation_envelope_max_pa": max(envelope_icon),
            "all_candidate_envelope_max_pa": max(envelope_all),
            "top_interface_envelope_pa": envelope_all[0],
        })
    return table


def build_evidence(root=ROOT):
    source = load_source(root)
    steps = packing_steps(source["messages"])
    columns = [analyze_column(column, steps) for column in source["columns"]]
    interior = [row for column in columns for row in column["diag_pres_identity"]["interior"]]
    beyond = [row for row in interior if not row["within_packing_bound"]]
    return {
        "schema": "flexpart-gpu.icon-eu-interface-pressure-evidence",
        "version": 1,
        "issue": 242,
        "status": "DERIVED_EVIDENCE_FROM_PINNED_231_COLUMNS",
        "validation_level": "research: real decoded ICON-EU columns plus ICON-source identities; no oracle, no production path, no GPU",
        "source": {
            "path": SOURCE_PATH.as_posix(),
            "sha256_lf": SOURCE_SHA256_LF,
            "cycle": "2026-11-03T00:00:00Z",
            "column_selection": "the seven deterministic #231 columns (extreme and representative), not a random sample",
        },
        "indexing": "0-based top-down arrays: half level i (GRIB level i+1, HHL[i]); full level k between half levels k and k+1",
        "constants": {
            "grav_m_s2": GRAV_M_S2,
            "rd_j_kg_k": RD_J_KG_K,
            "rv_j_kg_k": RV_J_KG_K,
            "vtmpc1": VTMPC1,
            "flexpart_convection_top_pa": FLEXPART_CONVECTION_TOP_PA,
            "condensate_ceiling_kg_kg": CONDENSATE_CEILING_KG_KG,
        },
        "packing_steps": {
            "P_pa": sorted({steps[("P", level)] for level in range(1, FULL_LEVELS + 1)}),
            "PS_pa": steps[("PS", None)],
            "T_k": sorted({steps[("T", level)] for level in range(1, FULL_LEVELS + 1)}),
            "HHL_m": sorted({steps[("HHL", level)] for level in range(1, HALF_LEVELS + 1)}),
        },
        "candidates": list(CANDIDATES),
        "columns": columns,
        "summary": {
            "diag_pres_identity_interior": {
                "samples": len(interior),
                "within_packing_bound": len(interior) - len(beyond),
                "residual_pa": stats(row["residual_pa"] for row in interior),
                "residual_relative": stats(row["residual_relative"] for row in interior),
                "beyond_bound_condensate_equivalent_kg_kg": stats(
                    row["condensate_equivalent_kg_kg"] for row in beyond),
                "beyond_bound_above_condensate_ceiling": sum(
                    row["condensate_equivalent_kg_kg"] > CONDENSATE_CEILING_KG_KG for row in beyond),
                # Omitted water loading makes Tv(T, QV) too warm, so it can only
                # produce from_above < from_below; positive excess is not condensate.
                "beyond_bound_positive_not_condensate": sum(row["residual_relative"] > 0.0 for row in beyond),
                "per_column_fraction_within_bound": {
                    column["rule"]: column["diag_pres_identity"]["fraction_within_packing_bound"]
                    for column in columns},
                "by_height_band": band_summary(columns),
            },
            "per_column": column_table(columns),
            "diag_pres_identity_surface_pa": stats(
                column["diag_pres_identity"]["surface"]["estimate_minus_ps_pa"] for column in columns),
            "inverse_packing_amplification_bound_pa": stats(
                value for column in columns for value in column["inverse_packing_amplification_bound_pa"]),
            "interface_pairwise_spreads": pairwise_spreads(columns),
            "layer_mass_pairwise_spreads": layer_mass_spreads(columns),
            "all_candidates_positive": all(all(column["positive"].values()) for column in columns),
            "monotone_by_candidate": {
                name: all(column["monotone"][name] for column in columns) for name in CANDIDATES},
            "interleaved_by_candidate": {
                name: all(column["interleaves_full_level_p"][name] for column in columns) for name in CANDIDATES},
            "convection_top_interface_1_read_any_column": any(
                column["convection_requirement"]["top_interface_1_read"] for column in columns),
        },
    }


def check(root=ROOT):
    """Regenerate the evidence and require byte-identical committed JSON."""
    evidence = build_evidence(root)
    committed = json.loads((Path(root) / EVIDENCE_PATH).read_text(encoding="utf-8"))
    if evidence != committed:
        raise ValueError(f"{EVIDENCE_PATH.as_posix()} differs from the regenerated evidence")
    decision = json.loads((Path(root) / DECISION_PATH).read_text(encoding="utf-8"))
    pinned = decision["evidence"]["sha256_lf"]
    actual = sha256_lf(Path(root) / EVIDENCE_PATH)
    if pinned != actual:
        raise ValueError(f"decision pins evidence {pinned}, committed evidence is {actual}")
    return evidence


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    write = sub.add_parser("analyze", help="write the evidence JSON")
    write.add_argument("--output", type=Path, default=ROOT / EVIDENCE_PATH)
    sub.add_parser("check", help="regenerate and compare with the committed evidence")
    args = parser.parse_args(argv)
    if args.command == "analyze":
        args.output.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.output, build_evidence())
        print(f"wrote {args.output} sha256_lf={sha256_lf(args.output)}")
    else:
        check()
        print("evidence matches regeneration and decision pin")
    return 0


if __name__ == "__main__":
    sys.exit(main())
