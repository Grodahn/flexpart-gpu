#!/usr/bin/env python3
"""Download ERA5 data for ETEX-1 from Google ARCO-ERA5 (no CDS account needed).

Uses the Analysis-Ready, Cloud Optimized (ARCO) ERA5 dataset hosted on
Google Cloud Storage. This is freely accessible without authentication.

Downloads only the variables needed for FLEXPART: 3D wind/T/q on pressure
levels + surface fields, for Oct 23-26, 1994 over Europe.

Prerequisites:
    uv pip install xarray gcsfs zarr numpy

Usage:
    python3 scripts/etex/download_era5_gcs.py --output-dir target/etex/era5_raw
"""

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time as time_mod

import numpy as np


ARCO_ERA5_BUCKET = "gs://gcp-public-data-arco-era5/ar/full_37-1h-0p25deg-chunk-1.zarr-v3"

LON_RANGE = slice(-15, 35)
LAT_RANGE = slice(65, 35)
TIME_START = "1994-10-23T00:00"
TIME_END = "1994-10-26T23:00"
GRID_STEP_DEGREES = 0.25

PRESSURE_LEVELS = [1000, 925, 850, 700, 600, 500, 400, 300, 250, 200, 150, 100, 70, 50]

VARS_3D = [
    "u_component_of_wind",
    "v_component_of_wind",
    "vertical_velocity",
    "temperature",
    "specific_humidity",
]

VARS_SFC = [
    "surface_pressure",
    "10m_u_component_of_wind",
    "10m_v_component_of_wind",
    "2m_temperature",
    "2m_dewpoint_temperature",
    "boundary_layer_height",
    "surface_sensible_heat_flux",
    "surface_net_solar_radiation",
    "mean_eastward_turbulent_surface_stress",
    "mean_northward_turbulent_surface_stress",
    "convective_precipitation",
    "large_scale_precipitation",
    "forecast_surface_roughness",
    "geopotential_at_surface",
    "land_sea_mask",
]
# The existing downloader skips invariant source fields without a time axis.
# The Fortran preparer accepts their absence; the GPU preparer does not use them.
OPTIONAL_STATIC_FIELDS = {"geopotential_at_surface", "land_sea_mask"}


def open_arco_era5():
    import gcsfs
    import xarray as xr

    fs = gcsfs.GCSFileSystem(token="anon")
    store = gcsfs.GCSMap(ARCO_ERA5_BUCKET, gcs=fs)
    return xr.open_zarr(store, consolidated=True)


def select_longitudes(dataset, west: float, east: float):
    """Return increasing signed longitudes even when ARCO uses 0..360."""
    if west < 0 <= east and float(dataset.longitude.min()) >= 0:
        import xarray as xr

        negative = dataset.sel(longitude=slice(360 + west, None))
        negative = negative.assign_coords(longitude=negative.longitude - 360)
        positive = dataset.sel(longitude=slice(0, east))
        return xr.concat([negative, positive], dim="longitude")
    return dataset.sel(longitude=slice(west, east))


def download_variable(ds, var_name: str, output_dir: str, is_3d: bool,
                      time_start: str, time_end: str,
                      lat_range: slice, lon_range: slice) -> dict:
    """Download a single variable and save as .npy."""
    if var_name not in ds:
        return None

    var = ds[var_name]
    t0 = time_mod.time()

    out_path = os.path.join(output_dir, f"{var_name}.npy")
    if os.path.isfile(out_path):
        cached = np.load(out_path, mmap_mode="r")
        print(f"  {var_name:45s} {str(cached.shape):25s} cached")
        return {"name": var_name, "dims": list(var.dims),
                "shape": list(cached.shape), "dtype": str(cached.dtype),
                "file": f"{var_name}.npy", "size_mb": round(cached.nbytes / 1e6, 1)}

    try:
        if is_3d and "level" in var.dims:
            subset = var.sel(
                time=slice(time_start, time_end),
                level=PRESSURE_LEVELS,
                latitude=lat_range,
            )
        else:
            subset = var.sel(
                time=slice(time_start, time_end),
                latitude=lat_range,
            )
    except Exception as e:
        print(f"  [SKIP] {var_name}: {e}")
        return None

    if lon_range.start < 0 and float(subset.longitude.min()) >= 0:
        west = subset.sel(longitude=slice(360 + lon_range.start, None))
        east = subset.sel(longitude=slice(0, lon_range.stop))
        shape = subset.shape[:-1] + (west.shape[-1] + east.shape[-1],)
        print(f"  {var_name:45s} {str(shape):25s}", end="", flush=True)
        data = np.concatenate([west.values, east.values], axis=-1)
    else:
        subset = subset.sel(longitude=lon_range)
        print(f"  {var_name:45s} {str(subset.shape):25s}", end="", flush=True)
        data = subset.values
    dt = time_mod.time() - t0
    size_mb = data.nbytes / 1e6

    np.save(out_path, data)
    print(f" {size_mb:6.1f} MB  ({dt:.1f}s)")

    return {
        "name": var_name,
        "dims": list(subset.dims),
        "shape": list(data.shape),
        "dtype": str(data.dtype),
        "file": f"{var_name}.npy",
        "size_mb": round(size_mb, 1),
    }


