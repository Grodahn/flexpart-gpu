#!/usr/bin/env python3
"""Derive and verify the #312 attribution of the residual prepared V exceedances.

``publish`` checks a complete diagnostic run and freezes its raw binary32
observations. ``verify`` recomputes the report offline from those observations
and the immutable #325 fixture. The #184 rule is unchanged; the report never
turns the recorded INPUT_MISMATCH into an acceptance.
"""

import argparse
import io
import json
from pathlib import Path
import sys
import zipfile

import numpy as np

import evidence as ev

FIXTURE = ev.ROOT / "fixtures/etex/m1-v-remap-312-v1"
SCHEMA = "flexpart-gpu.v-remap-312-attribution.v1"
ORIGINS = ("original", "candidate", "narrowed_q")  # T/H index of the device matrix
ROUTINE_REMAPS = ("OO", "CO", "OC", "CC")
DEVICES = {"hardware": "device", "software": "device-warp"}
LANES = 12
FAILING = ((2, 1, 76), (2, 1, 91))  # lane (1994102321, 25, 20), V, zero-based slot
STAGE_VARIANTS = {"original": (0, 0), "candidate": (1, 1)}
HEIGHT_WORDS = ("p_below", "p", "tv_below", "tv", "p_ratio", "log_p_ratio", "tv_difference",
                "tv_ratio", "log_tv_ratio", "height_below", "height")


def lane_key(lane):
    member, column = divmod(int(lane), 4)
    return {"member": ev.MEMBERS[member], "x": ev.COLUMNS[column][0], "y": ev.COLUMNS[column][1]}


def equal(a, b):
    return np.array_equal(np.ascontiguousarray(a).view(np.uint32), np.ascontiguousarray(b).view(np.uint32))


def words(blob, dtype=ev.F32):
    return np.frombuffer(blob, dtype)


def original_matrix(blobs):
    """Decode the genuine 11.2 routine streams into lane-major arrays."""
    result = {"targets": [], "native": [], "fields": [], "surface": [], "heights": [], "remap": []}
    size = ev.LEVELS
    for member in ev.MEMBERS:
        raw = words(blobs[f"original/{member}.original-matrix.f32"])
        ev.require(raw.size == size + 4 * (7 * size + 3) + 48 * size, "original stream length")
        result["targets"].append(raw[:size])
        columns = raw[size:size + 4 * (7 * size + 3)].reshape(4, -1)
        result["native"].append(columns[:, :size])
        result["fields"].append(columns[:, size:3 * size].reshape(4, 2, size))
        result["surface"].append(columns[:, 3 * size:3 * size + 3])
        rest = raw[size + columns.size:]
        result["heights"].append(rest[:16 * size].reshape(4, 4, size))
        result["remap"].append(rest[16 * size:].reshape(4, 4, 2, size))
    ev.require(all(equal(row, result["targets"][0]) for row in result["targets"]), "original target changed")
    return {"target": result["targets"][0], "native": np.concatenate(result["native"]),
            "fields": np.concatenate(result["fields"]), "surface": np.concatenate(result["surface"]),
            "heights": np.concatenate(result["heights"], axis=1), "remap": np.concatenate(result["remap"], axis=1)}


def original_trace(text):
    """Live operands of the instrumented routine: remap words per variant and height words."""
    remap = {name: np.zeros((LANES, 2, ev.LEVELS, 13), np.uint32) for name in ("remap-OO", "remap-CC")}
    height = {name: np.zeros((LANES, ev.LEVELS, 11), np.uint32) for name in ("height-OO", "height-OQ")}
    member = variant = None
    for line in text.splitlines():
        kind, *row = line.split()
        if kind == "VARIANT312":
            member, variant = ev.MEMBERS.index(row[0]), row[1]
        elif kind == "REMAP312":
            component, x, y, slot, bracket = map(int, row[:5])
            lane = 4 * member + ev.COLUMNS.index((x, y))
            remap[variant][lane, component, slot - 1] = [bracket] + [int(word, 16) for word in row[5:17]]
        else:
            x, y, slot = map(int, row[:3])
            height[variant][4 * member + ev.COLUMNS.index((x, y)), slot - 1] = [int(w, 16) for w in row[3:]]
    return remap, height


