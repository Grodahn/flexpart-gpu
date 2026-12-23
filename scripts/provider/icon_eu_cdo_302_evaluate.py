"""Evidence computation for the #302 external CDO regridding replay.

Runs inside the pinned CDO image only (``docker/Dockerfile.cdo``): it needs
ecCodes, libaec, netCDF4, scipy and the CDO executable. It never implements
an interpolation itself. Where a check needs a field remapped in a different
order (commutation), CDO performs that remap too.

Every comparison policy is the ``POLICIES`` table below. The policies were
fixed before any remapped value was inspected and are copied verbatim into
the evidence. A check without a policy reports values only and admits
nothing.
"""

import datetime
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

import eccodes
import netCDF4
import numpy as np
import scipy.io
from scipy.spatial import cKDTree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import icon_eu_cdo_302 as replay  # noqa: E402
import icon_eu_flux_audit as flux233  # noqa: E402
import icon_eu_grib2_sections as octets  # noqa: E402

# ICON icon-2024.10-public src/shared/mo_physical_constants.f90 (as #242).
GRAV_M_S2 = 9.80665
RD_J_KG_K = 287.04
RV_J_KG_K = 461.51
VTMPC1 = RV_J_KG_K / RD_J_KG_K - 1.0
FULL_LEVELS = 74
HALF_LEVELS = 75
EARTH_RADIUS_M = 6371229.0  # GRIB2 shape of earth 6, the ICON grid sphere
NX, NY = 1377, 657
X_FIRST_DEG, Y_FIRST_DEG, INC_DEG = -23.5, 29.5, 0.0625
# #233/#244 eastern-column box on the legacy grid (62.375-62.5 E, 68-70 N).
EAST_BOX = {"lon_min": 62.375, "lon_max": 62.5, "lat_min": 68.0, "lat_max": 70.0}
# #242 height bands (half-level index).
HEIGHT_BANDS = (("flat_upper_2_13", 2, 13), ("middle_14_50", 14, 50), ("lower_51_74", 51, 74))
TERRAIN_CLASSES = (("below_500m", -1.0e9, 500.0), ("500_to_1500m", 500.0, 1500.0),
                   ("above_1500m", 1500.0, 1.0e9))
DAPOLY_WEIGHTS = (-1.0 / 12.0, 7.0 / 12.0, 7.0 / 12.0, -1.0 / 12.0)  # disaggregation.py:62-103
PRECIP_COMPONENTS = ("RAIN_GSP", "SNOW_GSP", "RAIN_CON", "SNOW_CON")
FLUXES = ("ASHFL_S", "ASOB_S", "AUMFL_S", "AVMFL_S")
FLUX_STEPS = (3, 4, 5, 6, 7, 8, 9)
MODEL_STEP = 6
# Tie criterion of the independent nearest-centre check: two chord distances on
# the unit sphere that differ by no more than float64 evaluation rounding.
CHORD_TIE_ABS = 1.0e-12
CONTAINMENT_EDGE_EPS = 1.0e-15
CONTAINMENT_CANDIDATES = 8

POLICIES = {
    "decoder_agreement": "ecCodes and the octet reader plus libaec decode every native message to bitwise identical float64 values.",
    "reader_agreement": "netCDF4 (netcdf-c) and scipy.io.netcdf_file (pure Python) read every CDO NetCDF output to bitwise identical float64 values, coordinates and missing-value positions.",
    "nn_weights": "The admitted weights have exactly one link per target point, weight exactly 1.0, a valid source index, and select the same source cell as an independent float64 k-d tree nearest-centre search except for exact ties (chord distances equal within 1e-12 on the unit sphere).",
    "nn_value_identity": "Every admitted NN output value is bitwise equal to the float64 native value of its source cell. No tolerance.",
    "coverage": "Every target point is contained in a native triangle (independent spherical point-in-triangle test on the grid-file vertices). A point outside the native domain must be missing in an admitted output; a filled value there is extrapolation and rejects the operator.",
    "con_weights": "Conservative diagnostic weights are non-negative and sum to 1 per covered target point within n*2^-52 for n links (float64 summation bound). Reported only; the conservative profile is not admitted.",
    "repeat": "A repeated replay with identical inputs and configuration reproduces every weight and output file byte for byte (bitwise reproducibility). If not, decoded values are compared bitwise (numerical reproducibility).",
    "vertical": "Per column: HHL strictly decreasing with half-level index, HHL(75) bitwise equal to HSURF, P strictly increasing with full-level index, P > 0 and P(74) < PS.",
    "identity_242": "#242 interior-interface self-consistency: residual = ln(from_above) - ln(from_below) with Tv(T, QV), compared with the #242 first-order packing bound built from the per-message quanta of P, T, QV and HHL. Reported for native, NN and conservative columns; no new tolerance.",
    "precip_closure": "#232: |TOT_PREC - (RAIN_GSP + SNOW_GSP + RAIN_CON + SNOW_CON)| <= sum of the five message quanta, evaluated in float64 per cell.",
    "commutation": "NN: remapping then applying a temporal operation equals applying it then remapping, bitwise. Conservative: differences are reported, not admitted.",
    "asob_233": "#233 rule 5 on interval means: no cell below -B and no night cell (sun below -1 deg for the whole interval) outside +-B, with the #233 bound and float slack.",
    "wind_orientation": "U and V come from the same source cell for every target point; the meridian-convergence rotation between the source centre and the target point is reported in degrees. Earth-relative components need no rotation to a regular lat-lon target.",
    "categorical": "A categorical field may only take values that occur in the native field; any other value rejects the operator for that field.",
}


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def values_sha256(values):
    return sha256_bytes(np.ascontiguousarray(values, dtype="<f8").tobytes())


def stats(values):
    values = np.asarray(values, dtype=float)
    if values.size == 0:
        return None
    quantiles = np.quantile(values, [0.01, 0.5, 0.99])
    return {"min": float(values.min()), "p01": float(quantiles[0]), "p50": float(quantiles[1]),
            "p99": float(quantiles[2]), "max": float(values.max()), "mean": float(values.mean()),
            "count": int(values.size)}


def clean(value):
    """Round floats to 12 significant digits for compact, deterministic JSON."""
    if isinstance(value, float):
        return float(f"{value:.12g}") if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(item) for item in value]
    if isinstance(value, np.generic):
        return clean(value.item())
    return value


# ---------------------------------------------------------------- decoders


class NativeStore:
    """Decode native messages with both decoders once; keep the agreed values."""

    def __init__(self, data_root):
        self.data_root = Path(data_root)
        self.libaec = octets.load_libaec()
        if self.libaec is None:
            raise replay.ReplayError("libaec is required for the independent octet decoder")
        self.rows = {}

    def decode(self, dataset, relative):
        path = self.data_root / dataset / relative
        data = path.read_bytes()
        messages = octets.split_messages(data)
        if len(messages) != 1:
            raise replay.ReplayError(f"{path}: expected exactly one GRIB2 message")
        parsed = octets.parse(messages[0])
        independent = np.array(octets.decode_values(messages[0], self.libaec), dtype=np.float64)
        with open(path, "rb") as handle:
            gid = eccodes.codes_grib_new_from_file(handle)
            try:
                primary = np.array(eccodes.codes_get_double_array(gid, "values"), dtype=np.float64)
                labels = {key: eccodes.codes_get_string(gid, key)
                          for key in ("shortName", "units", "typeOfLevel", "stepType", "packingType")}
            finally:
                eccodes.codes_release(gid)
        identical = primary.shape == independent.shape and np.array_equal(
            primary.view(np.uint64), independent.view(np.uint64))
        key = (dataset, relative)
        self.rows[key] = {"parsed": parsed, "labels": labels, "identical": bool(identical),
                          "file_sha256": sha256_bytes(data), "values_sha256": values_sha256(primary)}
        if not identical:
            raise replay.ReplayError(f"{path}: decoders disagree")
        return primary, parsed


def identity_of(parsed):
    product, grid, rep = parsed["product"], parsed["grid"], parsed["representation"]
    identity = {
        "discipline": parsed["discipline"], "category": product["parameter_category"],
        "number": product["parameter_number"], "product_template": product["template"],
        "unit_of_time_range": product["unit_of_time_range"], "forecast_time": product["forecast_time"],
        "first_surface_type": product["first_surface_type"],
        "first_surface_value": product["first_surface_scaled_value"],
        "second_surface_type": product["second_surface_type"],
        "reference_time": parsed["identification"]["reference_time"],
        "grid": [grid["template"], grid["number_of_points"], grid.get("number_of_grid_used"),
                 grid.get("number_of_grid_in_reference"), grid.get("uuid_of_horizontal_grid")],
        "packing": {"template": rep["template"], "bits": rep["bits_per_value"],
                    "E": rep["binary_scale_factor"], "D": rep["decimal_scale_factor"],
                    "R": rep["reference_value"]},
        "vertical_coordinate_octets": product["vertical_coordinate_octets"],
    }
    if product["template"] == 8:
        identity.update({key: product[key] for key in (
            "statistical_processing", "unit_of_statistical_range", "statistical_range_length",
            "end_of_interval", "time_range_count")})
    return identity


