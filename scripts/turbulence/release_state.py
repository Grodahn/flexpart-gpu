#!/usr/bin/env python3
"""Common turbulent release state for the #630 timestep comparison (#635).

``inputs`` writes the driver input from the registration. ``record`` keeps two equal original runs.
``handoff`` derives the versioned start state from the original output. ``admit`` accepts a handoff
file or fails. ``check`` repeats all of it for the committed files and checks the device readback,
without Docker and without a GPU.

This is a validation state. It selects no production initialization and gives no parity verdict.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import struct
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_routine_probe as probe  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/release-state-635-v1"
SUBSTEP = ROOT / "fixtures/turbulence/substep-500-v1"
MODEL_RUNS = ROOT / "fixtures/turbulence/timestep-630-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("release_state_oracle.f90", "release_state_oracle.sh")]
SCHEMA = "flexpart-gpu.common-release-state.v1"
DEVICE_SCHEMA = "flexpart-gpu.release-state-device.v1"
UNITS = {"release_time": "s", "height_agl": "m", "turb_u": "m/s", "turb_v": "m/s", "w_over_sigw": "1",
         "sigma_w": "m/s", "reflection_sign": "1", "w_physical": "m/s", "first_proposal": "s"}
STATE = ("release_time", "height_agl", "turb_u", "turb_v", "w_over_sigw", "sigma_w", "reflection_sign")
FLOATS = ("height_agl", "turb_u", "turb_v", "w_over_sigw", "sigma_w")
PROFILE = ("ust", "wst", "ol", "h")
PROFILE_ROW = ("height", *PROFILE, "sigu", "sigv", "sigw", "dsigwdz", "tlu", "tlv", "tlw")
INITIAL_ROW = ("eta_u", "eta_v", "eta_w", "u", "v", "w_over_sigw", "w_physical", "u_x", "v_y", "icbt", "idt")
FRAME = "along and across the mean wind; the mean wind points to +x, so they are the x and y directions"
INJECTION = {
    "original": "part%turbvel and part%icbt on return of init_particle (timemanager_mod.f90:475), before the "
                "first advance and adv_in_pbl; the prescribed table is written to com_mod::rannumb before the call",
    "candidate": "turb_u, turb_v, turb_w (w/sigw) and cbt of Particle in the particle buffer, before the first "
                 "turbulence dispatch",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(Path(path).read_bytes())


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def f32(value):
    return struct.unpack("f", struct.pack("f", value))[0]


def bits(value):
    return struct.pack(">f", value).hex()


def text(value):
    return f"{f32(value):.9g}"


# ---------------------------------------------------------------- inputs

def profiles(registration):
    regimes = {regime["id"]: regime for regime in load(ROOT / registration["profiles_from"])["regimes"]}
    return {name: {key: f32(regimes[name][key]) for key in PROFILE} for name in registration["profiles"]}


def releases(registration):
    """The nine profile and height inputs: logical ID from 1, profile and height."""
    states = profiles(registration)
    pairs = [(name, zeta) for name in registration["profiles"] for zeta in registration["release_zeta"]]
    return [(index + 1, name, f32(f32(zeta) * states[name]["h"])) for index, (name, zeta) in enumerate(pairs)]


def prescribed_table(registration):
    """The random numbers that #500 already prescribes, read from its committed driver input."""
    tables = registration["gaussian_tables"]
    lines = iter((ROOT / tables["prescribed_from"]).read_text(encoding="utf-8").splitlines())
    regimes, _, groups = map(int, next(lines).split())
    for _ in range(regimes + 1):
        next(lines)
    for _ in range(groups):
        name, _, steps, lanes, *_ = next(lines).split()
        for _ in range(int(lanes)):
            next(lines)
        rows = [next(lines) for _ in range(int(steps) * int(lanes))]
        if name == tables["prescribed_group"]:
            return [f32(float(value)) for row in rows for value in row.split()]
    raise ValueError("the prescribed noise group is missing")