def device_streams(blobs, name):
    prefix = f"{name}/"
    uv = words(blobs[prefix + "production-uv.f32"]).reshape(3, 3, 2, LANES, ev.LEVELS).transpose(0, 1, 3, 2, 4)
    stages = words(blobs[prefix + "stages.u32"], np.dtype("<u4")).reshape(2, LANES, ev.LEVELS, 20)
    return uv, stages


def summarize(original, values):
    """Unchanged #184 comparison of one variant with the frozen original values."""
    error = values.astype(np.float64) - original
    ratio = np.abs(error) / ev.limit(original, values)
    failing = np.argwhere(ev.outside(original, values))
    return {
        "differing_values": int(np.count_nonzero(error)),
        "outside_policy": {name: int((failing[:, 1] == c).sum()) for c, name in enumerate("uv")},
        "outside_rows": [lane_key(lane) | {"component": "uv"[c], "slot": int(slot)} for lane, c, slot in failing],
        "max_absolute_error_m_s": {name: float(np.abs(error[:, c]).max()) for c, name in enumerate("uv")},
        "max_error_in_limit_units": float(ratio.max()),
        "signed_error_at_failing_rows_m_s": [float(error[row]) for row in FAILING],
    }


def per_column(original, values):
    """Largest signed error of every member, column and component with its slot."""
    error = values.astype(np.float64) - original
    return [lane_key(lane) | {"component": name, "slot": int(slot), "signed_error_m_s": float(error[lane, c, slot])}
            for lane in range(LANES) for c, name in enumerate("uv")
            for slot in (np.abs(error[lane, c]).argmax(),)]


def operation_graph(stages, produced, trace):
    """Compare every isolated WGSL operation with the original routine's live words."""
    bracket = trace[..., 0]
    active = bracket[:, 0] > 0
    # Trace brackets are Fortran indices of the upper centre; device brackets are zero based.
    ev.require(np.array_equal(stages[..., 0][active] + 1, bracket[:, 0][active])
               and np.array_equal(stages[..., 0] > 0, active), "interpolation brackets differ")
    result = {"interpolated_slots": int(active.sum()), "brackets_identical": True, "components": {}}
    shared = {"dz1": (1, 6), "dz2": (2, 7), "denominator": (3, 8)}
    for c, name in enumerate("uv"):
        j = 4 + 8 * c
        graph = shared | {"lower_product": (j, 9), "upper_product": (j + 1, 10), "numerator": (j + 2, 11),
                          "quotient": (j + 5, 12)}
        differing = {}
        maximum = {}
        for operation, (device, original) in graph.items():
            a, b = stages[..., device][active], trace[:, c, :, original][active]
            differing[operation] = int((a != b).sum())
            ordered = [np.where(w >> 31, -(w & 0x7FFFFFFF).astype(np.int64), w.astype(np.int64)) for w in (a, b)]
            maximum[operation] = int(np.abs(ordered[0] - ordered[1]).max())
        output = np.ascontiguousarray(produced[:, c]).view(np.uint32)[active]
        result["components"][name] = {
            "words_differing_from_original": differing, "max_ulp": maximum,
            "first_differing_operation": next((key for key, count in differing.items() if count), None),
            "contracted_numerator_differs_from_rounded_sum": int(
                (stages[..., j + 6][active] != stages[..., j + 5][active]).sum()),
            "production_output_equals": {
                "separate_operations": int((stages[..., j + 5][active] == output).sum()),
                "fma_lower_product": int((stages[..., j + 6][active] == output).sum()),
                "fma_upper_product": int((stages[..., j + 7][active] == output).sum())}}
    return result


def as_float(array):
    return np.ascontiguousarray(array).view(np.float32)


