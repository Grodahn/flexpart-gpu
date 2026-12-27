#!/usr/bin/env python3
"""Declare, plan, retrieve and verify a historical ERA5 dataset of a regional grid (#578).

A declaration names region, period and directories. From it this tool derives every analysis
and rain interval that a run needs, the exact MARS requests, and their sizes. The requests, the
transfer and the receipts are those of ``retrieve_m1_scale.py`` (#466). The preparation is
``prepare_era5_dataset.py``. The format and the commands: ``docs/era5-datasets.md``.

  plan          dry run: requests, halos, sizes and memory. No network, no files.
  retrieve      fetch what is missing. Files with a matching receipt are kept.
  verify-raw    check all raw files against the declaration. No network.
  adopt         describe an accepted ``preparation.json`` (#466) with the dataset manifest
  verify        check a manifest and its prepared files. No network.

All commands except ``adopt`` also accept a supplement (#622). It adds the surface flux
parameters to a declared dataset and leaves the declaration and its files as they are. Its
prepared dataset (#623) holds the analyses of the base with these fields added.

Needs only the standard library, and ``cdsapi`` for ``retrieve``.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retrieve_m1_scale as transfer  # noqa: E402

DECLARATION_SCHEMA = "flexpart-gpu.era5-dataset.v1"
SUPPLEMENT_SCHEMA = "flexpart-gpu.era5-supplement.v1"
MANIFEST_SCHEMA = "flexpart-gpu.prepared-dataset.v1"
RECEIPT_SCHEMA = "flexpart-gpu.m1-scale-preparation.v1"
# Identity of the qualified preprocessor. Other versions need their own evidence first.
FLEX_EXTRACT_COMMIT = json.loads((Path(__file__).resolve().parents[2] / "reference/flex-extract.json")
                                 .read_text(encoding="utf-8"))["pinned_commit"]
# calc_etadot_fast.out of the qualified resolute-eccodes-2.34.1 build (#359).
CALC_ETADOT_SHA256 = "5fc45a08bd2ef3bdce939efb3d1b5afc739f7283fd2e7b04f8128f3299f0435e"
ECCODES_VERSION = "2.34.1"

# The one meteorological configuration with evidence (#466). A declaration must state it.
PRODUCT, SPACING_DEG, MODEL_LEVELS, INTERVAL_HOURS = "reanalysis-era5-complete", 0.25, 137, 3
HOUR = timedelta(hours=1)
INTERVAL = timedelta(hours=INTERVAL_HOURS)
# One analysis beyond the bracketing ones on each side, as in the accepted workloads B and C.
HALO_ANALYSES = 1
# deacc_fluxes with RRINT=0 reads the hourly amounts that end at these hours around an analysis.
RAIN_ENDS = range(-1, 3)
# ERA5 forecasts start at 06 and 18 UTC. The accepted requests use steps 1 to 12 of each.
FORECAST_HOURS, FORECAST_STEPS = (6, 18), 12
ERA5_START = datetime(1940, 1, 1)
# Before the final release CDS returns preliminary ERA5T data, which the preparation rejects.
FINAL_RELEASE = timedelta(days=92)
MAX_JOBS = 6  # Parallel CDS requests of the accepted retrieval.

# Bytes beyond the packed values, from accepted files on 65 x 41 and 121 x 81 columns.
MODEL_MESSAGE, SURFACE_MESSAGE, GEOPOTENTIAL_MESSAGE, SPECTRAL_MESSAGE = 1300, 108, 107, 822_674
COMPLETE_VALUES_PER_COLUMN, COMPLETE_OVERHEAD = 1387, 892_555
BUNDLE_BYTES_PER_COLUMN = 4 * (6 + 4 * MODEL_LEVELS + MODEL_LEVELS + 1)

DECLARATION_KEYS = {"schema", "id", "product", "region", "grid_spacing_deg", "model_levels", "start_utc", "end_utc",
                    "analysis_interval_hours", "raw_directory", "prepared_directory"}
SUPPLEMENT_KEYS = {"schema", "id", "base", "parameters", "raw_directory", "prepared_directory"}
SUPPLEMENT_BASE_KEYS = {"declaration", "declaration_sha256", "request_sha256"}
# SSHF, EWSS, NSSS and SSR in the order of the OG_acc_SL group of flex_extract 7.1.2.
FLUX_PARAMETERS = ["146.128", "180.128", "181.128", "176.128"]
# What deacc_fluxes with RRINT=0 writes for them. The GRIB headers cannot show it (#623).
FLUX_PREPARATION = {
    "og_acc_sl": "LSP/CP/SSHF/EWSS/NSSS/SSR",
    "units": {"146": "W m**-2", "180": "N m**-2", "181": "N m**-2", "176": "W m**-2"},
    "sign": "unchanged from the provider",
    "value": "dapoly of the four hourly means that end 1 h before to 2 h after the analysis",
    "headers": "analysis time with step 0, but the stepType and unit of the provider accumulation"}
# GRIB 1 section 1, octets 41 to 49: local definition 1, class ea, type fc, stream oper, expver 0001.
ERA5_FORECAST_LOCAL_SECTION = bytes([1, 23, 9]) + (1025).to_bytes(2, "big") + b"0001"
ECMWF_CENTRE, ECMWF_TABLE = 98, 128
GRIB1_HEADER_BYTES = 8 + 52 + 32  # Sections 0, 1 and 2 of an ERA5 field on a regular grid.
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
MANIFEST_NAME, MEMBER = "dataset.json", "members/{}/complete.grib"


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def canonical_sha256(value):
    """Identity of a JSON value, independent of its layout in a file."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def load_json(path):
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs), f"repeated key in {path}")
        return dict(pairs)
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def write_json(path, value):
    """Replace a file in one step, so that no reader sees a part of it."""
    pending = path.with_name(path.name + ".part")
    pending.write_text(json.dumps(value, indent=1, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    pending.replace(path)


def instant(text):
    require(isinstance(text, str), f"not a UTC time: {text!r}")
    time = datetime.strptime(text, TIME_FORMAT)
    require(time.strftime(TIME_FORMAT) == text, f"write UTC times as 1994-10-23T18:00:00Z: {text!r}")
    return time


def stamp(time):
    return time.strftime("%Y%m%d%H")


def epoch(time):
    return int((time - datetime(1970, 1, 1)).total_seconds())


def data_root():
    root = Path(os.environ.get("FLEXPART_DATA_ROOT") or ".")
    require(root.is_absolute(), "set FLEXPART_DATA_ROOT to an absolute path")
    return root


def relative_directory(text):
    """A directory below the data root, in POSIX spelling. It can never leave the root."""
    require(isinstance(text, str) and re.fullmatch(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)+", text)
            and not any(part.strip(".") == "" for part in text.split("/")),
            f"not a relative directory of at least two levels: {text!r}")
    return PurePosixPath(text)


def dataset_directories(declaration):
    """Raw and prepared directory of a declaration. Raw data lie below ERA5."""
    raw, prepared = (relative_directory(declaration[name]) for name in ("raw_directory", "prepared_directory"))
    require(raw.parts[0] == "ERA5", "raw_directory must be below ERA5")
    require(separate(raw, prepared), "raw and prepared data need separate directories")
    return raw, prepared


def separate(one, other):
    return one != other and one not in other.parents and other not in one.parents


# ---------------------------------------------------------------- declaration and plan


def expand(first, last, step):
    while first <= last:
        yield first
        first += step


class Dataset:
    """A checked declaration and everything that follows from it."""

    def __init__(self, declaration):
        require(isinstance(declaration, dict) and declaration.keys() == DECLARATION_KEYS,
                f"the declaration needs exactly these keys: {sorted(DECLARATION_KEYS)}")
        require(declaration["schema"] == DECLARATION_SCHEMA, f"unknown schema: {declaration['schema']!r}")
        for key, only in (("product", PRODUCT), ("grid_spacing_deg", SPACING_DEG), ("model_levels", MODEL_LEVELS),
                          ("analysis_interval_hours", INTERVAL_HOURS)):
            require(declaration[key] == only, f"{key} {declaration[key]!r} has no evidence, only {only!r} has")
        self.id = declaration["id"]
        require(is_identifier(self.id), "invalid id")
        region = declaration["region"]
        require(isinstance(region, dict) and region.keys() == {"west", "east", "south", "north"}, "invalid region")
        self.west, self.east, self.south, self.north = (
            self.edge(name, region[name]) for name in ("west", "east", "south", "north"))
        # The canonical grid is regional: whole cells inside +-180 and +-90 degrees, no seam.
        require(-180 < self.west < self.east < 180, "need -180 < west < east < 180")
        require(-90 < self.south < self.north < 90, "need -90 < south < north < 90")
        self.nx = round((self.east - self.west) / SPACING_DEG) + 1
        self.ny = round((self.north - self.south) / SPACING_DEG) + 1
        self.start, self.end = instant(declaration["start_utc"]), instant(declaration["end_utc"])
        require(self.start < self.end, "the period must end after its start")
        self.raw, self.prepared = dataset_directories(declaration)
        self.analyses = self._analyses()
        self.forecasts = self._forecasts()
        first_forecast = datetime.fromisoformat(self.forecasts[0][0]) + int(self.forecasts[0][1]) * HOUR
        require(first_forecast >= ERA5_START, "the data with their halo begin before ERA5")

    @staticmethod
    def edge(name, value):
        require(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value),
                f"invalid {name}: {value!r}")
        # Multiples of 0.25 are exact in binary64.
        require(math.fmod(value, SPACING_DEG) == 0, f"{name} {value} is not on the {SPACING_DEG} degree grid")
        return float(value) + 0.0  # No negative zero in the request.

    def _analyses(self):
        midnight = self.start.replace(hour=0, minute=0, second=0)
        first = midnight + (self.start - midnight) // INTERVAL * INTERVAL
        last = midnight - (midnight - self.end) // INTERVAL * INTERVAL
        return list(expand(first - HALO_ANALYSES * INTERVAL, last + HALO_ANALYSES * INTERVAL, INTERVAL))

    def _forecasts(self):
        """Forecast date, hour and steps of the hourly amounts around all analyses."""
        steps = {}
        for end in expand(self.analyses[0] + RAIN_ENDS[0] * HOUR, self.analyses[-1] + RAIN_ENDS[-1] * HOUR, HOUR):
            # The amount of the hour that ends at a start time belongs to step 12 of the run before.
            before = end - HOUR
            base = before.replace(hour=0) + (FORECAST_HOURS[0] + (before.hour - FORECAST_HOURS[0]) // 12 * 12) * HOUR
            steps.setdefault(base, []).append((end - base) // HOUR)
        return tuple((f"{base:%Y-%m-%d}", f"{base:%H}", range(found[0], found[-1] + 1))
                     for base, found in steps.items())

    @property
    def spec(self):
        """The form of ``retrieve_m1_scale.DOMAINS``, which the #466 tools read."""
        days = {}
        for time in self.analyses:
            days.setdefault(f"{time:%Y-%m-%d}", []).append(f"{time:%H}")
        area = "/".join(f"{edge:g}" for edge in (self.north, self.west, self.south, self.east))
        return {"area": area, "analyses": {date: "/".join(hours) for date, hours in days.items()},
                "rain": self.forecasts}

    @property
    def requests(self):
        return transfer.requests_of(self.spec)

    @property
    def base(self):
        """The dataset that gives grid, times and analyses. Only a supplement has another one."""
        return self

    @property
    def extended_requests(self):
        """All requests that the preparation needs. Only a supplement has more than its own."""
        return self.requests

    @staticmethod
    def check_file(path, request):
        """Checks of a raw file beyond its receipt. The preparation reads the headers."""
        check_messages(path, expected_messages(request))

    @property
    def grid(self):
        """Fields of the canonical ``HorizontalGrid``."""
        return {"nx": self.nx, "ny": self.ny, "xlon0_deg": self.west, "ylat0_deg": self.south,
                "dx_deg": SPACING_DEG, "dy_deg": SPACING_DEG, "longitude_domain": "minus180_to180"}

    @property
    def coverage(self):
        return {"start_utc": self.start.strftime(TIME_FORMAT), "end_utc": self.end.strftime(TIME_FORMAT),
                "analysis_interval_seconds": int(INTERVAL.total_seconds()), "halo_analyses": HALO_ANALYSES}

    @property
    def provider(self):
        return {"name": "Copernicus Climate Data Store", "url": transfer.CDS_URL, "product": PRODUCT, "class": "ea",
                "stream": "oper", "expver": "1", "doi": "10.24381/cds.143582cf", "licence": "CC BY 4.0"}


class Supplement:
    """More parameters for every forecast run of a declared dataset, in files of their own (#622).

    The base stays as it is: its declaration, requests, receipts and files are only read. The
    supplement names the base by hash, so it can never be combined with another one.
    """

    def __init__(self, declaration, base_declaration):
        require(isinstance(declaration, dict) and declaration.keys() == SUPPLEMENT_KEYS,
                f"the supplement needs exactly these keys: {sorted(SUPPLEMENT_KEYS)}")
        require(declaration["schema"] == SUPPLEMENT_SCHEMA, f"unknown schema: {declaration['schema']!r}")
        require(declaration["parameters"] == FLUX_PARAMETERS,
                f"parameters {declaration['parameters']!r} are not the supported ones: {FLUX_PARAMETERS}")
        self.base = Dataset(base_declaration)
        self.binding = declaration["base"]
        require(self.binding["declaration_sha256"] == canonical_sha256(base_declaration)
                and self.binding["request_sha256"] == canonical_sha256(self.base.requests),
                f"{self.binding['declaration']} is not the dataset that the supplement was declared for")
        self.id = declaration["id"]
        require(is_identifier(self.id) and self.id != self.base.id, "invalid id")
        self.raw, self.prepared = dataset_directories(declaration)
        for own in (self.raw, self.prepared):
            for foreign in (self.base.raw, self.base.prepared):
                # Windows does not distinguish the case of a path.
                require(separate(*(PurePosixPath(str(path).lower()) for path in (own, foreign))),
                        f"{own} is not separate from {foreign} of the base")
        self.nx, self.ny, self.analyses = self.base.nx, self.base.ny, self.base.analyses

    @property
    def requests(self):
        """One request for each forecast run of the base: same area, grid, base time and steps."""
        spec = self.base.spec
        return {f"era5-{date}-{hour}-pbl-fluxes.grib": transfer.forecast_request(
            spec, date, hour, steps, "/".join(FLUX_PARAMETERS)) for date, hour, steps in spec["rain"]}

    @property
    def extended_requests(self):
        """All requests of the base and the supplement. The file names never collide."""
        return self.base.requests | self.requests

    def check_file(self, path, request):
        check_messages(path, expected_messages(request))
        check_forecast_headers(path, request, self.base)


def is_identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,63}", value) is not None


def load_declaration(path):
    """A dataset, or a supplement with the base declaration that lies next to it."""
    declaration = load_json(path)
    if not isinstance(declaration, dict) or declaration.get("schema") != SUPPLEMENT_SCHEMA:
        return Dataset(declaration)
    base = declaration.get("base")
    require(isinstance(base, dict) and base.keys() == SUPPLEMENT_BASE_KEYS,
            f"the base needs exactly these keys: {sorted(SUPPLEMENT_BASE_KEYS)}")
    name = base["declaration"]
    require(isinstance(name, str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.json", name),
            f"the base is not a declaration file next to the supplement: {name!r}")
    return Supplement(declaration, load_json(Path(path).with_name(name)))


def expected_messages(request):
    """Number of GRIB messages that answer a request."""
    count = 1
    for key in ("time", "step", "param", "levelist"):
        values = request.get(key, "1").split("/")
        count *= int(values[2]) - int(values[0]) + 1 if "to" in values else len(values)
    return count


def expected_bytes(request, columns):
    count = expected_messages(request)
    if request["param"] == "152":
        return count * SPECTRAL_MESSAGE
    if request["levtype"] == "ml":
        return count * (2 * columns + MODEL_MESSAGE)
    size = count * (2 * columns + SURFACE_MESSAGE)
    if "129" in request["param"].split("/"):  # Three bytes per value.
        size += len(request["time"].split("/")) * (columns + GEOPOTENTIAL_MESSAGE - SURFACE_MESSAGE)
    return size


def raw_sizes(dataset):
    """Calculated bytes of every raw file, with the packing of the accepted files."""
    return {name: expected_bytes(request, dataset.nx * dataset.ny) for name, request in dataset.requests.items()}


def estimate(dataset, bundle=False, jobs=1):
    """Calculated bytes. The packing is that of the accepted files, so the archive may differ."""
    columns = dataset.nx * dataset.ny
    raw = raw_sizes(dataset)
    complete = COMPLETE_VALUES_PER_COLUMN * columns + COMPLETE_OVERHEAD
    member = complete + bundle * BUNDLE_BYTES_PER_COLUMN * columns
    busiest_day = max(len(hours.split("/")) for hours in dataset.spec["analyses"].values())
    analysis = 5 * MODEL_LEVELS * (2 * columns + MODEL_MESSAGE) + SPECTRAL_MESSAGE
    return {"raw_bytes": sum(raw.values()), "prepared_bytes": len(dataset.analyses) * member,
            # Per analysis of one day: staged raw copies, fort.15 and the assembled file.
            "preparation_scratch_bytes": busiest_day * (analysis + complete + member),
            "largest_raw_file_bytes": max(raw.values()), "prepared_analysis_bytes": complete,
            "preparation_memory_bytes": preparation_memory(columns, busiest_day, analysis, jobs)}, raw


def preparation_memory(columns, analyses, analysis_bytes, jobs):
    """Upper estimate of the resident memory, fitted to runs on 65 x 41 and 121 x 81 columns (#578)."""
    checks = 90_000_000 + analyses * analysis_bytes + 16_500 * columns
    return checks + jobs * (140_000_000 + 7_200 * columns)


def coverage_plan(dataset):
    """Grid and times of a plan. A supplement covers exactly those of its base."""
    return {"grid": dataset.grid, "coverage": dataset.coverage, "analysis_count": len(dataset.analyses),
            "first_analysis_utc": dataset.analyses[0].strftime(TIME_FORMAT),
            "last_analysis_utc": dataset.analyses[-1].strftime(TIME_FORMAT),
            "first_rain_interval_end_utc": (dataset.analyses[0] + RAIN_ENDS[0] * HOUR).strftime(TIME_FORMAT),
            "last_rain_interval_end_utc": (dataset.analyses[-1] + RAIN_ENDS[-1] * HOUR).strftime(TIME_FORMAT)}


def request_plan(dataset, raw):
    return {"request_count": len(raw), "message_count": sum(map(expected_messages, dataset.requests.values())),
            "requests": [{"file": name, "request_sha256": canonical_sha256(request),
                          "messages": expected_messages(request), "estimated_bytes": raw[name], "request": request}
                         for name, request in dataset.requests.items()]}


def plan_supplement(supplement):
    """The additional requests alone. The files of the base are not requested again."""
    raw, base = raw_sizes(supplement), sum(raw_sizes(supplement.base).values())
    return {"schema": "flexpart-gpu.era5-supplement-plan.v1", "id": supplement.id, "state": "PLANNED",
            "request_sha256": canonical_sha256(supplement.requests),
            "base": {"id": supplement.base.id, **supplement.binding, "request_count": len(supplement.base.requests)},
            "extended_request_sha256": canonical_sha256(supplement.extended_requests),
            "parameters": FLUX_PARAMETERS, **coverage_plan(supplement.base),
            "raw_directory": str(supplement.raw), "prepared_directory": str(supplement.prepared),
            "estimate": {"raw_bytes": sum(raw.values()), "largest_raw_file_bytes": max(raw.values()),
                         "base_raw_bytes": base, "extended_raw_bytes": base + sum(raw.values())},
            **request_plan(supplement, raw)}


def plan(dataset, bundle=False, jobs=1):
    sizes, raw = estimate(dataset, bundle, jobs)
    return {"schema": "flexpart-gpu.era5-dataset-plan.v1", "id": dataset.id, "state": "PLANNED",
            "request_sha256": canonical_sha256(dataset.requests), **coverage_plan(dataset),
            "raw_directory": str(dataset.raw), "prepared_directory": str(dataset.prepared),
            "estimate": sizes, **request_plan(dataset, raw)}


# ---------------------------------------------------------------- shared storage


@contextmanager
def single_writer(staging, take_over):
    """Hold the only writer lock of a dataset. A killed writer leaves it for its owner."""
    staging.mkdir(parents=True, exist_ok=True)
    lock = staging / ".lock"
    if take_over:
        lock.unlink(missing_ok=True)
    try:
        with lock.open("x", encoding="utf-8") as stream:
            json.dump({"host": socket.gethostname(), "pid": os.getpid()}, stream)
    except FileExistsError:
        raise ValueError(f"another writer holds {lock}: {lock.read_text(encoding='utf-8')}. "
                         "If it has stopped, repeat with --take-over") from None
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def require_space(directory, needed):
    while not directory.exists():
        directory = directory.parent
    free = shutil.disk_usage(directory).free
    require(free >= needed, f"{directory} has {free} free bytes, the estimate needs {needed}")


def grib_headers(path):
    """First bytes of every message. A cut or foreign file is an error."""
    size, offset = path.stat().st_size, 0
    with path.open("rb") as stream:
        while offset < size:
            stream.seek(offset)
            head = stream.read(GRIB1_HEADER_BYTES)
            require(len(head) >= 16 and head[:4] == b"GRIB" and head[7] in (1, 2), f"damaged GRIB file: {path}")
            length = int.from_bytes(head[4:7] if head[7] == 1 else head[8:16], "big")
            require(16 < length <= size - offset, f"incomplete GRIB file: {path}")
            stream.seek(offset + length - 4)
            require(stream.read(4) == b"7777", f"damaged GRIB file: {path}")
            yield head[:length]
            offset += length


def check_messages(path, expected):
    """Another number of messages than requested is an error, as is a cut or foreign file."""
    count = sum(1 for _ in grib_headers(path))
    require(count == expected, f"{path} has {count} messages, the request has {expected}")


def grib1_forecast_header(date, hour, step, parameter, dataset):
    """Header fields of the hourly amount that ends at a step, as in the accepted rain files."""
    def signed(degrees):
        """Millidegrees as sign and magnitude in three octets."""
        value = round(abs(degrees) * 1000)
        return (value | (degrees < 0) << 23).to_bytes(3, "big")

    century, year = divmod(date.year - 1, 100)
    spacing = round(SPACING_DEG * 1000).to_bytes(2, "big")
    return {
        "edition": bytes([1]), "table and centre": bytes([ECMWF_TABLE, ECMWF_CENTRE]), "parameter": bytes([parameter]),
        "forecast start": bytes([year + 1, date.month, date.day, hour, 0]), "century": bytes([century + 1]),
        # Unit hour, both ends of the interval, accumulation.
        "interval": bytes([1, step - 1, step, 4]), "class, type, stream and expver": ERA5_FORECAST_LOCAL_SECTION,
        "grid": bytes([0]) + dataset.nx.to_bytes(2, "big") + dataset.ny.to_bytes(2, "big")
        + signed(dataset.north) + signed(dataset.west),
        "grid end and spacing": signed(dataset.south) + signed(dataset.east) + 2 * spacing + bytes([0])}


GRIB1_FIELDS = {"edition": (7, 8), "table and centre": (11, 13), "parameter": (16, 17), "forecast start": (20, 25),
                "interval": (25, 29), "century": (32, 33), "class, type, stream and expver": (48, 57),
                "grid": (65, 76), "grid end and spacing": (77, 88)}


def check_forecast_headers(path, request, dataset):
    """Every requested field, step and grid exactly once, whatever the receipt says.

    Reads only headers, so it needs no ecCodes. It proves which fields a file holds, not their values.
    """
    date, hour = datetime.fromisoformat(request["date"]), int(request["time"])
    parameters = [int(value.split(".")[0]) for value in request["param"].split("/")]
    missing = {(step, parameter) for step in map(int, request["step"].split("/")) for parameter in parameters}
    for head in grib_headers(path):
        require(len(head) == GRIB1_HEADER_BYTES, f"damaged GRIB file: {path}")
        found = {name: head[slice(*place)] for name, place in GRIB1_FIELDS.items()}
        key = (head[27], head[16])  # End of the interval in hours, parameter.
        require(found["edition"] == b"\1" and key in missing,
                f"{path} has a repeated or foreign field: edition {head[7]}, parameter {key[1]}, step {key[0]}")
        expected = grib1_forecast_header(date, hour, *key, dataset)
        wrong = [name for name in GRIB1_FIELDS if found[name] != expected[name]]
        require(not wrong, f"{path} has a field with another {', '.join(wrong)}: parameter {key[1]}, step {key[0]}")
        missing.remove(key)
    require(not missing, f"{path} lacks these steps and parameters: {sorted(missing)}")


# ---------------------------------------------------------------- raw data


def verify_raw(dataset):
    """SHA-256 of every raw file. Reports all bad files, not only the first."""
    folder, found, failures = data_root() / dataset.raw, {}, []
    for name, request in dataset.requests.items():
        try:
            found[name] = transfer.verify(folder / name, request)["sha256"]
            dataset.check_file(folder / name, request)
        except FileNotFoundError as error:
            failures.append(f"missing: {error.filename}")
        except (ValueError, KeyError) as error:
            failures.append(str(error))
    require(not failures, "raw data incomplete:\n  " + "\n  ".join(failures))
    return found


def verify_extended(supplement):
    """Check base and supplement and give their identity as one raw input for #623.

    ``extended_raw_sha256`` covers requests and bytes of all files, but no directory, so the data can move.
    """
    parts, failures = {}, []
    for role, part in (("base", supplement.base), ("supplement", supplement)):
        try:
            raw = verify_raw(part)
            parts[role] = {"id": part.id, "request_sha256": canonical_sha256(part.requests), "raw_sha256": raw}
        except ValueError as error:
            failures.append(f"{role} {part.id}: {error}")
    require(not failures, "\n".join(failures))
    return parts | {"extended_request_sha256": canonical_sha256(supplement.extended_requests),
                    "extended_raw_sha256": extended_raw_sha256(parts)}


def extended_raw_sha256(parts):
    return canonical_sha256({"schema": "flexpart-gpu.era5-extended-raw.v1"} | parts)


def verify_inputs(dataset):
    """SHA-256 of every raw file that the preparation reads, after the full check of all of them."""
    if not isinstance(dataset, Supplement):
        return verify_raw(dataset)
    found = verify_extended(dataset)
    return found["base"]["raw_sha256"] | found["supplement"]["raw_sha256"]


def retrieve(dataset, jobs, take_over=False):
    require(1 <= jobs <= MAX_JOBS, f"--jobs must be 1 to {MAX_JOBS}")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    require(dataset.analyses[-1] + FINAL_RELEASE <= now, "the period is too recent for final ERA5 data")
    folder, plan_ = data_root() / dataset.raw, dataset.requests
    staging = folder / ".staging"
    with single_writer(staging, take_over):
        left = [staging / name for name in plan_ if (staging / name).exists()]
        require(take_over or not left, f"unfinished files of another writer: {[path.name for path in left]}. "
                "If it has stopped, repeat with --take-over")
        for path in left:
            path.unlink()
        sizes = raw_sizes(dataset)
        require_space(folder, sum(size for name, size in sizes.items() if not (folder / name).exists()))

        def one(name, request):
            try:
                record = transfer.retrieve(folder, name, request, lambda path: dataset.check_file(path, request))
                dataset.check_file(folder / name, request)  # Also for a file that was already there.
                return record
            finally:
                (staging / name).unlink(missing_ok=True)

        failures = []
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            waiting = {pool.submit(one, name, request): name for name, request in plan_.items()}
            for job in as_completed(waiting):
                if job.exception():
                    failures.append(f"{waiting[job]}: {job.exception()}")
                    print(f"FAILED {failures[-1]}", file=sys.stderr, flush=True)
    require(not failures, f"{len(failures)} of {len(plan_)} files failed. The others are kept; repeat the command.")
    return verify_raw(dataset)


# ---------------------------------------------------------------- dataset manifest


def build_manifest(dataset, raw_sha256, hybrid, preparation, members, evidence):
    """The contract with the runtime loader (#579).

    ``dataset_sha256`` covers everything except itself and ``evidence``. Two preparations of
    the same declaration have the same identity if and only if they give the same files.
    """
    names = [stamp(time) for time in dataset.analyses]
    require(list(members) == names, "the prepared analyses are not the declared ones")
    requests, base = dataset.extended_requests, dataset.base
    require(raw_sha256.keys() == requests.keys(), "the raw files are not the declared ones")
    manifest = {
        "schema": MANIFEST_SCHEMA, "id": dataset.id, "provider": base.provider, "coverage": base.coverage,
        "grid": base.grid, "model_levels": MODEL_LEVELS,
        "hybrid_a_interface_pa": hybrid[0], "hybrid_b_interface": hybrid[1],
        "preprocessor": {"flex_extract_commit": FLEX_EXTRACT_COMMIT, "calc_etadot_sha256": CALC_ETADOT_SHA256},
        "preparation": preparation, "request_sha256": canonical_sha256(requests),
        "raw": [{"file": name, "sha256": raw_sha256[name], "request": request}
                for name, request in requests.items()],
        "analyses": [{"valid_time_utc": time.strftime(TIME_FORMAT), "valid_time_epoch_seconds": epoch(time),
                      "file": MEMBER.format(name), "bytes": members[name]["bytes"], "sha256": members[name]["sha256"]}
                     for name, time in zip(names, dataset.analyses)]}
    if isinstance(dataset, Supplement):
        manifest["supplement"] = supplement_record(dataset, raw_sha256)
    return {"dataset_sha256": canonical_sha256(manifest)} | manifest | {"evidence": evidence}


def supplement_record(supplement, raw_sha256):
    """The key that only the manifest of an extended dataset has. It names the base and all raw data."""
    parts = {role: {"id": part.id, "request_sha256": canonical_sha256(part.requests),
                    "raw_sha256": {name: raw_sha256[name] for name in part.requests}}
             for role, part in (("base", supplement.base), ("supplement", supplement))}
    base = {key: parts["base"][key] for key in ("id", "request_sha256")}
    return {"base": base, "request_sha256": parts["supplement"]["request_sha256"], "parameters": FLUX_PARAMETERS,
            "extended_raw_sha256": extended_raw_sha256(parts)}


def declared_supplement(manifest_id, record, base_declaration):
    """The supplement of a manifest. A manifest names no directories, so these are placeholders."""
    return Supplement({
        "schema": SUPPLEMENT_SCHEMA, "id": manifest_id, "parameters": record["parameters"],
        "base": {"declaration": "any.json", "declaration_sha256": canonical_sha256(base_declaration),
                 "request_sha256": record["base"]["request_sha256"]},
        "raw_directory": "ERA5/any-supplement", "prepared_directory": "any/supplement"}, base_declaration)


def is_sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def check_manifest(manifest):
    """Everything that holds without the prepared files. The declaration is derived again."""
    require(isinstance(manifest, dict) and manifest.get("schema") == MANIFEST_SCHEMA, "not a prepared dataset manifest")
    content = {key: value for key, value in manifest.items() if key not in ("dataset_sha256", "evidence")}
    require(manifest.get("dataset_sha256") == canonical_sha256(content), "the manifest was changed after its preparation")
    try:
        grid, coverage, preparation = content["grid"], content["coverage"], content["preparation"]
        supplement = content.get("supplement")
        base_declaration = {
            "schema": DECLARATION_SCHEMA, "id": supplement["base"]["id"] if supplement else content["id"],
            "product": content["provider"]["product"],
            "region": {"west": grid["xlon0_deg"], "south": grid["ylat0_deg"],
                       "east": grid["xlon0_deg"] + (grid["nx"] - 1) * grid["dx_deg"],
                       "north": grid["ylat0_deg"] + (grid["ny"] - 1) * grid["dy_deg"]},
            "grid_spacing_deg": grid["dx_deg"], "model_levels": content["model_levels"],
            "start_utc": coverage["start_utc"], "end_utc": coverage["end_utc"],
            "analysis_interval_hours": coverage["analysis_interval_seconds"] / 3600,
            "raw_directory": "ERA5/any", "prepared_directory": "any/any"}
        dataset = (declared_supplement(content["id"], supplement, base_declaration) if supplement
                   else Dataset(base_declaration))
        require(preparation.get("surface_fluxes") == (FLUX_PREPARATION if supplement else None),
                "the preparation of the surface fluxes does not fit the declaration of the manifest")
        members = {stamp(datetime(1970, 1, 1) + timedelta(seconds=entry["valid_time_epoch_seconds"])): entry
                   for entry in content["analyses"]}
        raw = {entry["file"]: entry["sha256"] for entry in content["raw"]}
        hybrid = content["hybrid_a_interface_pa"], content["hybrid_b_interface"]
        require(all(len(values) == MODEL_LEVELS + 1 and all(type(value) is float and math.isfinite(value) for value in values)
                    for values in hybrid) and (hybrid[0][0], hybrid[1][0], hybrid[0][-1], hybrid[1][-1]) == (0, 0, 0, 1),
                "invalid hybrid coefficients")
        require(content["preprocessor"] == {"flex_extract_commit": FLEX_EXTRACT_COMMIT,
                                            "calc_etadot_sha256": CALC_ETADOT_SHA256}
                and preparation["eccodes"] == ECCODES_VERSION and preparation["rrint"] == 0, "unqualified preprocessor")
        require(all(map(is_sha256, [*raw.values(), *(entry["sha256"] for entry in members.values()),
                                    *preparation["flex_extract_sources_sha256"].values()]))
                and all(type(entry["bytes"]) is int and entry["bytes"] > 0 for entry in members.values()),
                "invalid file identity")
        expected = build_manifest(dataset, raw, hybrid, preparation, members, None)
    except (KeyError, TypeError, AttributeError, OverflowError, IndexError) as error:
        raise ValueError(f"incomplete manifest: {type(error).__name__}: {error}") from None
    # Catches missing, repeated, unordered and shifted analyses, and any other derived entry.
    for key in content.keys() | (expected.keys() - {"dataset_sha256", "evidence"}):
        require(content.get(key) == expected.get(key), f"{key} does not follow from the declaration of the manifest")
    return dataset


def verify_manifest(path, dataset=None):
    """The checked manifest, after every prepared file was hashed."""
    manifest = load_json(path)
    found = check_manifest(manifest)
    if dataset:
        require(all(part(found) == part(dataset) for part in (
            lambda one: one.id, lambda one: one.extended_requests, lambda one: one.base.coverage)),
                "the manifest belongs to another declaration")
    failures = []
    for entry in manifest["analyses"]:
        file = path.parent / entry["file"]
        if not file.is_file():
            failures.append(f"missing: {file}")
        elif file.stat().st_size != entry["bytes"] or transfer.digest(file) != entry["sha256"]:
            failures.append(f"changed: {file}")
    require(not failures, "prepared data incomplete:\n  " + "\n  ".join(failures))
    return manifest


def manifest_of_receipt(dataset, receipt):
    """The manifest of an accepted #466 preparation. The receipt keeps its own meaning."""
    preparation = receipt["preparation"]
    require(receipt["schema"] == RECEIPT_SCHEMA and receipt["state"] == "PASS", "not an accepted #466 preparation")
    require(receipt["grid"] == {key: value for key, value in dataset.grid.items() if key != "longitude_domain"}
            and receipt["model_levels"] == MODEL_LEVELS, "the preparation has another grid")
    require((preparation["flex_extract_commit"], preparation["calc_etadot_sha256"], preparation["eccodes"])
            == (FLEX_EXTRACT_COMMIT, CALC_ETADOT_SHA256, ECCODES_VERSION), "unqualified preprocessor")
    manifest = build_manifest(
        dataset, receipt["raw_sha256"], (receipt["hybrid_a_interface_pa"], receipt["hybrid_b_interface"]),
        preparation_identity(preparation["flex_extract_sources_sha256"], preparation["namelist"]),
        {name: {"bytes": member["bytes"]["complete.grib"], "sha256": member["sha256"]["complete.grib"]}
         for name, member in receipt["members"].items()},
        {"origin": f"adopted from {RECEIPT_SCHEMA}"})
    check_manifest(manifest)
    return manifest


def preparation_identity(sources, namelist, surface_fluxes=False):
    identity = {"flex_extract_version": "7.1.2", "flex_extract_sources_sha256": sources, "eccodes": ECCODES_VERSION,
            "rrint": 0, "namelist": namelist,
            # The GRIB headers cannot show this (docs/prepared-flex-extract-decoder.md).
            "parameter_77": "pressure velocity on the lower interface of its level, Pa/s, positive downward"}
    return identity | ({"surface_fluxes": FLUX_PREPARATION} if surface_fluxes else {})


def adopt(dataset, prepared):
    """Write the manifest next to an accepted ``preparation.json`` whose files are complete."""
    target = prepared / MANIFEST_NAME
    require(not target.exists(), f"{target} exists; use verify")
    manifest = manifest_of_receipt(dataset, load_json(prepared / "preparation.json"))
    pending = prepared / f".{MANIFEST_NAME}.unverified"
    write_json(pending, manifest)
    try:
        verify_manifest(pending, dataset)
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "retrieve", "verify-raw", "adopt"):
        commands.add_parser(name).add_argument("declaration", type=Path)
    commands.choices["plan"].add_argument("--bundle", action="store_true", help="count member.f32 too")
    commands.choices["plan"].add_argument("--jobs", type=int, default=1, help="calc_etadot processes of the preparation")
    commands.choices["plan"].add_argument("--summary", action="store_true", help="omit the single requests")
    commands.choices["retrieve"].add_argument("--jobs", type=int, default=4, help=f"parallel requests, 1 to {MAX_JOBS}")
    commands.choices["retrieve"].add_argument("--take-over", action="store_true",
                                              help="the former writer has stopped; discard its unfinished files")
    commands.choices["verify-raw"].add_argument("--supplement-only", action="store_true",
                                                help="do not read the base of a supplement; gives no extended identity")
    commands.choices["adopt"].add_argument("prepared", type=Path, help="folder with preparation.json and members")
    check = commands.add_parser("verify")
    check.add_argument("manifest", type=Path)
    check.add_argument("--declaration", type=Path, help="also require this declaration")
    args = parser.parse_args(argv)
    try:
        dataset = load_declaration(args.declaration) if args.declaration else None
        supplement = isinstance(dataset, Supplement)
        if args.command == "plan":
            require(args.jobs >= 1, "--jobs must be positive")
            require(not (supplement and args.bundle), "a supplement has no prepared bundle")
            result = plan_supplement(dataset) if supplement else plan(dataset, args.bundle, args.jobs)
            if args.summary:
                del result["requests"]
        elif args.command == "verify-raw" and supplement and not args.supplement_only:
            result = {"state": "COMPLETE", "id": dataset.id} | verify_extended(dataset)
        elif args.command in ("retrieve", "verify-raw"):
            require(supplement or not getattr(args, "supplement_only", False), "the declaration is not a supplement")
            found = retrieve(dataset, args.jobs, args.take_over) if args.command == "retrieve" else verify_raw(dataset)
            # The files of a supplement alone say nothing about its base.
            result = {"state": "SUPPLEMENT_COMPLETE" if supplement else "COMPLETE", "id": dataset.id,
                      "files": len(found), "raw_sha256": found}
        else:
            require(not (supplement and args.command == "adopt"), "a #466 preparation has no surface fluxes")
            manifest = (adopt(dataset, args.prepared) if args.command == "adopt"
                        else verify_manifest(args.manifest, dataset))
            result = {"state": "COMPLETE", "id": manifest["id"], "analyses": len(manifest["analyses"]),
                      "dataset_sha256": manifest["dataset_sha256"]}
    except (ValueError, OSError) as error:
        parser.exit(1, f"FAILED {error}\n")
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
