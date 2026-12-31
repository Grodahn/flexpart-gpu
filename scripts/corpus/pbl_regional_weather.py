#!/usr/bin/env python3
"""Regional native weather of the revised PBL corpus cases (#520, #151).

The original reads global synthetic GRIB files. The native candidate path takes regional grids only, from a
dataset of the pinned flex_extract programs. This tool makes that dataset for the same case:

* ``prepare`` (locked flex_extract image) writes the files of the original again with ``generate_pbl_grib.py``,
  takes the one value of each record, writes regional raw fields with it and runs ``calc_etadot`` and
  ``deacc_fluxes`` through ``prepare_m1_scale.py`` (#466, #623). The values are synthetic, the preparation is real.
* ``check`` compares every value of a dataset with the files of the original, cell by cell.
* ``compare`` applies the registered criteria to the device readback of the candidate.

``fixtures/corpus/regional-weather-520-v1/registration.json`` owns the criteria. Docs: docs/research/corpus-runner-520.md.
"""
import argparse
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import density_pair  # noqa: E402

REGISTRATION = ROOT / "fixtures/corpus/regional-weather-520-v1/registration.json"
CASES = ("PBL-STABLE-004-R2", "PBL-NEUTRAL-005-R2", "PBL-UNSTABLE-006-R2")
LEVELS = 37
SPACING_DEG = 0.1
MODEL = {130: "temperature", 133: "specific humidity", 131: "u wind", 132: "v wind"}
SURFACE = (134, 165, 166, 167, 168, 146, 176, 180, 181)
FLUXES = (146, 176, 180, 181)
ORIGINAL_MOTION, REGIONAL_MOTION = 135, 77
SURFACE_FIELDS = ("friction_velocity_m_s", "inv_obukhov_length_per_m", "convective_velocity_scale_m_s", "mixing_height_m")
WIND = ("u_m_s", "v_m_s", "w_m_s")
SAMPLE_TIMES_S = (0, 1800, 3600)
# Policy of #80 for prepared and sampled wind (docs/shared-height-query.md), unchanged.
WIND_ABSOLUTE_M_S, WIND_RELATIVE = 1e-6, 1e-5
# Logarithm of the surface pressure. The original files have it beside the pressure (134), the regional ones do not.
ORIGINAL_LOG_PRESSURE = 152


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text_sha256(path):
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def registration():
    """The registered criteria, if every file that they name is still the same."""
    document = load(REGISTRATION)
    for path, expected in document["bound_rules"].items():
        require(text_sha256(ROOT / path) == expected, f"{path} is not the registered file")
    for case, bound in document["cases"].items():
        require(text_sha256(ROOT / f"fixtures/corpus/cases/{case}.json") == bound["case_sha256"], f"{case}: other case file")
        require(text_sha256(original_path(case)) == bound["original_resolved_sha256"], f"{case}: other export of the original")
    return document


def original_path(case):
    return ROOT / f"fixtures/corpus/original-resolved-151-v1/{case}.json"


def word(value):
    """Bits of the nearest binary32 value."""
    return struct.pack("<f", value).hex()


# ---------------------------------------------------------------- the files of the original


def records(path):
    """Decoded values and hybrid coefficients of a GRIB file by parameter and level."""
    import eccodes as ec
    import numpy as np
    fields, hybrid = {}, None
    with Path(path).open("rb") as stream:
        while (handle := ec.codes_grib_new_from_file(stream)) is not None:
            key = ec.codes_get(handle, "paramId"), ec.codes_get(handle, "level")
            require(key not in fields, f"{path}: repeated record {key}")
            fields[key] = np.unique(ec.codes_get_values(handle))
            if key[0] in (130, 131, 132, 133):
                pv = ec.codes_get_array(handle, "pv")
                require(hybrid is None or np.array_equal(hybrid, pv), f"{path}: several vertical coordinates")
                hybrid = pv
            ec.codes_release(handle)
    return fields, hybrid


def source_values(path):
    """The one value of each record of a file of the original, and its hybrid coefficients."""
    fields, hybrid = records(path)
    require(all(len(values) == 1 for values in fields.values()), f"{path}: a record is not uniform")
    return {key: float(values[0]) for key, values in fields.items()}, hybrid