def quantum(parsed):
    return flux233.quantum(parsed["representation"])


def error_bound(parsed):
    return flux233.packing_error_bound(parsed["representation"])


# ---------------------------------------------------------------- NetCDF readers


def data_variable(names, dimensions):
    candidates = [name for name in names if len(dimensions[name]) >= 2 and not name.endswith("_bnds")]
    if len(candidates) != 1:
        raise replay.ReplayError(f"expected one data variable, found {candidates}")
    return candidates[0]


def read_netcdf4(path):
    with netCDF4.Dataset(path) as dataset:
        dataset.set_auto_mask(False)
        names = list(dataset.variables)
        name = data_variable(names, {key: dataset[key].dimensions for key in names})
        variable = dataset[name]
        attrs = {key: (variable.getncattr(key).item() if hasattr(variable.getncattr(key), "item")
                       else str(variable.getncattr(key))) for key in variable.ncattrs()}
        values = np.array(variable[:], dtype=np.float64)
        coords = {key: np.array(dataset[key][:], dtype=np.float64) for key in ("lon", "lat") if key in dataset.variables}
        time = None
        if "time" in dataset.variables:
            time = {"value": float(np.array(dataset["time"][:]).ravel()[0]),
                    "units": dataset["time"].getncattr("units") if "units" in dataset["time"].ncattrs() else None}
        meta = {"name": name, "dims": list(variable.dimensions), "attrs": attrs,
                "variables": sorted(names), "time": time,
                "global": sorted(dataset.ncattrs()), "format": dataset.data_model}
    return values, coords, meta


def read_scipy(path):
    with scipy.io.netcdf_file(path, "r", mmap=False) as dataset:
        names = list(dataset.variables)
        name = data_variable(names, {key: dataset.variables[key].dimensions for key in names})
        values = np.array(dataset.variables[name].data, dtype=np.float64)
        coords = {key: np.array(dataset.variables[key].data, dtype=np.float64)
                  for key in ("lon", "lat") if key in dataset.variables}
    return values, coords


def missing_mask(values, attrs):
    mask = ~np.isfinite(values)
    for key in ("_FillValue", "missing_value"):
        if key in attrs:
            mask |= values == float(attrs[key])
    return mask


def read_output(run_dir, relative, expected=NX * NY):
    """Read one CDO output with both readers; returns flat target values and metadata."""
    path = Path(run_dir) / relative
    first, first_coords, meta = read_netcdf4(path)
    second, second_coords = read_scipy(path)
    same = (first.shape == second.shape and np.array_equal(first.view(np.uint64), second.view(np.uint64))
            and all(np.array_equal(first_coords[key], second_coords[key]) for key in first_coords))
    if not same:
        raise replay.ReplayError(f"{path}: NetCDF readers disagree")
    flat = first.reshape(-1)
    if flat.size != expected:
        raise replay.ReplayError(f"{path}: unexpected target size {flat.size}")
    meta["missing"] = int(missing_mask(flat, meta["attrs"]).sum())
    return flat, first_coords, meta


# ---------------------------------------------------------------- geometry


def unit_vectors(lon_rad, lat_rad):
    cos_lat = np.cos(lat_rad)
    return np.stack([cos_lat * np.cos(lon_rad), cos_lat * np.sin(lon_rad), np.sin(lat_rad)], axis=-1)


def target_axes():
    lon = X_FIRST_DEG + INC_DEG * np.arange(NX)
    lat = Y_FIRST_DEG + INC_DEG * np.arange(NY)
    return lon, lat


def target_points_flat():
    lon, lat = target_axes()
    lon2d, lat2d = np.meshgrid(lon, lat)
    return lon2d.reshape(-1), lat2d.reshape(-1)


REFIN_ROWS = 14


def boundary_rows_from_topology(neighbours, rows=REFIN_ROWS):
    """Lateral-boundary row of every cell from the grid topology alone.

    Edge-neighbour hops from the domain edge (hop 1: a cell with a missing
    edge neighbour) pair up into ICON rows: row k = hops 2k-1 and 2k. On grid
    62 this reproduces refin_c_ctrl 1-14 for every cell (evidence.boundary_zone),
    which licenses its use for grid files that omit refin_c_ctrl (grid 27).
    """
    cells = neighbours.shape[1]
    hops = np.zeros(cells, dtype=np.int64)
    frontier = np.where((neighbours <= 0).any(axis=0))[0]
    hops[frontier] = 1
    for hop in range(2, 2 * rows + 1):
        candidates = neighbours[:, frontier].ravel() - 1
        candidates = np.unique(candidates[candidates >= 0])
        frontier = candidates[hops[candidates] == 0]
        hops[frontier] = hop
    return (hops + 1) // 2


class Grid:
    """Native grid 62 geometry from the pinned grid file (radians)."""

    def __init__(self, data_root, dataset_name=replay.GRID_DATASET, file_name=replay.GRID_FILE_NAME):
        path = Path(data_root) / dataset_name / file_name
        with netCDF4.Dataset(path) as dataset:
            self.clon = np.array(dataset["clon"][:], dtype=np.float64)
            self.clat = np.array(dataset["clat"][:], dtype=np.float64)
            self.elon = np.array(dataset["elon"][:], dtype=np.float64)
            self.elat = np.array(dataset["elat"][:], dtype=np.float64)
            self.vlon = np.array(dataset["vlon"][:], dtype=np.float64)
            self.vlat = np.array(dataset["vlat"][:], dtype=np.float64)
            self.vertex_of_cell = np.array(dataset["vertex_of_cell"][:], dtype=np.int64) - 1
            self.cell_area = np.array(dataset["cell_area"][:], dtype=np.float64)
            self.cell_area_units = dataset["cell_area"].getncattr("units")
            # ICON lateral-boundary row index of a nest cell: 1-4 boundary
            # interpolation zone, 5-14 the following rows (nudging zone), 0 interior.
            neighbours = np.array(dataset["neighbor_cell_index"][:], dtype=np.int64)
            self.refin_derived = boundary_rows_from_topology(neighbours)
            self.refin_from_file = "refin_c_ctrl" in dataset.variables
            self.refin = (np.array(dataset["refin_c_ctrl"][:], dtype=np.int64) if self.refin_from_file
                          else self.refin_derived)
            self.attrs = {key: str(dataset.getncattr(key)) for key in (
                "uuidOfHGrid", "uuidOfParHGrid", "number_of_grid_used", "grid_level", "grid_root",
                "semi_major_axis", "source") if key in dataset.ncattrs()}
        self.centres = unit_vectors(self.clon, self.clat)
        self.tree = cKDTree(self.centres)
        self.vertices = unit_vectors(self.vlon, self.vlat)

    def contains(self, lon_deg, lat_deg):
        """Independent spherical point-in-triangle test against the candidate cells."""
        points = unit_vectors(np.radians(lon_deg), np.radians(lat_deg))
        _, candidates = self.tree.query(points, k=CONTAINMENT_CANDIDATES)
        inside = np.zeros(points.shape[0], dtype=bool)
        for column in range(CONTAINMENT_CANDIDATES):
            cells = candidates[:, column]
            a, b, c = (self.vertices[self.vertex_of_cell[corner, cells]] for corner in range(3))
            orientation = np.sign(np.einsum("ij,ij->i", np.cross(a, b), c))
            signs = [np.einsum("ij,ij->i", np.cross(p, q), points) * orientation
                     for p, q in ((a, b), (b, c), (c, a))]
            inside |= (signs[0] >= -CONTAINMENT_EDGE_EPS) & (signs[1] >= -CONTAINMENT_EDGE_EPS) & (
                signs[2] >= -CONTAINMENT_EDGE_EPS)
        return inside


def chord(a, b):
    return np.linalg.norm(a - b, axis=-1)


# ---------------------------------------------------------------- weights


def read_weights(path):
    with netCDF4.Dataset(path) as dataset:
        weights = {
            "src": np.array(dataset["src_address"][:], dtype=np.int64) - 1,
            "dst": np.array(dataset["dst_address"][:], dtype=np.int64) - 1,
            "w": np.array(dataset["remap_matrix"][:], dtype=np.float64)[:, 0],
            "dst_lon": np.array(dataset["dst_grid_center_lon"][:], dtype=np.float64),
            "dst_lat": np.array(dataset["dst_grid_center_lat"][:], dtype=np.float64),
            "dst_size": dataset.dimensions["dst_grid_size"].size,
            "src_size": dataset.dimensions["src_grid_size"].size,
            "dst_frac": np.array(dataset["dst_grid_frac"][:], dtype=np.float64),
            "attrs": {key: str(dataset.getncattr(key)) for key in dataset.ncattrs()},
        }
    return weights


