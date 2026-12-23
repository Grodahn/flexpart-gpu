"""Certified error budgets for the #292 ERA5 trajectory registration.

Pure standard library, so the validator derives every number again offline.

The common ideal map is one real-arithmetic Petterssen step on the original prepared
winds, with trilinear interpolation in space and linear interpolation in time:

    P = q + h S(q) w0(q)
    F = q + h [S(q) - S(P)/2] w0(q) + h/2 S(P) w1(P)

``S`` is diagonal: ``dxconst/cos(latitude)``, ``dyconst`` and 1. Both programs evaluate
this map with local defects. The module encloses every state that they can reach, bounds
the defects on that tube and propagates them with a nonnegative recurrence per axis.
No program output for a new case enters.
"""
import math

HOUR3 = 10800
AXES = ("x", "y", "z")
# Original constants, binary32 (par_mod.f90:61-62, windfields_mod.f90:546-547).
PI180 = float.fromhex("0x1.1df46ap-6")
GRID = {"nx": 65, "ny": 41, "xlon0_deg": -8.0, "ylat0_deg": 43.0, "dx_deg": 0.25, "dy_deg": 0.25}
EARTH_RADIUS_M = 6.371e6
# One spacing: WGSL may return either neighbor of an inexact sum or product.
GPU = 2.0**-23
# Half a spacing: the original uses IEEE round-to-nearest without fused multiply-add.
CPU = 2.0**-24
# Rounding steps on the longest path from a stored node to the sampled wind.
GPU_SAMPLER_STEPS = 18
CPU_SAMPLER_STEPS = 17
# WGSL division: 2.5 units in the last place.
GPU_DIVISION = 2.5 * GPU
# Binary64 position additions below 128 grid intervals and 2^17 m.
DOUBLE_GRID = 2.0**-46
DOUBLE_METRE = 2.0**-36
# Covers the binary64 rounding of this module itself.
OUTWARD = 1.0 + 2.0**-40


def require(condition, message):
    """Reject an incomplete proof instead of returning a number."""
    if not condition:
        raise ValueError(message)


def gamma(steps, unit):
    """Relative bound for a chain of rounded operations."""
    return steps * unit / (1.0 - steps * unit)


def spacing(magnitude):
    """Binary32 spacing at the largest magnitude of a range."""
    return 2.0 ** (math.frexp(max(magnitude, 2.0**-100))[1] - 24)


def interval_sum(*parts):
    return (sum(p[0] for p in parts), sum(p[1] for p in parts))


def interval_product(a, b):
    ends = [x * y for x in a for y in b]
    return (min(ends), max(ends))


def magnitude(interval):
    return max(abs(interval[0]), abs(interval[1]))


def inflate(interval, pad):
    return (interval[0] - pad, interval[1] + pad)


class Fields:
    """Prepared winds of both programs on one block of grid columns and levels.

    ``original`` and ``candidate`` map ``(member, component)`` to flat binary32 sequences
    with X fastest, then Y, then level. ``origin`` is the first node ``(x, y, level)``.
    """

    def __init__(self, heights, origin, shape, original, candidate, scales):
        self.heights, self.origin, self.shape = list(heights), tuple(origin), tuple(shape)
        self.original, self.candidate, self.scales = original, candidate, scales
        require(len(self.heights) >= self.origin[2] + shape[2] and self.heights[0] == 0.0
                and all(a < b for a, b in zip(self.heights, self.heights[1:])), "shared target heights")
        size = shape[0] * shape[1] * shape[2]
        for table in (original, candidate):
            require(sorted(table) == [(m, c) for m in range(3) for c in range(3)]
                    and all(len(values) == size for values in table.values()), "incomplete prepared winds")

    def index(self, i, j, k):
        x, y, z = i - self.origin[0], j - self.origin[1], k - self.origin[2]
        nx, ny, nz = self.shape
        require(0 <= x < nx and 0 <= y < ny and 0 <= z < nz, f"node {(i, j, k)} is outside the support")
        return x + nx * (y + ny * z)

    def cells(self, box):
        """Cells whose closure meets the box, clipped to the grid."""
        ranges = []
        for axis, last in ((0, GRID["nx"] - 2), (1, GRID["ny"] - 2)):
            low, high = box[axis]
            require(0.0 <= low <= high <= last + 1, "tube leaves the horizontal grid")
            ranges.append(range(max(math.ceil(low) - 1, 0), min(math.floor(high), last) + 1))
        low, high = box[2]
        require(0.0 < low <= high < self.heights[-1], "tube reaches the ground or the model top")
        first = max(k for k, z in enumerate(self.heights) if z < low)
        final = min(k for k, z in enumerate(self.heights) if z > high)
        # Closed cells: a bound at a level also belongs to the cell above it.
        return (*ranges, range(first, final))

    def view(self, box, bracket, offset):
        return StageView(self, box, bracket, offset)


