#!/usr/bin/env python3
"""Stage and hash the frozen #277 original-only inputs for the #280 trace."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil

import input_equivalence as audit


def stage(upstream_options, reader_dir, output):
    receipt = json.loads((audit.REPO / "fixtures/etex/m1-oracle-preflight-v1.json").read_bytes())
    case_path = audit.REPO / receipt["case_path"]
    if audit.GEN.sha256_file(case_path) != receipt["case_sha256"]:
        raise ValueError("Frozen case hash mismatch")
    case = audit.load_case(case_path)
    tracer = audit.REPO / "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024"
    files = audit.GEN.validate_and_normalize_case_for_generation(
        case["case_id"], case, case_path, tracer, None
    )["files"]
    files["COMMAND"], _ = audit.GEN.set_namelist_key(files["COMMAND"], "IPOUT", "1")
    files["SPECIES/SPECIES_024"] = files.pop("SPECIES")
    for name, expected in receipt["staged_options_sha256"].items():
        if sha256(files[name].encode("utf-8")).hexdigest() != expected:
            raise ValueError(f"Frozen options hash mismatch: {name}")
    available = ["FLEXPART ERA5 Complete", "YYYYMMDD HHMMSS filename", "-------- ------"]
    for stamp, members in receipt["original_reader_members"].items():
        path = reader_dir / stamp / "complete.grib"
        if audit.GEN.sha256_file(path) != members["complete.grib"]:
            raise ValueError(f"Frozen ERA5 envelope hash mismatch: {stamp}")
        available.append(f"{stamp[:8]} {stamp[8:]}0000      {stamp}/complete.grib ")

    output.mkdir()
    options = output / "options"
    (output / "output").mkdir()
    for name in receipt["staged_options_sha256"]:
        path = options / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(files[name].encode("utf-8"))
    for name in ("IGBP_int1.dat", "sfcdata.t", "sfcdepo.t"):
        shutil.copyfile(upstream_options / name, options / name)
    partoptions, count = re.subn(
        r"(?m)^(  MASS=\s*)\.false\.", r"\1.true.",
        (upstream_options / "PARTOPTIONS").read_text(encoding="utf-8"),
    )
    if count != 1:
        raise ValueError("Pinned PARTOPTIONS is missing MASS switch")
    (options / "PARTOPTIONS").write_bytes(partoptions.encode("utf-8"))
    (output / "AVAILABLE").write_bytes(("\n".join(available) + "\n").encode())
    (output / "pathnames").write_bytes(b"./options/\n./output/\n/meteo/\n./AVAILABLE\n")
    report = audit.evaluate_case_file(case_path, options)
    if report["verdict"] != audit.VERDICT_NOT_DEMONSTRATED:
        raise ValueError(f"Unexpected #52 result: {report['verdict']}")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream_options", type=Path)
    parser.add_argument("reader_dir", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(stage(args.upstream_options, args.reader_dir, args.output), indent=2))