def height_origin(original, heights, parsed_q, narrowed_q, trace):
    """Attribute local native heights to q admission and to the logarithm."""
    q_words = original["fields"][:, 1, 1:]
    ev.require(equal(q_words, narrowed_q), "binary64-narrowed q differs from the original reader")
    lane = FAILING[0][0]
    with_original_q = {name: as_float(trace[name][lane]) for name in ("height-OO", "height-OQ")}
    first = {}
    for index, name in enumerate(HEIGHT_WORDS):
        changed = np.flatnonzero(trace["height-OO"][lane][:, index] != trace["height-OQ"][lane][:, index])
        if name in ("tv", "tv_difference", "tv_ratio", "log_tv_ratio", "height"):
            first[name] = int(changed[0]) if changed.size else None
        elif name in ("p", "p_ratio", "log_p_ratio"):
            ev.require(not changed.size, "q substitution changed pressure operands")

    def distance(values, lanes=slice(None)):
        delta = values[lanes].astype(np.float64) - heights[0][lanes]
        return {"differing_slots": int(np.count_nonzero(delta)), "max_absolute_m": float(np.abs(delta).max())}

    slot = first["height"]
    rows = {name: dict(zip(HEIGHT_WORDS, map(float, values[slot]), strict=True))
            for name, values in with_original_q.items()}
    variants = {"original_routine_original_q": original["heights"][0],
                "original_routine_parsed_q": original["heights"][1],
                "candidate_routine_original_q": heights[2], "candidate_routine_parsed_q": heights[1]}
    return {
        "columns": [lane_key(k) | {
            "q_words_differing": int((parsed_q[k] != narrowed_q[k]).sum()),
            "height_difference": {name: distance(values, k) for name, values in variants.items()}}
            for k in range(LANES)],
        "all_columns": {name: distance(values) for name, values in variants.items()},
        "failing_column": lane_key(lane) | {
            "q_slots_differing": (np.flatnonzero(parsed_q[lane] != narrowed_q[lane]) + 1).tolist(),
            "first_slot_changed_by_parsed_q": first, "amplification_at_first_height": {"slot": slot, **rows}},
        "failing_brackets": [{
            "slot": s, "lower_slot": int(k - 1), "upper_slot": int(k),
            "height_error_m": {name: [float(values[lane][k + d]) - float(heights[0][lane][k + d])
                                      for d in (-1, 0)] for name, values in variants.items()}}
            for (_, _, s), k in ((row, int(np.searchsorted(original["native"][lane], original["target"][row[2]])))
                                 for row in FAILING)],
    }


STAGE_WORDS = ("upper_slot", "dz1", "dz2", "denominator", "lower_product", "upper_product", "numerator", "quotient")
TRACE_WORDS = (0, 6, 7, 8, 9, 10, 11, 12)


def row_words(stages, trace, row):
    """Raw binary32 words of one failing row; the bracket is a zero-based integer."""
    lane, c, slot = row
    j = 4 + 8 * c
    device = stages[lane, slot][[0, 1, 2, 3, j, j + 1, j + 2, j + 5]].tolist()
    original = trace[lane, c, slot][list(TRACE_WORDS)].tolist()
    original[0] -= 1
    return {side: {name: value if name == "upper_slot" else f"{value:08x}"
                   for name, value in zip(STAGE_WORDS, values, strict=True)}
            for side, values in (("original", original), ("wgsl", device))}