class StageView:
    """The original winds at one stage time, restricted to the cells of one box."""

    def __init__(self, fields, box, bracket, offset):
        require(bracket in (0, 1) and 0 <= offset <= HOUR3, "stage time outside its bracket")
        self.fields, self.box = fields, box
        self.weights = (1.0 - offset / HOUR3, offset / HOUR3)
        self.members = (bracket, bracket + 1)
        self.cells = fields.cells(box)
        nodes = [range(r.start, r.stop + 1) for r in self.cells]
        self.nodes = nodes
        self.at = [{(i, j, k): sum(w * fields.original[m, c][fields.index(i, j, k)]
                                   for w, m in zip(self.weights, self.members))
                    for i in nodes[0] for j in nodes[1] for k in nodes[2]} for c in range(3)]

    def cuts(self, axis):
        """Per cell of one axis: (cell, interval of local coordinates inside the box)."""
        low, high = self.box[axis]
        result = []
        for cell in self.cells[axis]:
            a, b = (float(cell), cell + 1.0) if axis < 2 else (self.fields.heights[cell], self.fields.heights[cell + 1])
            start, stop = max(low, a), min(high, b)
            if start <= stop:
                result.append((cell, (start - a) / (b - a), (stop - a) / (b - a), b - a))
        return result

    def extremes(self, component):
        """Exact range over the box. A multilinear function takes its extremes at vertices."""
        values = []
        table = self.at[component]
        for i, x0, x1, _ in self.cuts(0):
            for j, y0, y1, _ in self.cuts(1):
                for k, z0, z1, _ in self.cuts(2):
                    corners = [table[i + a, j + b, k + c] for c in (0, 1) for b in (0, 1) for a in (0, 1)]
                    for z in (z0, z1):
                        plane = [corners[n] * (1 - z) + corners[n + 4] * z for n in range(4)]
                        for y in (y0, y1):
                            line = [plane[n] * (1 - y) + plane[n + 2] * y for n in range(2)]
                            values += [line[0] * (1 - x) + line[1] * x for x in (x0, x1)]
        return (min(values), max(values))

    def gradient(self, component):
        """Largest absolute partial derivatives per grid interval, grid interval and metre."""
        table = self.at[component]
        cuts = [self.cuts(axis) for axis in range(3)]
        bounds = []
        for axis in range(3):
            others = [a for a in range(3) if a != axis]
            best = 0.0
            for cell, _, _, width in cuts[axis]:
                for first, a0, a1, _ in cuts[others[0]]:
                    for second, b0, b1, _ in cuts[others[1]]:
                        def slope(p, q):
                            node = [0, 0, 0]
                            node[axis], node[others[0]], node[others[1]] = cell, first + p, second + q
                            low = table[tuple(node)]
                            node[axis] += 1
                            return (table[tuple(node)] - low) / width
                        corners = [slope(p, q) for q in (0, 1) for p in (0, 1)]
                        for a in (a0, a1):
                            for b in (b0, b1):
                                value = ((corners[0] * (1 - a) + corners[1] * a) * (1 - b)
                                         + (corners[2] * (1 - a) + corners[3] * a) * b)
                                best = max(best, abs(value))
            bounds.append(best * OUTWARD)
        return bounds

    def stencil(self, component):
        """Largest |wind| of each program and largest difference on every usable node."""
        fields, sums = self.fields, [0.0, 0.0, 0.0]
        for weight, member in zip(self.weights, self.members):
            if weight == 0.0:
                continue
            peak = [0.0, 0.0, 0.0]
            for i in self.nodes[0]:
                for j in self.nodes[1]:
                    for k in self.nodes[2]:
                        at = fields.index(i, j, k)
                        old, new = fields.original[member, component][at], fields.candidate[member, component][at]
                        peak = [max(peak[0], abs(new)), max(peak[1], abs(old)), max(peak[2], abs(new - old))]
            sums = [total + weight * value for total, value in zip(sums, peak)]
        return {"candidate_max_m_s": sums[0], "original_max_m_s": sums[1], "field_difference_m_s": sums[2] * OUTWARD}


