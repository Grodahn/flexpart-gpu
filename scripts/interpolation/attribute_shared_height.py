#!/usr/bin/env python3
"""Attribute the frozen #311 profile using paired #272/#293/#294 evidence."""
import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import struct
import zipfile

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures"
LEVELS = 138
MEMBER = "1994102321"
PIN = "c70586c2b7f5258850705325881c61f557ea9bd8"
COLUMN = [44, 0]
F32 = struct.Struct("<f")
U32 = struct.Struct("<I")
ORIGINAL_COLUMNS = ("a", "b", "full_a", "full_b", "t", "q", "pressure", "agl", "w_agl", "target")
TRACE_COLUMNS = ("lower_pressure", "pressure", "lower_tv", "tv", "pressure_ratio", "log_pressure",
                 "delta_tv", "tv_ratio", "log_tv")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def f32(value):
    return F32.unpack(F32.pack(value))[0]


def bits(value):
    return U32.unpack(F32.pack(value))[0]


def value(word):
    return F32.unpack(U32.pack(word))[0]


def check_file(path, expected):
    require(digest(path.read_bytes()) == expected, f"source identity mismatch: {path}")


def frozen_evidence():
    geometry_dir = FIXTURES / "etex/m1-native-geometry-v1"
    wind_dir = FIXTURES / "etex/m1-prepared-wind-v1"
    initializer = FIXTURES / "interpolation/shared-height-initializer-v1/hardware-report.json"
    geometry = read(geometry_dir / "handoff.json")
    wind = read(wind_dir / "comparison.json")
    require(wind["native_geometry_artifacts_sha256"] == geometry["artifacts"], "#293/#294 identity")
    for name, expected in geometry["artifacts"].items():
        check_file(geometry_dir / name, expected)
    check_file(wind_dir / "observations.zip", wind["observations_sha256"])
    return initializer, geometry_dir, wind_dir, wind


def original_observation(directory):
    raw = (directory / "original.f32").read_bytes()
    require(raw == (directory / "instrumented/original.f32").read_bytes(),
            "trace changes original reader/geometry output bits")
    receipts = dict(line.split("  ", 1)[::-1] for line in (directory / "run.sha256").read_text().splitlines())
    require({"oracle", "original.f32", "trace.txt", "compiler.txt", "instrumented/oracle",
             "instrumented/verttransform_mod.o", "instrumented/verttransform_mod.f90"} <= receipts.keys(),
            "incomplete original run receipt")
    for name in ("oracle", "original.f32", "trace.txt", "compiler.txt", "instrumented/oracle",
                 "instrumented/verttransform_mod.o", "instrumented/verttransform_mod.f90"):
        check_file(directory / name, receipts[name])
    return decode_original(raw, (directory / "trace.txt").read_text())


def decode_original(raw, trace_text):
    """Decode the #311 probe words and trace operands, independent of the release that wrote them."""
    data = struct.unpack(f"<{7 + LEVELS * len(ORIGINAL_COLUMNS)}I", raw)
    surface = dict(zip(("pressure", "terrain", "t2m", "td2m", "ew", "r_air", "ga"), data[:7]))
    source = dict(zip(ORIGINAL_COLUMNS, zip(*[iter(data[7:])] * LEVELS)))
    require(source["target"] == source["agl"], "original target or datum differs from native AGL")
    trace = []
    for line in trace_text.splitlines():
        prefix, slot, *operands = line.split()
        columns = TRACE_COLUMNS if trace else ("tv",)
        require(prefix == "TRACE311" and int(slot) == len(trace) + 1 and len(operands) == len(columns),
                "trace level or shape mismatch")
        trace.append(dict(zip(columns, [int(word, 16) for word in operands])))
    require(len(trace) == LEVELS, "incomplete original trace")
    for k in range(1, LEVELS):
        row = trace[k]
        require(row["lower_pressure"] == source["pressure"][k-1]
                and row["pressure"] == source["pressure"][k]
                and row["lower_tv"] == trace[k-1]["tv"], "original trace operands lose continuity")
    return surface, source, trace


