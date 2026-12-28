#!/usr/bin/env python3
"""Inputs that FLEXPART 11.2 resolves for the revised PBL corpus cases (#151).

``observe`` repeats archived pristine runs with the logging-only observer of #630, extended by the result of
``calcpar`` and the sampled wind. ``report`` reduces the traces to the resolved inputs. ``check`` compares the
stored report with the case files, the generator and the independent #63 replay. It needs no Docker.
Rules: ``fixtures/corpus/pbl-inputs-151-v1/registration.json``.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import shlex
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / name) for name in ("turbulence", "corpus")] + [str(ROOT / "scripts")]

import convective_pbl as pbl  # noqa: E402
import generate_pbl_grib as weather  # noqa: E402
import observe_timestep as observer  # noqa: E402

FIXTURE = ROOT / "fixtures/corpus/pbl-inputs-151-v1"
CASES = ("PBL-STABLE-004-R2", "PBL-NEUTRAL-005-R2", "PBL-UNSTABLE-006-R2")
DERIVED = {"ustar": "friction_velocity_m_s", "oli": "inv_obukhov_length_per_m",
           "wstar": "convective_velocity_scale_m_s", "h": "mixing_height_m"}
SOURCES = [Path(__file__), ROOT / "scripts/turbulence/observe_timestep.py"]
require, load = observer.require, observer.load


def text_sha256(path):
    """Hash of the committed text, independent of the line ends of the checkout."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def case_document(case):
    return load(ROOT / f"fixtures/corpus/cases/{case}.json")


def regime(h, length):
    """turbulence_mod::hanna: neutral below h/|L| = 1, else the sign of L."""
    if h / abs(length) < 1.0:
        return "neutral"
    return "unstable" if length < 0 else "stable"


# ---------------------------------------------------------------- original runs


def instrument(module, source, base=observer.instrument):
    """The #630 observer plus the four derived surface values of each cell and the sampled mean wind."""
    if module == "getfields_mod":
        source = observer.insert(
            source, "      hmix(ix,jy,1,n)=min(hmixmax,hmix(ix,jy,1,n)) ! set maximum PBL height",
            observer.emit("C", "n, ix, jy, ustar(ix,jy,1,n), oli(ix,jy,1,n), &\n"
                               "      wstar(ix,jy,1,n), hmix(ix,jy,1,n), sshf(ix,jy,1,n), sfcstress(ix,jy,1,n)"))
        return observer.insert(source, "  call calcpv(n)", observer.emit("P", "n, tropopause(0,0,1,n)"), before=True)
    source = base(module, source)
    if module == "advance_mod":
        source = observer.insert(source, "    part(ipart)%idt=max(part(ipart)%idt,mintime)",
                                 observer.emit("U", "ipart, u, v, w"))
    return source


def decode(directory):
    """Runs in the locked image: the uniform value of each message, as the original stores it."""
    import eccodes

    members = []
    for path in sorted(directory.glob("EN*")):
        values = {}
        with path.open("rb") as stream:
            while (message := eccodes.codes_grib_new_from_file(stream)) is not None:
                field = eccodes.codes_get_values(message)
                require(field.min() == field.max(), f"{path.name}: a field is not uniform")
                key = f"{eccodes.codes_get(message, 'indicatorOfParameter')}/{eccodes.codes_get(message, 'level')}"
                require(key not in values, f"{path.name}: duplicate message {key}")
                values[key] = pbl.f32(float(field[0]))
                eccodes.codes_release(message)
        members.append(values)
    require(len(members) == 2 and members[0] == members[1], "the weather changes in time")
    print(json.dumps(members[0]))


def observe(args):
    target = args.data_root.resolve(strict=True) / "Target"
    caches = target / "oracle-cache"
    archives = [target / "corpus/oracle-releases" / f"11.2-{observer.ENVIRONMENT}" / name for name in args.archives]
    status = load(archives[0] / "build-status.json")
    directory = caches / "flexpart-11.2" / status["cache_key"]
    build, objects = load(directory / "build.json"), directory / "artifacts"
    image = load(ROOT / "docker" / f"oracle-ci-images.{observer.ENVIRONMENT}.json")["images"]["fortran"]["reference"]
    require(build["identity"]["oracle_commit"] == observer.REVISION
            and build["identity"]["docker_image_reference"] == image
            and build["identity"]["build_profile"]["effective_fortran_flags"] == observer.FLAGS, "other build")
    for name, digest in build["artifacts_sha256"].items():
        require(observer.sha(objects / name) == digest, f"build artifact changed: {name}")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    observer.MODULES, observer.instrument = (*observer.MODULES, "getfields_mod"), instrument
    sources = observer.build_observer(caches / "sources/flexpart-11.2", objects, output, image)
    cases = {}
    for case, archive in zip(CASES, archives, strict=True):
        cases[case] = observer.run_case(case, archive, caches, objects, output, image, build)
        meteo = caches / f"meteo-{observer.ENVIRONMENT}" / cases[case]["weather_cache_key"]
        observer.docker(image, [(ROOT, "/repository", True), (meteo, "/meteo", True)],
                        ["python3", "/repository/scripts/corpus/pbl_case_inputs.py", "decode", "/meteo"],
                        output / case / "weather.json", cwd="/repository")
    receipt = {"reference_revision": observer.REVISION, "environment": observer.ENVIRONMENT, "image": image,
               "build_sha256": observer.sha(directory / "build.json"),
               "pristine_executable_sha256": build["oracle_executable_sha256"],
               "observer_executable_sha256": observer.sha(output / "flexpart-observer"),
               "observer_drivers_sha256": {path.name: text_sha256(path) for path in SOURCES},
               "sources": sources, "cases": cases}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- reduction