# Weight-file content that defines the remap. The ``history`` attribute holds
# the date and the run paths and is excluded on purpose.
WEIGHT_CONTENT_VARIABLES = ("src_address", "dst_address", "remap_matrix", "src_grid_center_lat",
                            "src_grid_center_lon", "dst_grid_center_lat", "dst_grid_center_lon",
                            "src_grid_imask", "dst_grid_imask")
WEIGHT_CONTENT_ATTRIBUTES = ("title", "normalization", "map_method", "remap_order", "conventions",
                             "source_grid", "dest_grid", "CDO")


def weights_content_sha256(path):
    """Content identity of a SCRIP weight file: arrays and method attributes, no history."""
    digest = hashlib.sha256()
    with netCDF4.Dataset(path) as dataset:
        dataset.set_auto_mask(False)
        for key in WEIGHT_CONTENT_ATTRIBUTES:
            if key in dataset.ncattrs():
                digest.update(f"{key}={dataset.getncattr(key)}\n".encode())
        if "knn_params" in dataset.variables:
            params = dataset["knn_params"]
            digest.update(json.dumps({key: str(params.getncattr(key)) for key in params.ncattrs()},
                                     sort_keys=True).encode())
        for name in WEIGHT_CONTENT_VARIABLES:
            array = np.ascontiguousarray(dataset[name][:])
            digest.update(f"{name}:{array.dtype.str}:{array.shape}\n".encode())
            digest.update(array.tobytes())
    return digest.hexdigest()


def nn_source_index(weights):
    """Per-target source cell of a one-link-per-target NN weight set (-1 when unlinked)."""
    index = np.full(weights["dst_size"], -1, dtype=np.int64)
    index[weights["dst"]] = weights["src"]
    return index


def check_nn_weights(weights, grid, label):
    counts = np.bincount(weights["dst"], minlength=weights["dst_size"])
    lon, lat = target_points_flat()
    target_vectors = unit_vectors(np.radians(lon), np.radians(lat))
    index = nn_source_index(weights)
    linked = index >= 0
    _, independent = grid.tree.query(target_vectors[linked], k=1)
    cdo_choice = index[linked]
    mismatch = cdo_choice != independent
    distance_cdo = chord(grid.centres[cdo_choice[mismatch]], target_vectors[linked][mismatch])
    distance_kd = chord(grid.centres[independent[mismatch]], target_vectors[linked][mismatch])
    ties = np.abs(distance_cdo - distance_kd) <= CHORD_TIE_ABS
    dst_lon_deg = np.degrees(weights["dst_lon"])
    dst_lat_deg = np.degrees(weights["dst_lat"])
    return {
        "label": label,
        "attrs": weights["attrs"],
        "links": int(weights["src"].size),
        "targets_with_one_link": int((counts == 1).sum()),
        "targets_without_link": int((counts == 0).sum()),
        "targets_with_several_links": int((counts > 1).sum()),
        "weights_exactly_one": bool(np.all(weights["w"] == 1.0)),
        "source_index_in_range": bool(np.all((weights["src"] >= 0) & (weights["src"] < replay.GRID_CELLS))),
        "independent_nearest_mismatches": int(mismatch.sum()),
        "independent_nearest_mismatches_exact_ties": int(ties.sum()),
        "independent_nearest_mismatches_not_ties": int((~ties).sum()),
        "max_mismatch_chord_difference": float(np.max(np.abs(distance_cdo - distance_kd))) if mismatch.any() else 0.0,
        "target_centre_lon_max_abs_deg": float(np.max(np.abs((dst_lon_deg - lon + 180.0) % 360.0 - 180.0))),
        "target_centre_lat_max_abs_deg": float(np.max(np.abs(dst_lat_deg - lat))),
        "distinct_source_cells": int(np.unique(weights["src"]).size),
        "max_nn_distance_km": float(np.max(chord(grid.centres[cdo_choice], target_vectors[linked]))) * EARTH_RADIUS_M / 1000.0,
    }


def check_con_weights(weights):
    w, dst = weights["w"], weights["dst"]
    sums = np.bincount(dst, weights=w, minlength=weights["dst_size"])
    counts = np.bincount(dst, minlength=weights["dst_size"])
    covered = counts > 0
    bound = counts[covered] * 2.0 ** -52
    deviation = np.abs(sums[covered] - 1.0)
    return {
        "attrs": weights["attrs"], "links": int(w.size), "negative_weights": int((w < 0).sum()),
        "targets_covered": int(covered.sum()), "targets_uncovered": int((~covered).sum()),
        "links_per_target": {str(int(k)): int(v) for k, v in zip(*np.unique(counts, return_counts=True))},
        "max_abs_sum_minus_one": float(deviation.max()),
        "targets_beyond_summation_bound": int((deviation > bound).sum()),
        "dst_frac": stats(weights["dst_frac"]),
    }


# ---------------------------------------------------------------- evaluation helpers


class Context:
    def __init__(self, args):
        self.data_root = Path(args.data_root)
        self.run_a = Path(args.run_dir)
        self.run_b = Path(args.repeat_run_dir)
        self.manifest_a = json.loads((self.run_a / "run-manifest.json").read_text(encoding="utf-8"))
        self.manifest_b = json.loads((self.run_b / "run-manifest.json").read_text(encoding="utf-8"))
        self.outputs = {(item["method"], item["cycle"], item["field"], item["level"], item["step"]): item
                        for item in self.manifest_a["outputs"]}
        self.store = NativeStore(self.data_root)
        self.grid = Grid(self.data_root)
        self.weights_nn = read_weights(self.run_a / "grid" / "weights_nn.nc")
        self.nn_index = nn_source_index(self.weights_nn)
        self.sample_paths = {}
        for item in json.loads((self.data_root / replay.SAMPLE_DATASET / "retrieval-manifest.json")
                               .read_text(encoding="utf-8"))["files"]:
            parts = item["path"].split("/")
            level = int(parts[2][1:]) if len(parts) == 4 else None
            self.sample_paths[(parts[1], level, int(parts[-1][2:5]))] = item["path"]
        self.native_cache = {}

    def native(self, field, level, step, dataset=replay.SAMPLE_DATASET, relative=None):
        relative = relative or self.sample_paths[(field, level, step)]
        key = (dataset, relative)
        if key not in self.native_cache:
            self.native_cache[key] = self.store.decode(dataset, relative)
        return self.native_cache[key]

    def drop(self):
        self.native_cache.clear()

    def output(self, method, field, level, step, cycle=replay.SAMPLE_CYCLE):
        item = self.outputs[(method, cycle, field, level, step)]
        values, coords, meta = read_output(self.run_a, item["path"])
        return values, coords, meta, item


def cdo_remap_expression(ctx, weights_name, operators, inputs, tmpdir):
    """Let CDO apply native-grid operators and then remap (other operation order)."""
    output = Path(tmpdir) / f"commute_{hashlib.sha1(' '.join(operators + inputs).encode()).hexdigest()[:12]}.nc"
    cell_area = ctx.run_a / "grid" / "icon_grid_0062_cell_area.nc"
    weights = ctx.run_a / "grid" / f"weights_{weights_name}.nc"
    target = (replay.ROOT / replay.TARGET_GRID_FILE).resolve()
    command = [*replay.CDO_COMMON, *replay.REMAP_OUTPUT, f"remap,{target},{weights}", *operators]
    command += [part if not part.startswith("@") else f"-setgrid,{cell_area}" for part in inputs]
    command.append(str(output))
    replay.run(command)
    values, _, _ = read_output(tmpdir, output.name)
    return values, command


# ---------------------------------------------------------------- sections


def valid_minutes(product):
    """Minutes from the reference time to the valid time (end of a PDT 4.8 interval).

    PDT 4.0 carries the valid time as forecastTime; PDT 4.8 carries the start
    of the statistical interval there and its length separately. Only minute
    units occur in the sample; any other unit is reported as a mismatch.
    """
    if product["unit_of_time_range"] != 0:
        return None
    minutes = product["forecast_time"]
    if product.get("template", product.get("product_template")) == 8:  # parsed product or identity row
        if product["unit_of_statistical_range"] != 0 or product["time_range_count"] != 1:
            return None
        minutes += product["statistical_range_length"]
    return minutes


