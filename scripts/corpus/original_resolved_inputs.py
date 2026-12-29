#!/usr/bin/env python3
"""Inputs that FLEXPART 11.2 resolves in the PBL cases, in the form of the #673 evidence (#151).

``observe`` repeats the archived pristine runs with a logging-only observer and proves with the restart files
of the original that no particle bit changes. ``report`` reduces the traces to one
``schemas/resolved-inputs-v1.schema.json`` file for each case. ``check`` tests the stored files without Docker.
Rules: ``fixtures/corpus/original-resolved-151-v1/registration.json``. The files describe one side only and
hold no verdict.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / name) for name in ("turbulence", "corpus")] + [str(ROOT / "scripts")]

import observe_timestep as observer  # noqa: E402
import pbl_case_inputs as inputs  # noqa: E402
import validation_case_schema as schemas  # noqa: E402

FIXTURE = ROOT / "fixtures/corpus/original-resolved-151-v1"
MANIFESTS = ROOT / "fixtures/corpus/field-evidence-673-v1"
SCHEMA = ROOT / "schemas/resolved-inputs-v1.schema.json"
SOURCES = [Path(__file__), ROOT / "scripts/turbulence/observe_timestep.py", ROOT / "scripts/corpus/pbl_case_inputs.py"]
MODULES = ("turbulence_mod", "initialise_mod", "advance_mod", "timemanager_mod")
SAMPLING_FILE = "resolved_inputs.txt"
SPREAD_TIMES_S = (0, 1800, 3600)
OUTER_STEP_S = 300
SURFACE = ("friction_velocity_m_s", "inv_obukhov_length_per_m", "convective_velocity_scale_m_s", "mixing_height_m")
COLUMN = ("u_m_s", "v_m_s", "w_m_s", "air_density_kg_m3", "density_gradient_kg_m4")
# Options and output of each run. A sampled run reads SAMPLING_FILE, a control run writes restart files.
RUNS = {"pristine": (False, False), "probe": (False, False), "observer": (True, False), "repeat": (True, False),
        "control-pristine": (False, True), "control-observer": (True, True)}
require, load, f32 = observer.require, observer.load, inputs.pbl.f32


def single(text):
    """The binary32 word behind nine printed digits."""
    return f32(float(text))


# ---------------------------------------------------------------- observer


# Reads fields only. It samples with the routines of the original before the particle loop of an outer step.
# These routines set the work variables of interpol_mod, which init_particle and advance set again.
RESOLVED_INPUTS = f"""subroutine resolved_inputs(itime)
  integer, intent(in) :: itime
  integer :: column, row, level, analysis, point, moment, item, points, moments, heights, input
  integer, allocatable :: at(:)
  real, allocatable :: xs(:), ys(:), zs(:)
  real :: density_here, gradient_here
  logical :: sampled

{observer.emit("G", "nx, ny, nz, dx, dy, xlon0, ylat0, xpoint1(1), ypoint1(1)")}
  do level=1,nz
{observer.emit("H", "level, height(level)")}
  end do
  do analysis=1,2
    do row=0,ny-1
      do column=0,nx-1
{observer.emit("C", "analysis, column, row, ustar(column,row,1,memind(analysis)), oli(column,row,1,memind(analysis)), &"
                    + chr(10) + "      wstar(column,row,1,memind(analysis)), hmix(column,row,1,memind(analysis))")}
        do level=1,nz
{observer.emit("V", "analysis, column, row, level, uu(column,row,level,memind(analysis)), &" + chr(10)
                    + "      vv(column,row,level,memind(analysis)), ww(column,row,level,memind(analysis)), &" + chr(10)
                    + "      rho(column,row,level,memind(analysis)), drhodz(column,row,level,memind(analysis))")}
        end do
      end do
    end do
  end do

  inquire(file='{SAMPLING_FILE}', exist=sampled)
  if (.not. sampled) return
  open(newunit=input, file='{SAMPLING_FILE}', status='old')
  read(input,*) points, moments, heights
  allocate(xs(points), ys(points), at(moments), zs(heights))
  do point=1,points
    read(input,*) xs(point), ys(point)
  end do
  read(input,*) at
  do item=1,heights
    read(input,*) zs(item)
  end do
  close(input)
  do point=1,points
    call find_ngrid(xs(point), ys(point))
    call find_grid_indices(xs(point), ys(point))
    do moment=1,moments
      do item=1,heights
        call interpol_pbl(at(moment), xs(point), ys(point), zs(item), 0., 1)
        call interpol_pbl_short(zs(item), density_here, gradient_here, 1)
{observer.emit("X", "point, at(moment), zs(item), u, v, w, density_here, gradient_here")}
      end do
    end do
  end do