def candidate_observation(candidate, baseline, historical, wind, *, refreshed=False, pin=PIN):
    """Gate a candidate profile; ``pin`` is the commit of the release the #272 baseline compared."""
    require(candidate["selected_xy_zero_based"] == COLUMN and candidate["device_status"] == [2, 44],
            "wrong candidate column or device status")
    require(candidate["datum"] == "agl" and candidate["ordering"] == "surface_to_top",
            "wrong candidate datum or ordering")
    require(candidate["downstream_same_target_buffer"], "candidate target handoff missing")
    case = baseline["cases"]["era5"]
    require(baseline["gpu_evidence"]["execution"]["calculation_path"] == "wgsl_device"
            and baseline["gpu_evidence"]["execution"]["status"] == "passed"
            and baseline["gpu_evidence"]["oracle"]["revision"] == pin, "invalid GPU or oracle status")
    require(baseline["gpu_evidence"]["execution"]["adapter"]
            == historical["gpu_evidence"]["execution"]["adapter"], "hardware differs from #272")
    expected_source = (wind["candidate"]["target"]["identity"]["initial_source"] if refreshed
                       else historical["cases"]["era5"]["target"]["initial_source"])
    require(candidate["upload_sha256"] == case["target"]["initial_source"]["input_sha256"]
            == expected_source["input_sha256"],
            "wrong source upload")
    require(baseline["gpu_evidence"]["candidate"]["shader_sha256"]
            == historical["gpu_evidence"]["candidate"]["shader_sha256"], "initializer shader differs")
    if not refreshed:
        require(case["target_height_sha256"] == historical["cases"]["era5"]["target_height_sha256"]
                and case["heights"] == historical["cases"]["era5"]["heights"], "#272 target differs")
    require(case["target_height_sha256"] == wind["candidate"]["target"]["height_sha256"],
            "#294 target differs")
    rows = candidate["rows"]
    require(len(rows) == LEVELS, "candidate height profile is incomplete")
    for k, row in enumerate(rows):
        require(row["slot"] == k and row["interface"][0] == LEVELS - 1 - k, "wrong interface level")
        valid_level = row["level"] is None if k == 0 else row["level"][0] == LEVELS - 1 - k
        require(valid_level, "wrong model level")
        require(row["normalized_height_bits"] == row["device_height_bits"]
                == bits(case["heights"][k]["gpu_m_agl"]), "upload/device target bits differ")
        require(row["device_height_bits"] == (row["level"][4] if k else 0), "wrong native AGL input")
        if k:
            require(bits(value(row["level"][4]) + value(candidate["surface_bits"][1])) == row["level"][5],
                    "wrong native ASL conversion")
    target_words = [row["device_height_bits"] for row in rows]
    require(digest(struct.pack(f"<{LEVELS}I", *target_words)) == case["target_height_sha256"],
            "candidate target digest differs")
    return rows, case


def surface_virtual_temperature(t, dew, p):
    y = f32(f32(373.16) / dew)
    exponent = f32(f32(-7.90298) * f32(y - 1))
    exponent = f32(exponent + f32(f32(f32(5.02808) * f32(0.43429)) * f32(math.log(y))))
    c = f32(f32(1 - f32(1 / y)) * f32(11.344))
    c = f32(f32(f32(-1.3816) * f32(f32(10 ** c) - 1)) / 1e7)
    d = f32(f32(1 - y) * f32(3.49149))
    d = f32(f32(f32(8.1328) * f32(f32(10 ** d) - 1)) / 1e3)
    exponent = f32(exponent + f32(c + d))
    ew = f32(f32(101324.6) * f32(10 ** exponent))
    return ew, f32(t * f32(1 + f32(f32(f32(0.378) * ew) / p)))


