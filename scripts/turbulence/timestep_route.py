#!/usr/bin/env python3
"""Original side and stored evidence of the diagnostic timestep route (#630).

``inputs`` writes the driver input from the registration and the #635 release state. ``record`` keeps
two equal original runs. ``check`` repeats the registered rules for the original and audits the stored
device report, without Docker and without a GPU. The device rules run in
``tests/turbulence_timestep_630.rs``.

The route qualifies the means of the #630 comparison. It compares no arms and decides no timestep.
"""

import argparse
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_state as release  # noqa: E402
from release_state import bits, f32, load, probe, require, sha256, text  # noqa: E402

ROOT = release.ROOT
FIXTURE = ROOT / "fixtures/turbulence/timestep-route-630-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("timestep_route_oracle.f90", "timestep_route_oracle.sh")]
DEVICE_SCHEMA = "flexpart-gpu.timestep-route-device.v1"
SHADERS = ("src/shaders/hanna_profiles.wgsl", "src/shaders/langevin_update.wgsl",
           "src/shaders/turbulence_lane_inputs.wgsl", "src/shaders/langevin_fused.wgsl", "tests/support/timestep_route.wgsl")
STATE = ("z", "u", "v", "w_over_sigw")


def fixed(arm):
    return arm["local_step_s"] > 0


def start_state(registration):
    document = load(ROOT / registration["start_state"])
    release.admit(document)
    return document


def input_text(registration):
    document = start_state(registration)
    names, arms = list(document["profiles"]), registration["arms"]
    lines = [f"{len(names)} {len(document['particles'])} {len(arms)} {registration['original_intervals']} "
             f"{registration['outer_interval_s']}", " ".join(map(text, document["mean_wind_m_s"]))]
    lines += [" ".join(text(document["profiles"][name][key]) for key in release.PROFILE) for name in names]
    for particle, expected in zip(document["particles"], document["expected"], strict=True):
        state = " ".join(text(particle[key]) for key in ("height_agl", "turb_u", "turb_v", "w_over_sigw"))
        lines.append(f"{particle['logical_id']} {names.index(particle['profile']) + 1} {state} "
                     f"{particle['reflection_sign']} {expected['first_proposal']}")
    lines += [f"{arm['id']} {arm['local_step_s']} {arm['substeps']}" for arm in arms]
    return "\n".join(lines) + "\n"


def read_original(path):
    """Configuration, start records, local steps and random numbers by arm."""
    result = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kind, arm, *fields = line.split()
        rows = result.setdefault(arm, {"C": None, "S": {}, "L": {}, "N": {}})
        if kind == "C":
            require(rows["C"] is None, f"repeated row: {line}")
            rows["C"] = fields
            continue
        count = {"S": 1, "L": 3, "N": 3}[kind]
        key = tuple(map(int, fields[:count]))
        require(key not in rows[kind], f"repeated row: {line}")
        values = fields[count:]
        if kind == "N":
            row = [f32(float(value)) for value in values]
            numbers = row
        else:
            names = (*STATE, "icbt", "idt") if kind == "S" else ("used", "elapsed", *STATE, "sigw_next", "icbt", "idt")
            row = {name: int(value) if name in ("used", "elapsed", "icbt", "idt") else f32(float(value))
                   for name, value in zip(names, values, strict=True)}
            numbers = row.values()
        require(all(map(math.isfinite, numbers)), f"nonfinite original row: {line}")
        rows[kind][key] = row
    return result


def audit_original(registration, original):
    """Apply the registered rules for the original; return the used steps by arm."""
    document, outer = start_state(registration), registration["outer_interval_s"]
    arms = {arm["id"]: arm for arm in registration["arms"]}
    require(list(original) == list(arms), "unexpected original arms")
    declared = {particle["logical_id"]: particle for particle in document["particles"]}
    proposals = {row["logical_id"]: row["first_proposal"] for row in document["expected"]}
    result = {}
    for name, rows in original.items():
        arm = arms[name]
        switch, mesoscale, cbl, method, mintime, ifine, interval_s, _, ctl = rows["C"]
        require([switch, mesoscale, cbl, method] == ["T", "F", "0", "1"], f"{name}: not the CTL >= 0.1 Gaussian branch")
        require([int(mintime), int(ifine), int(interval_s)] == [arm["local_step_s"] or 1, arm["substeps"], outer]
                and f32(float(ctl)) == (0.0 if fixed(arm) else f32(0.2)), f"{name}: other schedule")
        require(list(rows["S"]) == [(lane,) for lane in declared], f"{name}: incomplete start records")
        proposal = {}
        for (lane,), start in rows["S"].items():
            state = declared[lane]
            require([bits(start[key]) for key in STATE]
                    == [bits(state[key]) for key in ("height_agl", "turb_u", "turb_v", "w_over_sigw")]
                    and start["icbt"] == state["reflection_sign"], f"{name} {lane}: start record")
            require(start["idt"] == (arm["local_step_s"] or proposals[lane]), f"{name} {lane}: first proposal")
            proposal[lane] = start["idt"]
        steps = {}
        for (lane, interval, ordinal), row in rows["L"].items():
            where = f"{name} {lane} {interval} {ordinal}"
            used = steps.setdefault((lane, interval), [])
            require(ordinal == len(used) + 1, f"{where}: missing local step")
            require(row["used"] == min(proposal[lane], outer - sum(used)) >= 1, f"{where}: used step")
            used.append(row["used"])
            require(row["elapsed"] == sum(used), f"{where}: elapsed time")
            require(not fixed(arm) or row["used"] == row["idt"] == arm["local_step_s"], f"{where}: not the fixed step")
            proposal[lane] = row["idt"]
            if fixed(arm):
                require(len(rows["N"][lane, interval, ordinal]) == 2 + arm["substeps"], f"{where}: random numbers")
        expected = {(lane, interval) for lane in declared for interval in range(1, registration["original_intervals"] + 1)}
        require(steps.keys() == expected and all(sum(used) == outer for used in steps.values()),
                f"{name}: incomplete time accounting")
        require(len(rows["N"]) == (len(rows["L"]) if fixed(arm) else 0), f"{name}: unexpected random numbers")
        result[name] = steps
    return result


