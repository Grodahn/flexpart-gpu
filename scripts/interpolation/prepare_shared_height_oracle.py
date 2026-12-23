#!/usr/bin/env python3
"""Audit direct #118 output; competing algorithms are diagnostics, never oracles."""

import math
import struct

from prepare_w_production_oracle import ABSOLUTE_TOLERANCE_M_S, RELATIVE_TOLERANCE


def require(condition, message):
    """Reject incomplete scientific evidence rather than producing a verdict."""
    if not condition:
        raise ValueError(message)


def close(a, b):
    """Reuse #80's predeclared combined velocity comparison policy."""
    return abs(a - b) <= ABSOLUTE_TOLERANCE_M_S + RELATIVE_TOLERANCE * max(abs(a), abs(b))


def f32(value):
    return struct.unpack('f', struct.pack('f', value))[0]


def decode_input(path):
    """Preserve every controlled thermodynamic, hybrid and motion input."""
    lines = [list(map(float, line.split())) for line in path.read_text().splitlines()]
    require(bool(lines) and lines[0] == [3] and len(lines) == 36, 'wrong input dimensions')
    coefficients = lines[1:5]
    require(all(len(row) == 2 for row in coefficients), 'invalid A/B input')
    require(coefficients[0] == [0, 1], 'hybrid surface must be actual local pressure')
    columns = []
    cursor = 6
    for memory in (1, 2):
        for x in (0, 1):
            surface = lines[cursor]
            require(len(surface) == 3, 'invalid surface input')
            rows = lines[cursor + 1:cursor + 5]
            require(all(len(row) == 5 for row in rows), 'invalid native input')
            require(rows[0][0] == surface[1] and rows[0][1] == rows[1][1],
                    'ground T/q must follow pinned readwind_ecmwf assignment')
            columns.append({'memory': memory, 'x': x, 'pressure_pa': surface[0],
                            'temperature_2m_k': surface[1], 'dewpoint_2m_k': surface[2],
                            'rows_t_k_q_kg_kg_u_m_s_v_m_s_omega_pa_s': rows})
            cursor += 5
    require(lines[cursor] == [9] and all(len(q) == 5 for q in lines[cursor+1:]), 'invalid query input')
    require(all(math.isfinite(v) for row in lines for v in row), 'non-finite raw input')
    return {'native_layers': 3, 'ordering': 'bottom_to_top', 'half_level_a_pa_b': coefficients,
            'terrain_m_asl': lines[5], 'columns_repeated_in_y': columns,
            'query_time_s_x_y_target_bracket_fraction': lines[cursor+1:],
            'motion': 'interface omega Pa/s positive pressure-increasing; normalized by pristine pinmconv',
            'artificial_ground': 'row 1 U/V represents 10m wind assigned to z=0; T/q supplied explicitly'}


def sample(heights, values, z):
    """Diagnostic linear sampling only; authoritative values come from Fortran."""
    require(len(heights) == len(values) and len(heights) >= 2, 'invalid profile')
    require(all(a < b for a, b in zip(heights, heights[1:])), 'unordered heights')
    if z <= heights[0]:
        return values[0]
    if z >= heights[-1]:
        return values[-1]
    for k in range(len(heights) - 1):
        if z <= heights[k + 1]:
            fraction = (z - heights[k]) / (heights[k + 1] - heights[k])
            return values[k] * (1 - fraction) + values[k + 1] * fraction
    raise AssertionError('bounded sampling missed bracket')


def decode(path):
    lines = path.read_text(encoding='utf-8').splitlines()
    require(bool(lines) and lines[0] == 'FLEXPART_SHARED_HEIGHT_ORACLE_V1', 'wrong oracle header')
    native, shared, queries = {}, {}, []
    for line in lines[1:]:
        tokens = line.split()
        tag = tokens[0]
        if tag in ('NATIVE', 'SHARED'):
            require(len(tokens) == (12 if tag == 'NATIVE' else 8), 'wrong field count')
            key = tuple(map(int, tokens[1:4]))
            target = native if tag == 'NATIVE' else shared
            require(key not in target, 'duplicate profile row')
            target[key] = list(map(float, tokens[4:]))
        elif tag == 'QUERY':
            require(len(tokens) == 10, 'wrong query count')
            queries.append([int(tokens[1]), int(tokens[2]), *map(float, tokens[3:])])
        else:
            raise ValueError('unknown oracle record')
    keys = {(m, x, k) for m in (1, 2) for x in (0, 1) for k in range(1, 5)}
    require(set(native) == keys and set(shared) == keys, 'incomplete 2x2x3 two-time evidence')
    require(len(queries) == 9 and [q[0] for q in queries] == list(range(1, 10)), 'incomplete queries')
    require(all(math.isfinite(v) for row in [*native.values(), *shared.values(), *queries] for v in row),
            'non-finite oracle value')
    return native, shared, queries