def layer(p0, p1, tv0, tv1, scale, height, logs=None, precision=f32, contracted=False):
    ratio = precision(p0 / p1)
    log_p = precision(math.log(ratio)) if logs is None else logs[0]
    delta = precision(tv1 - tv0)
    tv_ratio = precision(tv1 / tv0)
    log_tv = precision(math.log(tv_ratio)) if logs is None else logs[1]
    near_isothermal = abs(delta) <= f32(0.2)
    numerator = precision(scale * log_p)
    multiplier = tv1 if near_isothermal else delta
    product = precision(numerator * multiplier)
    thickness = product if near_isothermal else precision(product / log_tv)
    accumulated = f32(height + thickness)
    if contracted and near_isothermal:
        accumulated = f32(height + numerator * multiplier)
    return accumulated, {
        "lower_pressure": p0, "pressure": p1, "lower_tv": tv0, "tv": tv1, "pressure_ratio": ratio,
        "log_pressure": log_p, "delta_tv": delta, "tv_ratio": tv_ratio, "log_tv": log_tv,
        "thickness_m": thickness, "previous_height_m": height, "near_isothermal": near_isothermal,
    }


def attribution(surface, source, trace, candidate, rows, case):
    ps, terrain, t2m, td2m, r_air, ga = map(value, candidate["surface_bits"])
    require(bits(ps) == surface["pressure"] == bits(case["selected_pressure_pa"]), "surface pressure mismatch")
    require((bits(t2m), bits(td2m)) == (surface["t2m"], surface["td2m"]), "surface thermodynamics mismatch")
    require((bits(r_air), bits(ga)) == (surface["r_air"], surface["ga"]), "constants mismatch")
    scale = f32(r_air / ga)
    ew, surface_tv = surface_virtual_temperature(t2m, td2m, ps)
    coefficients = [list(map(value, row["interface"][1:3])) for row in rows]
    interfaces = [value(row["interface"][3]) for row in rows]
    require(all((bits(a), bits(b)) == (source["a"][k], source["b"][k])
                for k, (a, b) in enumerate(coefficients)), "native A/B source or layout differs")
    normal_p = [ps] + [value(row["level"][3]) for row in rows[1:]]
    normal_tv = [surface_tv]
    reader_thermodynamics_tv = [surface_tv]
    original_p = list(map(value, source["pressure"]))
    original_tv = [value(r["tv"]) for r in trace]
    folded = [ps]
    require([bits(f32(a + f32(b * ps))) for a, b in coefficients]
            == [bits(p) for p in interfaces], "candidate interface pressure replay changes bits")
    fused_faces = [f32(a + b * ps) for a, b in coefficients]
    fused_p = [ps]
    for k in range(1, LEVELS):
        _, t, q, _, _, _ = rows[k]["level"]
        reader_thermodynamics_tv.append(f32(value(source["t"][k]) *
            f32(1 + f32(f32(0.608) * value(source["q"][k])))))
        normal_tv.append(f32(value(t) * f32(1 + f32(f32(0.608) * value(q)))))
        a0, b0 = coefficients[k-1]
        a1, b1 = coefficients[k]
        a = f32(f32(a0 + a1) * 0.5)
        b = f32(f32(b0 + b1) * 0.5)
        require((bits(a), bits(b)) == (source["full_a"][k], source["full_b"][k]), "original coefficient averaging differs")
        folded.append(f32(a + f32(b * ps)))
        require(bits(f32(f32(interfaces[k-1] + interfaces[k]) * 0.5)) == bits(normal_p[k]),
                "candidate full pressure replay differs")
        fused_p.append(f32(f32(fused_faces[k-1] + fused_faces[k]) * 0.5))
    require(folded == original_p, "coefficient-first evaluation differs from original observed pressure")
    variants = {
        "candidate_replay": (normal_p, normal_tv),
        "original_pressure": (original_p, normal_tv),
        "coefficients_first": (folded, normal_tv),
        "original_virtual_temperature": (normal_p, original_tv),
        "original_native_t_q": (normal_p, reader_thermodynamics_tv),
        "original_surface_virtual_temperature": (normal_p, [original_tv[0], *normal_tv[1:]]),
        "original_pressure_and_virtual_temperature": (original_p, original_tv),
        "original_operands_and_logged_values": (original_p, original_tv),
        "f64_integration": (normal_p, normal_tv),
        "contracted_interface_pressure": (fused_p, normal_tv),
        "contracted_accumulation": (normal_p, normal_tv),
    }
    heights = dict.fromkeys(variants, 0.0)
    output = []
    first = "surface_virtual_temperature" if bits(surface_tv) != trace[0]["tv"] else None
    first_input = None
    for k, row in enumerate(rows):
        oracle_bits = source["target"][k]
        oracle = value(oracle_bits)
        candidate_bits = row["device_height_bits"]
        actual = value(candidate_bits)
        require(oracle_bits == bits(case["heights"][k]["oracle_m_agl"]), "genuine reader and #272 original differ")
        signed = actual - oracle
        operands = None
        local = None
        matched_log_deltas = None
        stage = None
        if k:
            original_logs = tuple(value(trace[k][name]) for name in ("log_pressure", "log_tv"))
            matched_log_deltas = {
                kind: bits(math.log(value(trace[k][f"{kind}_ratio"]))) - trace[k][f"log_{kind}"]
                for kind in ("pressure", "tv")
            }
            for name, position in (("t", 1), ("q", 2)):
                if first_input is None and row["level"][position] != source[name][k]:
                    first_input = {"slot": k, "quantity": name}
            for name, (pressures, temperatures) in variants.items():
                logs = original_logs if name == "original_operands_and_logged_values" else None
                precision = float if name == "f64_integration" else f32
                heights[name], computed = layer(
                    pressures[k-1], pressures[k], temperatures[k-1], temperatures[k],
                    r_air / ga if precision is float else scale, heights[name], logs, precision,
                    contracted=name == "contracted_accumulation")
                if name == "candidate_replay":
                    operands = {key: bits(computed[key]) for key in TRACE_COLUMNS}
                    operands["thickness"] = bits(computed["thickness_m"])
                    operands["previous_height"] = bits(computed["previous_height_m"])
                    operands["near_isothermal"] = computed["near_isothermal"]
            _, original_layer = layer(original_p[k-1], original_p[k], original_tv[k-1], original_tv[k],
                                      scale, value(source["target"][k-1]), original_logs)
            previous_oracle = value(source["target"][k-1])
            local = {
                "original_thickness_replayed_m": original_layer["thickness_m"],
                "candidate_thickness_replayed_m": value(operands["thickness"]),
                "previous_observed_residual_m": output[-1]["signed_error_m"],
                "local_replayed_thickness_delta_m": value(operands["thickness"]) - original_layer["thickness_m"],
                "local_observed_height_increment_delta_m": signed - output[-1]["signed_error_m"],
                "original_accumulation_rounding_m": (oracle - previous_oracle) - original_layer["thickness_m"],
                "candidate_accumulation_rounding_m":
                    (actual - output[-1]["candidate_m_agl"]) - value(operands["thickness"]),
            }
            stage = next((name for name in TRACE_COLUMNS if operands[name] != trace[k][name]), None)
            if first is None:
                first = stage
        require(bits(heights["candidate_replay"]) == candidate_bits, f"candidate replay differs at slot {k}")
        require(bits(heights["original_operands_and_logged_values"]) == oracle_bits,
                f"observed-original-operand replay differs at slot {k}")
        output.append({
            "slot": k, "fortran_level": k+1, "native_model_level": LEVELS-k if k else None,
            "original_m_agl": oracle, "candidate_m_agl": actual,
            "original_f32_bits": oracle_bits, "candidate_f32_bits": candidate_bits,
            "signed_error_m": signed, "absolute_error_m": abs(signed),
            "signed_relative_error": signed / oracle if oracle else None, "ulp_distance": abs(candidate_bits-oracle_bits),
            "first_divergent_stage_up_to_slot": first,
            "first_differing_layer_operand": stage,
            "first_differing_native_t_q_input_up_to_slot": first_input,
            "matched_operand_log_bit_deltas": matched_log_deltas,
            "original_operands_bits": trace[k], "candidate_replay_operands_bits": operands,
            "original_native_bits": {name: words[k] for name, words in source.items()},
            "candidate_native_bits": row,
            "layer_budget": local,
            "diagnostic_variants": {name: {"height_m": height, "effect_vs_replay_m": height-heights["candidate_replay"],
                                           "residual_vs_original_m": height-oracle}
                                    for name, height in heights.items()},
        })
    return output, {"original_bits": surface, "candidate_bits": candidate["surface_bits"],
                    "candidate_vapor_pressure_replay_bits": bits(ew),
                    "candidate_surface_tv_replay_bits": bits(surface_tv), "scale_bits": bits(scale),
                    "terrain_asl_candidate_m": terrain}


