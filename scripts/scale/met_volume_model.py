#!/usr/bin/env python3
"""Calculate meteorology bytes of the shared-height transport path by grid and period.

The model counts the arrays that the code of the current path keeps, for hybrid-level input with
the six surface fields of ``m1-scale-run``. It is a calculation, not a measurement:
``test_met_volume_model.py`` compares it with the retained receipts of stage B. It does not cover
particles, outputs, allocator overhead, driver memory or fields of further physics operators.

Usage: ``python scripts/scale/met_volume_model.py`` prints the tables of
``docs/research/m2-operational-meteorology.md``.
"""
from __future__ import annotations

from dataclasses import dataclass

F32 = 4
SURFACE_PLANES = 6
MODEL_LEVEL_FIELDS = 4  # T, U, V, q
FIELDS = 3  # U, V, W of one adopted bracket
MEMBERS = 2  # analyses of one bracket
# Stage B stores every analysis in exactly this size, so its packing has a fixed width.
STAGE_B_COLUMNS = 121 * 81
STAGE_B_COMPLETE_GRIB_BYTES = 14_486_542


@dataclass(frozen=True)
class Grid:
    """Horizontal columns and full model levels of one regional input."""

    name: str
    nx: int
    ny: int
    levels: int = 137

    @property
    def columns(self) -> int:
        return self.nx * self.ny


GRIDS = (
    Grid("#466 stage B, 0.25 deg", 121, 81),
    Grid("#466 stage C, 0.25 deg", 201, 141),
    Grid("Europe box, 0.25 deg", 281, 169),
    Grid("Europe box, 0.1 deg", 701, 421),
)
PERIODS_H = (48, 14 * 24, 21 * 24)


def analyses(hours: int, interval_h: int = 3) -> int:
    """Count the analyses that cover a period, including both ends."""
    if hours <= 0 or interval_h <= 0 or hours % interval_h:
        raise ValueError("the period must be a positive multiple of the interval")
    return hours // interval_h + 1


def per_analysis(grid: Grid) -> dict[str, int]:
    """Bytes of one analysis in each representation."""
    full, interfaces, columns = grid.levels, grid.levels + 1, grid.columns
    snapshot = SURFACE_PLANES + MODEL_LEVEL_FIELDS * full
    return {
        # Scaled by columns from stage B; valid for its fields, levels and packing only.
        "source": round(STAGE_B_COMPLETE_GRIB_BYTES * columns / STAGE_B_COLUMNS),
        "decoded": (snapshot + interfaces) * columns * F32,
        "snapshot": snapshot * columns * F32,
        # Pressure, ASL and AGL on levels and interfaces, normalized W, terrain.
        "geometry": (3 * full + 4 * interfaces + 1) * columns * F32,
        # U, V, W on the shared heights, with the U/V and the W column status.
        "prepared": (FIELDS * interfaces + 2) * columns * F32,
        # Native lanes that only the preparation reads: 16 bytes for U/V, 8 bytes for W.
        "native_lanes": (4 + 2) * interfaces * columns * F32,
    }


def per_bracket(grid: Grid) -> dict[str, int]:
    """Bytes that two resident analyses keep today, and the short maximum while one is loaded."""
    one = per_analysis(grid)
    return {
        # The adopted bracket itself keeps metadata only, whose size does not depend on the grid (#541).
        "host_members": MEMBERS * (one["snapshot"] + one["geometry"]),
        # Transport reads all of it.
        "gpu_retained": MEMBERS * one["prepared"],
        # The native lanes of an analysis live until its preparation is complete (#542).
        "gpu_loading": MEMBERS * one["prepared"] + one["native_lanes"],
    }


def removed_by_542(grid: Grid) -> int:
    """Device bytes of the native lanes that one bracket kept before #542."""
    return MEMBERS * per_analysis(grid)["native_lanes"]


def removed_by_541(grid: Grid) -> dict[str, int]:
    """Bytes that adoption added to one bracket before #541. No transport step read them."""
    planes = FIELDS * MEMBERS * (grid.levels + 1) * grid.columns * F32
    field_copy = grid.levels * grid.columns * F32
    return {
        # Each of the six field members copied the snapshot and one field and kept zero planes.
        "host": FIELDS * MEMBERS * (per_analysis(grid)["snapshot"] + field_copy) + planes,
        "gpu": planes,
    }


def text(value: int) -> str:
    """Decimal units, as in the provider audits."""
    return f"{value / 1e9:.2f} GB" if value >= 1e9 else f"{value / 1e6:.1f} MB"


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = [header, ["---"] + ["---:"] * (len(header) - 1), *rows]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def report() -> str:
    analysis_keys = ("source", "decoded", "snapshot", "geometry", "prepared")
    bracket_keys = ("host_members", "gpu_retained", "gpu_loading")
    first = table(
        ["One analysis", "Columns", *analysis_keys],
        [[g.name, f"{g.columns:,}", *(text(per_analysis(g)[k]) for k in analysis_keys)] for g in GRIDS],
    )
    second = table(
        ["One bracket", *bracket_keys, "gpu before #542", "host before #541", "gpu before #541"],
        [[g.name, *(text(per_bracket(g)[k]) for k in bracket_keys),
          text(per_bracket(g)["gpu_retained"] + removed_by_542(g)),
          text(per_bracket(g)["host_members"] + removed_by_541(g)["host"]),
          text(per_bracket(g)["gpu_retained"] + removed_by_542(g) + removed_by_541(g)["gpu"])] for g in GRIDS],
    )
    third = table(
        ["Period", "Analyses", "source", "snapshot", "prepared"],
        [
            [f"{g.name}, {hours} h", str(analyses(hours)),
             *(text(analyses(hours) * per_analysis(g)[k]) for k in ("source", "snapshot", "prepared"))]
            for g in GRIDS for hours in PERIODS_H
        ],
    )
    return "\n\n".join((first, second, third))


if __name__ == "__main__":
    print(report())