def sampling_defect(view, component):
    """Bound |sampled - ideal| for the candidate and the original at one stage."""
    stencil = view.stencil(component)
    slope = view.gradient(component)
    # The original casts X, Y and Z to binary32 before it interpolates. The candidate
    # samples its own split state, so its query adds nothing.
    query = sum(g * 0.5 * spacing(magnitude(b)) for g, b in zip(slope, view.box))
    return {
        "gradient": slope, **stencil,
        "candidate_rounding_m_s": gamma(GPU_SAMPLER_STEPS, GPU) * stencil["candidate_max_m_s"],
        "original_rounding_m_s": gamma(CPU_SAMPLER_STEPS, CPU) * stencil["original_max_m_s"],
        "original_query_m_s": query * OUTWARD,
    }


def total_defect(record):
    return OUTWARD * (record["field_difference_m_s"] + record["candidate_rounding_m_s"]
                      + record["original_rounding_m_s"] + record["original_query_m_s"])


def candidate_cosine_error():
    """Relative bound for ``cos_f32`` of the predictor and corrector shaders, 43 to 53 N.

    The truncation error of each polynomial is a small power series in ``z``. A grid and
    the largest slope of that series bound it on the full interval.
    """
    def series(coefficients, high):
        cells = 4096
        slope = sum(abs(c) * n * high ** (n - 1) for n, c in enumerate(coefficients) if n)
        peak = max(abs(sum(c * (high * i / cells) ** n for n, c in enumerate(coefficients))) for i in range(cells + 1))
        return peak + slope * high / cells

    low, high = (latitude * PI180 for latitude in (43.0, 53.0))
    split = 0.78539816
    # cos(x) = 1 - z/2 + z^2 q(z), x <= pi/4
    z = split * split
    exact = [(-1) ** (n // 2) / math.factorial(n) for n in range(4, 13, 2)]
    used = [4.166664568298827e-2, -1.388731625493765e-3, 2.443315711809948e-5, 0.0, 0.0]
    truncation = series([a - b for a, b in zip(used, exact)], z) * z * z + z**7 / math.factorial(14)
    tail = sum(abs(c) * z**n for n, c in enumerate(used)) * z * z
    # At most nine rounded steps reach the tail, three reach z/2 and one the final sum.
    direct = (truncation + gamma(9, GPU) * tail + gamma(3, GPU) * z / 2 + 2 * GPU) / math.cos(split)
    # cos(x) = sin(pi/2 - x) = r + r z s(z) beyond pi/4
    r = math.pi / 2 - split
    z = r * r
    exact = [-1 / 6, 1 / 120, -1 / 5040, 1 / 362880]
    used = [-1.6666654611e-1, 8.3321608736e-3, -1.9515295891e-4, 0.0]
    truncation = series([a - b for a, b in zip(used, exact)], z) * z + z**5 / math.factorial(11)
    tail = sum(abs(c) * z**n for n, c in enumerate(used)) * z
    reduction = 2 * GPU + 1e-12
    reflected = (truncation + gamma(9, GPU) * tail + GPU) / (1 - tail) + reduction
    require(low < split < high, "the bound must cover both branches")
    return max(direct, reflected) * OUTWARD


def x_scale(fields, y, cosine):
    """Range and slope of dxconst/cos(latitude), and both programs' relative errors."""
    dxconst = fields.scales[0]
    angles = [(v * GRID["dy_deg"] + GRID["ylat0_deg"]) * PI180 for v in y]
    require(0.0 < angles[0] <= angles[1] < math.pi / 2, "latitude outside the northern regional route")
    span = tuple(dxconst / math.cos(a) for a in angles)
    tangent = math.tan(angles[1])
    slope = span[1] * tangent * GRID["dy_deg"] * PI180
    degrees = magnitude([GRID["ylat0_deg"] + v * GRID["dy_deg"] for v in y])
    # (y*dy + ylat0)*pi180 in binary32. The product with dy = 1/4 is exact.
    gpu_angle = (spacing(y[1]) * GRID["dy_deg"] + spacing(degrees)) * PI180 + GPU * angles[1]
    cpu_angle = 0.5 * (spacing(y[1]) * GRID["dy_deg"] + spacing(degrees)) * PI180 + CPU * angles[1]
    # Second-order terms of the quotient stay below one part in a thousand of the sum.
    relative = [1.001 * (tangent * angle + cos + quotient) for angle, cos, quotient in (
        (gpu_angle, cosine["candidate_relative"], GPU_DIVISION), (cpu_angle, cosine["original_relative"], CPU))]
    return {"range": span, "slope": slope * OUTWARD, "relative": relative}


def dot(row, vector):
    return sum(a * b for a, b in zip(row, vector))


def split_place(distance):
    """Rounding of the split add and of the carry removal, in grid intervals."""
    return GPU * (1.0 + distance) + 2.0**-24


def horizontal_fate(fields, box):
    """Return ``"east"`` or ``None`` if every point of a stage box has the same fate.

    Both programs stop a lane at ``x < 0 or x >= nx-1 or y < 0 or y > ny-1``
    (advance_mod.f90:863-864, ``horizontal_stop`` of both WGSL stages) before the next wind
    sample. They treat the ground and the model top in a different order around that test.
    The order cannot matter here: the box must decide the east predicate completely, and no
    other predicate may hold anywhere in it.
    """
    east, north, top = GRID["nx"] - 1.0, GRID["ny"] - 1.0, fields.heights[-1]
    (x_low, x_high), (y_low, y_high), (z_low, z_high) = box
    require(0.0 < z_low <= z_high < top, "tube reaches the ground or the model top")
    leaves = x_low >= east
    require(0.0 <= y_low <= y_high <= north,
            "another edge competes with the east exit" if leaves else "tube leaves the horizontal grid")
    require(leaves or 0.0 <= x_low <= x_high < east, "tube leaves the horizontal grid")
    return "east" if leaves else None


def clearances(fields, boxes):
    """Smallest distance of the boxes to every boundary, positive inside the domain."""
    return {
        "west_grid": min(b[0][0] for b in boxes), "east_grid": GRID["nx"] - 1.0 - max(b[0][1] for b in boxes),
        "south_grid": min(b[1][0] for b in boxes), "north_grid": GRID["ny"] - 1.0 - max(b[1][1] for b in boxes),
        "ground_m": min(b[2][0] for b in boxes), "top_m": fields.heights[-1] - max(b[2][1] for b in boxes)}


def predictor_stage(fields, box, error, bracket, offset, dt, pad, cosine):
    """The predictor of every step, scored or terminal: tube, local defect and error bound.

    ``local`` bounds the sum of both programs' distances to the ideal predictor from the
    same start, so it bounds each of them. It must stay below the pad before the box can
    decide anything, because only then does the box contain both placed predictors.
    """
    dyconst = fields.scales[1]
    now = fields.view(box, bracket, offset)
    wind = [now.extremes(c) for c in range(3)]
    sampling = [sampling_defect(now, c) for c in range(3)]
    defect = [total_defect(r) for r in sampling]
    scale = x_scale(fields, box[1], cosine)
    move = [interval_product(interval_product(scale["range"], (dt, dt)), wind[0]),
            interval_product((dt * dyconst,) * 2, wind[1]), interval_product((dt, dt), wind[2])]
    reached = [inflate(interval_sum(b, m), p) for b, m, p in zip(box, move, pad)]

    # Placement rounding: the split add, the removal of the carry, and one add in metres.
    shift = [magnitude(m) for m in move]
    rounding = [
        shift[0] * (2 * GPU + scale["relative"][0]) + split_place(shift[0])
        + shift[0] * (2 * CPU + scale["relative"][1]) + DOUBLE_GRID,
        shift[1] * (2 * GPU + 2 * CPU) + split_place(shift[1]) + DOUBLE_GRID,
        shift[2] * (GPU + CPU) + spacing(magnitude(reached[2])) + DOUBLE_METRE]
    local = [dt * scale["range"][1] * defect[0] + rounding[0], dt * dyconst * defect[1] + rounding[1],
             dt * defect[2] + rounding[2]]
    require(all(a <= p for a, p in zip(local, pad)), "local predictor defect exceeds the tube pad")
    slope = [r["gradient"] for r in sampling]
    propagated = [error[0] + dt * (scale["range"][1] * dot(slope[0], error)
                                   + scale["slope"] * magnitude(wind[0]) * error[1]) + local[0],
                  error[1] + dt * dyconst * dot(slope[1], error) + local[1],
                  error[2] + dt * dot(slope[2], error) + local[2]]
    return {"wind": wind, "sampling": sampling, "defect": defect, "scale": scale, "shift": shift, "box": reached,
            "rounding": rounding, "local": local, "error": [value * OUTWARD for value in propagated]}


def step_budget(fields, box, error, bracket, offset, dt, pad, cosine):
    """One step: tube, defects and error bounds at the predictor and the corrector."""
    dyconst = fields.scales[1]
    first = predictor_stage(fields, box, error, bracket, offset, dt, pad, cosine)
    w0, d0, s0, shift, predictor = (first[key] for key in ("wind", "defect", "scale", "shift", "box"))
    round_p, local_p, ep = first["rounding"], first["local"], first["error"]
    if horizontal_fate(fields, predictor) == "east":
        # advance_mod.f90:279-280 returns before petterssen_corr. The shader returns with an
        # inactive endpoint query. So the endpoint field is not read here either.
        return {"bracket": bracket, "offset_s": offset, "current_box": box, "predictor_box": predictor,
                "current_sampling": first["sampling"], "local_predictor": local_p,
                "exit": "east_predictor", "exit_margin": predictor[0][0] - (GRID["nx"] - 1.0)}
    later = fields.view(predictor, bracket, offset + dt)
    w1 = [later.extremes(c) for c in range(3)]
    second = [sampling_defect(later, c) for c in range(3)]
    d1 = [total_defect(r) for r in second]
    s1 = x_scale(fields, predictor[1], cosine)
    c0 = (s0["range"][0] - s1["range"][1] / 2, s0["range"][1] - s1["range"][0] / 2)
    half = (s1["range"][0] / 2, s1["range"][1] / 2)
    mean = [interval_sum(interval_product((dt, dt), interval_product(c0, w0[0])),
                         interval_product((dt, dt), interval_product(half, w1[0]))),
            interval_product((dt * dyconst / 2,) * 2, interval_sum(w0[1], w1[1])),
            interval_product((dt / 2,) * 2, interval_sum(w0[2], w1[2]))]
    corrected = [inflate(interval_sum(b, m), p) for b, m, p in zip(box, mean, pad)]

    change = [magnitude(interval_sum(w1[c], (-w0[c][1], -w0[c][0]))) for c in range(3)]
    correction = [dt / 2 * s1["range"][1] * change[0], dt / 2 * dyconst * change[1], dt / 2 * change[2]]
    y_mean = magnitude(mean[1])
    round_f = [
        round_p[0] + correction[0] * (3 * (GPU + CPU) + sum(s1["relative"])) + split_place(correction[0]) + DOUBLE_GRID,
        # The candidate adds one mean displacement to the start. The original corrects its predictor.
        y_mean * 3 * GPU + split_place(y_mean) + shift[1] * 2 * CPU + correction[1] * 3 * CPU + 2 * DOUBLE_GRID,
        round_p[2] + correction[2] * 2 * (GPU + CPU) + spacing(magnitude(corrected[2])) + DOUBLE_METRE]

    g0, g1 = [r["gradient"] for r in first["sampling"]], [r["gradient"] for r in second]
    scale1 = s1["range"][1]
    speed, jump, blend = magnitude(w0[0]), change[0], magnitude(c0)
    local_f = [dt * (blend * d0[0] + scale1 / 2 * d1[0]) + round_f[0],
               dt * dyconst / 2 * (d0[1] + d1[1]) + round_f[1], dt / 2 * (d0[2] + d1[2]) + round_f[2]]
    ef = [error[0] + dt * (blend * dot(g0[0], error) + s0["slope"] * speed * error[1]
                           + s1["slope"] / 2 * jump * ep[1] + scale1 / 2 * dot(g1[0], ep)) + local_f[0],
          error[1] + dt * dyconst / 2 * (dot(g0[1], error) + dot(g1[1], ep)) + local_f[1],
          error[2] + dt / 2 * (dot(g0[2], error) + dot(g1[2], ep)) + local_f[2]]
    ef = [value * OUTWARD for value in ef]
    # The pad must cover the local defect, or the next tube would not contain both programs.
    require(all(a <= p for a, p in zip(local_f, pad)), "local corrector defect exceeds the tube pad")
    require(horizontal_fate(fields, corrected) is None, "a corrector exit is not registered")
    return {
        "bracket": bracket, "offset_s": offset,
        "current_box": box, "predictor_box": predictor, "corrector_box": corrected,
        "current_wind_m_s": w0, "endpoint_wind_m_s": w1, "current_sampling": first["sampling"], "endpoint_sampling": second,
        "local_predictor": local_p, "local_corrector": local_f, "placement_rounding": [round_p, round_f],
        "predictor": ep, "corrector": ef,
    }


def case_budget(fields, release, steps, dt, start_offset, pad, cosine):
    """Every step of one case. ``release`` is the exact encoded start in grid and metres."""
    box = [(value, value) for value in release]
    error = [0.0, 0.0, 0.0]
    rows = []
    for step in range(steps):
        seconds = start_offset + step * dt
        # The current sample at a member time uses the new pair, the endpoint sample the old one.
        bracket, offset = divmod(seconds, HOUR3)
        require(offset + dt <= HOUR3, "the original skips the corrector across a member time")
        row = step_budget(fields, box, error, bracket, offset, dt, pad, cosine)
        rows.append(row)
        if "exit" in row:
            break
        box, error = row["corrector_box"], row["corrector"]
    return rows


def ideal(fields, table, bracket, offset, point, component):
    """Real-arithmetic interpolation of one program's prepared winds at one point."""
    x, y, z = point
    i, j = int(x), int(y)
    k = next(n for n, height in enumerate(fields.heights) if height > z) - 1
    a, b = x - i, y - j
    c = (z - fields.heights[k]) / (fields.heights[k + 1] - fields.heights[k])
    t = offset / HOUR3
    return math.fsum(
        wt * wz * wy * wx * table[m, component][fields.index(i + p, j + q, k + r)]
        for m, wt in ((bracket, 1 - t), (bracket + 1, t)) if wt
        for r, wz in ((0, 1 - c), (1, c)) if wz
        for q, wy in ((0, 1 - b), (1, b)) if wy
        for p, wx in ((0, 1 - a), (1, a)) if wx)


def metres(errors, y):
    """East, north and vertical bounds at the widest latitude of a box."""
    radian = math.pi / 180.0
    east = EARTH_RADIUS_M * math.cos((GRID["ylat0_deg"] + y[0] * GRID["dy_deg"]) * radian) * GRID["dx_deg"] * radian
    north = EARTH_RADIUS_M * GRID["dy_deg"] * radian
    return [errors[0] * east, errors[1] * north, errors[2]]
