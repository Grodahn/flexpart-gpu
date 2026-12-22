"""Bind #272 device test winds to the same original #264/#266 analyses.

``FLEXPART_270_REFERENCE`` selects the reader receipts: the #320
regeneration on FLEXPART 11.2 (unset or ``11.2``) or the 11.1 #264/#266 fixtures (``11.1``).
"""

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

import numpy as np

from stage_shared_height_initializer import CASE, HANDOFF, LEVELS, NX, NY, ROOT, digest

sys.path.insert(0, str(ROOT / "scripts/corpus"))
import m1_selection

CASES = (CASE, "1994102400", "1994102403")
READER_11_1 = ROOT / "fixtures/etex/reader-envelope-v1/run-manifest.json"
REFERENCE_11_2 = ROOT / "fixtures/etex/m1-reference-11.2-v1"
RECEIPT_KEYS = ("snapshot_sha256", "motion_sha256", "fort15_sha256", "reader_slots_sha256", "shape")


def checked(path, expected):
    data = path.read_bytes()
    if digest(data) != expected:
        raise ValueError(f"source checksum mismatch: {path}")
    return data


def reader_receipts(reference=None, fixture=REFERENCE_11_2):
    """Return the eta-W handoff and reader comparison of one release.

    11.1 binds the reader comparison through the #266 run manifest, 11.2 through
    the #320 handoff, which also proves the pin, the case and the run receipt.
    """
    if m1_selection.selected(reference) == m1_selection.TARGET:
        m1_selection.admit_reference(fixture)
        handoff = json.loads((fixture / "eta-w/handoff-manifest.json").read_bytes())
        reader = json.loads(checked(fixture / "reader/comparison.json",
                                    handoff["original_reader_comparison_sha256"]))
        if reader["flexpart_reference"] != m1_selection.TARGET:
            raise ValueError("reader comparison belongs to another release")
    else:
        handoff = json.loads(HANDOFF.read_bytes())
        checked(READER_11_1, handoff["original_reader_manifest_sha256"])
        reader = json.loads(READER_11_1.with_name("comparison.json").read_bytes())
    if reader["state"] != "PASS" or reader["cases"].keys() != handoff["cases"].keys():
        raise ValueError("unapproved reader scope")
    return handoff, reader


def prepare(handoff_path, replay, reader_dir, rain_dir, output, all_reader_confirmed=False, reference=None):
    # This is replay plumbing, using the existing #266 decoder and audit.
    sys.path.insert(0, str(ROOT / "scripts/etex"))
    from check_reader_envelope import compare, decode_inputs

    handoff, reader = reader_receipts(reference)
    output.mkdir(parents=True, exist_ok=False)
    members = {}
    cases = handoff["cases"] if all_reader_confirmed else CASES
    for case in cases:
        receipt = handoff["cases"][case]
        snapshot_path = handoff_path / case / "snapshot.json"
        motion_path = handoff_path / case / "motion.json"
        snapshot = json.loads(checked(snapshot_path, receipt["snapshot_sha256"]))
        checked(motion_path, receipt["motion_sha256"])
        fort = replay / f"run-{case[6:8]}-{case[8:10]}" / "fort.15"
        reader_source = reader_dir / case
        surface = reader_source / "surface.grib"
        slots = reader_source / "complete.float32"
        rain = rain_dir / f"flux{case}"
        checksums = {}
        paths = (fort, surface, slots, rain)
        if all_reader_confirmed:
            paths += (reader_source / "complete.grib",)
        for path in paths:
            expected = reader["cases"][case]["sha256"][path.name]
            checked(path, expected)
            checksums[path.name] = expected
        if checksums[fort.name] != receipt["fort15_sha256"] or checksums[slots.name] != receipt["reader_slots_sha256"]:
            raise ValueError("unapproved pressure or reader envelope")
        fields, pv = decode_inputs(fort, rain, surface, datetime.strptime(case, "%Y%m%d%H"))
        compare(fields, pv, slots)

        def field(parameter, level):
            return fields[parameter, level].reshape(NY, NX)[::-1].ravel().astype("f4")

        templates = {f["id"]: f for f in snapshot["fields"]}
        if not np.array_equal(field(134, 1), np.array(templates["surface_pressure"]["values"], dtype="f4")):
            raise ValueError("prepared pressure differs from #264 canonical pressure")
        for parameter, name, sign, template in (
            (131, "wind_u", "positive_eastward", "temperature"),
            (132, "wind_v", "positive_northward", "temperature"),
            (165, "wind_u10m", "positive_eastward", "temperature2m"),
            (166, "wind_v10m", "positive_northward", "temperature2m"),
        ):
            levels = range(1, LEVELS) if template == "temperature" else [0]
            values = np.concatenate([field(parameter, level) for level in levels])
            snapshot["fields"].append(dict(templates[template], id=name, sign=sign,
                                            unit="meter_per_second", values=values.tolist()))
        encoded = json.dumps(snapshot, separators=(",", ":"), allow_nan=False).encode()
        (output / f"{case}.json").write_bytes(encoded)
        members[case] = dict({key: receipt[key] for key in RECEIPT_KEYS}, candidate_snapshot_sha256=digest(encoded), sources_sha256=checksums)
    (output / "members.json").write_text(json.dumps(members, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("handoff", "vertical_replay", "reader", "rain", "output"):
        parser.add_argument(argument, type=Path)
    parser.add_argument("--all-reader-confirmed", action="store_true",
                        help="Stage all four #264 analyses and check the original-reader GRIBs")
    args = parser.parse_args()
    prepare(args.handoff, args.vertical_replay, args.reader, args.rain, args.output, args.all_reader_confirmed)
