#!/usr/bin/env python3
"""Size of the density term in the Gaussian drift for real ERA5 columns (#625 D).

``measure`` reads the 275 columns of ``calcpar-real-667-v1`` (needs ecCodes and FLEXPART_DATA_ROOT). u*,
w*, 1/L and h are the stored original words. Density, gradient and one step of 300 s follow the replay
of the documented rules, with and without the gradient, from rest and without random numbers.
``check`` repeats the summary from the stored columns, offline.

It measures a change of input for single steps. It is no model run, no ensemble and no device result.
"""

import argparse
import json
import math
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import calcpar_real as real  # noqa: E402
import density_drift as drift  # noqa: E402
import density_gradient as density  # noqa: E402
from convective_pbl import Single, load, require, sha256  # noqa: E402

DOCUMENT = drift.FIXTURE / "era5-effect.json"
ZETAS = (0.1, 0.3, 0.5, 0.7, 0.9)
COLUMNS = ("quotient_per_m", "change_of_w_over_sigw", "change_of_height_m")
STEP_S = 300.0


def column_state(fields, levels, x, y):
    """Heights and densities of the model levels: verttransform_mod.f90:2019-2039, heights in binary64."""
    pressure, t2m, d2m, _, _, _, t, q, _, _ = real.column(fields, len(levels[0]) - 1, x, y)
    p = [float(pressure)] + [a + b * float(pressure) for a, b in zip(levels[0][1:], levels[1][1:])]
    rho = [density.surface_density(float(pressure), float(t2m), float(d2m))]
    virtual, heights = [p[0] / (density.R_AIR * rho[0])], [0.0]
    for k in range(1, len(t)):
        virtual.append(float(t[k]) * (1 + 0.608 * float(q[k])))
        rho.append(p[k] / (density.R_AIR * virtual[k]))
        a, b = virtual[k], virtual[k - 1]
        mean = (a - b) / math.log(a / b) if abs(a - b) > 0.2 else a
        heights.append(heights[-1] + density.R_AIR / 9.81 * math.log(p[k - 1] / p[k]) * mean)
    return heights, rho


def reference_heights(fields, levels):
    """Common heights of the run: the first column in scan order above 100000 Pa."""
    pressure = fields["sp", 0]
    ny, nx = pressure.shape
    x, y = next((x, y) for y in range(ny) for x in range(nx) if pressure[y][x] > 100000.0)
    return column_state(fields, levels, x, y)[0]


def pair(heights, rho, slope, z):
    k = next(k for k in range(1, len(heights)) if heights[k] > z)
    weight = (z - heights[k - 1]) / (heights[k] - heights[k - 1])
    return [value[k - 1] * (1 - weight) + value[k] * weight for value in (rho, slope)]


def regime(h, inverse):
    return "neutral" if h * abs(inverse) < 1 else "unstable" if inverse < 0 else "stable"


def measure():
    registration = load(real.FIXTURE / "registration.json")
    manifest = load(drift.ROOT / registration["dataset"]["manifest"])
    folder = Path(os.environ["FLEXPART_DATA_ROOT"]) / registration["dataset"]["path"]
    words, rows, common = iter(real.original_words(real.FIXTURE / "output.txt")), {}, None
    for analysis in manifest["analyses"]:
        path = folder / analysis["file"]
        require(sha256(path) == analysis["sha256"], f"{path} is not the declared file")
        fields, levels, _ = real.read_analysis(path)
        common = common or reference_heights(fields, levels)
        for y in registration["sample"]["y"]:
            for x in registration["sample"]["x"]:
                ustar, inverse, wstar, h = map(float, next(words))
                heights, native = column_state(fields, levels, x, y)
                rho = density.on_common_heights(common, heights, native)
                slope = density.gradient(common, rho)
                length = 1.0 / inverse if inverse != 0 else 99999.0
                state = tuple(map(Single, (ustar, wstar, length, h)))
                row = {"regime": regime(h, inverse), "h_m": h,
                       "density_h_over_01h": pair(common, rho, slope, h)[0] / pair(common, rho, slope, 0.1 * h)[0]}
                values = []
                for zeta in ZETAS:
                    local = pair(common, rho, slope, zeta * h)
                    quotient = local[1] / local[0]
                    run = lambda q, z=zeta * h, state=state: drift.step(  # noqa: E731
                        state, Single(z), Single(0.0), 1, [Single(0.0)] * drift.IFINE, Single(STEP_S), Single(q))
                    (z1, w1, _, _), (z0, w0, _, _) = run(quotient), run(0.0)
                    values.append([float(f"{v:.4g}") for v in (quotient, float(w0) - float(w1), float(z0) - float(z1))])
                row = {key: float(f"{v:.5g}") if isinstance(v, float) else v for key, v in row.items()}
                rows[f"{path.parent.name} {x} {y}"] = row | {"at_zeta": values}
    require(next(words, None) is None, "more original columns than the sample")
    return rows


def spread(values):
    values = sorted(values)
    at = lambda share: values[round(share * (len(values) - 1))]  # noqa: E731
    return {"p05": at(0.05), "median": at(0.5), "p95": at(0.95), "smallest": values[0], "largest": values[-1]}


def summary(rows):
    result = {}
    for name in ("neutral", "stable", "unstable"):
        chosen = [row for row in rows.values() if row["regime"] == name]
        result[name] = {"columns": len(chosen), "h_m": spread([row["h_m"] for row in chosen]),
                        "density_h_over_01h": spread([row["density_h_over_01h"] for row in chosen])}
        for index, key in enumerate(COLUMNS):
            result[name][key] = spread([value[index] for row in chosen for value in row["at_zeta"]])
    return result


def document(rows):
    registration = load(real.FIXTURE / "registration.json")
    head = {"schema": "flexpart-gpu.density-drift-effect.v1",
            "verdict": "Change of one step of 300 s with IFINE 4 if the density gradient is zero, as in the candidate today. Replay of "
                       "the documented rules on real columns. No model run, no ensemble, no device result.",
            "dataset": registration["dataset"], "zeta": ZETAS, "at_zeta": COLUMNS,
            "sign": "Changes are the value with a zero gradient minus the value with the real one.",
            "boundary_layer_sha256": sha256(real.FIXTURE / "output.txt"), "summary": summary(rows)}
    lines = ",\n".join(f"  {json.dumps(name)}: {json.dumps(row)}" for name, row in rows.items())
    return (json.dumps(head, indent=1).removesuffix("\n}") + ',\n "columns": {\n' + lines + "\n }\n}\n").encode()


def check():
    stored = load(DOCUMENT)
    require(len(stored["columns"]) == 275, "the sample has 275 columns")
    require(DOCUMENT.read_bytes() == document(stored["columns"]), "era5-effect.json is stale")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("measure", "check"))
    if parser.parse_args().action == "measure":
        DOCUMENT.write_bytes(document(measure()))
    check()
    print(json.dumps(load(DOCUMENT)["summary"], indent=1))


if __name__ == "__main__":
    main()