def failing_rows(frozen, native, heights, targets, matrix, stages, trace):
    """Paired signed effects at the two exceedances; residuals are measured, not assumed additive."""
    rows = []
    for number, (lane, c, slot) in enumerate(FAILING):
        z = float(targets[0][slot])
        k = int(np.searchsorted(heights[0][lane], targets[0][slot]))
        low, high = (float(native[lane, c, i]) for i in (k - 1, k))
        depth = float(heights[0][lane][k]) - float(heights[0][lane][k - 1])
        slope = (high - low) / depth
        limit = float(ev.limit(frozen[0][lane, c, slot], frozen[1][lane, c, slot]))
        error = {name: matrix[name]["signed_error_at_failing_rows_m_s"][number] for name in matrix}
        total = error["hardware/target=candidate/heights=candidate"]
        rows.append(lane_key(lane) | {
            "component": "uv"[c], "slot": slot, "fortran_slot": slot + 1,
            "target_m_agl": z, "target_identical": equal(targets[0][slot:slot + 1], targets[1][slot:slot + 1]),
            "wind_operands_m_s": [low, high], "layer_depth_m": depth, "wind_shear_per_s": slope,
            "original_m_s": float(frozen[0][lane, c, slot]), "candidate_m_s": float(frozen[1][lane, c, slot]),
            "limit_m_s": limit, "height_error_that_exhausts_limit_m": limit / abs(slope),
            "operation_words": {
                "original_operands": row_words(stages[0], trace["remap-OO"], FAILING[number]),
                "candidate_operands": row_words(stages[1], trace["remap-CC"], FAILING[number])},
            "effects_m_s": {
                "total": total,
                "shared_target": error["original_routine/CO"],
                "local_native_heights": error["original_routine/OC"],
                "wgsl_arithmetic": error["hardware/target=original/heights=original"],
                "interaction": total - error["original_routine/CO"] - error["original_routine/OC"]
                - error["hardware/target=original/heights=original"],
                "logarithm_part_of_native_heights": error["software/target=original/heights=narrowed_q"],
                "residual_with_narrowed_q": error["hardware/target=narrowed_q/heights=narrowed_q"]}})
    return rows


def analyze(blobs, manifest):
    """Pure function of the frozen observations; every mismatch in identity or coverage raises."""
    ev.require(set(blobs) == set(manifest["observations_sha256"]), "observation inventory")
    for name, blob in blobs.items():
        ev.require(ev.hashlib.sha256(blob).hexdigest() == manifest["observations_sha256"][name],
                   f"changed observation: {name}")
    frozen_original, frozen_candidate, native = (a.reshape(LANES, 2, ev.LEVELS) for a in ev.frozen_wind())
    frozen_heights = ev.frozen_heights().reshape(2, LANES, ev.LEVELS)
    frozen_targets = ev.frozen_targets()
    original = original_matrix(blobs)
    remap_trace, height_trace = original_trace(blobs["original/trace.txt"].decode("ascii"))
    targets = words(blobs["device/targets.f32"]).reshape(3, ev.LEVELS)
    heights = words(blobs["device/heights.f32"]).reshape(3, LANES, ev.LEVELS)
    parsed_q, narrowed_q = (words(blobs[f"device/{n}-q.f32"]).reshape(LANES, ev.LEVELS - 1)
                            for n in ("parsed", "narrowed"))
    baseline = np.concatenate([words(blobs[f"baseline/{m}.candidate.f32"]).reshape(4, 7, ev.LEVELS)[:, :2]
                               for m in ev.MEMBERS])

    ev.require(equal(targets[:2], frozen_targets) and equal(heights[:2], frozen_heights), "changed target or level")
    ev.require(equal(original["target"], frozen_targets[0]) and equal(original["native"], frozen_heights[0])
               and equal(original["heights"][0], frozen_heights[0]), "original geometry differs from #320")
    ev.require(equal(original["remap"][0], frozen_original), "original routine differs from #320")
    ev.require(equal(baseline, frozen_candidate), "ordinary candidate preparation differs from #325")
    ev.require(equal(original["fields"][:, 0, 1:], words(blobs["device/parsed-t.f32"]).reshape(LANES, -1)),
               "temperature operands differ")

    matrix = {f"original_routine/{name}": summarize(frozen_original, original["remap"][i])
              for i, name in enumerate(ROUTINE_REMAPS)}
    graphs = {}
    for label, directory in DEVICES.items():
        uv, stages = device_streams(blobs, directory)
        if label == "hardware":
            hardware_stages = stages
            ev.require(equal(uv[1, 1], frozen_candidate), "isolated dispatch differs from production preparation")
        for t, target in enumerate(ORIGINS):
            for h, origin in enumerate(ORIGINS):
                matrix[f"{label}/target={target}/heights={origin}"] = summarize(frozen_original, uv[t, h])
        graphs[label] = {name: operation_graph(stages[i], uv[pair], remap_trace[trace])
                         for (i, (name, pair)), trace in zip(enumerate(STAGE_VARIANTS.items()),
                                                             ("remap-OO", "remap-CC"), strict=True)}
    return {
        "schema": SCHEMA, "issue": 312, "case_id": "M1-ERA5-DET-320", "evidence_level":
        "direct pinned-routine and device numerical attribution; no scientific acceptance",
        "input_state": "INPUT_MISMATCH",
        "comparison_rule": {"owner": "#184", "absolute_m_s": ev.ABSOLUTE_LIMIT, "relative": ev.RELATIVE_LIMIT,
                            "changed": False},
        "baseline": {"pairs": int(baseline.size), "bytes_identical_to_325": True}
        | summarize(frozen_original, baseline) | {"columns": per_column(frozen_original, baseline)},
        "matrix": matrix, "operation_graph": graphs,
        "native_height_origin": height_origin(original, heights, parsed_q, narrowed_q, height_trace),
        "shared_target": {name: {"differing_slots": int((row != targets[0]).sum()),
                                 "max_absolute_m": float(np.abs(row.astype(np.float64) - targets[0]).max())}
                          for name, row in zip(ORIGINS[1:], targets[1:], strict=True)},
        "failing_rows": failing_rows((frozen_original, frozen_candidate), native, heights, targets, matrix,
                                     hardware_stages, remap_trace),
    }


