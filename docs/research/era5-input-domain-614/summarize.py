"""Write audit.json and oracle.json of #614 from the outputs of the audit, the raw scan and the experiment.

Fails if an analysis, a shard or a routine case is missing. Usage: summarize.py <output folder of the investigation>
"""
import glob, hashlib, json, struct, sys
from pathlib import Path

HERE, BASE = Path(__file__).resolve().parent, Path(sys.argv[1])
ANALYSES = 171
COMMIT = "3c4e8e45d5f6ecbc8759c30fcefd20550fe3bc18"


def sha256(path):
    # Text files are hashed with LF, as git stores them.
    data = path.read_bytes()
    return hashlib.sha256(data if path.suffix == ".exe" else data.replace(b"\r\n", b"\n")).hexdigest()


def write(name, document):
    (HERE / name).write_bytes((json.dumps(document, indent=1) + "\n").encode())


def number(bits):
    return struct.unpack(">f", bytes.fromhex(bits))[0]


raw_files = [f for name in ("ml-0", "ml-1", "ml-2", "ml-3", "ml-4", "ml-5", "other", "fluxes")
             for f in json.loads((BASE / f"raw/{name}.json").read_text())["files"]]
raw_negative = {}
for entry in raw_files:
    for record in entry["negative_humidity"]:
        for cell in record["cells"]:
            raw_negative[record["validity"], record["level"], cell["longitude"], cell["latitude"]] = (entry, record, cell)

datasets, columns = [], {}
for name in ("europe-21d", "europe-21d-pbl-fluxes"):
    records, ends = [], []
    for path in sorted((BASE / f"audit-{name}").glob("shard-*.jsonl")):
        assert path.with_suffix(".log").stat().st_size == 0, path
        for line in path.read_text().splitlines():
            record = json.loads(line)
            (ends if "complete" in record else records).append(record)
    records.sort(key=lambda r: r["index"])
    assert [r["index"] for r in records] == list(range(ANALYSES)) and len(ends) == ends[0]["shards"]
    identity, = {r["dataset_sha256"] for r in records}
    fields, violations, rejected = {}, [], []
    for r in records:
        for field, v in r["fields"].items():
            f = fields.setdefault(field, {"parameter": v["parameter"], "expected_domain": v["expected_domain"], "records": 0,
                                          "values": 0, "non_finite": 0, "missing_value_sentinels": 0, "outside_domain": 0,
                                          "minimum": v["minimum"], "maximum": v["maximum"]})
            for key in ("records", "values", "non_finite", "missing_value_sentinels", "outside_domain"):
                f[key] += v[key]
            f["minimum"] = min(f["minimum"], v["minimum"], key=lambda e: e["value"])
            f["maximum"] = max(f["maximum"], v["maximum"], key=lambda e: e["value"])
        member = r["file"].split("/")[1]
        for v in r["violations"]:
            source, message, cell = raw_negative[member + "00", v["model_level"], v["longitude_deg"], v["latitude_deg"]]
            assert cell["value"] == v["value_decoded_binary64"]
            violations.append({"valid_time": member, **v, "file": r["file"], "file_sha256": r["file_sha256"],
                               "raw": {"file": source["file"], "sha256": source["sha256"], "message": message["message"],
                                       "same_value": True, "steps_below_zero": cell["steps_below_zero"]}})
        if not r["admission"]["admitted"]:
            rejected.append({"index": r["index"], "file": r["file"], "error": r["admission"]["error"],
                             "accepted_with_listed_cells_zero": r["host_preparation"]["accepted"]})
            for c in r["host_preparation"]["columns"]:
                columns[name, member, c["x"], c["y"]] = c["height_agl_m_bits_top_to_bottom"]
        else:
            assert r["host_preparation"] == {**r["host_preparation"], "accepted": True, "input": "production input"}
    fluxes = [r["surface_fluxes"] for r in records if r["surface_fluxes"]]
    datasets.append({
        "id": name, "dataset_sha256": identity, "analyses": ANALYSES, "analyses_audited": len(records),
        "admitted_by_production_decoder_and_host_preparation": ANALYSES - len(rejected), "rejected": rejected,
        "violation_count": len(violations), "violations": violations, "fields": fields,
        "surface_flux_normalization_of_admitted_analyses": fluxes and {
            "analyses": len(fluxes), "clipped_solar_radiation_cells": sum(f["clipped_solar_radiation_cells"] for f in fluxes),
            "unfilled_zero_stress_cells": sum(f["unfilled_zero_stress_cells"] for f in fluxes)},
        "prepared_files": {r["file"]: r["file_sha256"] for r in records},
    })
