#!/opt/conda/bin/python3
"""Decode the particle files of the original into one ``.npz`` for each run (#466).

Runs inside the decoder image: ``decode_particles.py <run dir> <output dir> <mode>...``. The
original adds ``_init`` to the name of its first particle file, which holds every output time.
"""
from pathlib import Path
import sys

import netCDF4
import numpy as np

run, output = Path(sys.argv[1]), Path(sys.argv[2])
for mode in sys.argv[3:]:
    (path,) = (run / mode / "output").glob("partoutput_*.nc")
    with netCDF4.Dataset(path) as data:
        data.set_auto_mask(False)
        print(mode, {name: (var.dimensions, var.dtype.str) for name, var in data.variables.items()})
        np.savez(output / f"{mode}.npz", **{name: var[:] for name, var in data.variables.items()})
