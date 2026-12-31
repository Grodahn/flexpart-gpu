"""Run the registered #826 idealized, single-threaded CPU diagnostics."""

import json
import math
import random
import statistics
import sys


BATCHES = 16
T_CRITICAL = 2.13145
STEPS = (2.0, 1.0, 0.5, 0.25, 0.125)
STATIONARY_BANDS = (0.035, 0.035, 0.05, 0.035)
POINT_BANDS = (0.08, 0.15, 0.10, 0.035)
HOMOGENEOUS_BANDS = (0.035, 0.035, 0.035, 0.035, 0.035, 0.0015)
PERIOD = math.tau
PROFILE_AMPLITUDE = 0.35
POTENTIAL_AMPLITUDE = 0.7
RELAXATION_AMPLITUDE = 0.6
NORMAL_LIMIT = 3.0
TAIL = math.erfc(NORMAL_LIMIT / math.sqrt(2.0))
NORMAL_DENSITY_AT_LIMIT = math.exp(-0.5 * NORMAL_LIMIT**2) / math.sqrt(PERIOD)
CLIPPED_VARIANCE = (
    1.0 - 2.0 * NORMAL_LIMIT * NORMAL_DENSITY_AT_LIMIT
    + (NORMAL_LIMIT**2 - 1.0) * TAIL
)


def joint_coefficients(duration, relaxation, drift):
    """Return the affine mean and triangular noise factor for (q, integral q)."""
    ratio = relaxation * duration
    memory = math.exp(-ratio)
    lost_memory = -math.expm1(-ratio)
    if ratio < 0.025:
        # These differences start at orders two and three, respectively.
        drift_integral = ratio**2 * (
            1 / 2 + ratio * (-1 / 6 + ratio * (1 / 24 + ratio * (
                -1 / 120 + ratio * (1 / 720 - ratio / 5040)
            )))
        )
        conditional_variance = ratio**3 * (
            1 / 6 + ratio**2 * (-1 / 60 + ratio**2 * 17 / 10080)
        )
    else:
        drift_integral = ratio - lost_memory
        conditional_variance = 2 * (ratio - 2 * math.tanh(ratio / 2))
    velocity_noise = math.sqrt(-math.expm1(-2 * ratio))
    return (
        memory, drift * lost_memory / relaxation,
        lost_memory / relaxation, drift * drift_integral / relaxation**2,
        velocity_noise, lost_memory**2 / (relaxation * velocity_noise),
        math.sqrt(conditional_variance) / relaxation,
    )


def transition_moments(coefficients, initial_velocity):
    memory, velocity_drift, integral_weight, integral_drift, vv, xv, xx = coefficients
    return (
        memory * initial_velocity + velocity_drift,
        integral_weight * initial_velocity + integral_drift,
        vv * vv, vv * xv, xv * xv + xx * xx,
    )


def sample_joint(coefficients, velocity, velocity_normal, integral_normal):
    memory, velocity_drift, integral_weight, integral_drift, vv, xv, xx = coefficients
    return (
        memory * velocity + velocity_drift + vv * velocity_normal,
        integral_weight * velocity + integral_drift + xv * velocity_normal + xx * integral_normal,
    )


def interval(values, target, band):
    differences = [value - target for value in values]
    mean = statistics.mean(differences)
    half_width = T_CRITICAL * statistics.stdev(differences) / math.sqrt(BATCHES)
    lower, upper = mean - half_width, mean + half_width
    if lower >= -band and upper <= band:
        assessment = "within"
    elif lower > band or upper < -band:
        assessment = "outside"
    else:
        assessment = "inconclusive"
    return {"difference": mean, "interval": [lower, upper], "assessment": assessment}


def summarize(batches, targets, bands):
    return [interval(values, target, band)
            for values, target, band in zip(zip(*batches, strict=True), targets, bands, strict=True)]


def compare_batches(batches, reference, bands):
    differences = [tuple(a - b for a, b in zip(left, right, strict=True))
                   for left, right in zip(batches, reference, strict=True)]
    return summarize(differences, (0.0,) * len(bands), bands)


def affine_control(duration, substeps):
    """Covariances of the frozen clipped original-form update at a fixed clock."""
    step = duration / substeps
    if step < 0.5:
        memory, forcing_variance = 1 - step, 2 * step
    else:
        memory, forcing_variance = math.exp(-step), -math.expm1(-2 * step)
    velocity_variance = covariance = integral_variance = 0.0
    for _ in range(substeps):
        velocity_variance = memory**2 * velocity_variance + forcing_variance * CLIPPED_VARIANCE
        integral_variance += 2 * step * memory * covariance + step**2 * velocity_variance
        covariance = memory * covariance + step * velocity_variance
    return integral_variance, covariance