def csv_index(archive, level_field):
    with zipfile.ZipFile(archive) as zipped, zipped.open("points.csv") as data:
        return {(r["member"], int(r["x"]), int(r["y"]), r["quantity"], r[level_field]): r
                for r in csv.DictReader(io.TextIOWrapper(data, encoding="utf-8"))}


def wind_sensitivity(geometry_dir, wind_dir, wind, heights):
    geometry = csv_index(geometry_dir / "points.zip", "level_top_down")
    winds = csv_index(wind_dir / "observations.zip", "slot")
    selection = [(MEMBER, 24, 20, "shared_v", 4)]
    selection += [("1994102403", x, y, "shared_u", 2) for x in (24, 25) for y in (20, 21)]
    result = []
    for member, x, y, quantity, slot in selection:
        require(member == MEMBER or slot in wind["sampled_slots_by_member"][member], "wrong frozen query slot")
        point = winds[member, x, y, quantity, str(slot)]
        require(point["within_policy"] == "False", "wind control does not exceed frozen policy")
        profile = [(float(r["candidate"]), int(k)) for (m, cx, cy, q, k), r in geometry.items()
                   if (m, cx, cy, q) == (member, x, y, "center_agl")]
        require(len(profile) == 137, "incomplete candidate wind source column")
        z_gpu = heights[slot]["candidate_m_agl"]
        z_orig = heights[slot]["original_m_agl"]
        lower, li = max((z, i) for z, i in profile if z < min(z_orig, z_gpu))
        upper, ui = min((z, i) for z, i in profile if z > max(z_orig, z_gpu))
        require(not any(min(z_orig, z_gpu) <= z <= max(z_orig, z_gpu) for z, _ in profile),
                "counterfactual crosses a native bracket")
        native = quantity.replace("shared_", "native_")
        lo = float(winds[member, x, y, native, str(li)]["candidate"])
        hi = float(winds[member, x, y, native, str(ui)]["candidate"])
        delta = (hi - lo) / (upper - lower) * (z_orig - z_gpu)
        observed = float(point["signed_error"])
        corrected = float(point["candidate"]) + delta
        limit = 1e-6 + 1e-5 * max(abs(corrected), abs(float(point["original"])))
        result.append({"member": member, "x": x, "y": y, "slot": slot, "quantity": quantity,
                       "candidate_native_indices": [li, ui], "candidate_bracket_agl_m": [lower, upper],
                       "candidate_bracket_wind_m_s": [lo, hi], "observed_signed_error_m_s": observed,
                       "target_only_adjustment_m_s": delta, "observed_error_fraction_removed": -delta/observed,
                       "remaining_signed_error_m_s": observed + delta, "counterfactual_limit_m_s": limit,
                       "within_counterfactual_limit": abs(observed + delta) <= limit})
    return result


