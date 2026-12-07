"""Stage exact #264 geometry inputs for the pristine initializer and its ordering controls."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct

ROOT = Path(__file__).resolve().parents[2]
HANDOFF = ROOT / "fixtures/etex/eta-w-handoff-v1/handoff-manifest.json"
CASE = "1994102321"
NX, NY, LEVELS = 65, 41, 138
THRESHOLD_PA = 100_000.0


def digest(data):
    return sha256(data).hexdigest()


def stage(snapshot_path, output):
    receipt = json.loads(HANDOFF.read_bytes())
    raw = snapshot_path.read_bytes()
    if (receipt["pressure_representation"] != "same_fort15_parameter_134_pa"
            or digest(raw) != receipt["cases"][CASE]["snapshot_sha256"]):
        raise ValueError("snapshot does not match the #264 source-bound receipt")
    snapshot = json.loads(raw)
    grid = snapshot["horizontal_grid"]
    if tuple(grid[k] for k in ("nx", "ny", "xlon0_deg", "ylat0_deg", "dx_deg", "dy_deg")) != (
            NX, NY, -8., 43., .25, .25):
        raise ValueError("unexpected original grid")
    fields = {field["id"]: field for field in snapshot["fields"]}
    coordinate = snapshot["vertical_coordinate"]
    a = coordinate["hybrid_a_interface_pa"][::-1]
    b = coordinate["hybrid_b_interface"][::-1]
    surface_pressure = fields["surface_pressure"]["values"]
    values = [a, b, surface_pressure, fields["temperature2m"]["values"], fields["dewpoint2m"]["values"]]
    cells = NX * NY
    for name in ("temperature", "specific_humidity"):
        field = fields[name]
        if field["shape"] != [NX, NY, LEVELS - 1]:
            raise ValueError(f"unexpected {name} geometry")
        levels = field["values"]
        values.append([v for k in reversed(range(LEVELS - 1)) for v in levels[k*cells:(k+1)*cells]])
    if [len(v) for v in values] != [LEVELS, LEVELS, cells, cells, cells,
                                     cells * (LEVELS-1), cells * (LEVELS-1)]:
        raise ValueError("incomplete initializer input")
    output.mkdir(parents=True, exist_ok=False)
    report = {"case": CASE, "handoff_manifest_sha256": digest(HANDOFF.read_bytes()),
              "source": receipt["cases"][CASE], "inputs": {}}
    # An equal-threshold cell, two ties in row zero and a larger pressure
    # in row one distinguish strict comparison, scan order and maximum selection.
    for name, changes in (
            ("era5", {}),
            ("ordering", {0: THRESHOLD_PA, 2: 100001., 3: 100001., NX: 102000.}),
            ("first", {0: 100001., 1: 102000.}),
            ("no_match", {})):
        pressure = surface_pressure if name == "era5" else [
            changes.get(i, min(p, THRESHOLD_PA)) for i, p in enumerate(surface_pressure)]
        # Fortran reads x fastest, bottom-to-top profiles, IEEE binary32.
        arrays = values[:2] + [pressure] + values[3:]
        payload = struct.pack("<3i", NX, NY, LEVELS) + b"".join(
            struct.pack(f"<{len(array)}f", *array) for array in arrays)
        (output / f"{name}.input").write_bytes(payload)
        report["inputs"][name] = {
            "sha256": digest(payload),
            "pressure_sha256": digest(struct.pack(f"<{cells}f", *pressure)),
        }
    (output / "inputs.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    stage(args.snapshot, args.output)