def shader_sha256():
    source = "".join((ROOT / name).read_bytes().replace(b"\r\n", b"\n").decode("utf-8") for name in SHADERS)
    return release.hashlib.sha256(source.encode()).hexdigest()


def audit_device(registration, original, report):
    """The stored device report covers every arm and rule of the registration."""
    require(report.get("schema") == DEVICE_SCHEMA, "unknown device schema")
    execution = report["execution"]
    require(execution["calculation_path"] == "wgsl_device" and execution["status"] == "passed", "no device execution")
    adapter = execution["adapter"]
    require(adapter["adapter_class"] in ("software_wgsl", "hardware_gpu") and adapter["name"] and adapter["backend"],
            "adapter provenance is missing")
    require((adapter["device_type"] == "cpu") == (adapter["adapter_class"] == "software_wgsl"),
            "adapter class contradicts the device type")
    for key, path in (("handoff_sha256", ROOT / registration["start_state"]),
                      ("registration_sha256", FIXTURE / "registration.json"),
                      ("original_output_sha256", FIXTURE / "output.txt")):
        require(report[key] == sha256(path), f"device run with another input: {key}")
    outer, particles = registration["outer_interval_s"], len(start_state(registration)["particles"])
    require(report["observation_times_s"] == [outer * (index + 1) for index in range(registration["observed_intervals"])],
            "other observation times")
    arms = [arm for arm in registration["arms"] if fixed(arm)]
    require([row["id"] for row in report["arms"]] == [arm["id"] for arm in arms], "other arms")
    for arm, row in zip(arms, report["arms"]):
        name, local = arm["id"], outer // arm["local_step_s"]
        observed = particles * registration["observed_intervals"]
        steps = len(original[name]["L"])
        require(row["start_records_equal"] == particles, f"{name}: start records")
        require(row["one_step"]["rows"] == steps and row["one_step"]["outside"] == 0
                and 0 <= row["one_step"]["largest_share_of_rule"] <= 1, f"{name}: one_step rule")
        require(row["loop"]["values"] == 5 * particles * registration["original_intervals"]
                and row["loop"]["outside"] == 0, f"{name}: loop rule")
        if arm["substeps"] <= 4:
            require(row["production"]["values"] == 5 * observed and row["production"]["outside"] == 0,
                    f"{name}: production rule")
        else:
            require(row["production"] is None, f"{name}: the production kernel has only four vertical numbers")
            require(row["reused_number_control"]["outside"] > 0, f"{name}: the reuse control did not act")
        ledger = row["ledger"]
        require(ledger == {"records": observed, "elapsed_s": observed * outer, "local_steps": observed * local,
                           "substeps": observed * local * arm["substeps"],
                           "vertical_numbers": observed * local * arm["substeps"]}, f"{name}: device ledger")
        # One pair of words serves u and v; two vertical substeps share one pair.
        pairs = observed * local * (1 + math.ceil(arm["substeps"] / 2))
        require(row["random_word_pairs"] == pairs, f"{name}: random addresses")
    require(report["partition_equal"] is True and report["remainder_steps_s"] == [70, 70, 70, 70, 20],
            "partition or remainder control")


def record(view_path, runs):
    """Keep the output of two independent links and runs with the identity of the linked objects."""
    require(len(runs) == 2 and len({sha256(run / "output.txt") for run in runs}) == 1,
            "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    files = [*SOURCES, *(FIXTURE / name for name in ("registration.json", "input.txt", "output.txt"))]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.timestep-route-oracle.v1",
        "claim": "Output of the unmodified advance with prescribed fields. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs),
        "driver_executable_sha256": [(run / "executable.sha256").read_text(encoding="utf-8").split()[0] for run in runs],
        "view": view, "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in files}})


def check():
    registration = load(FIXTURE / "registration.json")
    require((FIXTURE / "input.txt").read_bytes() == input_text(registration).encode(), "input.txt is stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    original = read_original(FIXTURE / "output.txt")
    steps = audit_original(registration, original)
    devices = sorted(FIXTURE.glob("device-*.json"))
    require(devices, "no device evidence")
    for device in devices:
        audit_device(registration, original, load(device))
    adaptive = [used for row in steps["Original"].values() for used in row]
    print(f"timestep route: {sum(len(rows['L']) for rows in original.values())} original local steps in {len(steps)} arms, "
          f"adaptive steps {min(adaptive)} to {max(adaptive)} s, {len(devices)} device report")
    if any(load(device)["shader_sha256"] != shader_sha256() for device in devices):
        print("note: the turbulence shaders changed after the device report; repeat the device test before use")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("inputs")
    action = sub.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    sub.add_parser("check")
    args = parser.parse_args()
    try:
        if args.action == "inputs":
            (FIXTURE / "input.txt").write_bytes(input_text(load(FIXTURE / "registration.json")).encode())
        elif args.action == "record":
            record(args.view, args.runs)
        else:
            check()
    except (ValueError, KeyError, TypeError, OSError) as error:
        sys.exit(f"timestep route failed: {error}")


if __name__ == "__main__":
    main()