def investigate(native, shared, queries):
    comparisons = []
    for number, time, x, y, z, asl, *oracle in queries:
        require(0 < x < 1 and 0 < y < 1 and 0 <= time <= 3600, 'query outside supported domain')
        terrain_error = abs(asl - z - (120 * (1 - x) + 870 * x))
        require(terrain_error <= 0.02, 'terrain equivalence mismatch (#30 height tolerance)')
        methods = {'native_vertical_then_horizontal': [], 'averaged_native_geometry': [],
                   'shared_horizontal_vertical_temporal': []}
        for component in range(3):
            at_times = {name: [] for name in methods}
            for memory in (1, 2):
                rows = [[native[memory, col, k] for k in range(1, 5)] for col in (0, 1)]
                # U/V use native centers (including artificial surface). W uses
                # #30/#80's native interfaces and already converted omega.
                heights = [[r[0 if component < 2 else 1] for r in col] for col in rows]
                values = [[r[4 + component if component < 2 else 7] for r in col] for col in rows]
                direct = (1 - x) * sample(heights[0], values[0], z) + x * sample(heights[1], values[1], z)
                averaged_z = [(1 - x) * a + x * b for a, b in zip(*heights)]
                averaged_values = [(1 - x) * a + x * b for a, b in zip(*values)]
                shared_z = [shared[memory, 0, k][0] for k in range(1, 5)]
                shared_values = [(1 - x) * shared[memory, 0, k][component + 1] +
                                 x * shared[memory, 1, k][component + 1] for k in range(1, 5)]
                at_times['native_vertical_then_horizontal'].append(direct)
                at_times['averaged_native_geometry'].append(sample(averaged_z, averaged_values, z))
                at_times['shared_horizontal_vertical_temporal'].append(sample(shared_z, shared_values, z))
            for method, values_at_time in at_times.items():
                methods[method].append(values_at_time[0] * (1 - time / 3600) + values_at_time[1] * time / 3600)
        require(all(close(a, b) for a, b in zip(oracle, methods['shared_horizontal_vertical_temporal'])),
                'decoded shared-grid diagnostic disagrees with actual Fortran sample')
        comparisons.append({'query': number, 'time_s': time, 'x': x, 'y': y,
                            'height_m_agl': z, 'equivalent_height_m_asl_diagnostic': asl,
                            'oracle_uv_w_m_s': oracle, 'diagnostics_m_s': methods,
                            'absolute_differences_m_s': {method: [abs(a-b) for a,b in zip(oracle, values)]
                                                        for method, values in methods.items()}})
    for alternative in ('native_vertical_then_horizontal', 'averaged_native_geometry'):
        for component in range(3):
            require(any(not close(row['oracle_uv_w_m_s'][component],
                                  row['diagnostics_m_s'][alternative][component]) for row in comparisons),
                    f'fixture does not distinguish {alternative}, component {component}')
    # The three equal-height cases at time endpoints and midpoint must exercise
    # actual temporal blending, rather than identical stored meteorology.
    for component in range(3):
        a, mid, b = [comparisons[i]['oracle_uv_w_m_s'][component] for i in (5, 6, 7)]
        require(not close(a, b) and close(mid, (a+b)/2), 'temporal route not distinguished')
    return comparisons


def audit_query_inputs(inputs, target, queries):
    """Bind executed f32 query heights to raw brackets and require finite coverage."""
    coverage = set()
    for raw, actual in zip(inputs['query_time_s_x_y_target_bracket_fraction'], queries):
        time, x, y, bracket, fraction = raw
        require(time == int(time) and bracket == int(bracket), 'noninteger query time/bracket')
        require(actual[1:4] == [int(time), f32(x), f32(y)], 'raw query/output mismatch')
        k = int(bracket)
        if k in (0, len(target)):
            require(fraction == 0, 'boundary query must declare zero fraction')
            expected_z = target[0] if k == 0 else target[-1]
            coverage.add('lower' if k == 0 else 'upper')
        else:
            require(1 <= k < len(target) and 0 < f32(fraction) < 1, 'invalid strict interior query')
            expected_z = f32(target[k-1] + f32(f32(fraction) * f32(target[k] - target[k-1])))
            require(target[k-1] < expected_z < target[k], 'rounded query is not strict interior')
            coverage.add('interior')
        require(actual[4] == expected_z, 'raw query height/output mismatch')
    require(coverage == {'lower', 'upper', 'interior'}, 'missing vertical query coverage')


def audit(inputs, native, shared, queries):
    """Bind the raw output to its input and return the shared target heights."""
    require(inputs['terrain_m_asl'] == [120, 870], 'unexpected terrain fixture')
    for col in inputs['columns_repeated_in_y']:
        for level, raw in enumerate(col['rows_t_k_q_kg_kg_u_m_s_v_m_s_omega_pa_s'], 1):
            row = native[col['memory'], col['x'], level]
            require(row[4:7] == list(map(f32, raw[2:])), 'raw wind input/output mismatch')
            if level == 1:
                require(row[2] == f32(col['pressure_pa']), 'raw pressure input/output mismatch')
    target = [shared[1, 0, k][0] for k in range(1, 5)]
    audit_query_inputs(inputs, target, queries)
    require(target == [native[1, 0, k][0] for k in range(1, 5)], 'initializer did not select first high-pressure column')
    require(all([shared[m, x, k][0] for k in range(1, 5)] == target for m in (1, 2) for x in (0, 1)),
            'target grid changed across columns/times')
    require(any(native[1, 0, k][0] != native[1, 1, k][0] for k in range(2, 5)), 'uniform columns')
    require(any(native[1, 0, k][0] != native[2, 0, k][0] for k in range(2, 5)), 'time-invariant native geometry')
    return target
