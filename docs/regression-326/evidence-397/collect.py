"""Summarize the reference state of the CORPUS-REMAINING families (#397).

Reads committed files and the parsed observations only. It runs neither model
and decides nothing: the ETEX mass unit stays with #392.

Usage: python docs/regression-326/evidence-397/collect.py MEASUREMENTS.json OUTPUT.json
"""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BASELINE = "5d46430"  # merge of PR #367, the #324 corpus handoff
HANDOFF = "docs/corpus-reference-11.2-v1.json"
FAMILIES = ("CORPUS-ETEX-MINI-013", "CORPUS-RESTART-010", "ETEX-OBS")
CASE = "fixtures/corpus/cases/ETEX-MINI-013.json"
RELEASES = ("fixtures/etex/mini/config/RELEASES", "fixtures/etex/real/config/RELEASES")
# Every tracked statement of the ETEX release mass that a consumer applies.
MASS_ANCHORS = {
    "scripts/etex/audit_input_equivalence.py": 'float(release["MASS"]) / 1000',
    "scripts/etex/prepare_flexpart_input_from_npy.py": '"mass_g": 340000',
    "scripts/etex/prepare_native_era5.py": '"mass_kg": 340.0',
    "fixtures/etex/PROVENANCE.md": "3.4E+05 g (FLEXPART `MASS` is in grams)",
}


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True,
                          text=True).stdout


def text(path):
    return (ROOT / path).read_text(encoding="utf-8")


def sha256(path):
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def namelist(path):
    return dict(re.findall(r"^\s*(\w+)\s*=\s*([^,\n]+),", text(path), re.MULTILINE))


def blobs(revision, paths):
    lines = git("ls-tree", "-r", revision, "--", *paths).splitlines()
    return {line.split("\t")[1]: line.split()[2] for line in lines}


def identity(family):
    paths = [path.rstrip("/") for path in family["artifacts"]]
    head = blobs("HEAD", paths)
    if not head or head != blobs(BASELINE, paths):
        raise SystemExit(f"{family['id']}: artifacts differ from {BASELINE}")
    return {"classification": family["classification"], "blockers": family["blockers"],
            "artifact_count": len(head), "unchanged": True, "git_blobs": head}


def observations(parsed, handoff):
    """Compare every source record with the parser output; it skips bad lines silently."""
    source = [line.split() for line in text("fixtures/etex/data/meas-t1.txt").splitlines()]
    source = [row for row in source if row and re.fullmatch(r"\d{4}", row[0])]
    stations = [line.split() for line in text("fixtures/etex/data/stations.txt").splitlines()]
    stations = {str(int(row[0])): {"lat": float(row[1]), "lon": float(row[2])}
                for row in stations if row and row[0].isdigit()}
    expected = [(f"{int(y):04d}-{int(m):02d}-{int(d):02d} {int(start) // 100:02d}:{int(start) % 100:02d}",
                 int(duration) // 100 * 60 + int(duration) % 100,
                 float(lat), float(lon), float(value), int(station))
                for y, m, d, start, duration, lat, lon, value, station in source]
    actual = [(r["start_time"], r["duration_min"], r["lat"], r["lon"],
               r["concentration_pg_m3"], r["station"]) for r in parsed["measurements"]]
    if expected != actual or stations != parsed["stations"]:
        raise SystemExit("parsed observations differ from the source records")
    hashes = {path: sha256(path) for path in handoff["sha256"]}
    if hashes != handoff["sha256"]:
        raise SystemExit("observations differ from the #324 handoff")
    return {"source_records": len(source), "parsed_records": len(actual),
            "source_stations": len(stations), "parsed_stations": len(parsed["stations"]),
            "statistics": parsed["statistics"], "handoff_sha256": hashes}


def etex_mass():
    case = json.loads(text(CASE))
    declared = case["release"]["inventory"]
    native = {path: float(namelist(path)["MASS"]) for path in RELEASES}
    for path, anchor in MASS_ANCHORS.items():
        if anchor not in text(path):
            raise SystemExit(f"mass anchor moved in {path}")
    command = namelist("fixtures/etex/mini/config/COMMAND")
    return {"status": "UNDECIDED", "owner_issue": 392, "declared_inventory": declared,
            "native_mass": native,
            "native_over_declared": {path: value / declared["quantity_kg"]
                                     for path, value in native.items()},
            "command": {key: command[key].strip() for key in ("LDIRECT", "IND_SOURCE")},
            "anchors": MASS_ANCHORS,
            "proven_forward_unit": "kg for an instantaneous LDIRECT=1, IND_SOURCE=1 release "
                                   "(#259 and forward-mass-v2); not shown for the ETEX window release"}


def etex_release():
    release = namelist(RELEASES[0])
    command = namelist("fixtures/etex/mini/config/COMMAND")
    return {**{key: release[key].strip() for key in
               ("IDATE1", "ITIME1", "IDATE2", "ITIME2", "Z1", "Z2", "PARTS")},
            "LSYNCTIME": command["LSYNCTIME"].strip(),
            "oracle_seed": json.loads(text(CASE))["stochastic"]["oracle_seed"]}


def restart():
    directory = "fixtures/corpus/fortran/RESTART-010/"
    command = namelist(directory + "COMMAND")
    entry = next(case for case in json.loads(text("fixtures/corpus/corpus.json"))["cases"]
                 if case["id"] == "RESTART-010")
    neutral = "fixtures/corpus/fortran/PBL-NEUTRAL-005/"
    return {"corpus_status": entry["status"], "blocked_by": entry["blocked_by"],
            "IPIN": command["IPIN"].strip(), "LOUTRESTART": command.get("LOUTRESTART"),
            "identical_to_PBL-NEUTRAL-005": sorted(
                name for name in ("AGECLASSES", "COMMAND", "METEO.txt", "METEO_ARGS.txt",
                                  "OUTGRID", "RECEPTORS", "RELEASES", "SPECIES/SPECIES_024")
                if text(directory + name) == text(neutral + name))}


def main():
    inventory = json.loads(text("docs/reference-inventory-v1.json"))["families"]
    handoff = json.loads(text(HANDOFF))
    rows = {row["id"]: row for row in handoff["families"]}
    result = {
        "issue": 397, "candidate_revision": git("rev-parse", "HEAD").strip(),
        "baseline_commit": git("rev-parse", BASELINE).strip(),
        "handoff": {"path": HANDOFF, "sha256": sha256(HANDOFF),
                    "status": {fid: rows[fid]["status"] for fid in FAMILIES},
                    "owner_issues": {fid: rows[fid].get("owner_issues", []) for fid in FAMILIES}},
        "families": {f["id"]: identity(f) for f in inventory if f["id"] in FAMILIES},
        "etex_mini_release": etex_release(),
        "etex_mass": etex_mass(),
        "restart": restart(),
        "observations": observations(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")),
                                     rows["ETEX-OBS"]),
    }
    Path(sys.argv[2]).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8",
                                 newline="\n")
    print(json.dumps({"status": "PASS", "families": len(result["families"]),
                      "observations": result["observations"]["parsed_records"]}))


if __name__ == "__main__":
    main()
