#!/usr/bin/env python3
"""Verify versioned content identities of canonical meteorology without the Rust encoder (#553).

This encoder follows only docs/meteorology-content-identity.md. JSON text carries no types, so the
layouts below name the type of every field. An unknown, missing or misplaced field is an error.

A record names its scheme in ``source_identity_scheme``. Evidence from before #553 has no such
field. Only a reader that knows it reads such evidence may select ``JSON_V1``, and it does so by name.
"""
from array import array
import hashlib
import json
import math
import struct
import sys

JSON_V1 = "canonical-json-v1"
BINARY_V1 = "canonical-binary-v1"
CURRENT = BINARY_V1
PREFIX = b"flexpart-gpu.canonical-binary-identity\0" + struct.pack("<I", 1)

BOOL, SIGNED, UNSIGNED, BINARY32, BINARY64, TEXT, VARIANT, NONE, SOME, SEQUENCE, STRUCT = range(1, 12)

# Layouts: a scalar name, ("seq", item), ("option", item), ("struct", ((name, layout, may_be_absent), ...)),
# ("one_of", (struct, ...)) for a record that has one of several shapes and no tag of its own.
SCALARS = {"bool": BOOL, "signed": SIGNED, "unsigned": UNSIGNED, "f32": BINARY32, "f64": BINARY64,
           "text": TEXT, "variant": VARIANT}


def seq(item):
    return "seq", item


def option(item):
    return "option", item


def layout(absent=(), **fields):
    return "struct", tuple((name, item, name in absent) for name, item in fields.items())


def one_of(*structs):
    return "one_of", structs


TIME = layout(calendar="variant", kind="variant", valid_time_epoch_seconds="signed",
              interval_start_epoch_seconds=option("signed"), interval_end_epoch_seconds=option("signed"),
              accumulation=option(layout(reset_epoch_seconds="signed")))
VOLUME = layout(shape=seq("unsigned"), axis_order=seq("variant"), storage_order="variant", unit="variant",
                horizontal_staggering="variant", vertical_staggering="variant", time=TIME, vertical_grid_id="text",
                values=seq("f64"))
PACKING = layout(absent=("mars_class",), encoding="text", message_sha256="text", mars_class=option("text"),
                 paramId="unsigned", bitsPerValue="unsigned", binaryScaleFactor="signed", decimalScaleFactor="signed",
                 referenceValue="f64", bitmap_present="bool", forecast_reference_s="signed", step_s="signed",
                 source_unit="text", canonical_per_source_unit="unsigned", canonical_conversion="text")
GRIB_MESSAGE = layout(source_id="text", source_message_sha256="text", packing=PACKING)
# The two GRIB2 components of an ICON-EU precipitation field (#232, #240).
ICON_EU_COMPONENT = layout(
    encoding="text", message_sha256="text", centre="unsigned", typeOfGeneratingProcess="unsigned",
    generatingProcessIdentifier="unsigned", gridDefinitionTemplateNumber="unsigned", shapeOfTheEarth="unsigned",
    Ni="unsigned", Nj="unsigned", latitudeOfFirstGridPoint="signed", longitudeOfFirstGridPoint="signed",
    latitudeOfLastGridPoint="signed", longitudeOfLastGridPoint="signed", iDirectionIncrement="unsigned",
    jDirectionIncrement="unsigned", scanningMode="unsigned", discipline="unsigned", parameterCategory="unsigned",
    parameterNumber="unsigned", productDefinitionTemplateNumber="unsigned", typeOfStatisticalProcessing="unsigned",
    numberOfTimeRanges="unsigned", typeOfTimeIncrement="unsigned", indicatorOfUnitOfTimeRange="unsigned",
    indicatorOfUnitForTimeRange="unsigned", forecastTime="signed", lengthOfTimeRange="unsigned",
    end_of_interval_s="signed", forecast_reference_s="signed", referenceValue="f64", binaryScaleFactor="signed",
    decimalScaleFactor="signed", bitsPerValue="unsigned", bitmap_present="bool", source_unit="text")