def summarize(rows):
    return {name: {
        "max_absolute_residual_m": max(abs(r["diagnostic_variants"][name]["residual_vs_original_m"]) for r in rows),
        "nonzero_residual_slots": sum(r["diagnostic_variants"][name]["residual_vs_original_m"] != 0 for r in rows),
    } for name in rows[0]["diagnostic_variants"]}


def replay_receipts(geometry_dir, wind, geometry_path, wind_path):
    geometry = read(geometry_path)
    wind_replay = read(wind_path)
    require(geometry["state"] == "EQUIVALENT"
            and geometry["points_sha256"] == digest((geometry_dir / "points.zip").read_bytes()),
            "#293 comparison did not reproduce frozen native observations")
    require(wind_replay["state"] == wind["state"] == "INPUT_MISMATCH"
            and wind_replay["raw_sha256"] == wind["raw_sha256"]
            and wind_replay["reproduced_raw_observations"],
            "#294 paired comparison did not reproduce frozen wind observations")
    return {"293": geometry["state"], "294": wind_replay["state"]}


def generate(args):
    initializer, geometry_dir, wind_dir, wind = frozen_evidence()
    candidate = read(args.candidate)
    baseline = read(args.baseline)
    rows, case = candidate_observation(candidate, baseline, read(initializer), wind)
    surface, original, trace = original_observation(args.original)
    heights, thermodynamics = attribution(surface, original, trace, candidate, rows, case)
    identical_hash = digest(struct.pack(f"<{LEVELS}I", *original["target"]))
    require(identical_hash == candidate["identical_profile_device_height_sha256"],
            "identical-profile device control failed")
    for name, expected in wind["raw_sha256"].items():
        directory = args.original_wind if name.endswith(".original.f32") else args.candidate_wind
        check_file(directory / name, expected)
    return {
        "schema": "flexpart-gpu.shared-height-numerical-attribution.v1", "case_id": wind["case_id"],
        "member": MEMBER, "selected_xy_zero_based": COLUMN, "datum": "agl", "original_revision": PIN,
        "candidate_revision": baseline["gpu_evidence"]["candidate"]["revision"],
        "candidate_executable_sha256": digest(args.candidate_executable.read_bytes()),
        "candidate_rustc": args.rustc_version.read_text().splitlines(),
        "adapter": baseline["gpu_evidence"]["execution"]["adapter"], "device_status": candidate["device_status"],
        "upload_sha256": candidate["upload_sha256"], "target_sha256": case["target_height_sha256"],
        "identical_profile_device_height_sha256": identical_hash,
        "original_executable_sha256": digest((args.original / "oracle").read_bytes()),
        "original_instrumented_executable_sha256": digest((args.original / "instrumented/oracle").read_bytes()),
        "original_reader_source_receipt": baseline["original_inputs"]["source"],
        "prepared_wind_replayed_raw_sha256": wind["raw_sha256"],
        "paired_replays": replay_receipts(geometry_dir, wind, args.geometry_comparison, args.wind_comparison),
        "baseline_272_controls": {name: baseline["cases"][name]["status"] for name in ("ordering", "first", "no_match")},
        "baseline_272_canonical_queries": len(baseline["canonical_queries"]),
        "initializer_shader_sha256": baseline["gpu_evidence"]["candidate"]["shader_sha256"],
        "historical_272_sha256": digest(initializer.read_bytes()),
        "native_geometry_artifacts_sha256": wind["native_geometry_artifacts_sha256"],
        "prepared_wind_comparison_sha256": digest((wind_dir / "comparison.json").read_bytes()),
        "original_observation_sha256": digest((args.original / "original.f32").read_bytes()),
        "original_trace_sha256": digest((args.original / "trace.txt").read_bytes()),
        "original_compiler": (args.original / "compiler.txt").read_text().splitlines()[0],
        "surface_thermodynamics": thermodynamics, "heights": heights,
        "summary": summarize(heights),
        "assessment": {
            "demonstrated": ["full_level_pressure_operation_order", "bitwise_initializer_copy"],
            "experimental": ["log_rounding_on_matched_operands_explains_diagnostic_residue",
                             "selected_target_only_wind_sensitivity"],
            "unresolved": ["specific_math_library_instructions_causing_log_rounding_difference",
                           "quantitative_generalization_outside_selected_column"],
            "recommended_follow_up": 314,
        },
        "wind_counterfactuals": wind_sensitivity(geometry_dir, wind_dir, wind, heights),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("candidate", "candidate-executable", "rustc-version", "baseline", "original",
                 "original-wind", "candidate-wind", "geometry-comparison", "wind-comparison", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    report = generate(args)
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, indent=2, allow_nan=False, sort_keys=True)
        stream.write("\n")
