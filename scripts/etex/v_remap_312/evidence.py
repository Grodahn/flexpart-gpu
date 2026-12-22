"""Shared loaders for the #312 diagnostic: frozen 11.2 evidence and column layout."""

import csv
from fractions import Fraction
import hashlib
import io
import json
from pathlib import Path
import zipfile

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
REBASELINE = ROOT / "fixtures/etex/m1-rebaseline-11.2-v1"
MEMBERS = ("1994102321", "1994102400", "1994102403")
COLUMNS = ((24, 20), (24, 21), (25, 20), (25, 21))
LEVELS = 138
GRID = (41, 65)
F32 = np.dtype("<f4")
# Unchanged #184 rule in m/s.
ABSOLUTE_LIMIT, RELATIVE_LIMIT = 1e-6, 1e-5


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def limit(original, candidate):
    a, b = np.abs(original.astype(np.float64)), np.abs(candidate.astype(np.float64))
    return ABSOLUTE_LIMIT + RELATIVE_LIMIT * np.maximum(a, b)


def outside(original, candidate):
    error = candidate.astype(np.float64) - original.astype(np.float64)
    return np.abs(error) > limit(original, candidate)


def frozen_artifact(name):
    """Return bytes of a #325 artifact after checking the handoff hash."""
    path = REBASELINE / name
    artifacts = load(REBASELINE / "handoff.json")["artifacts"]
    expected = artifacts[name]
    expected = expected["sha256"] if isinstance(expected, dict) else expected
    require(digest(path) == expected, f"changed #325 artifact: {name}")
    return path.read_bytes()


def frozen_wind():
    """Original and candidate raw #294 streams, as [member, column, u/v, slot]."""
    archive = zipfile.ZipFile(io.BytesIO(frozen_artifact("comparison/prepared-wind/observations.zip")))
    original, candidate, native = [], [], []
    for member in MEMBERS:
        raw = np.frombuffer(archive.read(f"{member}.original.f32"), F32)
        columns = raw[LEVELS:LEVELS + 24 * LEVELS].reshape(4, 6, LEVELS)
        native.append(columns[:, 0:2])
        original.append(columns[:, 3:5])
        candidate.append(np.frombuffer(archive.read(f"{member}.candidate.f32"), F32).reshape(4, 7, LEVELS)[:, 0:2])
    return np.stack(original), np.stack(candidate), np.stack(native)


def frozen_heights():
    """Original and candidate local native AGL centers, bottom up with ground: [member, column, slot]."""
    archive = zipfile.ZipFile(io.BytesIO(frozen_artifact("comparison/native-geometry/points.zip")))
    result = np.zeros((2, 3, 4, LEVELS), F32)
    count = 0
    for row in csv.DictReader(io.TextIOWrapper(archive.open("points.csv"), encoding="utf-8")):
        cell = (int(row["x"]), int(row["y"]))
        if row["quantity"] != "center_agl" or cell not in COLUMNS:
            continue
        index = MEMBERS.index(row["member"]), COLUMNS.index(cell), LEVELS - 1 - int(row["level_top_down"])
        result[(0, *index)] = float(row["original"])
        result[(1, *index)] = float(row["candidate"])
        count += 1
    require(count == 3 * 4 * (LEVELS - 1), "incomplete frozen native heights")
    return result


def frozen_targets():
    """Original and candidate shared AGL target, bottom up."""
    points = json.loads(frozen_artifact("comparison/initializer-325.json"))["points"]
    require([row["fortran_level"] for row in points] == list(range(1, LEVELS + 1)), "target inventory")
    return np.array([[row["original_m_agl"] for row in points], [row["gpu_m_agl"] for row in points]], F32)


def nearest_f32(text):
    """Round a decimal directly to binary32, as the Rust JSON admission does (ties to even)."""
    exact = Fraction(text)
    through_f64 = np.float32(float(text))
    neighbours = (np.nextafter(through_f64, np.float32(step)) for step in (-np.inf, np.inf))
    return min((through_f64, *neighbours), key=lambda value: (abs(Fraction(float(value)) - exact),
                                                              int(value.view(np.uint32)) & 1))


def candidate_inputs(directory):
    """Candidate T, q [member, column, slot] and [ps, T2m, Td2m] from the hashed #270 members.

    Values are the binary32 words the candidate holds after JSON admission; the
    device harness asserts them against its own parse.
    """
    directory = Path(directory)
    manifest = load(directory / "members.json")
    execution = load(REBASELINE / "candidate/wind-294-candidate.json")
    require(digest(directory / "members.json") == execution["input"]["staged_manifest_sha256"],
            "candidate member manifest differs from the #325 execution")
    fields = np.zeros((2, 3, 4, LEVELS), F32)
    surface = np.zeros((3, 4, 3), F32)
    for m, member in enumerate(MEMBERS):
        path = directory / f"{member}.json"
        require(digest(path) == manifest[member]["candidate_snapshot_sha256"], f"changed member {member}")
        document = json.loads(path.read_text(encoding="utf-8"), parse_float=str, parse_int=str)
        by_id = {field["id"]: np.array(field["values"], object) for field in document["fields"]}
        for c, (x, y) in enumerate(COLUMNS):
            surface[m, c] = [nearest_f32(by_id[name].reshape(GRID)[y, x])
                             for name in ("surface_pressure", "temperature2m", "dewpoint2m")]
            for k, name in enumerate(("temperature", "specific_humidity")):
                fields[k, m, c, 1:] = [nearest_f32(text) for text in
                                       by_id[name].reshape(LEVELS - 1, *GRID)[::-1, y, x]]
            # windfields_mod.f90:2449-2450 fills the artificial ground level.
            fields[0, m, c, 0] = surface[m, c, 1]
            fields[1, m, c, 0] = fields[1, m, c, 1]
    return fields, surface