def generate_original(case, folder):
    """Write the weather of the original again. Its hashes must be the registered ones."""
    arguments = shlex.split((ROOT / f"fixtures/corpus/fortran/{case}/METEO_ARGS.txt").read_text(encoding="utf-8"))
    subprocess.run([sys.executable, str(ROOT / "scripts/generate_pbl_grib.py"), *arguments, "--output-dir", str(folder)],
                   check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
    files = {}
    for name, expected in registration()["cases"][case]["original_weather_sha256"].items():
        require(sha256(folder / name) == expected, f"{case}: {name} is not the file that the original read")
        files[datetime.strptime(name, "EN%Y%m%d%H")] = folder / name
    return files


# ---------------------------------------------------------------- regional raw fields


def hourly_amount(flux):
    """Hourly sum in GRIB1 encoding: the smallest one whose prepared value is not less than ``flux``.

    The encoding rounds down and has 6 hexadecimal digits. The formula is ``disaggregation.dapoly``
    of flex_extract for four equal hourly means.
    """
    def prepared(amount):
        mean = amount / 3600.0
        return -1.0 / 12.0 * mean + 7.0 / 12.0 * mean + 7.0 / 12.0 * mean - 1.0 / 12.0 * mean
    if flux == 0.0:
        return 0.0
    exponent = 0
    while abs(flux * 3600.0) >= 16.0**exponent:
        exponent += 1
    while abs(flux * 3600.0) < 16.0 ** (exponent - 1):
        exponent -= 1
    step = 16.0 ** (exponent - 6)
    amount = (math.floor(flux * 3600.0 / step) - 2) * step
    while prepared(amount) < flux:
        amount += step
    return amount


def log_pressure(pressure, exponential=math.exp):
    """The smallest binary64 number whose exponential is not less than the pressure."""
    value = math.log(pressure)
    while exponential(value) >= pressure:
        value = math.nextafter(value, 0.0)
    while exponential(value) < pressure:
        value = math.nextafter(value, math.inf)
    return value


def tools():
    """The accepted preparation tools, with the grid and levels of these cases in this process only."""
    sys.path.insert(0, str(ROOT / "scripts/scale"))
    import prepare_m1_scale as original
    import synthetic_era5_raw as synthetic
    envelope = original.envelope
    original.LEVELS, original.SPACING = LEVELS, SPACING_DEG
    envelope.LEVEL_COUNT, envelope.INTERFACE_COUNT = LEVELS, LEVELS + 1
    envelope.EXPECTED_MODEL = {(p, k) for p in (77, 130, 131, 132, 133) for k in range(1, LEVELS + 1)} | {(134, 1)}
    return original, synthetic


def regional_domain(original, case, times):
    grid = load(ROOT / f"fixtures/corpus/cases/{case}.json")["domain"]
    require((grid["dx_deg"], grid["dy_deg"]) == (SPACING_DEG, SPACING_DEG), f"{case}: other grid spacing")
    west, south = grid["xlon0_deg"], grid["ylat0_deg"]
    north, east = (round(start + SPACING_DEG * (count - 1), 6) for start, count in ((south, grid["ny"]), (west, grid["nx"])))

    class Regional(original.Domain):
        def namelist(self):
            text = super().namelist()
            require(text.count("137") == 2, "the namelist of the accepted tool changed")
            return text.replace("137", str(LEVELS))

        def analyses(self):
            return sorted(times)

    domain = Regional(case, {"area": f"{north}/{west}/{south}/{east}"})
    require((domain.nx, domain.ny) == (grid["nx"], grid["ny"]), f"{case}: other grid size")
    return domain


def write_raw(domain, synthetic, sources, hybrid, folder):
    """Raw files as a provider would deliver them: ERA5 record headers, values of the original."""
    import eccodes as ec
    import numpy as np

    class Writer(synthetic.Writer):
        current = None

        def pattern(self, parameter, level, _time):
            return np.full(domain.nx * domain.ny, self.current[parameter, level])

        def record(self, values, *arguments, **extra):
            self.current = values
            return self.regular(*arguments, iDirectionIncrementInDegrees=SPACING_DEG,
                                jDirectionIncrementInDegrees=SPACING_DEG, **extra)

        def pressure(self, time, value):
            handle = ec.codes_new_from_message(self.lnsp(time))
            values = np.zeros(ec.codes_get_size(handle, "values"))
            values[0] = log_pressure(value)
            # IEEE 64 for the mean value. IEEE 32 would move the pressure by up to 0.05 Pa.
            ec.codes_set(handle, "unpackedSubsetPrecision", 2)
            ec.codes_set_values(handle, values)
            require(ec.codes_get_values(handle)[0] == values[0], "the mean of the spectral pressure is not exact")
            return self.message(handle)

    writer = Writer(domain)
    ec.codes_set(writer.model, "PVPresent", 1)
    ec.codes_set_array(writer.model, "pv", hybrid)
    writer.pv = hybrid
    folder.mkdir(parents=True)
    by_day = {}
    for time in sorted(sources):
        by_day.setdefault(f"{time:%Y-%m-%d}", []).append(time)
    for date, times in by_day.items():
        model, surface, pressure = [], [], []
        for time in times:
            values = sources[time] | {(77, k): 0.0 for k in range(1, LEVELS + 1)} | {(129, 0): 0.0}
            require(all(sources[time][ORIGINAL_MOTION, k] == 0.0 for k in range(1, LEVELS + 1)),
                    "the preparation makes the motion from eta-dot, so only a zero motion is the same field")
            model += [writer.record(values, writer.model, time, p, k) for p in (77, *MODEL) for k in range(1, LEVELS + 1)]
            surface += [writer.record(values, writer.surface, time, p) for p in (129, 165, 166, 167, 168)]
            pressure.append(writer.pressure(time, values[134, 0]))
        for kind, messages in (("ml", model), ("surface", surface), ("spectral-lnsp", pressure)):
            (folder / f"era5-{date}-{kind}.grib").write_bytes(b"".join(messages))
    # One forecast whose hours 1 to 12 surround both analyses.
    base = min(sources) - timedelta(hours=6)
    first = sources[min(sources)]
    require(all(values[p, 0] == first[p, 0] for values in sources.values() for p in (*FLUXES, 142, 143)),
            "the hourly sums need the same fluxes in all analyses")
    amounts = {(p, 0): hourly_amount(first[p, 0]) for p in FLUXES} | {(p, 0): first[p, 0] for p in (142, 143)}
    require(amounts[142, 0] == amounts[143, 0] == 0.0, "the cases have no precipitation")
    for kind, parameters in (("rain", (142, 143)), ("pbl-fluxes", (146, 180, 181, 176))):
        (folder / f"era5-{base:%Y-%m-%d}-{base:%H}-{kind}.grib").write_bytes(b"".join(
            writer.record(amounts, writer.rain, base, p, timeRangeIndicator=4, P1=step - 1, P2=step)
            for step in range(1, 13) for p in parameters))
    return [(f"{base:%Y-%m-%d}", f"{base:%H}", range(1, 13))]


# ---------------------------------------------------------------- prepare and check


def prepare(case, binary, checkout, output):
    original, synthetic = tools()
    contract = synthetic.contract
    ec = original.ec
    require(ec.codes_get_api_version() == contract.ECCODES_VERSION, f"need ecCodes {contract.ECCODES_VERSION}")
    require(sha256(binary) == contract.CALC_ETADOT_SHA256, "unqualified calc_etadot executable")
    target, work = output / case, output / f"{case}.staging"
    require(not target.exists(), f"{target} exists")
    work.mkdir(parents=True)
    files = generate_original(case, work / "original")
    decoded = {time: source_values(path) for time, path in files.items()}
    hybrid = next(iter(decoded.values()))[1]
    require(all((pv == hybrid).all() for _, pv in decoded.values()), "analyses with different hybrid coefficients")
    domain = regional_domain(original, case, files)
    raw = work / "raw"
    forecasts = write_raw(domain, synthetic, {time: values for time, (values, _) in decoded.items()}, hybrid, raw)
    raw_sha256 = {path.name: sha256(path) for path in sorted(raw.glob("*.grib"))}
    sources, classes = original.load_deacc_fluxes(checkout, work / "source")
    fluxes = work / "fluxes"
    fluxes.mkdir()
    with (fluxes / "deacc_fluxes.log").open("w", encoding="utf-8") as log, redirect_stdout(log):
        checks = original.run_deacc_fluxes(domain, raw, classes, fluxes, domain.analyses(), forecasts, raw)
    entries, evidence, dataset = [], {}, work / "dataset"
    for date in sorted({f"{time:%Y-%m-%d}" for time in files}):
        for time, fields in original.analysis_fields(domain, raw, date).items():
            name = contract.stamp(time)
            folder = work / name
            folder.mkdir()
            original.run_calc_etadot(domain, binary, folder, fields)
            record, pv = original.assemble(domain, time, folder, fluxes / f"flux{name}.rain", False,
                                           fluxes / f"flux{name}.fluxes")
            require((pv.ravel() == hybrid).all(), "the preparation changed the hybrid coefficients")
            member = dataset / contract.MEMBER.format(name)
            member.parent.mkdir(parents=True)
            shutil.copyfile(folder / "complete.grib", member)
            entries.append({"valid_time_utc": time.strftime(contract.TIME_FORMAT), "valid_time_epoch_seconds": contract.epoch(time),
                            "file": contract.MEMBER.format(name), "bytes": member.stat().st_size, "sha256": sha256(member)})
            evidence[name] = {"w_recurrence": record["w_recurrence"]} | checks[name]
    interval, = {b["valid_time_epoch_seconds"] - a["valid_time_epoch_seconds"] for a, b in zip(entries, entries[1:])}
    manifest = {
        "schema": contract.MANIFEST_SCHEMA, "id": f"{case.lower()}-regional",
        "provider": {"name": "scripts/corpus/pbl_regional_weather.py", "product": "synthetic corpus weather, no ERA5 data",
                     "case_id": case, "registration_sha256": text_sha256(REGISTRATION),
                     "original_sha256": {path.name: sha256(path) for path in files.values()}},
        "coverage": {"start_utc": entries[0]["valid_time_utc"], "end_utc": entries[-1]["valid_time_utc"],
                     "analysis_interval_seconds": interval, "halo_analyses": 0},
        "grid": {"nx": domain.nx, "ny": domain.ny, "xlon0_deg": domain.west, "ylat0_deg": domain.south,
                 "dx_deg": SPACING_DEG, "dy_deg": SPACING_DEG, "longitude_domain": "minus180_to180"},
        "model_levels": LEVELS, "hybrid_a_interface_pa": hybrid[:LEVELS + 1].tolist(),
        "hybrid_b_interface": hybrid[LEVELS + 1:].tolist(),
        "preprocessor": {"flex_extract_commit": contract.FLEX_EXTRACT_COMMIT, "calc_etadot_sha256": contract.CALC_ETADOT_SHA256},
        "preparation": contract.preparation_identity(sources, domain.namelist(), surface_fluxes=True),
        "raw": [{"file": name, "sha256": value} for name, value in raw_sha256.items()],
        "supplement": {"parameters": contract.FLUX_PARAMETERS, "base": None,
                       "note": "the fluxes belong to the same preparation; there is no separate base dataset"},
        "analyses": entries}
    contract.write_json(dataset / contract.MANIFEST_NAME, {"dataset_sha256": contract.canonical_sha256(manifest)} | manifest | {
        "evidence": {"origin": "pbl_regional_weather.py", "analyses": evidence}})
    report = check(case, dataset, work / "original")
    require(not report["failures"], f"{case}: {report['failures'][:3]}")
    dataset.rename(target)
    return report | {"dataset_sha256": load(target / contract.MANIFEST_NAME)["dataset_sha256"], "manifest": manifest}


def record_pairs(case, source, regional):
    """Keys of each compared record in both files. A record that no pair names is an error."""
    pairs = {(MODEL[p], k): ((p, k), (p, k)) for p in MODEL for k in range(1, LEVELS + 1)}
    pairs |= {("vertical motion", k): ((ORIGINAL_MOTION, k), (REGIONAL_MOTION, k)) for k in range(1, LEVELS + 1)}
    pairs |= {("surface", p): ((p, 0), (p, int(p == 134))) for p in SURFACE + (142, 143)}
    for side, (fields, known) in enumerate(((source, ORIGINAL_LOG_PRESSURE), (regional, 129))):
        rest = {key[0] for key in fields.keys() - {keys[side] for keys in pairs.values()}}
        require(rest == {known}, f"{case}: {('original', 'regional')[side]} file with other records {sorted(rest)}")
    return pairs


def check(case, dataset, original_folder):
    """Criterion ``source_words``: equal binary32 words in every cell of every record."""
    manifest = load(dataset / "dataset.json")
    failures, compared = [], 0
    names = registration()["cases"][case]["original_weather_sha256"]
    require(len(manifest["analyses"]) == len(names), f"{case}: other number of analyses")
    for entry, (name, expected) in zip(manifest["analyses"], sorted(names.items())):
        require(sha256(original_folder / name) == expected, f"{case}: {name} is not the file that the original read")
        require(sha256(dataset / entry["file"]) == entry["sha256"], f"{case}: {entry['file']} changed")
        require(entry["valid_time_utc"] == datetime.strptime(name, "EN%Y%m%d%H").strftime("%Y-%m-%dT%H:%M:%SZ"), "other time")
        (source, source_pv), (regional, regional_pv) = (records(path) for path in (original_folder / name, dataset / entry["file"]))
        pairs = record_pairs(case, source, regional)
        require(not regional[129, 0].any(), f"{case}: the regional orography is not zero")
        for label, keys in pairs.items():
            words = [set(map(word, values)) for values in (source[keys[0]], regional[keys[1]])]
            compared += 1
            if len(words[0]) != 1 or words[0] != words[1]:
                failures.append({"analysis": name, "record": label, "original": source[keys[0]].tolist()[:2],
                                 "regional": regional[keys[1]].tolist()[:2]})
        if [word(v) for v in source_pv] != [word(v) for v in regional_pv]:
            failures.append({"analysis": name, "record": "hybrid coefficients"})
    return {"case": case, "records": compared, "failures": failures}


# ---------------------------------------------------------------- compare


def sampled_positions(original, domain):
    """Release point and corners of the particle extent in grid units, as the device test forms them."""
    lon, lat = original["particles"]["lon_deg"], original["particles"]["lat_deg"]

    def cell(degrees, axis):
        units = (degrees - domain[f"{axis[0]}0_deg"]) / domain[f"{axis[1]}_deg"]
        return round(units * 2**20) / 2**20
    # Corners of an extent that ends at the release point coincide with it.
    return {(cell(x, ("xlon", "dx")), cell(y, ("ylat", "dy"))) for x, y in [(10.0, 10.0), *((x, y) for x in lon for y in lat)]}


def show(condition, reason):
    if not condition:
        raise AssertionError(reason)


def complete_stations(original, candidate, domain, heights):
    """Samples by position and time, then by height. All required ones exist.

    A corner that coincides with the release point is sampled twice, with the same numbers.
    """
    stations = {}
    for sample in candidate["samples"]:
        station = stations.setdefault((sample["x"], sample["y"], sample["time_s"]), {})
        show(station.setdefault(sample["height_m"], sample) == sample, f"two different samples at {sample['height_m']} m")
    expected = {(x, y, time) for x, y in sampled_positions(original, domain) for time in SAMPLE_TIMES_S}
    show(stations.keys() == expected, f"samples at {len(stations)} positions and times, {len(expected)} are required")
    for (x, y, time), values in stations.items():
        missing = [z for z in heights if z not in values]
        show(not missing, f"no candidate sample at {missing[:2]} for cell {x}, {y} and {time} s")
    return stations


def compare(original, candidate, case):
    """Apply the registered criteria to a device readback. Each criterion has its first failure or None."""
    rule = load(density_pair.FIXED_PATHS[density_pair.RULE])
    results = {}

    def criterion(name, function):
        try:
            function()
            results[name] = None
        except AssertionError as error:
            results[name] = str(error)

    def grid():
        for key, value in candidate["grid"].items():
            show(key == "longitude_domain" or value == case["domain"][key], f"other {key}: {value}")
        show(candidate["analysis_times_s"] == original["analysis_times_s"], "other analysis times")

    def heights():
        pairs = list(zip(original["model_heights_m"], candidate["model_heights_m"]))
        show(len(pairs) == len(original["model_heights_m"]) == len(candidate["model_heights_m"]), "other number of heights")
        for k, (a, b) in enumerate(pairs):
            show(word(a) == word(b), f"height {k}: original {a}, candidate {b}")

    def uniform():
        # Numbers, as the check of #52 compares them: both signs of zero are one value. ``wind`` compares words.
        cells = candidate["grid"]["nx"] * candidate["grid"]["ny"] * len(candidate["analysis_times_s"])
        for name, field in {**candidate["surface"], **candidate["levels"]}.items():
            show(field["cells"] == cells, f"{name} covers {field['cells']} of {cells} cells")
            for k, (low, high) in enumerate(zip(field["min"], field["max"], strict=True)):
                show(low == high, f"{name} [{k}] goes from {low} to {high}")

    def equal_words(group, names):
        for name in names:
            a, b = original[group][name]["min"], candidate[group][name]
            show(len(a) == len(b["min"]) == len(b["max"]), f"{name} has another number of levels")
            for k, (x, low, high) in enumerate(zip(a, b["min"], b["max"])):
                show(word(x) == word(low) == word(high), f"{name} [{k}]: original {x}, candidate {low} to {high}")

    def density_levels():
        show(original["model_heights_m"] == candidate["model_heights_m"], "the density rule needs the same stored heights")
        density_pair.compare_levels(rule, original, candidate, len(original["model_heights_m"]) - 1, show)

    def density_samples(top, heights):
        by_height = {sample["height_m"]: sample for sample in original["samples"]}
        for values in complete_stations(original, candidate, case["domain"], heights).values():
            density_pair.check(rule, original, candidate, [{z: source[z] for z in heights} for source in (by_height, values)],
                               top, show)

    release = struct.unpack("<f", struct.pack("<f", case["release"]["geometry"]["z_m"]))[0]
    criterion("grid", grid)
    criterion("heights", heights)
    criterion("uniform", uniform)
    criterion("surface", lambda: equal_words("surface", SURFACE_FIELDS))
    criterion("wind", lambda: equal_words("levels", WIND))
    criterion("density_levels", density_levels)
    criterion("density_samples", lambda: density_samples(
        original["particles"]["height_m"][1], [sample["height_m"] for sample in original["samples"]]))
    criterion("release_height", lambda: density_samples(release, [release]))
    return results


def differences(original, candidate):
    """Numbers without a verdict of their own."""
    report = {"surface": {name: {"original": original["surface"][name]["min"][0], "candidate": candidate["surface"][name]["min"][0]}
                          for name in SURFACE_FIELDS}}
    for name in (*WIND, *density_pair.QUANTITIES):
        pairs = list(zip(original["levels"][name]["min"], candidate["levels"][name]["min"]))
        report[name] = {"levels": len(pairs), "equal_words": sum(word(a) == word(b) for a, b in pairs),
                        "equal_numbers": sum(a == b for a, b in pairs),
                        "largest_difference": max(abs(b - a) for a, b in pairs)}
    for name in WIND:
        expected = original["samples"][0][name]
        values = [sample[name] for sample in candidate["samples"]]
        report[f"sampled_{name}"] = {"samples": len(values), "other_words": sum(word(v) != word(expected) for v in values),
                                     "other_numbers": sum(v != expected for v in values),
                                     "largest_difference": max(abs(v - expected) for v in values)}
    return report


def wind_rounding(original, candidate, domain):
    """Diagnosis, no criterion: the wind policy of #80 at all stored heights and all samples.

    The policy is older than this comparison and used unchanged, but it was applied here only after the
    registered criterion of equal words had failed. All fields are uniform and constant, and U and V are the
    same at all heights, so it cannot show the wind of another level, time or cell.
    """
    largest = {}

    def agree(place, name, a, b):
        tolerance = WIND_ABSOLUTE_M_S + WIND_RELATIVE * max(abs(a), abs(b))
        # An infinite number would make its own tolerance infinite.
        show(math.isfinite(b) and abs(a - b) <= tolerance, f"{name} at {place}: original {a}, candidate {b}")
        kind = "samples" if place.endswith(" s") else "levels"
        largest[kind] = max(largest.get(kind, 0.0), abs(a - b) / tolerance)

    try:
        count = len(original["model_heights_m"])
        for name in WIND:
            for side in ("min", "max"):
                a, b = original["levels"][name][side], candidate["levels"][name][side]
                show(len(a) == len(b) == count, f"{name} has {len(b)} of {count} levels")
                for k, pair in enumerate(zip(a, b)):
                    agree(f"level {k}", name, *pair)
        by_height = {sample["height_m"]: sample for sample in original["samples"]}
        for (x, y, time), values in complete_stations(original, candidate, domain, by_height).items():
            show(values.keys() == by_height.keys(), "samples at other heights than the original")
            for z, sample in values.items():
                for name in WIND:
                    agree(f"{z} m, cell {x}, {y}, {time} s", name, by_height[z][name], sample[name])
    except AssertionError as error:
        return {"accepted": False, "refusal": str(error)}
    return {"accepted": True, "largest_share_of_the_tolerance": largest}


@lru_cache
def admissible_surface(dataset):
    """Results that the rule of #667 admits for the column of a dataset, and the function that matches them."""
    sys.path.insert(0, str(ROOT / "scripts/turbulence"))
    import calcpar_real as rule
    rule.device.Bounded.rule = load(rule.device.DOCUMENT)["epsilons"]
    # Every cell of both analyses has the same words (``check``), so one column is enough.
    fields, levels, count = rule.read_analysis(dataset / load(dataset / "dataset.json")["analyses"][0]["file"])
    return rule.admissible(rule.column(fields, count, 0, 0), levels), rule.matching


def surface_rounding(dataset, original, candidate):
    """Diagnosis, no criterion: the rule of #667 for the derivation of the surface fields, for this column.

    Its method and its numbers per operation are older than this comparison and are used unchanged, but it
    was applied here only after the registered criterion of equal words had failed. Both programs must be
    on the same path (level, sublevel, iterations): in the stable case rounding admits two.
    """
    paths, matching = admissible_surface(dataset)
    order = ("friction_velocity_m_s", "inv_obukhov_length_per_m", "convective_velocity_scale_m_s", "mixing_height_m")
    words = [[document["surface"][name]["min"][0] for name in order] for document in (original, candidate)]
    accepted = [path for path in paths if path in matching(words[0], paths) and path in matching(words[1], paths)
                and all(abs(a - b) <= bound for a, b, bound in zip(*words, path[7:]))]
    share = {name: abs(a - b) / bound if bound else float(a != b)
             for name, a, b, bound in zip(order, *words, accepted[0][7:])} if accepted else None
    return {"admissible_results": len(paths), "accepted": bool(accepted), "share_of_the_bound": share}


CRITERIA = ("grid", "heights", "uniform", "surface", "wind", "density_levels", "density_samples", "release_height")
# Criteria that ``--open`` may name. Each has a diagnosis that limits its failure.
DIAGNOSES = {"surface": "diagnosis_surface_rounding_667", "wind": "diagnosis_wind_rounding_80"}
# The first criterion that each control has to fail. ``surface_rounding`` stands for the #667 diagnosis.
CONTROLS = {"wrong_flux_sign": "surface_rounding", "other_column": "heights", "changed_cell": "uniform"}


def require_complete(path, original, readback):
    """Every number that a criterion, a diagnosis or the report reads exists."""
    for group, names in (("surface", SURFACE_FIELDS), ("levels", (*WIND, *density_pair.QUANTITIES))):
        for name in names:
            field, count = readback[group].get(name, {}), len(original[group][name]["min"])
            require(len(field.get("min", ())) == len(field.get("max", ())) == count, f"{path}: incomplete {name}")
    require(readback["samples"] and all(name in sample for sample in readback["samples"]
                                        for name in (*WIND, *density_pair.QUANTITIES)), f"{path}: incomplete samples")


def compare_file(path, datasets):
    readback = load(path)
    case, control = readback["case_id"], readback.get("control")
    registration()
    require(readback["dataset_sha256"] == load(datasets / case / "dataset.json")["dataset_sha256"], f"{path}: other dataset")
    original, declared = load(original_path(case)), load(ROOT / f"fixtures/corpus/cases/{case}.json")
    require_complete(path, original, readback)
    results = compare(original, readback, declared)
    require(tuple(results) == CRITERIA, f"{path}: only {list(results)} were evaluated")
    rounding = surface_rounding(datasets / case, original, readback)
    report = {"case_id": case, "control": control, "adapter": readback["adapter"], "revision": readback["revision"],
              "dataset_sha256": readback["dataset_sha256"], "readback_sha256": sha256(path), "criteria": results,
              "failed": [name for name, failure in results.items() if failure]}
    if control:
        expected = CONTROLS[control]
        refused = not rounding["accepted"] if expected == "surface_rounding" else results[expected] is not None
        return report | {"must_fail": expected, "refused": refused, "state": "REFUSED" if refused else "FAIL"}
    others = {other: compare(load(original_path(other)), readback, declared)["heights"] for other in CASES if other != case}
    require(all(others.values()), f"{case}: the heights do not separate the cases")
    return report | {"reported": differences(original, readback), "diagnosis_surface_rounding_667": rounding,
                     "diagnosis_wind_rounding_80": wind_rounding(original, readback, declared["domain"]),
                     "wrong_case_heights": others, "state": "FAIL" if report["failed"] else "PASS"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("prepare")
    command.add_argument("calc_etadot", type=Path)
    command.add_argument("flex_extract", type=Path)
    command.add_argument("output", type=Path)
    command = commands.add_parser("check")
    command.add_argument("datasets", type=Path, help="folder with one dataset for each case")
    command.add_argument("work", type=Path, help="new folder for the regenerated files of the original")
    command = commands.add_parser("compare")
    command.add_argument("readbacks", type=Path, nargs="+")
    command.add_argument("--output", type=Path)
    command.add_argument("--datasets", type=Path, default=REGISTRATION.parent)
    command.add_argument("--open", nargs="+", default=[], choices=tuple(DIAGNOSES),
                         help="exit 0 although these criteria fail, if both diagnoses accept the differences. "
                              "The report keeps the state FAIL")
    args = parser.parse_args(argv)
    if args.command == "prepare":
        reports = [prepare(case, args.calc_etadot.resolve(), args.flex_extract.resolve(), args.output.resolve()) for case in CASES]
        for report in reports:
            del report["manifest"]
        failed = False
    elif args.command == "check":
        reports = []
        for case in CASES:
            generate_original(case, args.work / case)
            reports.append(check(case, args.datasets / case, args.work / case))
        failed = any(report["failures"] for report in reports)
    else:
        reports = [compare_file(path, args.datasets) for path in args.readbacks]
        found = sorted((report["case_id"], report["control"] or "") for report in reports)
        required = sorted((case, control) for case in CASES for control in ("", *CONTROLS))
        require(found == required, f"readbacks of {found}, {required} are required")
        require(len({(report["revision"], json.dumps(report["adapter"], sort_keys=True)) for report in reports}) == 1,
                "readbacks of different revisions or adapters")
        failed = any(report["state"] == "FAIL" if report["control"] else
                     set(report["failed"]) - set(args.open) or not all(report[name]["accepted"] for name in DIAGNOSES.values())
                     for report in reports)
        if args.output:
            args.output.write_text(json.dumps(reports, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(reports, indent=1))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
