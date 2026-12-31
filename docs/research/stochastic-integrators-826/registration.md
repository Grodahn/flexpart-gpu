# Issue #826 diagnostic registration

This registration precedes numerical results. Both experiments target idealized
one-dimensional Gaussian-closure (`CBLFLAG=0`) models with static profiles,
no mean wind, no settling and no mass changes. They use binary64 and Python's
standard library on one CPU thread. Neither experiment scores FLEXPART or
changes the #630 registration or #64 acceptance margins.

## H. Homogeneous conditional transition

Set relaxation time and stationary Gaussian standard deviation to 1, initial
velocity to 0.7, and constant acceleration to 0.3 in consistent reference
units. Check the joint analytic update against two half transitions by
composing means and full covariance at `h/T = 1e-10, 1e-6, 0.025, 0.05, 0.1,
0.25, 0.5, 1, 2, 4, 8, 64`. Require each nonzero coefficient in the mean
and covariance to agree within `2e-10` relative and conditional residual
variance to stay finite and positive. Record the ballistic and diffusive
variance limits at `h/T = 1e-10, 64` with their finite-time corrections.

Compare unit Gaussian sampling and a separate componentwise clip to ±3 using
the same draws within each batch at `h/T = 0.1, 1, 4`. Use 16 batches of
4,096 pairs, Python `random.Random` with seeds `826000 + 100*j + i` for
ratio index `j` and batch index `i` (both zero-based). Report the means,
second central moments and cross moment about the analytic means, scaled to
unit Gaussian standard deviations. Report the marginal probability of an
endpoint at or beyond `3σ` using the standardized velocity noise, counting
the two endpoints as exceedances for the clipped control. Assess sampler
moments against the law-specific values with an absolute ±0.035 diagnostic
band per metric, except the velocity tail fraction uses ±0.0015. These
bands check the sampling code and do not resolve a 0.5% variance effect.
Derive the variance effect analytically. Also report analytic conditional
displacement variance and cross covariance relative to the integrated OU
law for exact velocity plus right endpoint, exact velocity plus trapezoid,
and the frozen original-form affine recurrence for one step and four steps
with the same total duration. The recurrence uses clipped innovations and
the documented `r < 0.5` Euler branch. It is an algebraic control.

## I. Inhomogeneous periodic column

Use the transformed coordinate `y` on a `2π` circle and unwrapped physical
coordinate `z = y + 0.35 sin(y)`. Set `σ = dz/dy`, `ρ = exp(0.7 cos(y))/σ`,
`λ = 1 + 0.6 sin(y)`, and `b = -0.7 sin(y)`. The target in reference units is
`dy = q dt`, `dq = (-λq + b)dt + sqrt(2λ)dW`. Its exact equilibrium in these
coordinates has density proportional to `exp(0.7 cos(y) - q²/2)`.

- Stationary release uses rejection from uniform `y` with acceptance
  `exp(0.7*(cos(y)-1))` and independently draws `q ~ N(0,1)`. Compare
  `E[cos(y)]`, `E[q]`, `E[q²]` and `E[q sin(y)]` at time 4 against quadrature
  (4,096-point periodic midpoint for the cosine) and exact Gaussian moments.
- Point release starts at `y = π/2, q = 0.7`, observes time 2, and compares
  `E[Δz]`, `E[Δz²]`, `E[q Δz]`, and `P(|Δz| > 2)`. Use direct Euler–Maruyama
  at `1/32` and `1/64` as a numerical refinement comparator for these
  transient metrics only. Couple each coarse normal to the corresponding
  two fine normals. Compare candidates with the finer Euler run and report
  the Euler refinement interval separately. These comparisons have a
  numerical reference error and are not an order estimate.
- Run frozen joint OU and symmetric OU/velocity-Verlet splitting at
  `h = 2, 1, 1/2, 1/4, 1/8`; retain adjacent halving differences at the
  common observation times. Use standard Gaussian innovations for these
  continuous-model arms. Run frozen joint OU with `b=0` at `1/8` as a
  stationary drift-omission control; the control is expected to disturb
  at least one equilibrium metric. Record all values even if it does not.
- Each release uses 16 batches of 1,024 particles. Batch `i` initial states
  use seeds `827000+i` (stationary release) or `828000+i` (point release,
  deterministic initial state). Noise uses `initial_seed + 10000*k` for
  arm index `k` starting at 1, ordered by frozen joint (largest step
  first), split (largest first), and finally the stationary control or
  the coupled Euler pair. Only initial states are shared across candidate
  arms. Take differences within batch. Assess all stationary metrics with
  absolute bands of 0.035, 0.035, 0.05, 0.035 in the order above. Assess
  all point and refinement differences with absolute bands of 0.08, 0.15,
  0.10, 0.035 in the order above. These are exploratory effect sizes in
  reference units. The stationary target must be compared directly even
  when the corresponding timestep difference is small.

## Uncertainty and stopping

Use a marginal two-sided 95% Student interval across the 16 independent
batch summaries (`t(15) = 2.13145`). Use the same rule for differences and
zero Monte Carlo error for analytic controls. Label each contrast `within`
when its entire interval lies in the band, `outside` when entirely beyond
one edge and `inconclusive` otherwise. These intervals do not give joint
95% coverage across metrics. Retain the registered design and report every
contrast, with no optional stopping, seed replacement or post-hoc tuning.
Non-finite samples, failed algebraic checks or partial batches invalidate
the run. GPU and normative reference execution are outside this diagnostic.