ICON_EU_COMPONENT_SUM = layout(components=seq(ICON_EU_COMPONENT), closure_verified=option("bool"))
SNAPSHOT = layout(
    schema=layout(id="text", version="unsigned"),
    horizontal_grid=layout(nx="unsigned", ny="unsigned", xlon0_deg="f64", ylat0_deg="f64", dx_deg="f64", dy_deg="f64",
                           longitude_domain="variant"),
    vertical_coordinate=layout(
        absent=("terrain_following",), kind="variant", reference="variant", ordering="variant", level_values=seq("f32"),
        interface_values=option(seq("f32")), hybrid_a_interface_pa=option(seq("f32")), hybrid_b_interface=option(seq("f32")),
        reference_surface_pressure_pa=option("f32"), surface_pressure_dependency=option("variant"),
        terrain_following=option(layout(half_level_count="unsigned", half_level_height=VOLUME, model_level_pressure=VOLUME))),
    fields=seq(layout(
        absent=("source_quantization",), id="variant", shape=seq("unsigned"), axis_order=seq("variant"), storage_order="variant",
        unit="variant", sign="variant", horizontal_staggering="variant", vertical_staggering="variant", time=TIME,
        values=seq("f32"),
        source_quantization=option(one_of(GRIB_MESSAGE, ICON_EU_COMPONENT_SUM)))))
MOTION = layout(kind="variant", unit="variant", sign="variant", vertical_staggering="variant", values=seq("f32"),
                provenance=layout(source_id="text"))
LAYOUTS = {"snapshot": SNAPSHOT, "motion": MOTION}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def integer(value, name):
    require(type(value) is int, f"{name} is no integer")
    return struct.pack("<q" if name == "signed" else "<Q", value)


def scalar(name, value):
    """Payload of one scalar without its tag."""
    if name == "bool":
        require(type(value) is bool, "no boolean")
        return bytes([value])
    if name in ("signed", "unsigned"):
        return integer(value, name)
    if name in ("f32", "f64"):
        require(type(value) in (int, float) and math.isfinite(value), "no finite number")
        return struct.pack("<f" if name == "f32" else "<d", value)
    require(type(value) is str, "no text")
    data = value.encode()
    return struct.pack("<Q", len(data)) + data


def floats(name, values):
    """All payloads of a long float sequence at once."""
    require(all(type(value) in (int, float) for value in values), "no number")
    words = array("f" if name == "f32" else "d", values)
    require(all(map(math.isfinite, words)), "no finite number")
    if sys.byteorder == "big":
        words.byteswap()
    return words.tobytes()


def encode(item, value):
    """Tag and payload of one value."""
    if isinstance(item, str):
        return bytes([SCALARS[item]]), scalar(item, value)
    kind, inner = item
    if kind == "one_of":
        require(type(value) is dict, "no struct")
        shapes = [shape for shape in inner if list(value) == [name for name, _, _ in shape[1]]]
        require(len(shapes) == 1, f"fields fit no single shape: {list(value)}")
        return encode(shapes[0], value)
    if kind == "option":
        return (bytes([NONE]), b"") if value is None else (bytes([SOME]), b"".join(encode(inner, value)))
    if kind == "seq":
        require(type(value) is list, "no sequence")
        count = struct.pack("<Q", len(value))
        if not value:
            return bytes([SEQUENCE]), count
        if inner in ("f32", "f64"):
            return bytes([SEQUENCE]), count + bytes([SCALARS[inner]]) + floats(inner, value)
        parts = [encode(inner, element) for element in value]
        require(len({tag for tag, _ in parts}) == 1, "sequence of different types")
        return bytes([SEQUENCE]), count + parts[0][0] + b"".join(payload for _, payload in parts)
    require(type(value) is dict, "no struct")
    present = [(name, field) for name, field, absent in inner if name in value or not absent]
    require(list(value) == [name for name, _ in present], f"fields differ from the declared order: {list(value)}")
    return bytes([STRUCT]), struct.pack("<Q", len(present)) + b"".join(
        scalar("text", name) + b"".join(encode(field, value[name])) for name, field in present)


def binary_sha256(kind, value):
    return hashlib.sha256(PREFIX + b"".join(encode(LAYOUTS[kind], value))).hexdigest()


def sha256(kind, text, scheme):
    """Identity of the compact serde JSON text of a ``snapshot`` or a ``motion`` under one scheme."""
    require(kind in LAYOUTS, f"unknown content {kind}")
    require(scheme in (JSON_V1, BINARY_V1), f"unknown identity scheme {scheme!r}")
    return hashlib.sha256(text.encode()).hexdigest() if scheme == JSON_V1 else binary_sha256(kind, json.loads(text))


def recorded(record):
    """Digest of a new record. A missing, an unknown and the historical scheme are errors."""
    scheme = record.get("source_identity_scheme")
    require(scheme == CURRENT, f"identity scheme {scheme!r} instead of {CURRENT!r}")
    names = [name for name in ("source_snapshot_sha256", "source_native_motion_sha256") if name in record]
    require(len(names) == 1, "no single content identity")
    return record[names[0]]


def snapshot_sha256(text):
    return sha256("snapshot", text, CURRENT)


def motion_sha256(text):
    return sha256("motion", text, CURRENT)