def section_messages(ctx):
    """Per message: two-decoder agreement, octet identity and NN value identity."""
    rows, problems = [], []
    lon_t, lat_t = target_points_flat()
    del lon_t, lat_t
    for (field, level, step), relative in sorted(ctx.sample_paths.items(), key=lambda kv: kv[1]):
        values, parsed = ctx.native(field, level, step)
        row = {"field": field, "level": level, "step": step, "path": relative,
               "sha256": ctx.store.rows[(replay.SAMPLE_DATASET, relative)]["file_sha256"],
               "decoded_sha256": ctx.store.rows[(replay.SAMPLE_DATASET, relative)]["values_sha256"],
               "decoders_identical": True, "identity": identity_of(parsed),
               "labels": ctx.store.rows[(replay.SAMPLE_DATASET, relative)]["labels"],
               "quantum": quantum(parsed), "error_bound": error_bound(parsed)}
        if valid_minutes(parsed["product"]) != 60 * step:
            problems.append(f"{relative}: valid time {valid_minutes(parsed['product'])} min is not step {step} h")
        if parsed["identification"]["reference_time"] != "2026-12-16T00:00:00Z":
            problems.append(f"{relative}: reference time {parsed['identification']['reference_time']}")
        key = ("nn", replay.SAMPLE_CYCLE, field, level, step)
        if key in ctx.outputs:
            target, _, meta, item = ctx.output("nn", field, level, step)
            expected = values[ctx.nn_index]
            row["nn_output_sha256"] = item["sha256"]
            row["nn_decoded_sha256"] = values_sha256(target)
            row["nn_bitwise_native"] = bool(np.array_equal(target.view(np.uint64), expected.view(np.uint64)))
            row["nn_missing"] = meta["missing"]
            row["nn_variable"] = {"name": meta["name"], "attrs": meta["attrs"], "time": meta["time"]}
            if not row["nn_bitwise_native"]:
                problems.append(f"{relative}: NN output differs from the native source cell values")
        con_key = ("con", replay.SAMPLE_CYCLE, field, level, step)
        if con_key in ctx.outputs:
            target, _, meta, item = ctx.output("con", field, level, step)
            row["con_output_sha256"] = item["sha256"]
            row["con_decoded_sha256"] = values_sha256(target)
            row["con_missing"] = meta["missing"]
        rows.append(row)
        ctx.drop()
    return rows, problems


def section_grid(ctx):
    """Grid file identity, CLAT/CLON and ELAT/ELON agreement, temporal stability."""
    clat, clat_parsed = ctx.native("CLAT", None, 0)
    clon, _ = ctx.native("CLON", None, 0)
    elat, elat_parsed = ctx.native("ELAT", None, 0)
    elon, _ = ctx.native("ELON", None, 0)
    old_lat, _ = ctx.native("CLAT", None, 0, replay.COORDINATES_244_DATASET, "2026121506/CLAT/PT000H00M.grib2")
    old_lon, _ = ctx.native("CLON", None, 0, replay.COORDINATES_244_DATASET, "2026121506/CLON/PT000H00M.grib2")
    grid = ctx.grid

    def wrap(delta):
        return (delta + 180.0) % 360.0 - 180.0

    def bound(parsed):
        return error_bound(parsed)
    cell_area = ctx.run_a / "grid" / "icon_grid_0062_cell_area.nc"
    with netCDF4.Dataset(cell_area) as dataset:
        extracted = {key: np.array(dataset[key][:], dtype=np.float64) for key in ("clon", "clat")}
        bounds_present = "clon_vertices" in dataset.variables or "clon_bnds" in dataset.variables
    vertex_lat = np.degrees(grid.vlat[grid.vertex_of_cell])
    vertex_lon = np.degrees(grid.vlon[grid.vertex_of_cell])
    return {
        "grid_file_attrs": grid.attrs,
        "grid_file_cells": int(grid.clon.size), "grid_file_edges": int(grid.elon.size),
        "clat_grib_vs_file_max_abs_deg": float(np.max(np.abs(clat - np.degrees(grid.clat)))),
        "clon_grib_vs_file_max_abs_deg": float(np.max(np.abs(wrap(clon - np.degrees(grid.clon))))),
        "clat_error_bound_deg": bound(clat_parsed),
        "elat_grib_vs_file_max_abs_deg": float(np.max(np.abs(elat - np.degrees(grid.elat)))),
        "elon_grib_vs_file_max_abs_deg": float(np.max(np.abs(wrap(elon - np.degrees(grid.elon))))),
        "elat_error_bound_deg": bound(elat_parsed),
        "edge_grid_reference_number": elat_parsed["grid"]["number_of_grid_in_reference"],
        "clat_clon_2026121506_vs_2026121600_bitwise": bool(
            np.array_equal(clat.view(np.uint64), old_lat.view(np.uint64))
            and np.array_equal(clon.view(np.uint64), old_lon.view(np.uint64))),
        "cell_area_extract_centres_bitwise_grid_file": bool(
            np.array_equal(extracted["clon"], grid.clon) and np.array_equal(extracted["clat"], grid.clat)),
        "cell_area_extract_has_cell_bounds": bool(bounds_present),
        "centre_extent_deg": {"lat_min": float(clat.min()), "lat_max": float(clat.max()),
                              "lon_min": float(clon.min()), "lon_max": float(clon.max())},
        "vertex_extent_deg": {"lat_min": float(vertex_lat.min()), "lat_max": float(vertex_lat.max()),
                              "lon_min": float(vertex_lon.min()), "lon_max": float(vertex_lon.max())},
        # The grid file labels cell_area "steradian", but its sum exceeds 4*pi
        # by orders of magnitude: the values are m2 on the 6371229 m sphere.
        "cell_area_units_attribute": grid.cell_area_units,
        "cell_area_sum": float(grid.cell_area.sum()),
        "cell_area_sum_over_sphere_area_m2": float(grid.cell_area.sum() / (4.0 * math.pi * EARTH_RADIUS_M ** 2)),
        "cell_area_km2": stats(grid.cell_area / 1.0e6),
        "equivalent_mesh_km": stats(np.sqrt(grid.cell_area) / 1000.0),
    }


def section_target(ctx):
    """Declared target geometry, as decoded from a CDO output by both readers."""
    _, coords, meta, item = ctx.output("nn", "HSURF", None, 0)
    lon, lat = target_axes()
    lon_out, lat_out = coords["lon"], coords["lat"]
    lat_spacing_km = math.radians(INC_DEG) * EARTH_RADIUS_M / 1000.0
    return {
        "definition_file": replay.TARGET_GRID_FILE.as_posix(),
        "definition_sha256_lf": replay.sha256_lf(replay.ROOT / replay.TARGET_GRID_FILE),
        "output_path": item["path"], "dims": meta["dims"], "format": meta["format"],
        "lon_count": int(lon_out.size), "lat_count": int(lat_out.size),
        "lon_bitwise_definition": bool(np.array_equal(lon_out, lon)),
        "lat_bitwise_definition": bool(np.array_equal(lat_out, lat)),
        "lat_ascending": bool(np.all(np.diff(lat_out) > 0)),
        "lon_first_last": [float(lon_out[0]), float(lon_out[-1])],
        "lat_first_last": [float(lat_out[0]), float(lat_out[-1])],
        "legacy_230_canonical": {"nx": 1377, "ny": 657, "xlon0": -23.5, "ylat0": 29.5, "dx": 0.0625, "dy": 0.0625},
        "spacing_km": {"north_south": lat_spacing_km,
                       "east_west_at_30N": lat_spacing_km * math.cos(math.radians(30.0)),
                       "east_west_at_50N": lat_spacing_km * math.cos(math.radians(50.0)),
                       "east_west_at_70N": lat_spacing_km * math.cos(math.radians(70.0))},
        "variables": meta["variables"],
    }