def filtered_trace(text):
    """Keep the traced variants the report consumes."""
    keep, lines = False, []
    for line in text.splitlines():
        if line.startswith("VARIANT312"):
            keep = line.split()[2] in ("remap-OO", "remap-CC", "height-OO", "height-OQ")
        if keep:
            lines.append(line)
    return ("\n".join(lines) + "\n").encode("ascii")


def collect(run):
    """Read one complete run fail-closed and return raw observations with their provenance."""
    device = {label: ev.load(run / name / "device.json") for label, name in DEVICES.items()}
    repeat = ev.load(run / "device-repeat/device.json")
    ev.require(repeat["outputs_sha256"] == device["hardware"]["outputs_sha256"], "device repeat differs")
    ev.require(device["hardware"]["adapter"]["adapter_class"] == "hardware_gpu"
               and device["software"]["adapter"]["adapter_class"] == "software_wgsl", "adapter roles")
    receipt = dict(line.split("  ", 1)[::-1] for line in (run / "original/run.sha256").read_text().splitlines())
    blobs = {}
    for member in ev.MEMBERS:
        name = f"pristine/{member}.original-matrix.f32"
        ev.require(ev.digest(run / "original" / name) == receipt[name], f"changed original output {name}")
        blobs[f"original/{member}.original-matrix.f32"] = (run / "original" / name).read_bytes()
        first, second = ((run / d / f"{member}.candidate.f32").read_bytes() for d in ("baseline", "baseline-repeat"))
        ev.require(first == second, "baseline repeat differs")
        blobs[f"baseline/{member}.candidate.f32"] = first
    ev.require(ev.digest(run / "original/trace.txt") == receipt["trace.txt"], "changed original trace")
    ev.require((run / "original/fused-instructions.txt").read_text().strip() == "0", "original object uses FMA")
    blobs["original/trace.txt"] = filtered_trace((run / "original/trace.txt").read_text(encoding="ascii"))
    for label, name in DEVICES.items():
        for file, value in device[label]["outputs_sha256"].items():
            data = (run / name / file).read_bytes()
            ev.require(ev.hashlib.sha256(data).hexdigest() == value, f"changed device output {name}/{file}")
            if file == "stages.u32":
                every = np.frombuffer(data, "<u4").reshape(3, 3, LANES, ev.LEVELS, 20)
                data = np.stack([every[pair] for pair in STAGE_VARIANTS.values()]).tobytes()
            if label == "hardware" or file in ("stages.u32", "production-uv.f32"):
                blobs[f"{name}/{file}"] = data
    baseline = ev.load(run / "baseline/candidate.json")
    build = ev.load(run / "original/build.json")
    manifest = {
        "schema": "flexpart-gpu.v-remap-312-run.v1", "case_id": "M1-ERA5-DET-320",
        "reference": {"version": "11.2", "pinned_commit": build["identity"]["oracle_commit"],
                      "environment": "resolute-eccodes-2.34.1", "build_cache_key": build["identity"]["cache_key"],
                      "docker_image_id": build["identity"]["docker_image_id"],
                      "toolchain": (run / "original/toolchain.txt").read_text().splitlines(),
                      "flags": (run / "original/flags.txt").read_text().strip(),
                      "traced_output_identical_to_pristine": True, "fused_instructions_in_original_object": 0,
                      "files_sha256": receipt},
        "candidate": {"baseline_revision": (run / "baseline/revision.txt").read_text().strip(),
                      "baseline_executable_sha256": baseline["executable_sha256"],
                      "baseline_adapter": baseline["adapter"], "baseline_shader_sha256": {
                          "shared_height_uv": baseline["shader_sha256"]["shared_height_uv"]},
                      "devices": {label: {key: value for key, value in report.items() if key != "json_narrowing_census"}
                                  for label, report in device.items()},
                      "device_repeat_identical": True},
        "json_narrowing_census": device["hardware"]["json_narrowing_census"],
        "fixture_325_handoff_sha256": ev.digest(ev.REBASELINE / "handoff.json"),
        "observations_sha256": {name: ev.hashlib.sha256(blob).hexdigest() for name, blob in sorted(blobs.items())},
    }
    ev.require(manifest["candidate"]["devices"]["hardware"]["shader_sha256"]["shared_height_uv"]
               == baseline["shader_sha256"]["shared_height_uv"], "production shader changed")
    return blobs, manifest