assert len(raw_negative) == 11 == datasets[0]["violation_count"] == datasets[1]["violation_count"]
raw_fields = {}
for entry in raw_files:
    for parameter, v in entry["fields"].items():
        f = raw_fields.setdefault(parameter, {})
        for key, value in v.items():
            if value is None or isinstance(value, bool):
                f[key] = value
            elif key in ("minimum", "maximum"):
                f[key] = value if f.get(key) is None else (min if key == "minimum" else max)(f[key], value)
            else:
                f[key] = f.get(key, 0) + value
write("audit.json", {
    "schema": "flexpart-gpu.era5-input-domain-audit-614.v1",
    "decoder": {"repository_commit": COMMIT, "decoder_ids": ["flexpart-gpu.prepared-flex-extract-decoder.v1", "flexpart-gpu.prepared-flex-extract-decoder.v2"],
                "eccodes_api_version": 23401, "audit_source_sha256": sha256(HERE / "audit.rs"),
                "audit_executable_sha256": sha256(BASE / "bin/era5_domain_audit.exe")},
    "datasets": datasets,
    "raw_scan": {"decoder": "Python binding of ecCodes 2.34.1", "source_sha256": sha256(HERE / "raw_scan.py"), "files": len(raw_files),
                 "bytes": sum(f["bytes"] for f in raw_files), "fields_by_parameter": raw_fields,
                 "negative_specific_humidity_values": len(raw_negative)},
    "not_checked": [
        "device upload, device kernels and their column status: no GPU execution was allowed",
        "quantities derived on the device: common heights, W, density, u*, 1/L, mixing height, w*, tropopause",
        "rain 142 and 143: finite, not missing and not negative, but the production decoder does not map them",
        "spectral ln(ps) of the raw files: no grid point values; the prepared surface pressure is checked"],
})

output = BASE / "exp1/output"
cases = {}
for path in sorted(output.glob("*.txt")):
    assert (output / f"{path.stem}.exit").read_text().strip() == "0", path
    case = cases.setdefault(path.stem, {})
    for line in path.read_text().splitlines():
        word = line.split()
        if line.startswith("STORED"):
            case["stored"] = dict(zip(("negative", "non_finite", "above_one"), map(int, word[2:5])))
        elif line.startswith("CELL"):
            case.setdefault("stored_cells", []).append({"x": int(word[1]), "y": int(word[2]), "level_index": int(word[3]), "bits": word[5].lower()})
        elif line.startswith("RESULT") and word[1] == "reader":
            assert word[4] == word[5] == "0", line
        elif line.startswith("RESULT"):
            # Fortran writes no E before a three-digit exponent; those values are only placeholders for "none" or x/0.
            case.setdefault("difference_from_reader_state", {})[word[2]] = {
                "values": int(word[3]), "changed": int(word[4]), "non_finite": int(word[5]), "maximum_absolute": float(word[6]) if int(word[4]) else 0.0}
        elif line.startswith("HEIGHTS"):
            bits = [w.lower() for w in word[3:]]
            for dataset in ("europe-21d", "europe-21d-pbl-fluxes"):
                member = path.stem.split("-")[1].replace("base", "2018123006")
                assert columns[dataset, member, int(word[1]), int(word[2])] == bits, line[:40]
            top = cases[path.stem].setdefault("model_level_heights_equal_candidate_bits", {"columns": 0, "values": 0})
            top["columns"] += 1
            top["values"] += len(bits)
for d in datasets[0]["violations"]:
    bits = columns["europe-21d", d["valid_time"], d["x"], d["y"]]
    print(d["valid_time"], d["model_level"], d["longitude_deg"], d["latitude_deg"], d["value_binary32"],
          round(number(bits[d["model_level"] - 1]), 1), "m", round(d["raw"]["steps_below_zero"], 2))
assert len(cases) == 19
view = json.loads((BASE / "view-2/view.json").read_text())
write("oracle.json", {
    "schema": "flexpart-gpu.era5-input-domain-oracle-614.v1", "reference": view["reference"], "build": view["build"],
    "driver_sha256": sha256(HERE / "oracle.f90"), "launcher_sha256": sha256(HERE / "oracle.sh"), "controls_sha256": sha256(HERE / "controls.py"),
    "driver_executable_sha256": (BASE / "exp1/executable.sha256").read_text().split()[0], "compiler": (BASE / "exp1/compiler.txt").read_text().strip(),
    "inputs": {"2018123006": "europe-21d-pbl-fluxes", "2019010403": "europe-21d-pbl-fluxes", "2019010409": "europe-21d-pbl-fluxes", "base": "europe-21d, 2018123006"},
    "cases": cases})
