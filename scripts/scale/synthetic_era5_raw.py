"""Raw files of a declared ERA5 dataset with invented values, for the tests of #578.

The envelope of every message comes from genuine ERA5 messages in the repository, so the
original programs accept it. The values prove the workflow, never meteorology.
"""
from datetime import datetime
import json
import math
from pathlib import Path

import eccodes as ec
import numpy as np

import era5_dataset as contract

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "fixtures/etex/native-mini/era5-19941023-151821-ml.grib"
SURFACE = ROOT / "fixtures/meteorology/prepared-flex-extract-v1/1994102321.grib"
TRUNCATION = 639
LEVEL_VALUES = {77: (0.0, 2e-5), 130: (210.0, 60.0), 131: (5.0, 10.0), 132: (-3.0, 6.0), 133: (1e-6, 8e-3)}
SURFACE_VALUES = {129: (0.0, 9000.0), 165: (2.0, 3.0), 166: (-1.0, 2.0), 167: (275.0, 9.0), 168: (270.0, 7.0),
                  142: (0.0, 1e-3), 143: (0.0, 2e-3),
                  146: (-4e5, 7e5), 180: (-4e3, 9e3), 181: (-5e3, 8e3), 176: (0.0, 1.2e6)}


def first(path, parameter):
    with path.open("rb") as stream:
        while (handle := ec.codes_grib_new_from_file(stream)) is not None:
            if ec.codes_get(handle, "paramId") == parameter:
                return handle
            ec.codes_release(handle)
    raise ValueError(f"no parameter {parameter} in {path}")


class Writer:
    def __init__(self, dataset):
        self.dataset = dataset
        self.model, self.surface, self.rain = first(MODEL, 130), first(SURFACE, 165), first(SURFACE, 142)
        self.spectral = ec.codes_grib_new_from_samples("sh_ml_grib2")
        self.pv = ec.codes_get_array(self.model, "pv")

    def pattern(self, parameter, level, time):
        """Smooth, positive where needed, and different in every index."""
        offset, scale = (LEVEL_VALUES | SURFACE_VALUES)[parameter]
        row, column = np.indices((self.dataset.ny, self.dataset.nx))
        phase = 0.3 * column + 0.5 * row + 0.05 * level + 2 * math.pi * contract.epoch(time) / 86400 + parameter
        return (offset + scale * (0.5 + 0.5 * np.sin(phase))).ravel()

    def regular(self, source, time, parameter, level=0, **extra):
        data = self.dataset
        handle = ec.codes_clone(source)
        edition = ec.codes_get(handle, "edition")
        settings = {"dataDate": int(f"{time:%Y%m%d}"), "dataTime": int(f"{time:%H%M}"), "Ni": data.nx, "Nj": data.ny,
                    "latitudeOfFirstGridPointInDegrees": data.north, "latitudeOfLastGridPointInDegrees": data.south,
                    "longitudeOfFirstGridPointInDegrees": data.west if edition == 1 else data.west % 360,
                    "longitudeOfLastGridPointInDegrees": data.east if edition == 1 else data.east % 360,
                    "iDirectionIncrementInDegrees": 0.25, "jDirectionIncrementInDegrees": 0.25}
        settings["indicatorOfParameter" if edition == 1 else "paramId"] = parameter
        for key, value in (settings | extra).items():
            ec.codes_set(handle, key, value)
        if level:
            ec.codes_set(handle, "level", level)
        end = time + extra.get("P2", 0) * contract.HOUR
        ec.codes_set_values(handle, self.pattern(parameter, level, end))
        return self.message(handle)

    @staticmethod
    def message(handle):
        data = ec.codes_get_message(handle)
        ec.codes_release(handle)
        return data

    def lnsp(self, time):
        handle = ec.codes_clone(self.spectral)
        for key, value in {"centre": 98, "setLocalDefinition": 1, "J": TRUNCATION, "K": TRUNCATION, "M": TRUNCATION, "paramId": 152,
                           "dataDate": int(f"{time:%Y%m%d}"), "dataTime": int(f"{time:%H%M}"), "marsClass": "ea",
                           "marsStream": "oper", "marsType": "an",
                           "experimentVersionNumber": "0001", "level": 1}.items():
            ec.codes_set(handle, key, value)
        ec.codes_set(handle, "PVPresent", 1)
        ec.codes_set_array(handle, "pv", self.pv)
        values = np.zeros((TRUNCATION + 1) * (TRUNCATION + 2))
        values[0], values[2], values[4] = math.log(98000.0), 0.01, 0.003
        ec.codes_set_values(handle, values)
        return self.message(handle)

    def file(self, request):
        times = [datetime.fromisoformat(f"{request['date']}T{hour}:00") for hour in request["time"].split("/")]
        parameters = [int(value.split(".")[0]) for value in request["param"].split("/")]
        if request["type"] == "fc":
            # Hour before to hour of the step, as an accumulation.
            return [self.regular(self.rain, times[0], parameter, timeRangeIndicator=4, P1=step - 1, P2=step)
                    for step in map(int, request["step"].split("/")) for parameter in parameters]
        if parameters == [152]:
            return [self.lnsp(time) for time in times]
        if request["levtype"] == "ml":
            return [self.regular(self.model, time, parameter, level)
                    for time in times for parameter in parameters for level in range(1, contract.MODEL_LEVELS + 1)]
        return [self.regular(self.surface, time, parameter) for time in times for parameter in parameters]


def receipt(path, request):
    record = {"dataset": contract.PRODUCT, "provider": contract.transfer.CDS_URL, "request": request,
              "bytes": path.stat().st_size, "sha256": contract.transfer.digest(path)}
    path.with_suffix(".request.json").write_text(json.dumps(record), encoding="utf-8")


def write(dataset, folder):
    folder.mkdir(parents=True)
    writer = Writer(dataset.base)
    for name, request in dataset.requests.items():
        (folder / name).write_bytes(b"".join(writer.file(request)))
        receipt(folder / name, request)
