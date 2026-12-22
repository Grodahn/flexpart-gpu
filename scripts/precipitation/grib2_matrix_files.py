#!/usr/bin/env python3
"""Prepare and decode the files of the GRIB2 compatibility matrix (#357), inside a container.

``control``  writes the snow-depth/cloud-cover control set: the #211 prepared
             GRIB1 files with only the values of SD (141) and TCC (164) replaced.
             The #211 files hold constant SD = 0 and TCC = 0.5, which cannot show
             a unit factor, a lost SD or a wrong node order.
``convert``  runs the *unmodified* flex_extract 7.1.2 ``EcFlexpart.process_output``
             on copies of prepared GRIB1 files under the installed ecCodes.
``decode``   decodes every message with the keys ``readwind_ecmwf`` requests, under
             the installed ecCodes. Run in the reader image, this is what the
             reader's own library sees.

The GRIB1 -> GRIB2 step depends only on ``grib_set`` and its definitions, so the
same pre-conversion bytes are used for every producer. No value is rescaled.
See docs/research/grib2-compatibility-matrix-357.md.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flex_extract_member_trace as member_trace  # noqa: E402  (#202 runner, same directory)
import grib2_cp_units_trace as units_trace  # noqa: E402  (#211 producer, same directory)

SD_PARAM = 141
TCC_PARAM = 164
AUDITED_PARAMS = (SD_PARAM, units_trace.LSP_PARAM, units_trace.CP_PARAM, TCC_PARAM)
NODES = [(i, j) for j in range(member_trace.NY) for i in range(member_trace.NX)]
# Snow depth [m water equivalent] and cloud cover [1] per node, j=0 south, i fastest.
# Zero, small, sub-metre and multi-metre SD; clear, partial and overcast TCC.
CONTROL_VALUES = {
    "EN23110112": {SD_PARAM: [0.0, 0.0012, 0.0375, 0.125, 0.41, 0.873, 1.65, 3.2, 10.0],
                   TCC_PARAM: [0.0, 0.03, 0.125, 0.31, 0.5, 0.6875, 0.84, 0.97, 1.0]},
    "EN23110206": {SD_PARAM: [2.4, 0.0, 0.0008, 0.066, 0.25, 0.0, 0.59, 1.02, 7.5],
                   TCC_PARAM: [1.0, 0.72, 0.0, 0.18, 0.43, 0.91, 0.055, 0.66, 0.28]},
}
# Keys of windfields_mod.f90:1944-1997, as the reader requests them (integers).
READER_KEYS = ("editionNumber", "stepRange", "level", "paramId")
READER_KEYS_GRIB1 = ("indicatorOfParameter",)
READER_KEYS_GRIB2 = ("discipline", "parameterCategory", "parameterNumber", "typeOfFirstFixedSurface")
LABEL_KEYS = ("shortName", "units", "class", "stepType", "packingType")
PACKING_KEYS = ("bitsPerValue", "binaryScaleFactor", "decimalScaleFactor")
STATISTICS_KEYS = ("productDefinitionTemplateNumber", "typeOfStatisticalProcessing")
PARAM_ID_DEFINITION = "grib2/localConcepts/ecmf/paramId.def"
require = units_trace.require


def names(directory):
    found = sorted(name for name in os.listdir(directory) if name.startswith(units_trace.OUTPUT_PREFIX))
    require(found == sorted(CONTROL_VALUES), "unexpected prepared files in " + directory)
    return found


def write_control(source, destination):
    from eccodes import (codes_grib_new_from_file, codes_get, codes_release, codes_set,
                         codes_set_values, codes_write)
    import numpy as np

    os.makedirs(destination)
    for name in names(source):
        replaced = []
        with open(os.path.join(source, name), "rb") as reader, \
                open(os.path.join(destination, name), "wb") as writer:
            while True:
                gid = codes_grib_new_from_file(reader)
                if gid is None:
                    break
                param = codes_get(gid, "indicatorOfParameter", int)
                if param in CONTROL_VALUES[name]:
                    values = dict(zip(NODES, CONTROL_VALUES[name][param]))
                    codes_set(gid, "bitsPerValue", units_trace.GRIB_BITS_PER_VALUE)
                    codes_set_values(gid, np.array(member_trace.grib_row_major(values), dtype=np.float64))
                    replaced.append(param)
                codes_write(gid, writer)
                codes_release(gid)
        require(sorted(replaced) == [SD_PARAM, TCC_PARAM], name + ": SD and TCC must occur exactly once")


def tool_identity():
    """Name the ecCodes library, tool and definitions that this process executes."""
    import eccodes

    grib_set = shutil.which("grib_set")
    definitions = os.environ.get("ECCODES_DEFINITION_PATH") or eccodes.codes_definition_path()
    if not definitions or not os.path.isdir(definitions.split(":")[0]):
        definitions = units_trace.ECCODES_DEFINITIONS
    # ecCodes reads a file from the first directory of the path that holds it.
    effective = next(directory for directory in definitions.split(":")
                     if os.path.isfile(os.path.join(directory, PARAM_ID_DEFINITION)))
    entries = units_trace.definition_excerpts(
        effective, [(PARAM_ID_DEFINITION, [str(param) for param in AUDITED_PARAMS])])
    identity = {"eccodes": eccodes.codes_get_api_version(), "definitions": definitions,
                "definition_entries": entries, "python": sys.version.split()[0]}
    if grib_set:
        libraries = subprocess.run(["ldd", grib_set], check=True, capture_output=True, text=True).stdout
        library = [os.path.realpath(line.split("=>")[1].split()[0]) for line in libraries.splitlines()
                   if "libeccodes.so" in line]
        require(len(library) == 1, "grib_set must load exactly one libeccodes")
        identity["grib_set"] = {"path": grib_set, "sha256": units_trace.sha256_file(grib_set),
                                "library": library[0],
                                "library_sha256": units_trace.sha256_file(library[0])}
    return identity


def convert(trace_dir, source, destination, grib_format):
    """Execute the unmodified process_output on copies of ``source``."""
    with open(os.path.join(trace_dir, "grib2-cp-units-trace.json")) as handle:
        trace = json.load(handle)
    source_root = os.path.join(trace_dir, "flex_extract_src")
    for path, digest in trace["flex_extract"]["archived_sha256"].items():
        require(units_trace.sha256_file(os.path.join(source_root, path)) == digest,
                "archived flex_extract source changed: " + path)
    os.makedirs(destination)
    before = {}
    for name in names(source):
        shutil.copyfile(os.path.join(source, name), os.path.join(destination, name))
        before[name] = units_trace.sha256_file(os.path.join(destination, name))
    process = units_trace.run_process_output(source_root, destination, names(destination), grib_format)
    process.pop("log_sha256")  # The log holds host paths; the converted bytes are the result.
    os.remove(os.path.join(destination, process.pop("log")))
    return {"routine": "Source/Python/Classes/EcFlexpart.py process_output", "format": process["format"],
            "flex_extract": trace["flex_extract"]["pinned_commit"], "tools": tool_identity(),
            "pre_conversion_sha256": before,
            "prepared_sha256": {name: units_trace.sha256_file(os.path.join(destination, name))
                                for name in names(destination)}}


def decode_file(path):
    from eccodes import (codes_get, codes_get_double, codes_get_values, codes_grib_new_from_file,
                         codes_is_defined, codes_release)

    messages = []
    with open(path, "rb") as handle:
        while True:
            gid = codes_grib_new_from_file(handle)
            if gid is None:
                break
            message = {key: codes_get(gid, key, int) for key in READER_KEYS}
            edition = message["editionNumber"]
            for key in READER_KEYS_GRIB1 if edition == 1 else READER_KEYS_GRIB2:
                message[key] = codes_get(gid, key, int)
            for key in LABEL_KEYS:
                message[key] = codes_get(gid, key, str)
            for key in PACKING_KEYS + (STATISTICS_KEYS if edition == 2 else ()):
                message[key] = codes_get(gid, key, int) if codes_is_defined(gid, key) else None
            message["referenceValue"] = codes_get_double(gid, "referenceValue")
            values = [float(value) for value in codes_get_values(gid)]
            # Constant support fields need one number; every other field is kept in full.
            if len(set(values)) == 1:
                message["constant_value"] = values[0]
            else:
                message["values_by_node"] = member_trace.node_values_from_grib(values)
                message["packed_by_node"] = member_trace.node_values_from_grib(units_trace.packed_integers(
                    values, message["referenceValue"], message["binaryScaleFactor"],
                    message["decimalScaleFactor"]))
            messages.append(message)
            codes_release(gid)
    return messages


def decode_tree(root):
    files = {}
    for directory, folders, _ in os.walk(root):
        folders.sort()
        if any(name.startswith(units_trace.OUTPUT_PREFIX) for name in os.listdir(directory)):
            for name in names(directory):
                path = os.path.join(directory, name)
                files[os.path.relpath(path, root)] = {"sha256": units_trace.sha256_file(path),
                                                      "messages": decode_file(path)}
    require(files, "no prepared file found in " + root)
    return {"tools": tool_identity(), "files": files}


def write_json(path, document):
    with open(path, "x", newline="\n") as handle:
        json.dump(document, handle, indent=1, sort_keys=True)
        handle.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    actions = parser.add_subparsers(dest="action", required=True)
    control = actions.add_parser("control")
    control.add_argument("source")
    control.add_argument("destination")
    conversion = actions.add_parser("convert")
    conversion.add_argument("--trace", required=True, help="output directory of grib2_cp_units_trace.py")
    conversion.add_argument("--format", choices=("GRIB1", "GRIB2"), required=True)
    conversion.add_argument("--record", required=True)
    conversion.add_argument("source")
    conversion.add_argument("destination")
    decoding = actions.add_parser("decode")
    decoding.add_argument("root")
    decoding.add_argument("output")
    args = parser.parse_args()
    if args.action == "control":
        write_control(args.source, args.destination)
    elif args.action == "convert":
        write_json(args.record, convert(os.path.abspath(args.trace), args.source,
                                        os.path.abspath(args.destination), args.format))
    else:
        write_json(args.output, decode_tree(args.root))


if __name__ == "__main__":
    main()