def section_weights_and_coverage(ctx):
    grid = ctx.grid
    nn = check_nn_weights(ctx.weights_nn, grid, "nn")
    dwd = read_weights(ctx.run_a / "grid" / "weights_nn_dwd_gennn.nc")
    dwd_check = check_nn_weights(dwd, grid, "nn_dwd_gennn")
    dwd_check["same_links_as_nn"] = bool(np.array_equal(nn_source_index(dwd), ctx.nn_index))
    con = check_con_weights(read_weights(ctx.run_a / "grid" / "weights_con.nc"))
    lon, lat = target_points_flat()
    inside = grid.contains(lon, lat)
    # Native sampling density: how many native cells under the target box are selected.
    in_box = ((np.degrees(grid.clat) >= Y_FIRST_DEG) & (np.degrees(grid.clat) <= Y_FIRST_DEG + INC_DEG * (NY - 1))
              & (np.degrees(grid.clon) >= X_FIRST_DEG) & (np.degrees(grid.clon) <= X_FIRST_DEG + INC_DEG * (NX - 1)))
    selected = np.zeros(grid.clon.size, dtype=bool)
    selected[ctx.nn_index[ctx.nn_index >= 0]] = True
    multiplicity = np.bincount(ctx.nn_index[ctx.nn_index >= 0], minlength=grid.clon.size)
    # Staircase: adjacent target points that copy the same native cell have a
    # zero centred difference; any horizontal-derivative consumer sees it.
    source_2d = ctx.nn_index.reshape(NY, NX)
    lat_rows = Y_FIRST_DEG + INC_DEG * np.arange(NY)
    east_equal = source_2d[:, 1:] == source_2d[:, :-1]
    north_equal = source_2d[1:, :] == source_2d[:-1, :]
    staircase = {"east_neighbour_same_source": float(east_equal.mean()),
                 "north_neighbour_same_source": float(north_equal.mean()),
                 "east_neighbour_same_source_by_latitude": {
                     str(int(band)): float(east_equal[(lat_rows >= band) & (lat_rows < band + 10.0)].mean())
                     for band in (30.0, 40.0, 50.0, 60.0)}}
    # Probe beyond the domain: extrapolation behaviour of the two NN operators.
    probe = {}
    probe_lon = -50.0 + 0.5 * np.arange(241)
    probe_lat = 10.0 + 0.5 * np.arange(141)
    plon, plat = np.meshgrid(probe_lon, probe_lat)
    probe_inside = grid.contains(plon.reshape(-1), plat.reshape(-1))
    for name in replay.PROBE_WEIGHT_SETS:
        item = ctx.outputs[(f"probe_{name}", replay.SAMPLE_CYCLE, "HSURF", None, 0)]
        values, _, meta = read_output(ctx.run_a, item["path"], expected=241 * 141)
        missing = missing_mask(values, meta["attrs"])
        probe[name] = {"points": int(values.size), "inside_domain": int(probe_inside.sum()),
                       "filled_outside_domain": int((~missing & ~probe_inside).sum()),
                       "missing_inside_domain": int((missing & probe_inside).sum()),
                       "missing_total": int(missing.sum()), "output_sha256": item["sha256"]}
    # DWD gennn on the legacy target and the default-read variant.
    dwd_values, _, _ = read_output(ctx.run_a, ctx.outputs[("nn_dwd_gennn", replay.SAMPLE_CYCLE, "HSURF", None, 0)]["path"])
    nn_values, _, _ = read_output(ctx.run_a, ctx.outputs[("nn", replay.SAMPLE_CYCLE, "HSURF", None, 0)]["path"])
    single, _, _ = read_output(ctx.run_a, ctx.outputs[("nn_default_read", replay.SAMPLE_CYCLE, "HSURF", None, 0)]["path"])
    native, _ = ctx.native("HSURF", None, 0)
    float32_rounded = native.astype(np.float32).astype(np.float64)[ctx.nn_index]
    return {
        "nn": nn, "nn_dwd_gennn": dwd_check, "con": con,
        "target_points": int(lon.size), "target_points_inside_native_cells": int(inside.sum()),
        "target_points_outside_native_cells": int((~inside).sum()),
        "native_cells_under_target_box": int(in_box.sum()),
        "native_cells_under_box_selected": int((selected & in_box).sum()),
        "selection_multiplicity": {str(int(k)): int(v) for k, v in zip(*np.unique(multiplicity[selected], return_counts=True))},
        "probe": probe,
        "staircase": staircase,
        "legacy_target_dwd_gennn_bitwise_nn": bool(np.array_equal(dwd_values.view(np.uint64), nn_values.view(np.uint64))),
        "default_read_differs_from_double_read": int((single != nn_values).sum()),
        "default_read_max_abs_difference": float(np.max(np.abs(single - nn_values))),
        "default_read_equals_float32_rounding": bool(np.array_equal(single, float32_rounded)),
    }


BOUNDARY_ROWS = range(1, 5)
LEGACY_GRID_DATASET = "icon-grid-0027-R03B08-N02_issue-302"
LEGACY_GRID_FILE = "icon_grid_0027_R03B08_N02.nc"
# Legacy anomaly locations on the withdrawn export: #233 rule-5 box and the
# #232 closure cells (0-based columns 1375-1376 at 69.5-69.5625 N).
LEGACY_232_CELLS = {"lon_min": 62.4375, "lon_max": 62.5, "lat_min": 69.5, "lat_max": 69.5625}


def histogram(values):
    keys, counts = np.unique(values, return_counts=True)
    return {str(int(key)): int(count) for key, count in zip(keys, counts)}


def box_mask(lon, lat, box):
    return (lon >= box["lon_min"]) & (lon <= box["lon_max"]) & (lat >= box["lat_min"]) & (lat <= box["lat_max"])


def section_boundary_zone(ctx):
    """Where the admitted target samples the nest lateral-boundary rows of grid 62."""
    refin = ctx.grid.refin
    lon_t, lat_t = target_points_flat()
    selected = refin[ctx.nn_index]
    return {
        "grid_cells_by_refin_c_ctrl": histogram(refin),
        "topology_rows_equal_refin_c_ctrl_all_cells": bool(np.array_equal(ctx.grid.refin_derived, refin)),
        "target_points_by_source_refin_c_ctrl": histogram(selected),
        "target_points_in_boundary_rows_1_4": int(np.isin(selected, list(BOUNDARY_ROWS)).sum()),
        "east_box_source_refin_c_ctrl": histogram(selected[box_mask(lon_t, lat_t, EAST_BOX)]),
        "legacy_232_cells_source_refin_c_ctrl": histogram(selected[box_mask(lon_t, lat_t, LEGACY_232_CELLS)]),
    }


def section_legacy_grid_hypothesis(ctx):
    """Hypothesis test only: were the withdrawn export's anomalous edge columns
    on the lateral-boundary rows of DWD's earlier EU nest (grid 27)? The export
    octets carry no native grid identity, so grid 27 as its source is assumed,
    not established."""
    path = ctx.data_root / LEGACY_GRID_DATASET / LEGACY_GRID_FILE
    if not path.exists():
        return {"status": "NOT_RUN", "reason": f"{LEGACY_GRID_DATASET} absent"}
    legacy = Grid(ctx.data_root, LEGACY_GRID_DATASET, LEGACY_GRID_FILE)
    lon_t, lat_t = target_points_flat()
    inside = legacy.contains(lon_t, lat_t)
    _, nearest = legacy.tree.query(unit_vectors(np.radians(lon_t), np.radians(lat_t)), k=1)
    refin = legacy.refin[nearest]
    columns = refin.reshape(NY, NX)
    result = {
        "status": "HYPOTHESIS_TEST",
        "grid_attrs": legacy.attrs, "grid_cells": int(legacy.clon.size),
        "boundary_rows_source": "refin_c_ctrl" if legacy.refin_from_file else "topology (grid file has no refin_c_ctrl)",
        "grid_cells_by_boundary_row": histogram(legacy.refin),
        "grid_file_sha256": replay.sha256_file(path),
        "legacy_points_inside_grid_27": int(inside.sum()), "legacy_points_outside_grid_27": int((~inside).sum()),
        "legacy_points_nearest_in_boundary_rows_1_4": int(np.isin(refin, list(BOUNDARY_ROWS)).sum()),
        "east_box_nearest_refin_c_ctrl": histogram(refin[box_mask(lon_t, lat_t, EAST_BOX)]),
        "legacy_232_cells_nearest_refin_c_ctrl": histogram(refin[box_mask(lon_t, lat_t, LEGACY_232_CELLS)]),
        "edge_columns_nearest_refin_c_ctrl": {
            "west_column_0": histogram(columns[:, 0]), "east_columns_1374_1376": histogram(columns[:, -3:]),
            "south_row_0": histogram(columns[0, :]), "north_row_656": histogram(columns[-1, :])},
    }
    return result


def section_repeat(ctx):
    a = {item["path"]: item["sha256"] for item in ctx.manifest_a["outputs"]}
    b = {item["path"]: item["sha256"] for item in ctx.manifest_b["outputs"]}
    differing = sorted(path for path in a if b.get(path) != a[path])
    value_identical = 0
    for path in differing:
        first, _, _ = read_output(ctx.run_a, path)
        second, _, _ = read_output(ctx.run_b, path)
        value_identical += int(np.array_equal(first.view(np.uint64), second.view(np.uint64)))
    grid_a, grid_b = ctx.manifest_a["grid_files"], ctx.manifest_b["grid_files"]
    content = {}
    for name in sorted(grid_a):
        if Path(name).name.startswith(("weights_", "probe_weights_")):
            first = weights_content_sha256(ctx.run_a / name)
            content[name] = {"content_sha256": first,
                             "repeat_content_identical": first == weights_content_sha256(ctx.run_b / name)}
    return {
        "weights_content": content,
        "outputs": len(a), "same_output_set": sorted(a) == sorted(b),
        "byte_identical_outputs": len(a) - len(differing),
        "differing_outputs": len(differing), "differing_but_values_bitwise_identical": value_identical,
        "grid_and_weight_files_byte_identical": grid_a == grid_b,
        "grid_and_weight_files": grid_a,
        "same_cdo_version": ctx.manifest_a["cdo_version"] == ctx.manifest_b["cdo_version"],
        "same_image": ctx.manifest_a["image_id"] == ctx.manifest_b["image_id"],
    }