end subroutine resolved_inputs

"""


def instrument(module, source):
    insert, emit = observer.insert, observer.emit
    if module == "turbulence_mod":
        return insert(source, "      zts=real(part(ipart)%z)", emit("F", "ipart, zts"))
    if module == "initialise_mod":
        return insert(source, "end subroutine init_particle",
                      emit("I", "ipart, itime, part(ipart)%xlon, part(ipart)%ylat, part(ipart)%z, &\n"
                           "      part(ipart)%turbvel%u, part(ipart)%turbvel%v, part(ipart)%turbvel%w, &\n"
                           "      part(ipart)%turbvel%w*sigw, sigw, h"), before=True)
    if module == "advance_mod":
        source = insert(source, "    call interpol_pbl_short(zts,rhoa,rhograd,ithread+1) ! Vertical interpolation",
                        emit("L", "ipart, itime, loop, zts, h, u, v, w, rhoa, rhograd"))
        source = insert(source, "  call interpol_wind(itime,xts,yts,zts,ztseta)", emit("A", "ipart, itime, zts, h, u, v, w"))
        return insert(source, "end module advance_mod", RESOLVED_INPUTS, before=True)
    source = insert(source, "  use advance_mod, only: advance", "  use advance_mod, only: resolved_inputs\n")
    source = insert(source, "    if (itime.eq.ideltas) exit         ! almost finished",
                    emit("M", "itime, memtime(1), memtime(2), memind(1), memind(2)")
                    + "    if (itime.eq.itime_init) call resolved_inputs(itime)\n")
    return insert(source, "      call advance(itime,j,thread)",
                  emit("E", "j, itime, part(j)%xlon, part(j)%ylat, part(j)%z, part(j)%nstop"))


def sample_heights(case, stored, highest):
    """The registered knots and midpoints, as field_evidence.py requires them for the highest particle."""
    candidates = (*stored, *case["domain"]["wind_heights_m"])
    knots = sorted({0.0, f32(case["release"]["geometry"]["z_m"]), f32(highest)} | {f32(z) for z in candidates if f32(z) <= highest})
    return sorted({*knots, *(f32((a + b) / 2) for a, b in zip(knots, knots[1:]))})


def sampling_text(points, heights):
    lines = [f"{len(points)} {len(SPREAD_TIMES_S)} {len(heights)}", *(f"{x:.9g} {y:.9g}" for x, y in points),
             " ".join(map(str, SPREAD_TIMES_S)), *(f"{z:.9g}" for z in heights)]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- original runs


def execute(case, name, context, sampling):
    """One run in its own folder. Returns the hash of the trace and of the trace without samples."""
    run, meteo, concentrations, runtime, _ = context["inputs"]
    sampled, control = RUNS[name]
    folder = context["output"] / case / name
    folder.mkdir(parents=True)
    shutil.copytree(run / "options", folder / "options")
    shutil.copyfile(run / "pathnames", folder / "pathnames")
    (folder / "output").mkdir()
    if sampled:
        (folder / SAMPLING_FILE).write_text(sampling, encoding="ascii", newline="\n")
    if control:
        command = folder / "options/COMMAND"
        text = command.read_text(encoding="ascii")
        text, changed = re.subn(r"(?m)^( IPOUT= *)2,$", r"\g<1>0,", text)
        require(changed == 1 and "LOUTRESTART" not in text and text.rstrip().endswith("/"), f"{case}: unexpected COMMAND")
        # The original accepts this restart interval only without particle output (readoptions_mod.f90:readpartoptions).
        command.write_text(text.rstrip()[:-1] + f"LOUTRESTART= {OUTER_STEP_S},\n /\n", encoding="ascii", newline="\n")
    pristine = name.endswith("pristine")
    raw = folder / "raw.log"
    observer.docker(context["image"], [(context["output"], "/work", False), (context["objects"], "/oracle-obj", True),
                                       (meteo, "/oracle-meteo", True)],
                    ["/oracle-obj/FLEXPART" if pristine else "/work/flexpart-observer"], raw,
                    cwd=f"/work/{case}/{name}", runtime=runtime)
    whole, particles, completed = hashlib.sha256(), hashlib.sha256(), False
    with raw.open("rb") as stream, (folder / "trace.txt").open("wb") as trace, (folder / "fortran.log").open("wb") as log:
        for line in stream:
            if line.lstrip().startswith(b"630:"):
                line = line.strip() + b"\n"
                trace.write(line)
                whole.update(line)
                if not line.startswith(b"630:X"):
                    particles.update(line)
            else:
                log.write(line)
                completed |= b"COMPLETED A FLEXPART MODEL RUN" in line
    raw.unlink()
    require(completed, f"{case}/{name}: run did not finish")
    require((((folder / "trace.txt").stat().st_size) == 0) == pristine, f"{case}/{name}: unexpected trace")
    for field, digest in concentrations.items():
        require(observer.sha(folder / "output" / field) == digest, f"{case}/{name}: archived concentration bytes differ: {field}")
    return whole.hexdigest(), particles.hexdigest()


def restart_hashes(folder):
    return {path.name: observer.sha(path) for path in sorted((folder / "output").glob("restart_*"))}


def observe_case(case, archive, context):
    context = {**context, "inputs": observer.archived_inputs(case, archive, context["caches"])}
    manifest = context["inputs"][4]
    require(manifest["oracle"]["executable_sha256"] == context["build"]["oracle_executable_sha256"], f"{case}: other pristine build")
    folder, hashes = context["output"] / case, {}
    for name in ("pristine", "probe"):
        hashes[name] = execute(case, name, context, None)
    with (folder / "probe/trace.txt").open("rb") as stream:
        probe = reduce_trace(stream)
    (west, east), (south, north) = probe["extent"]["x"], probe["extent"]["y"]
    points = [probe["release_point"], (west, south), (east, south), (west, north), (east, north)]
    heights = sample_heights(inputs.case_document(case), probe["heights"], probe["extent"]["z"][1])
    for name in RUNS:
        if name not in hashes:
            hashes[name] = execute(case, name, context, sampling_text(points, heights))
    require(hashes["observer"] == hashes["repeat"] == hashes["control-observer"], f"{case}: the observer traces differ")
    require(hashes["observer"][1] == hashes["probe"][1], f"{case}: sampling changes the particle records")
    restarts = [restart_hashes(folder / name) for name in ("control-pristine", "control-observer")]
    require(restarts[0] == restarts[1], f"{case}: the observer changes the particle state")
    return {"archive": archive.name, "run_manifest_sha256": observer.sha(archive / "oracle" / case / "run_manifest.json"),
            "weather_cache_key": context["inputs"][1].name, "runtime": context["inputs"][3],
            "native_concentrations_sha256": context["inputs"][2], "restart_files_sha256": restarts[0],
            "trace_sha256": hashes["observer"][0], "trace_without_samples_sha256": hashes["observer"][1]}


def observe(args):
    registration = load(FIXTURE / "registration.json")
    target = args.data_root.resolve(strict=True) / "Target"
    caches = target / "oracle-cache"
    archives = {case: target / "corpus/oracle-releases" / f"11.2-{observer.ENVIRONMENT}" / entry["archive"]
                for case, entry in registration["cases"].items()}
    status = load(archives[inputs.CASES[0]] / "build-status.json")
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
    observer.MODULES, observer.instrument = MODULES, instrument
    sources = observer.build_observer(caches / "sources/flexpart-11.2", objects, output, image)
    context = {"caches": caches, "objects": objects, "output": output, "image": image, "build": build}
    cases = {case: observe_case(case, archives[case], context) for case in inputs.CASES}
    receipt = {"reference_revision": observer.REVISION, "environment": observer.ENVIRONMENT, "image": image,
               "build_sha256": observer.sha(directory / "build.json"),
               "pristine_executable_sha256": build["oracle_executable_sha256"],
               "observer_executable_sha256": observer.sha(output / "flexpart-observer"),
               "observer_drivers_sha256": {path.name: inputs.text_sha256(path) for path in SOURCES},
               "sources": sources, "cases": cases}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- reduction


class Extent(inputs.Range):
    """Smallest and largest value. A value that is not finite stops the reduction."""

    def add(self, value):
        require(math.isfinite(value), "a value is not finite")
        super().add(value)


def reduce_trace(lines):
    """Raw values of one trace, still in the coordinates of the original."""
    extent = {axis: Extent() for axis in "xyz"}
    heights, surface, levels, samples, release, first = {}, [Extent() for _ in SURFACE], {}, {}, {}, {}
    cells, windows, ends, density, wind = [0, {}], {}, {}, {}, [Extent() for _ in range(3)]
    grid = point = None
    steps = above = 0
    for line in lines:
        tag, *fields = line.split()
        tag = tag[-1:].decode()
        if tag == "F":
            extent["z"].add(single(fields[1]))
        elif tag == "L":
            z, h = single(fields[3]), single(fields[4])
            extent["z"].add(z)
            values = tuple(map(single, fields[5:]))
            for item, value in zip(wind, values):
                item.add(value)
            steps += 1
            if int(fields[1]) == 0 and int(fields[2]) == 1:
                first[int(fields[0])] = (z, *values)
            if z <= h:
                entry = density.setdefault(int(z // 250) * 250, (Extent(), Extent()))
                entry[0].add(values[3])
                entry[1].add(values[4] / values[3])
        elif tag == "A":
            above += 1
            extent["z"].add(single(fields[2]))
        elif tag in "IE":
            particle, moment = int(fields[0]), int(fields[1])
            extent["x"].add(float(fields[2]))
            extent["y"].add(float(fields[3]))
            extent["z"].add(single(fields[4]))
            if tag == "I":
                require(particle not in release and moment == 0, "a particle is released twice or late")
                release[particle] = tuple(map(single, fields[5:]))
            else:
                require(fields[5] == b"F", "a particle left the domain")
                ends[moment] = ends.get(moment, 0) + 1
        elif tag == "V":
            entry = levels.setdefault(int(fields[3]), [Extent() for _ in COLUMN])
            for item, value in zip(entry, fields[4:], strict=True):
                item.add(single(value))
            cells[1][int(fields[3])] = cells[1].get(int(fields[3]), 0) + 1
        elif tag == "C":
            cells[0] += 1
            for item, value in zip(surface, fields[3:], strict=True):
                item.add(single(value))
        elif tag == "X":
            key = (int(fields[0]), int(fields[1]), single(fields[2]))
            require(key not in samples, "a height is sampled twice")
            samples[key] = tuple(map(single, fields[3:]))
            require(all(map(math.isfinite, samples[key])), "a sample is not finite")
        elif tag == "M":
            windows[int(fields[0])] = tuple(map(int, fields[1:]))
        elif tag == "H":
            heights[int(fields[0])] = single(fields[1])
        elif tag == "G":
            require(grid is None, "the fields are written twice")
            grid, point = (*map(int, fields[:3]), *map(single, fields[3:7])), tuple(map(single, fields[7:]))
        else:
            raise ValueError(f"unknown record {tag}")
    require(grid is not None, "the trace holds no grid")
    return {"grid": grid, "release_point": point, "heights": [heights[k] for k in sorted(heights)], "surface": surface,
            "surface_cells": cells[0], "levels": [levels[k] for k in sorted(levels)], "level_cells": cells[1],
            "samples": samples, "release": [release[k] for k in sorted(release)], "first": [first[k] for k in sorted(first)],
            "extent": {axis: item.values() for axis, item in extent.items()}, "windows": windows, "ends": ends,
            "local_steps": steps, "steps_above": above, "wind": [item.values() for item in wind], "density": density}


def words_sha256(rows):
    return hashlib.sha256(b"".join(struct.pack("<3f", *row) for row in rows)).hexdigest()


def degrees(origin, spacing, position):
    """output_mod.f90:257 in binary32."""
    return f32(origin + f32(f32(position) * spacing))


def spread(samples, points):
    """Largest relative difference of one height between positions and times, and the number of heights with any."""
    result = {}
    for k, name in enumerate(COLUMN):
        rows = {}
        for (_, _, z), values in samples.items():
            rows.setdefault(z, set()).add(values[k])
        largest = max((max(row) - min(row)) / max(map(abs, row)) if max(map(abs, row)) else 0.0 for row in rows.values())
        result[name] = {"heights_with_other_bits": sum(len(row) > 1 for row in rows.values()), "largest_relative": largest}
    return {"heights": len({z for _, _, z in samples}), "positions": points, "times_s": list(SPREAD_TIMES_S), "values": result}


def resolve(case_id, raw, receipt):
    """The export of one case and the observations beside it, or an error at the first broken criterion."""
    case = inputs.case_document(case_id)
    count = case["release"]["particle_count"]
    nx, ny, nz, dx, dy, west, south = raw["grid"]
    windows = set(raw["windows"].values())
    require(len(windows) == 1, f"{case_id}: the pair of analyses changes")
    times = list(next(iter(windows))[:2])
    cells = nx * ny * len(times)
    require(raw["surface_cells"] == cells and raw["level_cells"] == {k: cells for k in range(1, nz + 1)}
            and len(raw["heights"]) == nz, f"{case_id}: missing cells")
    outer = list(range(0, case["integration"]["total_s"], OUTER_STEP_S))
    require(len(raw["release"]) == len(raw["first"]) == count and raw["ends"] == {t: count for t in outer}
            and sorted(raw["windows"]) == outer, f"{case_id}: missing particles or steps")
    highest = raw["extent"]["z"][1]
    keys = {(p, t, z) for p in range(1, 6) for t in SPREAD_TIMES_S for z in sample_heights(case, raw["heights"], highest)}
    require(set(raw["samples"]) == keys, f"{case_id}: other samples than registered")
    here = {z: values for (p, t, z), values in sorted(raw["samples"].items()) if (p, t) == (1, 0)}
    start = f32(case["release"]["geometry"]["z_m"])
    require(all(row == (start, *here[start]) for row in raw["first"]), f"{case_id}: the sampler differs from the first local step")
    column = lambda edge, k: [getattr(level[k], edge) for level in raw["levels"]]  # noqa: E731
    released = raw["release"]
    document = {
        "schema": "flexpart-gpu.resolved-inputs.v1", "side": "original", "case_id": case_id,
        "case_sha256": inputs.text_sha256(ROOT / f"fixtures/corpus/cases/{case_id}.json"),
        "execution": {"program": "FLEXPART", "observer_executable_sha256": receipt["observer_executable_sha256"],
                      "run_manifest_sha256": receipt["cases"][case_id]["run_manifest_sha256"]},
        "grid": {"nx": nx, "ny": ny, "dx_deg": dx, "dy_deg": dy, "xlon0_deg": west, "ylat0_deg": south,
                 "horizontal_ref": "geographic_lon_lat_degrees"},
        "model_heights_m": raw["heights"], "analysis_times_s": times,
        "surface": {name: {"cells": cells, "min": [item.low], "max": [item.high]}
                    for name, item in zip(SURFACE, raw["surface"], strict=True)},
        "levels": {name: {"cells": cells, "min": column("low", k), "max": column("high", k)} for k, name in enumerate(COLUMN)},
        "samples": [{"height_m": z, **dict(zip(COLUMN, values, strict=True))} for z, values in here.items()],
        "particles": {"count": count, "lon_deg": [degrees(west, dx, x) for x in raw["extent"]["x"]],
                      "lat_deg": [degrees(south, dy, y) for y in raw["extent"]["y"]], "height_m": raw["extent"]["z"]},
        "release_state": {"count": count, "turbulent_velocity_sha256": words_sha256([(u, v, w) for u, v, _, w, *_ in released])}}
    beside = {
        "local_steps": raw["local_steps"], "steps_above_mixing_height": raw["steps_above"], "sampled_wind_m_s": raw["wind"],
        "release_state": {"stored_words_sha256": words_sha256([row[:3] for row in released]),
                          "sigma_w_m_s": sorted({row[4] for row in released})},
        "density_by_height_before_the_move": [
            {"from_m": band, "density_kg_m3": rho.values(), "gradient_over_density_per_m": quotient.values()}
            for band, (rho, quotient) in sorted(raw["density"].items())],
        "sample_spread": spread(raw["samples"], 5)}
    return document, beside


def report(args):
    receipt, documents, beside = load(args.run / "receipt.json"), {}, {}
    for case in inputs.CASES:
        with (args.run / case / "observer/trace.txt").open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            require(digest == receipt["cases"][case]["trace_sha256"], f"{case}: other trace")
            stream.seek(0)
            documents[case], beside[case] = resolve(case, reduce_trace(stream), receipt)
    observation = {"schema": "flexpart-gpu.original-resolved-inputs.v1", "issue": 151, "receipt": receipt, "cases": beside}
    check(documents, observation)
    for name, document in ((*documents.items(), ("observation", observation))):
        (FIXTURE / f"{name}.json").write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- offline check


def check(documents=None, observation=None):
    """Bindings and the criteria that need no trace. It judges neither uniformity nor equivalence."""
    registration, earlier = load(FIXTURE / "registration.json"), load(inputs.FIXTURE / "observation.json")
    rule, schema = load(inputs.pbl.FIXTURE / "registration.json"), load(SCHEMA)
    observation = observation or load(FIXTURE / "observation.json")
    documents = documents or {case: load(FIXTURE / f"{case}.json") for case in inputs.CASES}
    receipt = observation["receipt"]
    require((receipt["reference_revision"], receipt["environment"])
            == (registration["reference"]["commit"], registration["reference"]["environment"]), "other original")
    require(set(documents) == set(observation["cases"]) == set(registration["cases"]) == set(inputs.CASES), "other cases")
    for case_id, document in documents.items():
        schemas._validate_node(schema, schema, document, case_id)
        entry, run, case = registration["cases"][case_id], receipt["cases"][case_id], inputs.case_document(case_id)
        manifest = inputs.text_sha256(MANIFESTS / case_id / "original-run-manifest.json")
        require(document["side"] == "original" and document["case_id"] == case_id
                and document["case_sha256"] == entry["case_sha256"]
                == inputs.text_sha256(ROOT / f"fixtures/corpus/cases/{case_id}.json"), f"{case_id}: other case")
        require(document["execution"]["run_manifest_sha256"] == run["run_manifest_sha256"] == entry["run_manifest_sha256"]
                == manifest and run["archive"] == entry["archive"], f"{case_id}: other original run")
        require(document["execution"]["observer_executable_sha256"] == receipt["observer_executable_sha256"], f"{case_id}: other observer")
        require(len(run["restart_files_sha256"]) == case["integration"]["total_s"] // OUTER_STEP_S, f"{case_id}: missing particle states")
        beside, stored = observation["cases"][case_id], earlier["cases"][case_id]
        require(beside["local_steps"] == sum(stored["local_step_regimes"].values()), f"{case_id}: other local steps than #151")
        values = inputs.derived(stored)
        for name, key in inputs.DERIVED.items():
            field = document["surface"][key]
            require(field["min"] == field["max"] == [values[name]], f"{case_id}: {key} differs from #151")
        for k, key in enumerate(("u_m_s", "v_m_s", "w_m_s")):
            seen = beside["sampled_wind_m_s"][k] + [sample[key] for sample in document["samples"]]
            require(all(inputs.equal(rule, key[0], x, case["wind"][key]) for x in seen), f"{case_id}: other {key} than the case")
        heights = sample_heights(case, document["model_heights_m"], document["particles"]["height_m"][1])
        require([f32(sample["height_m"]) for sample in document["samples"]] == heights, f"{case_id}: other sample heights")
    return documents


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("observe")
    run.add_argument("--data-root", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True, help="new directory")
    commands.add_parser("report").add_argument("run", type=Path)
    commands.add_parser("check")
    args = parser.parse_args()
    if args.command == "observe":
        observe(args)
    elif args.command == "report":
        report(args)
    else:
        for case, document in check().items():
            particles = document["particles"]
            print(f"{case}: {len(document['samples'])} samples, longitude {particles['lon_deg']}, "
                  f"latitude {particles['lat_deg']}, height {particles['height_m']}")


if __name__ == "__main__":
    main()