def homogeneous():
    largest_composition_error = 0.0
    controls = {}
    ratios = (1e-10, 1e-6, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 64.0)
    initial_velocity, drift = 0.7, 0.3
    for duration in ratios:
        full = joint_coefficients(duration, 1.0, drift)
        half = joint_coefficients(duration / 2, 1.0, drift)
        mean_v, mean_x, var_v, cov, var_x = transition_moments(full, initial_velocity)
        mean_v1, mean_x1, var_v1, cov1, var_x1 = transition_moments(half, initial_velocity)
        mean_v2, mean_x2, _, _, _ = transition_moments(half, mean_v1)
        memory, _, weight, _, _, _, residual = half
        composed = (
            mean_v2, mean_x1 + mean_x2, (1 + memory**2) * var_v1,
            (1 + memory) * cov1 + memory * weight * var_v1,
            2 * var_x1 + 2 * weight * cov1 + weight**2 * var_v1,
        )
        error = max(abs(a / b - 1) for a, b in zip(composed, (mean_v, mean_x, var_v, cov, var_x)))
        largest_composition_error = max(largest_composition_error, error)
        if error > 2e-10 or not (math.isfinite(residual) and residual > 0 and full[-1] > 0):
            raise ArithmeticError(f"Invalid joint covariance composition at {duration}")
        stationary_variance = var_x + full[2] ** 2
        controls[str(duration)] = {
            "stationary_over_ballistic": stationary_variance / duration**2,
            "stationary_over_diffusive": stationary_variance / (2 * duration),
            "conditional_relative_var_x_cov_qx": {
                "right_endpoint": [duration**2 * var_v / var_x, duration * var_v / cov],
                "trapezoid": [(duration / 2)**2 * var_v / var_x, (duration / 2) * var_v / cov],
                **{f"clipped_affine_{n}": [x / ref for x, ref in zip(
                    affine_control(duration, n), (var_x, cov))] for n in (1, 4)},
            },
        }

    samples = {}
    for ratio_index, duration in enumerate((0.1, 1.0, 4.0)):
        coefficients = joint_coefficients(duration, 1.0, drift)
        mean_v, mean_x, var_v, cov, var_x = transition_moments(coefficients, initial_velocity)
        sd_v, sd_x = math.sqrt(var_v), math.sqrt(var_x)
        normalized_covariance = cov / (sd_v * sd_x)
        normal_batches, clipped_batches = [], []
        for batch in range(BATCHES):
            rng = random.Random(826000 + 100 * ratio_index + batch)
            normal_rows, clipped_rows = [], []
            for _ in range(4096):
                raw = rng.gauss(0, 1), rng.gauss(0, 1)
                limited = tuple(max(-NORMAL_LIMIT, min(NORMAL_LIMIT, value)) for value in raw)
                for draws, rows in ((raw, normal_rows), (limited, clipped_rows)):
                    velocity, integral = sample_joint(coefficients, initial_velocity, *draws)
                    v, x = (velocity - mean_v) / sd_v, (integral - mean_x) / sd_x
                    rows.append((v, x, v*v, x*x, v*x, abs(draws[0]) >= NORMAL_LIMIT))
            normal_batches.append(batch_mean(normal_rows, 4096))
            clipped_batches.append(batch_mean(clipped_rows, 4096))
        samples[str(duration)] = {
            "gaussian": summarize(normal_batches, (0, 0, 1, 1, normalized_covariance, TAIL),
                                  HOMOGENEOUS_BANDS),
            "clipped_components": summarize(clipped_batches, (
                0, 0, CLIPPED_VARIANCE, CLIPPED_VARIANCE,
                CLIPPED_VARIANCE * normalized_covariance, TAIL,
            ), HOMOGENEOUS_BANDS),
        }
    return {
        "clipped_innovation_variance": CLIPPED_VARIANCE,
        "max_relative_semigroup_error": largest_composition_error,
        "controls": controls,
        "sample_metric_order": ["q", "x", "q^2", "x^2", "qx", "abs_innovation_ge_3"],
        "sampling_contrasts": samples,
    }


def profile(position):
    sine = math.sin(position)
    return 1 + RELAXATION_AMPLITUDE * sine, -POTENTIAL_AMPLITUDE * sine


def physical(position):
    return position + PROFILE_AMPLITUDE * math.sin(position)


def frozen_joint(position, velocity, duration, rng, omit_drift=False):
    relaxation, drift = profile(position)
    coefficients = joint_coefficients(duration, relaxation, 0.0 if omit_drift else drift)
    velocity, displacement = sample_joint(coefficients, velocity, rng.gauss(0, 1), rng.gauss(0, 1))
    return position + displacement, velocity


def split(position, velocity, duration, rng):
    relaxation, drift = profile(position)
    half = duration / 2
    velocity = math.exp(-half * relaxation) * velocity + math.sqrt(
        -math.expm1(-duration * relaxation)) * rng.gauss(0, 1)
    velocity += half * drift
    position += duration * velocity
    relaxation, drift = profile(position)
    velocity += half * drift
    velocity = math.exp(-half * relaxation) * velocity + math.sqrt(
        -math.expm1(-duration * relaxation)) * rng.gauss(0, 1)
    return position, velocity


def euler(position, velocity, duration, normal):
    relaxation, drift = profile(position)
    return (position + duration * velocity,
            velocity + duration * (drift - relaxation * velocity)
            + math.sqrt(2 * duration * relaxation) * normal)