def section_metadata(rows):
    """CDO NetCDF metadata per field versus the native octet identity."""
    by_field = {}
    for row in rows:
        if "nn_variable" not in row or row["field"] in by_field:
            continue
        identity = row["identity"]
        by_field[row["field"]] = {
            "native_parameter": [identity["discipline"], identity["category"], identity["number"]],
            "native_product_template": identity["product_template"],
            "native_statistical_processing": identity.get("statistical_processing"),
            "native_first_surface": [identity["first_surface_type"], identity["first_surface_value"]],
            "ecCodes_units": row["labels"]["units"],
            "cdo_variable": row["nn_variable"]["name"],
            "cdo_attrs": row["nn_variable"]["attrs"],
            "cdo_time": row["nn_variable"]["time"],
        }
    return by_field


def section_wind(ctx):
    lon_t, lat_t = target_points_flat()
    src = ctx.nn_index
    lon_s, lat_s = np.degrees(ctx.grid.clon[src]), np.degrees(ctx.grid.clat[src])
    delta_lon = (lon_t - lon_s + 180.0) % 360.0 - 180.0
    rotation = np.abs(delta_lon * np.sin(np.radians(0.5 * (lat_t + lat_s))))
    # Orientation plausibility: 10 m wind against the (5, 6] h stress means.
    u10, _ = ctx.native("U_10M", None, MODEL_STEP)
    v10, _ = ctx.native("V_10M", None, MODEL_STEP)
    result = {"max_meridian_convergence_rotation_deg": float(rotation.max()),
              "p99_meridian_convergence_rotation_deg": float(np.quantile(rotation, 0.99))}
    for field, wind in (("AUMFL_S", u10), ("AVMFL_S", v10)):
        a5, _ = ctx.native(field, None, 5)
        a6, _ = ctx.native(field, None, 6)
        mean = flux233.interval_mean(5, a5, 6, a6)
        result[f"{field}_5_6h_mean_vs_wind_correlation"] = float(np.corrcoef(mean, wind)[0, 1])
    # Grid template 3.101 has no resolution-and-component flags (no uvRelativeToGrid).
    result["u_template_has_component_flag"] = False
    ctx.drop()
    return result


def read_columns(ctx, method, fields_levels):
    """Load full columns for the listed (field, levels) from native or a CDO method."""
    columns = {}
    for field, levels, step in fields_levels:
        stack = []
        for level in levels:
            if method == "native":
                values, _ = ctx.native(field, level, step)
                stack.append(values.copy())
                ctx.drop()
            else:
                values, _, _, _ = ctx.output(method, field, level, step)
                stack.append(values)
        columns[field] = np.stack(stack)
    return columns


def vertical_checks(columns, ps, hsurf):
    hhl, pressure = columns["HHL"], columns["P"]
    return {
        "columns": int(hhl.shape[1]),
        "hhl_strictly_decreasing": int(np.all(np.diff(hhl, axis=0) < 0, axis=0).sum()),
        "hhl75_bitwise_hsurf": int((hhl[-1] == hsurf).sum()),
        "hhl75_minus_hsurf_max_abs_m": float(np.max(np.abs(hhl[-1] - hsurf))),
        "p_strictly_increasing": int(np.all(np.diff(pressure, axis=0) > 0, axis=0).sum()),
        "p_positive": int(np.all(pressure > 0, axis=0).sum()),
        "p74_below_ps": int((pressure[-1] < ps).sum()),
        "min_layer_thickness_m": float(np.min(hhl[:-1] - hhl[1:])),
    }


def identity_arrays(columns, steps, loading=None):
    """Vectorised #242 identity residual (ln), packing bound (ln) and |residual| (Pa)."""
    pressure, temperature, qv, hhl = columns["P"], columns["T"], columns["QV"], columns["HHL"]
    tv = temperature * (1.0 + VTMPC1 * qv - (0.0 if loading is None else loading))
    thickness = hhl[:-1] - hhl[1:]
    factor = GRAV_M_S2 * thickness / (2.0 * RD_J_KG_K * tv)
    from_above = pressure[:-1] * np.exp(factor[:-1])     # interface k+1 from full level k (k = 1..73)
    from_below = pressure[1:] * np.exp(-factor[1:])      # interface k+1 from full level k+1
    residual = np.log(from_above) - np.log(from_below)
    absolute_pa = np.abs(from_above - from_below)
    del from_above, from_below
    d_tv = ((1.0 + VTMPC1 * qv) * steps["T"][:, None] / 2.0 + temperature * VTMPC1 * steps["QV"][:, None] / 2.0)
    d_dz = (steps["HHL"][:-1, None] + steps["HHL"][1:, None]) / 2.0
    ln_bound = steps["P"][:, None] / 2.0 / pressure + factor * d_tv / tv + factor * d_dz / thickness
    bound = ln_bound[:-1] + ln_bound[1:]
    return residual, bound, absolute_pa


def summarize_identity(residual, bound, absolute_pa, hsurf):
    within = np.abs(residual) <= bound
    result = {"samples": int(residual.size), "within_bound": int(within.sum()),
              "residual_pa_abs": stats(absolute_pa.ravel()),
              "excess_positive": int(((~within) & (residual > 0)).sum()),
              "excess_negative": int(((~within) & (residual < 0)).sum()), "bands": {}, "terrain": {}}
    for name, first, last in HEIGHT_BANDS:
        rows = slice(first - 2, last - 1)  # half level h -> residual row h-2
        result["bands"][name] = {"samples": int(within[rows].size), "within_bound": int(within[rows].sum()),
                                 "max_abs_residual_pa": float(np.max(absolute_pa[rows]))}
    for name, low, high in TERRAIN_CLASSES:
        mask = (hsurf >= low) & (hsurf < high)
        result["terrain"][name] = {"columns": int(mask.sum()), "samples": int(within[:, mask].size),
                                   "within_bound": int(within[:, mask].sum()),
                                   "max_abs_residual_pa": float(np.max(absolute_pa[:, mask])) if mask.any() else None}
    return result


def packing_steps(ctx, step):
    steps = {}
    for field, count, field_step in (("P", FULL_LEVELS, step), ("T", FULL_LEVELS, step),
                                     ("QV", FULL_LEVELS, step), ("HHL", HALF_LEVELS, 0)):
        values = []
        for level in range(1, count + 1):
            relative = ctx.sample_paths[(field, level, field_step)]
            row = ctx.store.rows[(replay.SAMPLE_DATASET, relative)]
            rep = row["parsed"]["representation"]
            values.append(0.0 if rep["bits_per_value"] == 0 else flux233.quantum(rep))
        steps[field] = np.array(values)
    return steps


def section_vertical_and_pressure(ctx):
    full = list(range(1, FULL_LEVELS + 1))
    half = list(range(1, HALF_LEVELS + 1))
    request = [("P", full, MODEL_STEP), ("T", full, MODEL_STEP), ("QV", full, MODEL_STEP),
               ("QC", full, MODEL_STEP), ("QI", full, MODEL_STEP), ("HHL", half, 0)]
    result = {}
    native = read_columns(ctx, "native", request)
    ps_native = ctx.native("PS", None, MODEL_STEP)[0].copy()
    hsurf_native = ctx.native("HSURF", None, 0)[0].copy()
    ctx.drop()
    steps = packing_steps(ctx, MODEL_STEP)
    index = ctx.nn_index
    result["packing_steps"] = {key: stats(value) for key, value in steps.items()}
    result["native"] = {"vertical": vertical_checks(native, ps_native, hsurf_native)}
    # NN columns are the selected native columns: every NN output was verified
    # bitwise against native[source] per message, so selection is exact.
    selected = {"HHL": native["HHL"][:, index], "P": native["P"][:, index]}
    result["nn"] = {"vertical": vertical_checks(selected, ps_native[index], hsurf_native[index])}
    del selected
    residual, bound, absolute_pa = identity_arrays(native, steps)
    result["native"]["identity_242"] = summarize_identity(residual, bound, absolute_pa, hsurf_native)
    result["nn"]["identity_242"] = summarize_identity(residual[:, index], bound[:, index], absolute_pa[:, index],
                                                      hsurf_native[index])
    del residual, bound, absolute_pa
    residual, bound, absolute_pa = identity_arrays(native, steps, loading=native["QC"] + native["QI"])
    result["native"]["identity_242_with_qc_qi_loading"] = summarize_identity(residual, bound, absolute_pa, hsurf_native)
    del residual, bound, absolute_pa, native
    con = read_columns(ctx, "con", request)
    ps_con = ctx.output("con", "PS", None, MODEL_STEP)[0]
    hsurf_con = ctx.output("con", "HSURF", None, 0)[0]
    result["con"] = {"vertical": vertical_checks(con, ps_con, hsurf_con)}
    residual, bound, absolute_pa = identity_arrays(con, steps)
    result["con"]["identity_242"] = summarize_identity(residual, bound, absolute_pa, hsurf_con)
    del residual, bound, absolute_pa, con
    return result