def request_identity(args):
    return {
        "source": ARCO_ERA5_BUCKET,
        "time_start": args.time_start,
        "time_end": args.time_end,
        "requested_domain": {
            "lat_north": args.lat_north, "lat_south": args.lat_south,
            "lon_west": args.lon_west, "lon_east": args.lon_east,
        },
        "pressure_levels_hpa": PRESSURE_LEVELS,
    }


def load_shared_array(directory, name):
    path = directory / name
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{name} must be a regular file")
    try:
        # A read-only mapping checks the payload length without reading each field.
        array = np.load(path, mmap_mode="r", allow_pickle=False)
        if not isinstance(array, np.memmap):
            raise ValueError("expected an NPY array")
        if path.stat().st_size != array.offset + array.nbytes:
            raise ValueError("file length differs from its NPY header")
        return array
    except (OSError, ValueError, EOFError) as error:
        raise ValueError(f"{name}: {error}") from error


def validate_shared(directory, args):
    metadata_path = directory / "metadata.json"
    if directory.is_symlink() or metadata_path.is_symlink() or not metadata_path.is_file():
        raise ValueError("expected a dataset directory with a regular metadata.json")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if not isinstance(metadata, dict):
        raise ValueError("metadata.json must be an object")
    for key, expected in request_identity(args).items():
        if metadata.get(key) != expected:
            raise ValueError(f"request mismatch in metadata.json: {key}")

    hour = np.timedelta64(1, "h")
    times = np.arange(np.datetime64(args.time_start), np.datetime64(args.time_end) + hour, hour)
    step = GRID_STEP_DEGREES
    lats = np.arange(args.lat_north, args.lat_south - step, -step)
    lons = np.arange(args.lon_west, args.lon_east + step, step)
    actual_times = load_shared_array(directory, "times.npy")
    if actual_times.dtype.kind != "U" or not np.array_equal(
        actual_times.astype("datetime64[ns]"), times
    ):
        raise ValueError("times.npy differs from the requested hourly timestamps")
    for filename, axis in (("latitudes.npy", lats), ("longitudes.npy", lons)):
        array = load_shared_array(directory, filename)
        if array.dtype.kind != "f" or not np.array_equal(array, axis):
            raise ValueError(f"{filename} differs from the requested grid")

    grid_metadata = {
        "n_timesteps": len(times), "n_lat": len(lats), "n_lon": len(lons),
        "latitudes_range": [lats[-1], lats[0]], "longitudes_range": [lons[0], lons[-1]],
        "timesteps": actual_times[:4].tolist() + ["..."],
    }
    for key, expected in grid_metadata.items():
        if metadata.get(key) != expected:
            raise ValueError(f"array coordinates differ from metadata.json: {key}")

    entries = metadata.get("variables")
    if not isinstance(entries, list) or not all(
        isinstance(entry, dict) and isinstance(entry.get("name"), str) for entry in entries
    ):
        raise ValueError("metadata.json has an invalid variables list")
    fields = {entry["name"]: entry for entry in entries}
    requested = set(VARS_3D + VARS_SFC)
    if (len(fields) != len(entries)
            or not requested - OPTIONAL_STATIC_FIELDS <= fields.keys() <= requested):
        raise ValueError("metadata.json variable inventory differs from the requested fields")
    for name in OPTIONAL_STATIC_FIELDS - fields.keys():
        if os.path.lexists(directory / f"{name}.npy"):
            raise ValueError(f"{name}.npy is present but missing from metadata.json")
    for name, entry in fields.items():
        filename = f"{name}.npy"
        dimensions = ["time", "latitude", "longitude"]
        shape = [len(times), len(lats), len(lons)]
        if name in VARS_3D:
            dimensions.insert(1, "level")
            shape.insert(1, len(PRESSURE_LEVELS))
        array = load_shared_array(directory, filename)
        if (entry.get("file") != filename or entry.get("dims") != dimensions
                or entry.get("shape") != shape or list(array.shape) != shape
                or entry.get("dtype") != str(array.dtype) or array.dtype.kind != "f"):
            raise ValueError(f"{filename}: array or metadata differs from the requested layout")