def sample_initial(rng):
    while True:
        position = PERIOD * rng.random()
        if rng.random() <= math.exp(POTENTIAL_AMPLITUDE * (math.cos(position) - 1)):
            return position, rng.gauss(0, 1)


def stationary_metrics(start, position, velocity):
    return math.cos(position), velocity, velocity**2, velocity * math.sin(position)


def point_metrics(start, position, velocity):
    displacement = physical(position) - physical(start)
    return displacement, displacement**2, velocity * displacement, abs(displacement) > 2


def batch_mean(rows, expected_count):
    if len(rows) != expected_count or not all(math.isfinite(value) for row in rows for value in row):
        raise ArithmeticError("Incomplete or non-finite batch")
    return tuple(math.fsum(values) / expected_count for values in zip(*rows, strict=True))


def run_arm(initial_states, rng, advance, step, horizon, metrics):
    rows = []
    for start, velocity in initial_states:
        position = start
        for _ in range(round(horizon / step)):
            position, velocity = advance(position, velocity, step, rng)
        rows.append(metrics(start, position, velocity))
    return batch_mean(rows, 1024)


def euler_pair(initial_states, rng):
    coarse_rows, fine_rows = [], []
    inverse_root_two = math.sqrt(0.5)
    for start, velocity in initial_states:
        coarse_position = fine_position = start
        coarse_velocity = fine_velocity = velocity
        for _ in range(64):
            first, second = rng.gauss(0, 1), rng.gauss(0, 1)
            coarse_position, coarse_velocity = euler(
                coarse_position, coarse_velocity, 1/32, (first + second) * inverse_root_two)
            fine_position, fine_velocity = euler(fine_position, fine_velocity, 1/64, first)
            fine_position, fine_velocity = euler(fine_position, fine_velocity, 1/64, second)
        coarse_rows.append(point_metrics(start, coarse_position, coarse_velocity))
        fine_rows.append(point_metrics(start, fine_position, fine_velocity))
    return batch_mean(coarse_rows, 1024), batch_mean(fine_rows, 1024)


def inhomogeneous(stationary):
    horizon = 4 if stationary else 2
    metrics = stationary_metrics if stationary else point_metrics
    bands = STATIONARY_BANDS if stationary else POINT_BANDS
    arms = [(advance, step) for advance in (frozen_joint, split) for step in STEPS]
    batches = [[] for _ in arms]
    control, fine_euler = [], []
    for batch in range(BATCHES):
        initial_seed = (827000 if stationary else 828000) + batch
        initial_rng = random.Random(initial_seed)
        initial_states = ([sample_initial(initial_rng) for _ in range(1024)] if stationary
                          else [(math.pi / 2, 0.7)] * 1024)
        for index, (advance, step) in enumerate(arms, start=1):
            noise = random.Random(initial_seed + 10000 * index)
            batches[index - 1].append(run_arm(initial_states, noise, advance, step, horizon, metrics))
        noise = random.Random(initial_seed + 10000 * (len(arms) + 1))
        if stationary:
            control.append(run_arm(initial_states, noise, omit_drift, 0.125, horizon, metrics))
        else:
            coarse, fine = euler_pair(initial_states, noise)
            control.append(coarse)
            fine_euler.append(fine)

    if stationary:
        cosine = [math.cos(PERIOD * (index + 0.5) / 4096) for index in range(4096)]
        weights = [math.exp(POTENTIAL_AMPLITUDE * value) for value in cosine]
        target = (math.fsum(w * c for w, c in zip(weights, cosine)) / math.fsum(weights), 0, 1, 0)
        metric_order = ["cos_y", "q", "q^2", "q_sin_y"]
        control_contrast = summarize(control, target, bands)
    else:
        target = [statistics.mean(values) for values in zip(*fine_euler, strict=True)]
        metric_order = ["delta_z", "delta_z^2", "q_delta_z", "abs_delta_z_gt_2"]
        control_contrast = compare_batches(control, fine_euler, bands)

    comparisons, halving = {}, {}
    for index, (advance, step) in enumerate(arms):
        key = f"{advance.__name__}/{step:g}"
        comparisons[key] = (summarize(batches[index], target, bands) if stationary else
                            compare_batches(batches[index], fine_euler, bands))
        if step != STEPS[-1]:
            halving[key] = compare_batches(batches[index], batches[index + 1], bands)
    return {
        "metric_order": metric_order,
        "reference": target,
        "method_minus_reference": comparisons,
        "coarse_minus_half_step": halving,
        "omit_drift" if stationary else "euler_1/32_minus_1/64": control_contrast,
    }


def omit_drift(position, velocity, duration, rng):
    return frozen_joint(position, velocity, duration, rng, omit_drift=True)


if __name__ == "__main__":
    result = {
        "python": sys.version.split()[0],
        "homogeneous": homogeneous(),
        "stationary": inhomogeneous(stationary=True),
        "point_release": inhomogeneous(stationary=False),
    }
    print(json.dumps(result, indent=2, allow_nan=False))