def section_precipitation(ctx, tmpdir):
    result = {"closure": {}, "monotone": {}, "commutation": {}}
    previous = None
    for step in FLUX_STEPS:
        parts, bound = [], 0.0
        for field in PRECIP_COMPONENTS + ("TOT_PREC",):
            values, parsed = ctx.native(field, None, step)
            parts.append(values.copy())
            bound += quantum(parsed)
        residual = parts[4] - (parts[0] + parts[1] + parts[2] + parts[3])
        con_parts = [ctx.output("con", field, None, step)[0] for field in PRECIP_COMPONENTS + ("TOT_PREC",)]
        con_residual = con_parts[4] - (con_parts[0] + con_parts[1] + con_parts[2] + con_parts[3])
        refin = ctx.grid.refin
        violating = np.abs(residual) > bound
        result["closure"][str(step)] = {
            "bound_kg_m2": bound,
            "native_violations_by_refin_c_ctrl": histogram(refin[violating]),
            "native_violations": int((np.abs(residual) > bound).sum()),
            "nn_violations": int((np.abs(residual[ctx.nn_index]) > bound).sum()),
            "con_violations": int((np.abs(con_residual) > bound).sum()),
            "con_max_abs_residual": float(np.max(np.abs(con_residual))),
            "native_max_abs_residual": float(np.max(np.abs(residual))),
        }
        keys = [ctx.native(field, None, step)[1]["representation"] for field in PRECIP_COMPONENTS + ("TOT_PREC",)]
        if previous is not None:
            entry = {}
            for index, field in enumerate(PRECIP_COMPONENTS + ("TOT_PREC",)):
                before, after = previous[0][index], parts[index]
                decrease = after < before
                old_rep, new_rep = previous[1][index], keys[index]
                same_keys = all(old_rep[key] == new_rep[key] for key in ("reference_value", "binary_scale_factor", "decimal_scale_factor"))
                limit = flux233.quantum(old_rep) + flux233.quantum(new_rep)
                outside = decrease & (same_keys | ((before - after) >= limit))
                entry[field] = {"decreasing_cells": int(decrease.sum()), "keys_differ": not same_keys,
                                "max_decrease": float((before - after)[decrease].max()) if decrease.any() else 0.0,
                                "q_prev_plus_q_cur": limit, "outside_232_bounded_decrease": int(outside.sum()),
                                "nn_decreasing_target_points": int(decrease[ctx.nn_index].sum())}
            result["monotone"][f"{step - 1}-{step}"] = entry
        previous = (parts, keys)
        ctx.drop()
    # Commutation of the interval difference (#235 amount A(e) - A(s)).
    for field in PRECIP_COMPONENTS + ("TOT_PREC",):
        start, end = ctx.sample_paths[(field, None, 5)], ctx.sample_paths[(field, None, 6)]
        source = ctx.data_root / replay.SAMPLE_DATASET
        entry = {}
        for method in ("nn", "con"):
            remapped_first = ctx.output(method, field, None, 6)[0] - ctx.output(method, field, None, 5)[0]
            other, _ = cdo_remap_expression(ctx, method, ["-sub"], ["@", str(source / end), "@", str(source / start)], tmpdir)
            difference = np.abs(remapped_first - other)
            entry[method] = {"bitwise_equal": bool(np.array_equal(remapped_first.view(np.uint64), other.view(np.uint64))),
                             "max_abs_difference": float(difference.max())}
            if method == "nn":
                native_e, _ = ctx.native(field, None, 6)
                native_s, _ = ctx.native(field, None, 5)
                entry["nn"]["equals_selected_native_difference"] = bool(np.array_equal(
                    remapped_first, (native_e - native_s)[ctx.nn_index]))
                ctx.drop()
        result["commutation"][field] = entry
    return result


def section_fluxes(ctx, tmpdir):
    result = {"commutation": {}, "dapoly_nn_bitwise": {}, "asob_clip": {}, "sign_ranges": {}}
    cycle = datetime.datetime(2026, 12, 16, tzinfo=datetime.timezone.utc)
    lat_n, lon_n = np.degrees(ctx.grid.clat), np.degrees(ctx.grid.clon)
    for field in FLUXES:
        averages = {step: ctx.native(field, None, step) for step in FLUX_STEPS}
        means = {step: flux233.interval_mean(step - 1, averages[step - 1][0], step, averages[step][0])
                 for step in FLUX_STEPS[1:]}
        bounds = {step: flux233.quantization_bound(step - 1, error_bound(averages[step - 1][1]),
                                                   step, error_bound(averages[step][1])) for step in FLUX_STEPS[1:]}
        nn_avg = {step: ctx.output("nn", field, None, step)[0] for step in FLUX_STEPS}
        con_avg = {step: ctx.output("con", field, None, step)[0] for step in FLUX_STEPS}
        nn_means = {step: flux233.interval_mean(step - 1, nn_avg[step - 1], step, nn_avg[step]) for step in FLUX_STEPS[1:]}
        con_means = {step: flux233.interval_mean(step - 1, con_avg[step - 1], step, con_avg[step]) for step in FLUX_STEPS[1:]}
        # De-averaging commutation with CDO performing the native-grid arithmetic first.
        source = ctx.data_root / replay.SAMPLE_DATASET
        start, end = ctx.sample_paths[(field, None, 5)], ctx.sample_paths[(field, None, 6)]
        entry = {}
        for method, remapped in (("nn", nn_means), ("con", con_means)):
            other, _ = cdo_remap_expression(ctx, method, ["-sub", "-mulc,6"], ["@", str(source / end), "-mulc,5", "@", str(source / start)], tmpdir)
            mine = 6.0 * (con_avg[6] if method == "con" else nn_avg[6]) - 5.0 * (con_avg[5] if method == "con" else nn_avg[5])
            entry[method] = {"bitwise_equal": bool(np.array_equal(mine.view(np.uint64), other.view(np.uint64))),
                             "max_abs_difference": float(np.max(np.abs(mine - other)))}
        result["commutation"][field] = entry
        # dapoly at 5, 6, 7 h: NN selection commutes with any pointwise operation.
        dapoly_rows = {}
        for centre in (5, 6, 7):
            stencil = [centre - 1, centre, centre + 1, centre + 2]
            native_point = sum(w * means[s] for w, s in zip(DAPOLY_WEIGHTS, stencil))
            nn_point = sum(w * nn_means[s] for w, s in zip(DAPOLY_WEIGHTS, stencil))
            con_point = sum(w * con_means[s] for w, s in zip(DAPOLY_WEIGHTS, stencil))
            dapoly_rows[str(centre)] = {
                "nn_bitwise_selected_native": bool(np.array_equal(nn_point.view(np.uint64), native_point[ctx.nn_index].view(np.uint64))),
                "con_range": [float(con_point.min()), float(con_point.max())],
                "native_range": [float(native_point.min()), float(native_point.max())]}
            if field == "ASOB_S":
                clipped_then = np.maximum(native_point, 0.0)[ctx.nn_index]
                then_clipped = np.maximum(nn_point, 0.0)
                result["asob_clip"][str(centre)] = {
                    "nn_clip_commutes_bitwise": bool(np.array_equal(clipped_then, then_clipped)),
                    "con_points_below_zero": int((con_point < 0).sum()),
                    "native_points_below_zero": int((native_point < 0).sum())}
        result["dapoly_nn_bitwise"][field] = dapoly_rows
        sign = {}
        for step in FLUX_STEPS[1:]:
            night = flux233.night_mask(lat_n, lon_n, cycle, step - 1, step) if field == "ASOB_S" else None
            row = {"bound": bounds[step], "native_range": [float(means[step].min()), float(means[step].max())],
                   "con_range": [float(con_means[step].min()), float(con_means[step].max())]}
            if field == "ASOB_S":
                row["native_below_minus_bound"] = int(flux233.below(means[step], bounds[step]).sum())
                row["native_violations_by_refin_c_ctrl"] = histogram(ctx.grid.refin[
                    flux233.below(means[step], bounds[step]) | (night & flux233.beyond(means[step], bounds[step]))])
                row["native_night_beyond_bound"] = int((night & flux233.beyond(means[step], bounds[step])).sum())
                row["nn_below_minus_bound"] = int(flux233.below(nn_means[step], bounds[step]).sum())
                row["con_below_minus_bound"] = int(flux233.below(con_means[step], bounds[step]).sum())
            sign[f"{step - 1}-{step}"] = row
        result["sign_ranges"][field] = sign
        ctx.drop()
    return result