def use_shared(args):
    output = args.output_dir
    checkout = Path(__file__).resolve().parents[2]
    if not output.is_absolute() or output.resolve().is_relative_to(checkout):
        raise ValueError("shared ERA5 output must be absolute and outside the checkout")

    lock = output.with_name(f".{output.name}.lock")
    if os.path.lexists(output):
        validate_shared(output, args)
        print(f"Verified shared ERA5 dataset: {output}")
        return
    if args.check_shared:
        if os.path.lexists(lock):
            raise ValueError(f"acquisition in progress or interrupted: {lock}")
        raise ValueError("shared ERA5 dataset missing; run scripts/run-etex.sh download")

    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock.mkdir()
    except FileExistsError as error:
        raise ValueError(f"acquisition in progress or interrupted: {lock}") from error
    try:
        # Recheck under the lock in case another writer just published.
        if os.path.lexists(output):
            validate_shared(output, args)
            print(f"Verified shared ERA5 dataset: {output}")
            return
        with TemporaryDirectory(dir=lock) as temporary_directory:
            staging = Path(temporary_directory) / output.name
            download(args, staging)
            validate_shared(staging, args)
            if os.path.lexists(output):
                raise ValueError("destination appeared during acquisition; leaving it untouched")
            staging.rename(output)
        print(f"Published shared ERA5 dataset: {output}")
    finally:
        lock.rmdir()


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--output-dir", type=Path, default="target/etex/era5_raw")
    parser.add_argument("--time-start", default=TIME_START)
    parser.add_argument("--time-end", default=TIME_END)
    parser.add_argument("--lon-west", type=float, default=LON_RANGE.start)
    parser.add_argument("--lon-east", type=float, default=LON_RANGE.stop)
    parser.add_argument("--lat-north", type=float, default=LAT_RANGE.start)
    parser.add_argument("--lat-south", type=float, default=LAT_RANGE.stop)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--shared", action="store_true", help="reuse or publish a complete dataset")
    mode.add_argument("--check-shared", action="store_true", help="validate without writing")
    args = parser.parse_args()
    if args.shared or args.check_shared:
        try:
            use_shared(args)
        except (ImportError, OSError, ValueError) as error:
            parser.exit(1, f"Shared ERA5 dataset {args.output_dir}: {error}\n")
    else:
        download(args, args.output_dir)


def download(args, output_dir):
    lat_range = slice(args.lat_north, args.lat_south)
    lon_range = slice(args.lon_west, args.lon_east)

    output_dir.mkdir(parents=True, exist_ok=True)
    identity = request_identity(args)
    metadata_path = output_dir / "metadata.json"
    if any(name.endswith(".npy") for name in os.listdir(output_dir)):
        if not os.path.isfile(metadata_path):
            raise ValueError("cached ERA5 arrays lack metadata; use a fresh output directory")
        with open(metadata_path, encoding="utf-8") as source:
            previous = json.load(source)
        if any(previous.get(key) != value for key, value in identity.items()):
            raise ValueError("cached ERA5 request differs; use a fresh output directory")

    print("=" * 70)
    print("  ERA5 for ETEX-1 via Google ARCO-ERA5 (no CDS account)")
    print("=" * 70)
    print(f"  Period:  {args.time_start} to {args.time_end}")
    print(f"  Domain:  {lat_range.start}°N-{lat_range.stop}°N, "
          f"{lon_range.start}°E-{lon_range.stop}°E")
    print(f"  Levels:  {len(PRESSURE_LEVELS)} pressure levels")
    print(f"  3D vars: {len(VARS_3D)}")
    print(f"  Sfc vars: {len(VARS_SFC)}")
    print()

    print("Opening ARCO-ERA5 store...")
    ds = open_arco_era5()
    print(f"  {len(ds.data_vars)} variables available")

    time_ds = ds.sel(time=slice(args.time_start, args.time_end))
    n_times = len(time_ds.time)
    print(f"  {n_times} hourly timesteps selected")

    lat_sub = ds.sel(latitude=lat_range).latitude.values
    lon_sub = select_longitudes(ds.longitude, lon_range.start, lon_range.stop).longitude.values
    print(f"  Grid: {len(lat_sub)} lat x {len(lon_sub)} lon")

    metadata = {
        **identity,
        "n_timesteps": n_times,
        "timesteps": [str(t) for t in time_ds.time.values[:4]] + ["..."],
        "latitudes_range": [float(lat_sub[-1]), float(lat_sub[0])],
        "longitudes_range": [float(lon_sub[0]), float(lon_sub[-1])],
        "n_lat": len(lat_sub),
        "n_lon": len(lon_sub),
        "variables": [],
    }

    print("\nDownloading 3D fields (pressure levels):")
    for var in VARS_3D:
        info = download_variable(ds, var, output_dir, is_3d=True,
                                 time_start=args.time_start, time_end=args.time_end,
                                 lat_range=lat_range, lon_range=lon_range)
        if info:
            metadata["variables"].append(info)

    print("\nDownloading surface fields:")
    for var in VARS_SFC:
        info = download_variable(ds, var, output_dir, is_3d=False,
                                 time_start=args.time_start, time_end=args.time_end,
                                 lat_range=lat_range, lon_range=lon_range)
        if info:
            metadata["variables"].append(info)

    np.save(output_dir / "latitudes.npy", lat_sub)
    np.save(output_dir / "longitudes.npy", lon_sub)
    np.save(output_dir / "times.npy",
            np.array([str(t) for t in time_ds.time.values]))

    with metadata_path.open("w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)

    total_mb = sum(v.get("size_mb", 0) for v in metadata["variables"])
    print(f"\nDone: {len(metadata['variables'])} variables, {total_mb:.0f} MB total")
    print(f"Metadata: {metadata_path}")
    print(f"\nNext: python3 scripts/etex/prepare_flexpart_input_from_npy.py \\")
    print(f"        --era5-dir {output_dir} --output-dir target/etex/meteo")


if __name__ == "__main__":
    main()