def input_text(registration):
    states, lanes, table = profiles(registration), releases(registration), prescribed_table(registration)
    schedules, names = registration["schedules"], registration["profiles"]
    lines = [f"{len(states)} {len(lanes)} {len(table)} {len(schedules)}",
             " ".join(map(text, registration["mean_wind_m_s"]))]
    lines += [" ".join(text(states[name][key]) for key in PROFILE) for name in names]
    lines += [f"{lane} {names.index(name) + 1} {registration['release_time_s']} {text(z)}" for lane, name, z in lanes]
    lines += [f"{schedule['id']} {schedule['local_step_s']} {schedule['substeps']}" for schedule in schedules]
    lines += [" ".join(map(text, table[start:start + 4])) for start in range(0, len(table), 4)]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- original output

def read_original(path):
    """Rows by table, schedule and logical ID."""
    result = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kind, table, schedule, *fields = line.split()
        trace = result.setdefault((table, schedule), {"P": {}, "I": {}, "A": {}})
        if kind == "C":
            require("configuration" not in trace, f"repeated row: {line}")
            trace["configuration"] = fields[1:]
            continue
        lane = int(fields[0])
        require(lane not in trace[kind], f"repeated row: {line}")
        if kind == "P":
            row = {"profile": int(fields[1]), "time": int(fields[2]), "index": int(fields[3])}
            values, names = fields[4:], PROFILE_ROW
        else:
            row, values = {}, fields[1:]
            names = INITIAL_ROW if kind == "I" else ("z", "u", "v", "w_over_sigw", "icbt")
        numbers = [int(value) if name in ("icbt", "idt") else f32(float(value))
                   for name, value in zip(names, values, strict=True)]
        require(all(map(math.isfinite, numbers)), f"nonfinite original row: {line}")
        trace[kind][lane] = row | dict(zip(names, numbers))
    return result