def section_east_columns(ctx):
    """#233/#244 eastern-column box on the new path (NN, 2026-12-15 00 UTC and 2026-12-16 00 UTC)."""
    lon_t, lat_t = target_points_flat()
    box = ((lon_t >= EAST_BOX["lon_min"]) & (lon_t <= EAST_BOX["lon_max"])
           & (lat_t >= EAST_BOX["lat_min"]) & (lat_t <= EAST_BOX["lat_max"]))
    cells = ctx.nn_index[box]
    result = {"target_points": int(box.sum()), "distinct_native_cells": int(np.unique(cells).size),
              "native_cell_lon_range": [float(np.degrees(ctx.grid.clon[cells]).min()), float(np.degrees(ctx.grid.clon[cells]).max())],
              "cycles": {}}
    flux_manifest = json.loads((ctx.data_root / replay.FLUX_244_DATASET / "retrieval-manifest.json").read_text(encoding="utf-8"))
    steps_244 = sorted(int(item["path"].split("/")[-1][2:5]) for item in flux_manifest["files"]
                       if item["path"].startswith(f"{replay.FLUX_244_CYCLE}/ASOB_S/"))
    for cycle_name, steps, dataset in ((replay.FLUX_244_CYCLE, steps_244, replay.FLUX_244_DATASET),
                                       (replay.SAMPLE_CYCLE, list(FLUX_STEPS), replay.SAMPLE_DATASET)):
        moment = datetime.datetime.strptime(cycle_name, "%Y%m%d%H").replace(tzinfo=datetime.timezone.utc)
        violations, nonzero, intervals, max_ratio = 0, 0, 0, 0.0
        for start, end in zip(steps, steps[1:]):
            if dataset == replay.SAMPLE_DATASET:
                a_start, p_start = ctx.native("ASOB_S", None, start)
                a_end, p_end = ctx.native("ASOB_S", None, end)
                nn_start = ctx.output("nn", "ASOB_S", None, start)[0]
                nn_end = ctx.output("nn", "ASOB_S", None, end)[0]
            else:
                rel_s, rel_e = f"{cycle_name}/ASOB_S/PT{start:03d}H00M.grib2", f"{cycle_name}/ASOB_S/PT{end:03d}H00M.grib2"
                a_start, p_start = ctx.native("ASOB_S", None, start, dataset, rel_s)
                a_end, p_end = ctx.native("ASOB_S", None, end, dataset, rel_e)
                nn_start = ctx.output("nn", "ASOB_S", None, start, cycle_name)[0]
                nn_end = ctx.output("nn", "ASOB_S", None, end, cycle_name)[0]
            if not (np.array_equal(nn_start, a_start[ctx.nn_index]) and np.array_equal(nn_end, a_end[ctx.nn_index])):
                raise replay.ReplayError(f"{cycle_name} ASOB_S NN output differs from native")
            mean = flux233.interval_mean(start, nn_start[box], end, nn_end[box])
            bound = flux233.quantization_bound(start, error_bound(p_start), end, error_bound(p_end))
            night = flux233.night_mask(lat_t[box], lon_t[box], moment, start, end)
            violations += int((flux233.below(mean, bound) | (night & flux233.beyond(mean, bound))).sum())
            nonzero += int((mean != 0).sum())
            max_ratio = max(max_ratio, float(np.max(np.abs(mean)) / bound) if bound > 0 else 0.0)
            intervals += 1
            ctx.drop()
        result["cycles"][cycle_name] = {"intervals": intervals, "rule5_violations": violations,
                                        "nonzero_interval_means": nonzero, "max_abs_mean_over_bound": max_ratio}
    return result


def section_land(ctx):
    result = {}
    for field in ("FR_LAND", "SOILTYP", "FR_LAKE", "DEPTH_LK", "PLCOV", "LAI", "ROOTDP", "Z0", "HSURF"):
        step = MODEL_STEP if field == "Z0" else 0
        native, _ = ctx.native(field, None, step)
        entry = {"native_range": [float(native.min()), float(native.max())],
                 "native_distinct_values": int(np.unique(native).size) if field == "SOILTYP" else None}
        if field == "SOILTYP":
            entry["native_categories"] = sorted(float(v) for v in np.unique(native))
        if ("con", replay.SAMPLE_CYCLE, field, None, step) in ctx.outputs:
            con, _, _, _ = ctx.output("con", field, None, step)
            entry["con_range"] = [float(con.min()), float(con.max())]
            if field == "SOILTYP":
                entry["con_values_not_native_categories"] = int((~np.isin(con, np.unique(native))).sum())
        nn, _, _, _ = ctx.output("nn", field, None, step)
        if field == "SOILTYP":
            entry["nn_values_not_native_categories"] = int((~np.isin(nn, np.unique(native))).sum())
        result[field] = entry
        ctx.drop()
    return result


def section_grib_output(ctx):
    rows = {}
    for field, level, step in replay.GRIB_OUTPUT_FIELDS:
        item = ctx.outputs[("dwd_grb2", replay.SAMPLE_CYCLE, field, level, step)]
        path = ctx.run_a / item["path"]
        with open(path, "rb") as handle:
            gid = eccodes.codes_grib_new_from_file(handle)
            try:
                values = np.array(eccodes.codes_get_double_array(gid, "values"), dtype=np.float64)
                keys = {key: eccodes.codes_get_string(gid, key) for key in ("packingType", "bitsPerValue", "gridType")}
                keys["binaryScaleFactor"] = eccodes.codes_get_long(gid, "binaryScaleFactor")
            finally:
                eccodes.codes_release(gid)
        reference = ctx.output("nn", field, level, step)[0]
        native, parsed = ctx.native(field, level, step)
        rows[f"{field}:{level}:{step}"] = {
            **keys, "max_abs_difference_vs_f64_nn": float(np.max(np.abs(values - reference))),
            "values_differing": int((values != reference).sum()), "native_quantum": quantum(parsed),
            "decoder": "ecCodes only (diagnostic, not an admitted output form)"}
        ctx.drop()
    return rows


def section_schedule(listings_path, rows):
    listings = json.loads(Path(listings_path).read_text(encoding="utf-8"))
    families = defaultdict(set)
    for record in listings["listings"]:
        for cycle in record["cycles"]:
            hour = cycle["cycle"][11:13]
            steps = cycle["steps_h"]
            changes = [a for a, b in zip(steps, steps[1:]) if b - a != steps[1] - steps[0]] if len(steps) > 1 else []
            families[(record["field"], record["level"])].add((hour, len(steps), steps[0], steps[-1],
                                                              tuple(sorted({b - a for a, b in zip(steps, steps[1:])})),
                                                              changes[0] if changes else None))
    fetched = sorted({(row["field"], row["step"], valid_minutes(row["identity"])) for row in rows})
    return {"listings_sha256_lf": replay.sha256_lf(listings_path),
            "families": {f"{field}:{level}": [list(item) for item in sorted(value)] for (field, level), value in families.items()},
            "fetched_valid_minutes_equal_hours_times_60": all(minutes == 60 * step for _, step, minutes in fetched)}


def main(args):
    ctx = Context(args)
    with tempfile.TemporaryDirectory() as tmpdir:
        rows, problems = section_messages(ctx)
        evidence = {
            "schema": replay.EVIDENCE_SCHEMA, "version": 1, "issue": 302,
            "policies": POLICIES,
            "tool": {"cdo_version_first_line": ctx.manifest_a["cdo_version"].splitlines()[0],
                     "image_id": ctx.manifest_a["image_id"],
                     "ecCodes": eccodes.codes_get_api_version(), "netCDF4": netCDF4.__version__,
                     "netcdf_c": netCDF4.__netcdf4libversion__, "numpy": np.__version__,
                     "scipy": scipy.__version__},
            "inputs": ctx.manifest_a["inputs"],
            "run_manifest_sha256": replay.sha256_file(ctx.run_a / "run-manifest.json"),
            "grid": section_grid(ctx),
            "target": section_target(ctx),
            "weights_coverage": section_weights_and_coverage(ctx),
            "repeat": section_repeat(ctx),
            "metadata": section_metadata(rows),
            "wind": section_wind(ctx),
            "vertical_pressure": section_vertical_and_pressure(ctx),
            "precipitation": section_precipitation(ctx, tmpdir),
            "fluxes": section_fluxes(ctx, tmpdir),
            "east_columns": section_east_columns(ctx),
            "boundary_zone": section_boundary_zone(ctx),
            "legacy_grid_hypothesis": section_legacy_grid_hypothesis(ctx),
            "land": section_land(ctx),
            "grib_output": section_grib_output(ctx),
            "schedule": section_schedule(args.listings, rows),
            "messages": [{key: value for key, value in row.items() if key != "nn_variable"} for row in rows],
            "problems": problems,
        }
    replay.write_json_rows(args.out, clean(evidence), "messages")
    print(f"evaluate: {len(rows)} messages, {len(problems)} problems -> {args.out}")
    return 0 if not problems else 1
