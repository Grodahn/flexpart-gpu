"""Write derived copies of one prepared analysis whose humidity record has control values (#614).

The registered dataset is only read. Copies lie in the scratch folder of the experiment.
Usage: controls.py <complete.grib> <cells> <output folder>
"""
import shutil, struct, sys
import numpy as np
import eccodes as ec

source, cell_file, folder = sys.argv[1:]
cells = [line.split() for line in open(cell_file)]
level = int(cells[0][2])


def write(name, change):
    with open(source, "rb") as original, open(f"{folder}/reader-{name}.grib", "xb") as out:
        while (h := ec.codes_grib_new_from_file(original)) is not None:
            message = ec.codes_get_message(h)
            if ec.codes_get(h, "paramId") == 133 and ec.codes_get(h, "level") == level:
                ni, nj = ec.codes_get(h, "Ni"), ec.codes_get(h, "Nj")
                where = [(nj - 1 - int(y)) * ni + int(x) for x, y, *_ in cells]
                message = change(h, ec.codes_get_values(h), where)
            out.write(message)
            ec.codes_release(h)
    shutil.copyfile(cell_file, f"{folder}/{name}.cells")


def value(number):
    def change(h, values, where):
        values[where] = number
        ec.codes_set_values(h, values)
        return ec.codes_get_message(h)
    return change


def missing(h, values, where):
    ec.codes_set(h, "bitmapPresent", 1)
    ec.codes_set(h, "missingValue", 9999)
    return value(9999.0)(h, values, where)


def not_a_number(h, values, where):
    # ecCodes refuses to pack NaN, so encode IEEE data with a marker and patch its bytes.
    marker = 12345.0
    ec.codes_set(h, "packingType", "grid_ieee")
    ec.codes_set(h, "precision", 1)
    message = value(marker)(h, values, where)
    pattern = struct.pack(">f", marker)
    assert message.count(pattern) == len(where)
    return message.replace(pattern, struct.pack(">f", float("nan")))


shutil.copyfile(source, f"{folder}/reader-observed.grib")
shutil.copyfile(cell_file, f"{folder}/observed.cells")
write("zero", value(0.0))
write("small-positive", value(1.0e-6))
write("invalid-minus-0.01", value(-0.01))
write("invalid-above-one", value(2.0))
write("invalid-missing", missing)
write("invalid-nan", not_a_number)