def hanna_rows():
    """The #500 original Hanna values by profile ID and height."""
    regimes = load(SUBSTEP / "registration.json")["regimes"]
    result = {}
    for line in (SUBSTEP / "output.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("H "):
            _, regime, _, *values = line.split()
            z, _, *rest = [f32(float(value)) for value in values]
            result[regimes[int(regime) - 1]["id"], z] = dict(
                zip(("sigu", "sigv", "sigw", "dsigwdz", "tlu", "tlv", "tlw"), rest, strict=True))
    return result


def model_run_starts(count):
    """w/sigw of the first particles in each original #630 model run, from its archived trace."""
    result = {}
    for archive in sorted(MODEL_RUNS.glob("*-original-trace.zip")):
        rows = []
        with zipfile.ZipFile(archive) as content, content.open(content.namelist()[0]) as trace:
            for line in trace:
                if line.startswith(b"630:I "):
                    fields = line.split()
                    require(int(fields[1]) == len(rows) + 1, f"{archive.name}: unexpected particle order")
                    rows.append(f32(float(fields[6])))
                    if len(rows) == count:
                        break
        result[archive.name.removesuffix("-original-trace.zip")] = rows
    require(len(result) == 3, "three original model runs are required")
    return result


def audit_original(registration, original):
    """Apply the registered rules for the original; return the facts that the report shows."""
    states, lanes, table = profiles(registration), releases(registration), prescribed_table(registration)
    hanna, schedules = hanna_rows(), registration["schedules"]
    names = [schedule["id"] for schedule in schedules]
    require(set(original) == {(kind, name) for kind in ("prescribed", "default") for name in names},
            "unexpected original traces")
    for (kind, name), trace in original.items():
        schedule = schedules[names.index(name)]
        switch, mesoscale, cbl, method, mintime, step, substeps, maxrand, ctl = trace["configuration"]
        require([switch, mesoscale, cbl, method, mintime] == ["T", "F", "0", "1", "1"]
                and f32(float(ctl)) == f32(0.2), "not the CTL 5 Gaussian branch")
        require([int(step), int(substeps)] == [schedule["local_step_s"], schedule["substeps"]], "other schedule")
        for part in "PIA":
            require(list(trace[part]) == [lane for lane, _, _ in lanes], f"{kind} {name}: incomplete rows {part}")
        for lane, profile, z in lanes:
            row, start = trace["P"][lane], trace["I"][lane]
            where = f"{kind} {name} {lane}"
            require(row["height"] == z and row["time"] == registration["release_time_s"], f"{where}: other release")
            require(all(row[key] == states[profile][key] for key in PROFILE), f"{where}: other profile")
            require(all(row[key] == value for key, value in hanna[profile, z].items()), f"{where}: other Hanna values")
            require(1 <= row["index"] <= int(maxrand) - 2, f"{where}: table index")
            if kind == "prescribed":
                entries = [table[(row["index"] - 1 + offset) % len(table)] for offset in range(3)]
                require(entries == [start["eta_u"], start["eta_v"], start["eta_w"]], f"{where}: other table entries")
            require(start["u"] == f32(start["eta_u"] * row["sigu"]) and start["v"] == f32(start["eta_v"] * row["sigv"])
                    and start["w_over_sigw"] == start["eta_w"], f"{where}: source crosswalk")
            require(start["w_physical"] == f32(start["w_over_sigw"] * row["sigw"]), f"{where}: physical velocity")
            require((start["u_x"], start["v_y"]) == (start["u"], start["v"]), f"{where}: wind frame")
            require(start["icbt"] == 1, f"{where}: reflection sign")
    for kind in ("prescribed", "default"):
        first, second = (original[kind, name] for name in names)
        require(first["P"] == second["P"] and first["I"] == second["I"], f"{kind}: start depends on the schedule")
        for lane, _, _ in lanes:
            after = [trace["A"][lane] for trace in (first, second)]
            require(after[0] != after[1] and all(row["w_over_sigw"] != first["I"][lane]["w_over_sigw"] for row in after),
                    f"{kind} {lane}: the schedule was not active")
    for lane, _, _ in lanes:
        indices = {original[kind, names[0]]["P"][lane]["index"] for kind in ("prescribed", "default")}
        require(len(indices) == 1, f"{lane}: the table index depends on the table")
    default = [original["default", names[0]]["I"][lane]["w_over_sigw"] for lane, _, _ in lanes]
    for case, values in model_run_starts(len(lanes)).items():
        require(values == default, f"{case}: the default trace is not the start of the model run")


# ---------------------------------------------------------------- handoff

def number(value):
    """The shortest decimal with at most nine digits; it returns the same binary32 value."""
    return float(text(value))


def canonical(state):
    """The serialized start record. sigma_w belongs to the profile and is compared separately."""
    return " ".join([str(state["logical_id"]), str(state["release_time"]),
                     *(bits(state[key]) for key in FLOATS[:-1]), str(state["reflection_sign"])])


def handoff(registration, original):
    audit_original(registration, original)
    table = registration["common_state"]["accepted_table"]
    trace = original[table, registration["schedules"][0]["id"]]
    particles, expected = [], []
    for lane, profile, _ in releases(registration):
        row, start = trace["P"][lane], trace["I"][lane]
        particles.append({"logical_id": lane, "profile": profile, "release_time": row["time"],
                          "height_agl": number(row["height"]), "turb_u": number(start["u"]),
                          "turb_v": number(start["v"]), "w_over_sigw": number(start["w_over_sigw"]),
                          "sigma_w": number(row["sigw"]), "reflection_sign": start["icbt"]})
        expected.append({"logical_id": lane, "w_physical": number(start["w_physical"]), "first_proposal": start["idt"]})
    return {
        "schema": SCHEMA, "scope": "validation only; not a production initialization",
        "origin": {"policy": registration["common_state"]["origin"], "reference": registration["reference"]["commit"],
                   "environment": registration["reference"]["environment"],
                   "output_sha256": sha256(FIXTURE / "output.txt")},
        "injection": INJECTION, "horizontal_frame": FRAME, "mean_wind_m_s": registration["mean_wind_m_s"],
        "units": UNITS,
        "profiles": {name: {key: number(value) for key, value in state.items()}
                     for name, state in profiles(registration).items()},
        "particles": particles, "expected": expected,
        "canonical_format": "logical ID, release time, binary32 bits of height, u, v and w/sigw, reflection sign",
        "canonical": [canonical(particle) for particle in particles]}


def admit(document):
    """Return the canonical start records of a complete and consistent handoff, or fail."""
    require(document.get("schema") == SCHEMA, "unknown handoff schema")
    require(document.get("units") == UNITS, "wrong or missing units")
    require(document.get("horizontal_frame") == FRAME, "unknown horizontal frame")
    wind = document.get("mean_wind_m_s")
    require(isinstance(wind, list) and len(wind) == 2 and wind[0] > 0 and wind[1] == 0,
            "the along-wind frame is the grid frame only for a mean wind to +x")
    particles, expected, states = document["particles"], document["expected"], document["profiles"]
    require(particles and [row["logical_id"] for row in particles] == list(range(1, len(particles) + 1)),
            "logical IDs are not complete and unique")
    require([row["logical_id"] for row in expected] == [row["logical_id"] for row in particles],
            "expected values are incomplete")
    hanna = hanna_rows()
    regimes = {regime["id"]: regime for regime in load(SUBSTEP / "registration.json")["regimes"]}
    for particle, values in zip(particles, expected):
        where = f"particle {particle['logical_id']}"
        require(particle.keys() == {"logical_id", "profile", *STATE}, f"{where}: missing or unknown field")
        require(values.keys() == {"logical_id", "w_physical", "first_proposal"}, f"{where}: missing or unknown field")
        numbers = [particle[key] for key in FLOATS] + [values["w_physical"]]
        require(all(isinstance(value, (int, float)) and math.isfinite(value) for value in numbers),
                f"{where}: nonfinite value")
        require(all(number(value) == value for value in numbers), f"{where}: not a binary32 value")
        require(all(isinstance(value, int) for value in (particle["release_time"], values["first_proposal"])),
                f"{where}: time is not an integer")
        require(particle["reflection_sign"] in (-1, 1), f"{where}: reflection sign")
        name = particle["profile"]
        require(name in states and name in regimes, f"{where}: missing profile")
        require(states[name].keys() == set(PROFILE)
                and all(states[name][key] == number(regimes[name][key]) for key in PROFILE), f"{where}: other profile")
        # Equal w/sigw is equal w only with the same sigma_w, so the profile comes first.
        reference = hanna.get((name, f32(particle["height_agl"])))
        require(reference is not None, f"{where}: no original profile value at this height")
        require(f32(particle["sigma_w"]) == reference["sigw"], f"{where}: sigma_w is not the original profile value")
        require(f32(values["w_physical"]) == f32(f32(particle["w_over_sigw"]) * reference["sigw"]),
                f"{where}: physical and normalized vertical velocity do not fit")
    lines = [canonical(particle) for particle in particles]
    require(document["canonical"] == lines, "canonical records differ from the values")
    return lines


# ---------------------------------------------------------------- device readback

def outside(candidate, original, absolute, relative):
    error = abs(candidate - original)
    return not (error <= absolute or error <= relative * max(abs(candidate), abs(original)))


def zero_state(line):
    return all(int(value, 16) & 0x7FFFFFFF == 0 for value in line.split()[3:6])


def audit_device(registration, document, device):
    """The readback of both schedules equals the admitted state; the production zero state does not."""
    declared = admit(document)
    require(device.get("schema") == DEVICE_SCHEMA, "unknown device schema")
    require(device["execution"]["calculation_path"] == "wgsl_device" and device["execution"]["status"] == "passed",
            "no device execution")
    adapter = device["execution"]["adapter"]
    require(adapter["adapter_class"] in ("software_wgsl", "hardware_gpu") and adapter["name"] and adapter["backend"],
            "adapter provenance is missing")
    require((adapter["device_type"] == "cpu") == (adapter["adapter_class"] == "software_wgsl"),
            "adapter class contradicts the device type")
    require(device["handoff_sha256"] == sha256(FIXTURE / "handoff.json"), "device run of another handoff")
    require([[row["id"], row["local_step_s"], row["substeps"]] for row in device["schedules"]]
            == [[row["id"], row["local_step_s"], row["substeps"]] for row in registration["schedules"]],
            "other schedules")
    rules = registration["rules"]
    profile, velocity = rules["profile"], rules["physical_vertical_velocity"]
    hanna = hanna_rows()
    for schedule in device["schedules"]:
        require(schedule["start"] == declared, f"{schedule['id']}: start records differ from the declared state")
        require(len(schedule["sigma_m_s"]) == len(schedule["after"]) == len(declared), "incomplete device rows")
        for particle, values, sigma in zip(document["particles"], document["expected"], schedule["sigma_m_s"]):
            where = f"{schedule['id']} {particle['logical_id']}"
            reference = hanna[particle["profile"], f32(particle["height_agl"])]
            for value, key in zip(sigma, ("sigu", "sigv", "sigw"), strict=True):
                require(not outside(value, reference[key], profile["absolute"], profile["relative"]),
                        f"{where}: {key} of the device")
            require(not outside(particle["w_over_sigw"] * sigma[2], values["w_physical"], velocity["absolute_m_s"],
                                velocity["relative"]), f"{where}: physical vertical velocity")
        for start, after in zip(schedule["start"], schedule["after"]):
            require(start.split()[5] != after.split()[5], f"{schedule['id']}: turbulence did not advance")
    first, second = device["schedules"]
    require(first["sigma_m_s"] == second["sigma_m_s"], "the profile depends on the schedule")
    require(all(a != b for a, b in zip(first["after"], second["after"], strict=True)), "the schedules are not active")
    control = device["zero_state_control"]
    require(len(control) == len(declared), "incomplete zero-state control")
    for line, zero in zip(declared, control):
        require(not zero_state(line), "the declared state is zero and controls nothing")
        require(zero_state(zero) and zero.split()[:3] == line.split()[:3], "not the zero state of this release")
        require(zero != line, "the zero state was accepted")


# ---------------------------------------------------------------- actions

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
        "schema": "flexpart-gpu.release-state-oracle.v1",
        "claim": "Output of the unmodified init_particle with prescribed fields. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs),
        "driver_executable_sha256": [(run / "executable.sha256").read_text(encoding="utf-8").split()[0] for run in runs],
        "view": view, "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in files}})


def write_handoff(registration):
    document = handoff(registration, read_original(FIXTURE / "output.txt"))
    admit(document)
    (FIXTURE / "handoff.json").write_bytes((json.dumps(document, indent=1) + "\n").encode())


def check():
    registration = load(FIXTURE / "registration.json")
    require((FIXTURE / "input.txt").read_bytes() == input_text(registration).encode(), "input.txt is stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    document = load(FIXTURE / "handoff.json")
    require(document == handoff(registration, read_original(FIXTURE / "output.txt")), "handoff.json is stale")
    lines = admit(document)
    devices = sorted(FIXTURE.glob("device-*.json"))
    require(devices, "no device evidence")
    for device in devices:
        audit_device(registration, document, load(device))
    print(f"common release state: {len(lines)} start records, {len(devices)} device readback")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("inputs")
    action = sub.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    sub.add_parser("handoff")
    action = sub.add_parser("admit")
    action.add_argument("file", type=Path)
    sub.add_parser("check")
    args = parser.parse_args()
    try:
        registration = load(FIXTURE / "registration.json")
        if args.action == "inputs":
            (FIXTURE / "input.txt").write_bytes(input_text(registration).encode())
        elif args.action == "record":
            record(args.view, args.runs)
        elif args.action == "handoff":
            write_handoff(registration)
        elif args.action == "admit":
            print("\n".join(admit(load(args.file))))
        else:
            check()
    except (ValueError, KeyError, TypeError, OSError) as error:
        sys.exit(f"common release state failed: {error}")


if __name__ == "__main__":
    main()