class Range:
    """Smallest and largest value of one sampled quantity."""

    def __init__(self):
        self.low, self.high = math.inf, -math.inf

    def add(self, value):
        self.low, self.high = min(self.low, value), max(self.high, value)

    def values(self):
        return [self.low, self.high]


def reduce_trace(lines):
    """Resolved inputs of one run: per cell from calcpar, and as sampled at the particles."""
    cells, tropopause, regimes, starts = {}, set(), {}, {}
    ranges = {name: Range() for name in ("h", "length", "ustar", "wstar", "height", "u", "v", "w")}
    density, below = {}, 0
    for line in lines:
        tag, *fields = line.split()
        tag = tag[-1:].decode()
        if tag == "C":
            key = tuple(map(float, fields[3:]))
            cells[key] = cells.get(key, 0) + 1
        elif tag == "P":
            tropopause.add(float(fields[1]))
        elif tag == "I":
            h, length = float(fields[3]), float(fields[8])
            name = regime(h, length)
            starts[name] = starts.get(name, 0) + 1
        elif tag == "U":
            for name, value in zip(("u", "v", "w"), fields[1:], strict=True):
                ranges[name].add(float(value))
        elif tag == "N":
            h, length, ustar, wstar, height = (float(fields[k]) for k in (4, 9, 10, 11, 12))
            rho, gradient = float(fields[14]), float(fields[15])
            name = regime(h, length)
            regimes[name] = regimes.get(name, 0) + 1
            for key, value in (("h", h), ("length", length), ("ustar", ustar), ("wstar", wstar), ("height", height)):
                ranges[key].add(value)
            band = int(height // 250) * 250
            if height > h:
                continue
            below += 1
            entry = density.setdefault(band, (Range(), Range()))
            entry[0].add(rho)
            entry[1].add(gradient / rho)
    return {
        "start_regimes": starts, "local_step_regimes": regimes,
        "sampled": {name: item.values() for name, item in ranges.items() if item.low <= item.high},
        "density_by_height": [
            {"from_m": band, "density_kg_m3": rho.values(), "gradient_over_density_per_m": quotient.values()}
            for band, (rho, quotient) in sorted(density.items())],
        "cells": [[*key, count] for key, count in sorted(cells.items())],
        "tropopause_m": sorted(tropopause),
    }


def replay(messages, profile, upward_flux_sign=1.0):
    """The documented rule of calcpar (#63) for the decoded weather, evaluated in binary32."""
    a, b = profile["hybrid_half_level_a_pa"], profile["hybrid_half_level_b"]
    single, levels = pbl.Single, len(a) - 1
    middle = lambda edges: [single(0.5 * (edges[k] + edges[k + 1])) for k in range(levels - 1, -1, -1)]  # noqa: E731
    vector = lambda parameter, ground: [single(messages[f"{ground}/0"])] + [  # noqa: E731
        single(messages[f"{parameter}/{k}"]) for k in range(levels, 0, -1)]
    humidity = vector(133, 134)
    humidity[0] = humidity[1]
    scalars = [single(messages[f"{key}/0"]) for key in (134, 167, 168, 180, 146)]
    scalars[4] = single(upward_flux_sign * scalars[4])
    result = pbl.column((*scalars, single(0.0), vector(130, 167), humidity, vector(131, 165), vector(132, 166)),
                        ([single(0.0), *middle(a)], [single(1.0), *middle(b)]), False)
    require(result is not None, "the replay finds no boundary-layer height")
    return dict(zip(("ustar", "oli", "wstar", "h"), map(float, result), strict=True))


def report(args):
    receipt = load(args.run / "receipt.json")
    result = {"schema": "flexpart-gpu.pbl-case-inputs.v1", "issue": 151, "receipt": receipt, "cases": {}, "predecessors": {}}
    for case in CASES:
        trace = args.run / case / "observer" / "trace.txt"
        require(observer.sha(trace) == receipt["cases"][case]["trace_sha256"], f"{case}: other trace")
        with trace.open("rb") as stream:
            observed = reduce_trace(stream)
        text = (args.run / case / "weather.json").read_text(encoding="utf-8")
        result["cases"][case] = {"weather": json.loads(text), **observed}
    for path in sorted((ROOT / "fixtures/turbulence/timestep-630-v1").glob("*-original-trace.zip")):
        with zipfile.ZipFile(path) as archive, archive.open(archive.namelist()[0]) as stream:
            observed = reduce_trace(stream)
        del observed["cells"], observed["tropopause_m"]
        result["predecessors"][path.name.removesuffix("-original-trace.zip")] = observed
    FIXTURE.mkdir(parents=True, exist_ok=True)
    (FIXTURE / "observation.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- offline check


def derived(observed):
    """The one set of values that calcpar gave for all cells of both analyses."""
    require(len(observed["cells"]) == 1, "calcpar gave different values in a uniform field")
    return dict(zip(("ustar", "oli", "wstar", "h"), map(pbl.f32, observed["cells"][0]), strict=False))


def equal(registration, quantity, a, b):
    bound = registration["criteria"]["absolute"].get({"h": "height_m", "height": "height_m"}.get(quantity, "other"), 0.0)
    return abs(a - b) <= max(1e-4 * max(abs(a), abs(b)), bound)


def check(document=None):
    """Return the rows of the mapping table, or raise at the first broken rule."""
    registration = load(FIXTURE / "registration.json")
    original = pbl.load(pbl.FIXTURE / "registration.json")
    document = document or load(FIXTURE / "observation.json")
    require(document["receipt"]["reference_revision"] == observer.REVISION, "other original")
    require(set(document["cases"]) == set(CASES), "other cases")
    profile = weather.load_profile("reference/oracle-meteorology/synthetic-grib-v2.json")
    rows = {}
    for case in CASES:
        observed, declared = document["cases"][case], case_document(case)
        expected = registration["cases"][case]["regime"]
        for key in ("start_regimes", "local_step_regimes"):
            require(set(observed[key]) == {expected}, f"{case}: {key} are {observed[key]}, not {expected}")
        require(observed["start_regimes"][expected] == declared["release"]["particle_count"], f"{case}: missing particles")
        values = derived(observed)
        require(observed["cells"][0][-1] == registration["cells_per_run"], f"{case}: incomplete calcpar record")

        # The weather file is the case: the flags of the fixture, the generator and the decoded messages agree.
        fixture = ROOT / f"fixtures/corpus/fortran/{case}/METEO_ARGS.txt"
        arguments = weather.arguments([*shlex.split(fixture.read_text(encoding="utf-8")), "--output-dir", "unused"])
        upper, surface = weather.fields(profile, arguments)
        intended = {f"{p}/{k + 1}": x for p, column in upper.items() for k, x in enumerate(column)}
        intended |= {f"{p}/{int(p == 152)}": x for p, x in surface.items()}
        require(set(intended) == set(observed["weather"]), f"{case}: other messages")
        for key, value in intended.items():
            require(abs(observed["weather"][key] - value) <= registration["criteria"]["packing_relative"] * abs(value),
                    f"{case}: message {key} holds {observed['weather'][key]}, not {value}")
        flux = declared["surface"]["sensible_heat_flux_w_m2"]
        require(observed["weather"]["146/0"] * flux < 0 and pbl.f32(observed["cells"][0][4]) == observed["weather"]["146/0"],
                f"{case}: the original did not read the converted heat flux")

        # The derived values of the case are the values of the original, and the documented rule explains them.
        predicted = replay(observed["weather"], profile)
        for name, key in DERIVED.items():
            require(pbl.f32(declared["surface"][key]) == values[name], f"{case}: {key} is not the original value")
            require(equal(original, name, predicted[name], values[name]), f"{case}: the replay gives another {name}")
        sampled = observed["sampled"]
        for name, value in (("h", values["h"]), ("ustar", values["ustar"]), ("wstar", values["wstar"]),
                            ("length", 1.0 / values["oli"])):
            require(all(equal(original, name, x, value) for x in sampled[name]), f"{case}: sampled {name} differs")
        for name, key in (("u", "u_m_s"), ("v", "v_m_s"), ("w", "w_m_s")):
            require(all(equal(original, name, x, declared["wind"][key]) for x in sampled[name]), f"{case}: sampled {name}")
        rows[case] = {**values, "length": 1.0 / values["oli"], "regime": expected, "replay": predicted,
                      "density_by_height": observed["density_by_height"]}
    for case, expected in registration["predecessor_regimes"].items():
        require(set(document["predecessors"][case]["local_step_regimes"]) == {expected}, f"{case}: other history")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("observe")
    run.add_argument("--data-root", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--archives", nargs=3, required=True, metavar="RUN_ID", help="pristine runs: stable, neutral, unstable")
    commands.add_parser("decode").add_argument("directory", type=Path)
    commands.add_parser("report").add_argument("run", type=Path)
    commands.add_parser("check")
    args = parser.parse_args()
    if args.command == "observe":
        observe(args)
    elif args.command == "decode":
        decode(args.directory)
    elif args.command == "report":
        report(args)
    else:
        for case, row in check().items():
            print(f"{case}: {row['regime']}, u* {row['ustar']}, 1/L {row['oli']}, w* {row['wstar']}, h {row['h']}")


if __name__ == "__main__":
    main()