def encode(value):
    return (json.dumps(value, indent=2, allow_nan=False) + "\n").encode("utf-8")


def archive(blobs):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as output:
        for name in sorted(blobs):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            output.writestr(info, blobs[name])
    return stream.getvalue()


def read_fixture(directory=FIXTURE):
    manifest = ev.load(directory / "run.json")
    with zipfile.ZipFile(directory / "observations.zip") as stream:
        return {name: stream.read(name) for name in stream.namelist()}, manifest


def verify(directory=FIXTURE):
    blobs, manifest = read_fixture(directory)
    ev.require(manifest["fixture_325_handoff_sha256"] == ev.digest(ev.REBASELINE / "handoff.json"),
               "the #325 basis changed")
    # A checkout may convert line endings; the recorded shader hash covers LF bytes.
    stages = Path(__file__).with_name("stages.wgsl").read_bytes().replace(b"\r\n", b"\n")
    ev.require(ev.hashlib.sha256(stages).hexdigest()
               == manifest["candidate"]["devices"]["hardware"]["shader_sha256"]["stages"], "staged shader changed")
    report = ev.load(directory / "report.json")
    ev.require(report == json.loads(encode(analyze(blobs, manifest))), "report differs from its observations")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    publish = commands.add_parser("publish")
    publish.add_argument("--run", type=Path, required=True)
    publish.add_argument("--output", type=Path, default=FIXTURE)
    commands.add_parser("verify")
    args = parser.parse_args()
    if args.command == "publish":
        blobs, manifest = collect(args.run)
        report = analyze(blobs, manifest)
        args.output.mkdir(parents=True)
        (args.output / "observations.zip").write_bytes(archive(blobs))
        (args.output / "run.json").write_bytes(encode(manifest))
        (args.output / "report.json").write_bytes(encode(report))
    else:
        report = verify()
    print(json.dumps({"state": report["input_state"], "outside_policy": report["baseline"]["outside_policy"]}))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError) as error:
        sys.exit(f"#312 attribution failed: {error}")
