# Can joint stochastic transitions replace small turbulence steps? (#826)

**Decision.** Exact joint velocity and displacement sampling removes the need to
resolve the relaxation time for a linear, Gaussian interior model with frozen
coefficients. In a periodic column with varying velocity variance, relaxation
and air density, large frozen steps introduce systematic mixing and transport
bias. A symmetric split improves some equilibrium statistics and makes coarse
transient dispersion worse. The experiment establishes no general reduction in
work at equal accuracy. The joint transition is worth investigating as a
restricted **continuous-model** proposal. Agreement with the discrete FLEXPART
11.2 trajectory law and a net GPU advantage both remain unestablished.

## The reference problem has three clocks

The software reference is FLEXPART 11.2 at
`d511c8cf8877a7fd1e57c48308706d0930687a62`, in the pinned
[reference environment](../reference-environment.md). The published FLEXPART
descriptions explain the parameterization and the motivation for shorter
vertical steps. The pinned source defines the discrete algorithm. The source
crosswalk below was checked against the local pinned checkout and the
[three-clock analysis](turbulence-timestep-630.md). [Bakels et al. (2024) · Pisso et al. (2019), §2.1](#bibliography)

| Clock | Pinned CBLFLAG=0, CTL ≥ 0.1 behavior | Accuracy controlled |
| --- | --- | --- |
| Synchronization | `timemanager_mod.f90:187–244,372–418,513–519`, `advance_mod.f90:158–334`. Weather bracket, releases, output, start-of-interval horizontal weights, accumulated horizontal motion and conditional Petterssen correction. | Operator composition, observation times and weather changes. |
| Particle-local | `advance_mod.f90:498–656`, `interpol_mod.f90:683–924`. Find vertical levels, sample mean winds and density pair, run full Hanna and horizontal turbulence, then advance mean motion. A proposed integer step carries forward and is capped by the remaining synchronization duration. | Changes in mean flow, the Eulerian turbulence profile, density drift and layer/regime membership. |
| Vertical turbulence | `turbulence_mod.f90:52–185,265–384,525–610`. Advance the normalized velocity, use the updated velocity for displacement, wrap/reflect and refresh a short profile between IFINE substeps. | Velocity memory, displacement quadrature, profile sampling and boundary events. |

The local proposal uses the minimum of `T_w`, `H/max(2 abs(w), 1e-5 m/s)`
and `0.5/abs(dσ_w/dz)`, divided by input CTL, truncated to integer seconds
with a 1 s floor. `H` is mixing height. Initialization also caps the minimum
at 600 s before division. Late substep profiles may lag the new height. Hanna
timescales and variances are empirical, depend on the stability regime, and
give velocity memory and vertical mixing different length and time scales.
The historical #630 traces found the `T_w` bound selected most used steps.
That is work evidence for those original-only runs. Their R1 case labels
misidentified two regimes and the inputs were retired for formal comparison.
[Hanna (1981, 1982)](#bibliography) · [#630 analysis](turbulence-timestep-630.md) · [R1 retirement](../corpus-pbl-retirement.md)

Four decisions in #500 matter to any comparison. The neutral `hanna_short`
gradient is evaluated before multiplying `σ_w` by friction velocity, the
short profile samples the height from before the preceding displacement,
the substep `δ/T_w` is held at its step-entry value, and the carried state
is `q=w/σ_w`. #625 holds `g_ρ=(∂_zρ)/ρ` for the local step after separately
interpolating the two inputs per particle. With no reflection, a vertical
update has the form `q⁺ = A q + B η + C D`, `Δz = σ_w q⁺ δ`, where
`D = dσ_w/dz + σ_w g_ρ` uses the source's sampled values. For `r=δ/T_w<0.5`,
`(A,B,C)=(1-r, sqrt(2r), δ)`. Otherwise they are
`(exp(-r), sqrt(1-exp(-2r)), T_w_current (1-exp(-r)))`. The original uses a
clipped normal table (`random_mod.f90:115–135`), and #739 adopted the
componentwise ±3 limit and fixed logical addressing on the device. Horizontal
displacements likewise use turbulence updated at the same local step. An
exponential endpoint velocity already exists in some branches. Joint
displacement sampling and coarsening the refresh clock are separate changes.
[#500](turbulence-substep-500.md) · [#625](density-drift-625.md) · [#739](normal-distribution-739.md) · [#743](turbulent-x-scaling-743.md)

Three comparisons follow from this distinction. An analytic solution tests a
continuous model. Prescribed values on a common schedule test discrete algebra
and chronology. Different schedules and stochastic laws require ensemble
comparisons on admitted inputs at common physical times. The observable set
includes vertical mean and quantiles, spread, fraction above the mixing
height, stationary mixing ratio and boundary incidence. Horizontal spread and
backward residence statistics matter if the complete transport update changes.

## Joint Ornstein–Uhlenbeck transition

Let `v` be a turbulent velocity component (m/s) and `x` its integrated
displacement (m). In a wall-free interval of length `h` (s), assume constant
`λ=1/T>0` (s⁻¹), `σ>0` (m/s), and acceleration `b` (m/s²). Independent
Brownian increments in disjoint intervals define

$$
dv=(-\lambda v+b)\,dt+\sqrt{2\lambda}\,\sigma\,dW,\qquad dx=v\,dt.
$$

Write `r=h/T`, `a=e⁻ʳ`, `d=1-a`, and `m=bT`. Conditional on `v₀`, integrating
the factor `e^{λt}` gives the velocity mean and integrating again gives the
displacement mean. The two noise kernels at lookback `s` are proportional to
`exp(-s/T)` and `T(1-exp(-s/T))`. Their squared integrals and inner product
give the covariance by Itô isometry. With `S` the covariance of `(vₕ, Δx)`,

$$
\begin{aligned}
\mu_v &= a v_0 + d m,& \mu_x &= T[d v_0+(r-d)m],\\
S_{vv} &= \sigma^2(1-a^2),& S_{vx} &= \sigma^2 T d^2,\\
S_{xx} &= \sigma^2 T^2[2r-4d+(1-a^2)].
\end{aligned}
$$

With two independent standard normals `ξ₁, ξ₂`, use
`vₕ=μ_v+√S_vv ξ₁` and
`Δx=μ_x+(S_vx/√S_vv)ξ₁+√(S_xx-S_vx²/S_vv)ξ₂`.
Independent noise in displacement loses the cross moment. One scalar noise
cannot represent this bivariate Gaussian, whose covariance has rank two for
every positive step. An expression for the residual is
`2 σ² T² [r−2 tanh(r/2)]`, strictly positive since `tanh(u)<u` for `u>0`.
The same formulas apply to a frozen normalized component with unit variance,
with `b` in s⁻¹ and multiplication by constant `σ_w` for physical displacement.
For three independent frozen components, sample three such pairs. If a target
specifies coupled components, the augmented drift and covariance become
matrices, and the scalar construction no longer applies. These equations are
derived here in this parameterization. [Gillespie (1996), §§II–III](#bibliography)

At small `r`, evaluate `d` and `1-a²` with `expm1` or a validated equivalent.
`r-d` starts at `r²/2`; the residual divided by `σ²T²` starts at
`r³/6−r⁵/60+17r⁷/10080`. Direct subtraction can destroy positivity or wipe
out the displacement noise in binary32. The diagnostic uses a binary64
series and produces no WGSL precision evidence. At `h=0` the limit is the
identity. A future transition needs explicit domains for finite scales,
drifts and positive variance, including treatment of zero turbulence and
failure for undefined normalized state. A negative step in the exponential
is invalid for stochastic reversal. For stationary initial velocity the
displacement variance is `2σ²T²(r-d)`, from integrating the velocity
autocorrelation. It approaches `σ²h²` for small `h` (ballistic) and
`2σ²Th` for large `h` (diffusive). At fixed initial velocity the small-step
noise variance instead starts at `2σ²h³/(3T)`. Substituting the endpoint for
the whole step gives three times this leading conditional variance while
trapezoidal velocity gives three quarters. At large steps both have an
incorrect conditional variance scaling proportional to `h²`.
[Taylor (1922) · Gillespie (1996)](#bibliography)

This solves relaxation stiffness for the stated target, even at `h/T ≫ 1`.
It also generalizes to externally prescribed time-varying linear coefficients
via the integrating factor `exp(-∫λ dt)` and quadrature for both noise
kernels. Along a turbulent particle path those coefficients are random and
correlated with the same noise. A deterministic quadrature or a midpoint
profile evaluation alone supplies no exact joint law there.

### The clipped discrete transition

For an ideal normal `G`, `η=clip(G,±3)` has two atoms and
`Var(η)=1−6φ(3)+16[1−Φ(3)]=0.995007278…`. This is a calculation for ideal
independent law samples. FLEXPART's finite, reused table and scheduling have
their own identities. The frozen Euler recurrence has stationary normalized
variance `Var(η)/(1−r/2)` for `0<r<0.5`, whereas the frozen exponential
recurrence has `Var(η)`. Thus shortening the Euler step removes its
amplification, leaving a variance offset from unit Brownian forcing under
the independent-innovation approximation. Clipping both joint draws likewise
scales the covariance and creates a different finite-step law.

With a prescribed homogeneous schedule the discrete state `(q,Z)` has a
deterministic affine map and innovation direction `(B,σδB)` in each step,
before boundaries. Its terminal random part is `Σ_j M_{n:j+1} (B_j,σδ_jB_j) η_j`,
where `M` is the product of subsequent deterministic transition matrices.
Independent unbounded normals permit exact Gaussian aggregation by summing
the rank-one covariances. For independent clipped draws the exact law is a
weighted convolution, possibly with atoms and bounded support. Neither two
Gaussian draws nor two freshly clipped values generally yield it. Computing
a few moments, tabulating a joint law for a frozen schedule or using a
central-limit approximation could be cheaper in a restricted model. The
recent innovations of velocity retain large weights when the memory is
short, and random schedules with boundary events invalidate the frozen
weights. An exact collapse of bounded sums with fixed random addresses,
variable profiles and the original crossing history has no demonstrated cost
advantage. [#739 distribution and adoption](normal-distribution-739.md)

## Inhomogeneity and well-mixedness

For a static, horizontal-uniform passive column, assume zero resolved
vertical wind, `σ(z)>0` (m/s), `λ(z)>0` (s⁻¹) and `ρ(z)>0` (kg/m³).
Let `q=w/σ(z)` be dimensionless. A continuous scalar model is

$$
dz=\sigma(z)q\,dt,\qquad
dq=(-\lambda(z)q+D(z))\,dt+\sqrt{2\lambda(z)}\,dW,
\qquad D=\partial_z\sigma+\sigma\,\partial_z\log\rho.
$$

The well-mixed target is `p(z,q) ∝ ρ(z) φ(q)`, a constant tracer mixing
ratio. At each `z` the OU generator annihilates this density in the forward
equation. The remaining probability flux divergence is
`−q φ(q)∂_z(ρσ) + ρ D q φ(q) = 0`. Therefore `D` is required even if
the target normalized variance is constant. Transforming back gives
`dw` drift `−λw+σ∂_zσ(1+q²)+σ²∂_z log ρ`. There is no Itô correction
from `z`, which has finite variation. The `q²` term is why a constant drift
in physical velocity is generally insufficient. The one-component
calculation applies under periodic or zero-flux conditions and assumes the
derivative is consistent with the sampled `σ`. The discrete #500 neutral
short gradient and lagged profile do not satisfy that derivation by
construction. General velocity PDFs, shear and multidimensional probability
currents require their own closure. [Thomson (1987), §§3.1, 4 · Stohl and Thomson (1999)](#bibliography)

Define the monotone coordinate `y(z)=∫dz/σ(z)`, in seconds before
nondimensionalization. Then `dy=q dt`, `π_y(y)∝ρ(z(y))σ(z(y))`, and
`D(y)=∂_y log π_y`. This exposes a possible decomposition. The deterministic
flow `dy=q dt, dq=D(y)dt` is Hamiltonian with
`H=q²/2−log π_y(y)` and preserves `π_y φ`. The stochastic relaxation at
fixed `y` preserves the same density. Composition of the exact two flows
would preserve the density at any step, while their noncommutation still
causes transient error. A symmetric alternative uses half OU at the start,
half conservative kick, full `y` drift, half kick at the end and half OU
there. The two kicks and drift are velocity Verlet and do not exactly
conserve `H`. Under smoothness and finite-time moment bounds a symmetric
generator splitting gives a formal weak second-order expansion for smooth
observables, with coefficients that can grow with gradient and relaxation
rates. It gives no uniform stiff-limit or threshold-crossing error guarantee.
Using the transform in a real column also costs an integral and inverse map
or local approximations, renewed for changing weather. [Leimkuhler and Matthews (2013) · Talay and Tubaro (1990)](#bibliography)

Two counterexamples explain the competing errors.

1. **Frozen joint OU can unmix a stationary release.** In `y`, let `L` be the
   generator and freeze `D` and `λ` at the starting `y` for a joint step.
   For observable `q`, the frozen second generator application minus the
   full `L²q` is `q² λ′−q D′`. Thus for smooth equilibrium release the
   one-step mean-`q` difference starts at `h² E_π[λ′]/2`. In the registered
   dimensionless column `λ=1+0.6 sin(y)`, so the coefficient is
   `0.3 E_π[cos(y)]≈0.099`. At very large `h` the frozen conditional
   Gaussian displacement has variance growing linearly in `h`. On the
   circle its position law approaches uniform despite the nonuniform
   target. Exact stochastic integration of the frozen operator does not
   eliminate the freezing error.
2. **Equilibrium preservation can coexist with wrong transport.** For
   homogeneous unit-variance `q`, the symmetric split preserves the
   stationary law of `q` and uniform position on a circle. Unwrapped
   displacement in a step is `h q_mid`, with variance `h²` even for
   `h≫T`. Consecutive midstep velocities have correlations `a^k` at lag
   `k`. Summing the resulting geometric series gives long-time diffusivity
   `h(1+a)/(2(1-a))`, in `y` coordinates, versus `T` for the integrated OU.
   Their ratio `r coth(r/2)/2` grows without bound as `r` increases. Exact
   equilibrium or a small error in velocity moments can miss this error.

Changing step duration based on state brings another distinction. To leading
order an update counted per step with duration `h(z)` has generator `h L`
and invariant sampling weighted by `1/h` relative to physical-time sampling,
under a smooth positive duration and an ergodic target. Sampling at equal
physical times avoids that counting artifact but does not undo errors from
finite state-dependent discretization. Wilson and Flesch showed that a
local time step based on a timescale gradient could itself bias trajectories.
FLEXPART uses adaptive steps to resolve local changes, a different argument
from proving stationarity for that adaptive scheme. [Wilson and Flesch (1993) · Brickman and Smith (2002)](#bibliography)

## Bounded numerical evidence

The [registration](stochastic-integrators-826/registration.md) was committed
at `b4c5e70a` before the run. The [script](stochastic-integrators-826/diagnose.py)
and [full results](stochastic-integrators-826/results.json.txt) contain the seed
policy, all contrasts and interval assessments. Reproduce with Python 3.12
from the repository root. The program writes JSON to standard output.

```sh
python docs/research/stochastic-integrators-826/diagnose.py
```

### Homogeneous check

Composition of two half transitions matched the full mean and covariance
to a maximum relative difference of `9.66e-14` over `h/T=1e-10…64`.
Stationary variance divided by the ballistic formula was `0.999999999967`
at `1e-10`, and divided by the diffusive formula was `0.984375` at 64,
with the expected `1−1/64` finite-time correction. Every registered sampler
interval for unbounded and clipped noise lay inside its law-specific band.
Those bands are too broad to distinguish a 0.50% variance change on their
own. The independent computation of the clipped variance gives that effect.

The ratios below compare conditional displacement variance and covariance
with terminal velocity (in that order) to the exact Gaussian OU values.
The discrete control isolates the frozen arithmetic; it does not invoke
FLEXPART or model its adaptive schedules.

| `h/T` | Exact velocity, endpoint displacement | Exact velocity, trapezoid | Clipped discrete, one step | Clipped discrete, four substeps |
| ---: | ---: | ---: | ---: | ---: |
| 0.1 | 2.93 / 2.00 | 0.732 / 1.00 | 3.22 / 2.20 | 1.42 / 1.27 |
| 1 | 2.57 / 2.16 | 0.643 / 1.08 | 2.56 / 2.15 | 1.56 / 1.48 |
| 4 | 3.15 / 4.15 | 0.788 / 2.07 | 3.14 / 4.13 | 1.28 / 1.59 |

### Periodic column

The smooth synthetic column uses `z=y+0.35 sin(y)`, `σ=dz/dy`,
`ρ=exp(0.7 cos(y))/σ`, and `T=1/(1+0.6 sin(y))`, with dimensionless
reference units, periodic profiles and unwrapped displacement. The sampled
stationary target has `E[cos(y)]=0.3301773…` and `E[q²]=1`. Point release
uses the `1/64` Euler ensemble as a numerical comparator. Its coupled
`1/32−1/64` differences were `−0.00070`, `−0.00510`, `−0.00904` and
`+0.000061` for the registered point metrics, with all four intervals
inside their refinement bands. This bounds observed refinement differences
at those resolutions, without a rigorous residual-error bound to the SDE.

The table gives representative contrasts (candidate minus comparator).
Intervals are marginal 95% Student intervals over 16 batches of 1,024 per
release. `Within / outside / inconclusive` counts cover all four registered
metrics per release. The transient cross moment `E[qΔz]` and second moment
`E[Δz²]` use unwrapped physical-coordinate displacement in reference units.

| Scheme | `h` | Equilibrium `ΔE[cos y]` [interval] | Equilibrium counts | Point `ΔE[Δz²]` [interval] | Point counts |
| --- | ---: | --- | --- | --- | --- |
| Joint OU | 2 | −0.186 [−0.197, −0.175] | 0 / 4 / 0 | −0.193 [−0.252, −0.133] | 1 / 1 / 2 |
| Joint OU | 1 | −0.101 [−0.111, −0.091] | 1 / 2 / 1 | −0.175 [−0.236, −0.114] | 2 / 1 / 1 |
| Joint OU | 0.5 | −0.053 [−0.066, −0.040] | 2 / 1 / 1 | −0.075 [−0.164, +0.014] | 2 / 0 / 2 |
| Joint OU | 0.25 | −0.028 [−0.042, −0.013] | 3 / 0 / 1 | −0.044 [−0.112, +0.024] | 3 / 0 / 1 |
| Joint OU | 0.125 | −0.017 [−0.027, −0.007] | 4 / 0 / 0 | −0.021 [−0.106, +0.064] | 4 / 0 / 0 |
| Symmetric split | 2 | −0.245 [−0.257, −0.234] | 0 / 4 / 0 | +4.485 [+4.306, +4.664] | 0 / 3 / 1 |
| Symmetric split | 1 | −0.065 [−0.077, −0.054] | 3 / 1 / 0 | +1.136 [+1.045, +1.226] | 0 / 3 / 1 |
| Symmetric split | 0.5 | −0.027 [−0.037, −0.017] | 3 / 0 / 1 | +0.265 [+0.175, +0.355] | 2 / 1 / 1 |
| Symmetric split | 0.25 | −0.003 [−0.012, +0.006] | 4 / 0 / 0 | +0.139 [+0.043, +0.234] | 3 / 0 / 1 |
| Symmetric split | 0.125 | −0.001 [−0.012, +0.011] | 4 / 0 / 0 | +0.039 [−0.049, +0.126] | 4 / 0 / 0 |

The omitted-drift control changed `E[cos(y)]` by `−0.322` [−0.330, −0.314]
at `h=0.125`. Frozen OU gave `E[qΔz]` biases of `−0.201` [−0.233, −0.170]
and `−0.183` [−0.231, −0.135] at `h=2` and 1, respectively. Their
halving comparison lay within the diagnostic band for all four point
metrics, even though both cross moments lay outside relative to the
comparator. At `h=0.125` the largest local `h/T` in the column is 0.20.
Both schemes came within all chosen bands there, with residual bias still
resolved in the frozen cosine moment. Because there is one profile, one
point source, two observation horizons and finite Monte Carlo precision,
these results establish neither a universal safe step nor convergence order.

## Other approaches and failure conditions

| Approach | What could make it useful | Reason to retain, defer or reject |
| --- | --- | --- |
| Exponential update with endpoint or trapezoidal displacement | One random variate per component and cheap position update. | Reject as a general coarse transition. The homogeneous conditional covariance and variance tests already distinguish both rules. |
| Joint exponential with profile prediction or weak two-stage corrector | Minier et al. use exponential linear updates and weak predictor/corrector ideas in a two-phase Lagrangian setting. A second evaluation can reduce freezing error in smooth regions. | Retain as research. The noise used in the predictor and corrector needs a derived joint law and a weak-order check. Adding an independent kick or simply evaluating at a predicted midpoint can bias diffusion. More evaluations can consume the saving. |
| Symmetric split or invariant-corrected split | A symmetric deterministic map and exact local OU can improve stationary statistics. A suitable Metropolis correction with momentum reversal can target the prescribed invariant for an autonomous column. | Useful control for well-mixedness. The proven stiff dispersion defect and measured point-release bias rule out substituting the tested split at large steps. Rejection changes transient dynamics and adds cost, even if it gives exact equilibrium. |
| Separate slow meteorology and fast stochastic clocks | Reuse a weather bracket and horizontal weights. Use multiple joint steps per weather refresh or refresh turbulence profiles more often than full meteorology. | Plausible if wind and density are demonstrably smooth along the path. Needs an error test for delayed wind, density and operator sampling. Coarsening either clock can change transport even with exact local velocity. |
| Bounded adaptive or quantized clocks, and grouping at identical clocks | Regular scheduling and finite work. Grouping by original proposed steps can preserve the original event sequence. | Distinguish schedule-preserving grouping (#825) from changing durations. Quantization changes transition and sampling laws and can add timestep bias. Extra queues and loss of weather locality may outweigh divergence savings. |
| Position-only diffusion or a tabulated coarse transition | In a genuine short-memory limit, a diffusion can evolve position without resolving velocity. A tabulated joint kernel might capture a narrow stationary column. | Reject as a general replacement. Diffusion loses short-time inertia, crossing histories and velocity covariance. For a stationary zero-flux column with diffusivity `K=σ²T`, a consistent diffusion drift is `K′+K ∂_z log ρ`. A table needs interpolation and memory, plus coverage of gradients, boundaries, releases and weather. Matching stationary marginals alone supplies little evidence about finite-time transport. |

The diffusion statement follows from the one-dimensional zero-current
condition `uρ−∂_z(Kρ)=0`. Deriving the limit from the kinetic model requires
scale separation, typically short mean free path relative to the profile
variation scale, a velocity relaxation layer for new releases, and a
separate boundary analysis. Hottovy et al. derive noise-induced drifts in
a small-mass limit with state-dependent friction. Their result supports
checking the limiting drift and its hypotheses, without qualifying a
FLEXPART limit. Molecular sampling work likewise concerns equilibrium or
pathwise accuracy under specific perturbations, with no evidence of ABL
transient accuracy. [Minier et al. (2003) · Bou-Rabee and Vanden-Eijnden (2010) · Hottovy et al. (2015)](#bibliography)

**Boundary and regime envelope.** A terminal draw contains no information
about a first hit, multiple hits or time on either side of an interface.
The integrated OU bridge has memory and differentiable position, so a
Brownian-position crossing rule for overdamped diffusion cannot be directly
reused. The original applies a displacement modulus and a reflection/sign
update within each substep, then handles mean motion, near-ground behavior
and above-PBL handoff. A conservative specular kinetic wall can preserve
the continuous zero-flux invariant because `p(z,q)=p(z,−q)` at the wall.
This is a different proof from reproducing the original finite-step rule.
Even for a mathematically conservative endpoint update, residence-time and
deposition operators can change. Equal particle mass is conserved by the
idealized transport here because each particle is retained at unchanged
weight, including periodic crossings. Stable layers, surface gradients,
transitions near mixing height, wind-frame rotation and unstable Gaussian
profiles require separate tests. Skewed CBLFLAG=1 and above-PBL turbulence
have different closures. A published reflected-diffusion convergence result
for smooth oblique reflection does not establish a rate for this kinetic wall.
[Wilson and Flesch (1993) · Bossy et al. (2004) · Cassiani et al. (2015)](#bibliography) · [#62](pbl-vertical-boundaries-62.md) · [#757](turbulence-wind-frame-757.md)

**Time direction.** In the pinned Gaussian branch the stochastic elapsed
duration stays positive and the density term keeps its sign in either run
direction. Mean resolved travel carries the signed time and the operator
ordering has its own source semantics. In the static continuous column the
Hamiltonian generator is antisymmetric in `π_y φ` and OU is symmetric.
Reversing velocity conjugates the stationary generator to its adjoint in
that measure. This gives a route to derive a stationary backward kernel
with the relevant velocity convention. Time-varying, compressible and
operator-split source–receptor transport need a separate derivation. Future
validation needs both the forward observables and backward residence/sensitivity
with common clocks and matched release states. [Thomson (1987), §§3.4–3.5](#bibliography) · [#630](turbulence-timestep-630.md) · [#625](density-drift-625.md)

## GPU work estimates and qualification decision

For `L` original local starts in a synchronization interval and IFINE 4,
the source uses `L` full Hanna profiles, up to `3L` short profiles, `L`
vertical weather/density samples with horizontal/temporal reuse, and
`6L` consumed normal variates across three components, plus cursor wraps
and the vertical draw-group gaps. Its vertical control loop has `4L`
updates and may diverge by lane. The retired R1 original traces imply
mean `L` of about 8.3, 17.0 and 30.6 per 300 seconds for realized neutral,
unstable and stable conditions respectively. At CTL 5 and IFINE 4 a 300 s
interval has a structural bound of 300 local calls and 1,200 inner
updates due to the integer 1 s floor. These counts characterize the
traced work, without predicting frequency in an admitted workload.
[Work counts, finite bounds and lane padding in #630](turbulence-timestep-630.md)

| Hypothetical schedule | Weather/profile work | Arithmetic and random work | Execution and storage |
| --- | --- | --- | --- |
| One joint vertical update per original local interval | `L` weather/density samples and `L` full profiles. Short-profile refresh is dropped, an approximation unless constant. | `4L` normals across vertical/horizontal if horizontal stays discrete. Each joint step needs an exponential, stable small-argument functions, two square roots and a correlated transform. | Removes the inner loop under its assumptions. The adaptive outer lane loop and boundaries still diverge. Holding the local schedule fixed for attribution requires an external schedule or prescribed replay. |
| `K` common full-vector joint intervals | `K` local samples and `K` full profiles at start points, with cost for any probes, guard data or coefficient refresh. | `6K` normals, three independent two-dimensional factors under frozen diagonal forcing. If `K=L`, variate count alone gives no reduction. | Bounded work and regular loop counts for live lanes. Memory benefit depends on weather level traffic and whether one dispatch can retain private state. |
| `K` symmetric split intervals | Two endpoint profile uses per step, with potential reuse across adjacent steps at the shared state. Transform and inverse may need tables or another profile evaluation. | Two scalar Gaussian kicks per vertical step, two exponential scale evaluations and forces. Adjacent half relaxations can combine when coefficients and stochastic semantics agree and no observation uses the intermediate state. | Uniform schedule. Requires extra state and coordinate conversion. Register pressure needs measurement. Stiff-limit position accuracy can force small steps despite stable velocity. |
| Quantized or event-assisted joint steps | Local sampling varies with accepted step and refinement count. | Adds rate/crossing checks, possible intermediate samples, and a deterministic work bound for subdivisions. | Grouping can add at least one resident 32-bit index (4 MB per million slots) and histogram/scatter synchronization. In-lane loops trade memory traffic for padding, branch divergence and private state. |

Coarsening has value only when fewer profile or interpolation evaluations,
less lane padding, or fewer particle-state loads and stores outweigh the
additional arithmetic and guards. Uniform fixed stages simplify addressing.
Bounded groups or refinement require a collision-free identity based on
particle ID, synchronization index, interval or refinement identity,
component and noise purpose, independent of lane order, sorting, cohorts and
dispatch splits. A rejection-based step that resamples a failed proposal can
change the accepted law. Adaptive refinement would need a conditioned noise
construction or a step rule based on pre-step information. A feasible GPU
path must retain resident weather and state, bound finite work by explicit
progress and depth limits, and fail closed on invalid coefficients, clocks
or unfinished intervals. Increased live state for covariance, predicted
profiles or boundary handling could reduce occupancy or cause spills. No
device, dispatch, bandwidth, occupancy or end-to-end times were measured.
[GPU execution contract](../GPU_CONTRACT.md)

**Recommendation.** Keep #630's registered comparison as the basis for the
M3 timestep decision. If a separate model research issue is opened, start
with a joint OU interior transition at the same local refresh times to
attribute the effect of replacing the inner integration alone. A later
coarsening experiment should choose steps from physical excursion relative
to variation lengths of `σ`, `λ` and `ρ`, available vertical levels and the
distance to a boundary, and should account for resolved advection as well.
An initial bound can use a declared quantile of the proposed excursion and
profile variations along an envelope, with explicit remainder and a
bounded refinement strategy. A quantile is a diagnostic risk estimate and
does not prove the absence of boundary hits. Demonstrate an accuracy–cost
advantage over an ordinary fixed or adaptive comparator before extending the
supported envelope. The present evidence does not justify a coarse-step
replacement or a production adoption ticket.

Proposed qualification order for a future, independently reviewed decision:

1. Declare the target: discrete 11.2 agreement or a separately authorized
   continuous scheme. Register analytic homogeneous cases, time-varying
   prescribed coefficients, stationary mass-weighted releases and several
   point releases in smooth and sharp stable/neutral/unstable profiles.
   Isolate gradient, density, law and clock effects, verify precision over
   the full ratio range, and observe at common physical times. Include
   velocity–displacement moments, near-boundary and tail diagnostics and
   both short-time and long-time dispersion.
2. Validate physical boundaries, elapsed time, operator ordering, wind-frame
   scaling and backward transport before claiming a complete path. Requalify
   #500 arithmetic where discrete equivalence is claimed, #625 density drift
   cadence, #739 forcing and logical random addresses, #650 initialization
   and #62/#63 boundary and regime coverage where applicable. A continuous
   law change would need a scientific decision covering the differences.
3. Use admitted #151/#650 inputs for any pinned 11.2 corpus comparison.
   Preserve #630's registered arms, observation times, ensembles and
   uncertainty. Use #64's unchanged mean margin `max(50 m, 5%)`, quantile
   margin of the stricter of one output layer or 10%, 3 percentage point
   above-BLH margin and strict `<5%` halving rule unless its declared
   original-sensitivity exception is demonstrated. Hard failures and input
   audit failures bar scoring. R1 traces remain chronology and work evidence.
   [#630 registration](turbulence-timestep-630-registration.md) · [#64](https://github.com/Grodahn/flexpart-gpu/issues/64)
4. With separate authorization, prove device execution and test partition
   invariance and finite-work bounds. Register measurements for the same
   scientific envelope under the hardware lock. Count weather/profile
   evaluations, RNG blocks, divergence, spills, memory traffic and complete
   transport wall time on required adapters at equal accuracy. An isolated
   arithmetic timing can diagnose costs, while the promised saving needs a
   complete measured path.

## Bibliography

- Taylor, G. I. (1922). *Diffusion by Continuous Movements*. Proceedings of
  the London Mathematical Society s2-20, 196–212. Displacement variance
  from the velocity correlation integral. [DOI](https://doi.org/10.1112/plms/s2-20.1.196)
- Hanna, S. R. (1981). *Lagrangian and Eulerian Time-Scale Relations in the
  Daytime Boundary Layer*. Journal of Applied Meteorology 20, 242–249.
  Observed timescales and their relation to turbulence scales.
  [DOI](https://doi.org/10.1175/1520-0450%281981%29020%3C0242%3ALAETSR%3E2.0.CO%3B2)
- Hanna, S. R. (1982). *Applications in Air Pollution Modeling*. In F. T. M.
  Nieuwstadt and H. van Dop (eds.), *Atmospheric Turbulence and Air Pollution
  Modelling*, 275–310, Reidel. Empirical dispersion and turbulence
  parameterization background. [DOI](https://doi.org/10.1007/978-94-010-9112-1_7)
- Thomson, D. J. (1987). *Criteria for the selection of stochastic models
  of particle trajectories in turbulent flows*. Journal of Fluid Mechanics
  180, 529–556. §3 covers well-mixedness and related criteria, §4 discusses
  model construction. [DOI](https://doi.org/10.1017/S0022112087001940)
- Wilson, J. D., and Flesch, T. K. (1993). *Flow Boundaries in Random-Flight
  Dispersion Models: Enforcing the Well-Mixed Condition*. Journal of Applied
  Meteorology 32, 1695–1707. Reflection, transient concentration error and
  adaptive timestep bias. [DOI](https://doi.org/10.1175/1520-0450%281993%29032%3C1695%3AFBIRFD%3E2.0.CO%3B2)
- Gillespie, D. T. (1996). *Exact numerical simulation of the
  Ornstein–Uhlenbeck process and its integral*. Physical Review E 54,
  2084–2091. Joint conditional transitions, short-time expansion and
  diffusion limit. [DOI](https://doi.org/10.1103/PhysRevE.54.2084)
- Stohl, A., and Thomson, D. J. (1999). *A Density Correction for Lagrangian
  Particle Dispersion Models*. Boundary-Layer Meteorology 90, 155–167.
  Well-mixedness with height-dependent density. [DOI](https://doi.org/10.1023/A:1001741110696)
- Brickman, D., and Smith, P. C. (2002). *Lagrangian Stochastic Modeling in
  Coastal Oceanography*. Journal of Atmospheric and Oceanic Technology 19,
  83–99. Section 2h treats timestep bias in varying turbulence.
  [Publisher](https://journals.ametsoc.org/view/journals/atot/19/1/1520-0426_2002_019_0083_lsmico_2_0_co_2.xml)
- Minier, J.-P., Peirano, E., and Chibbaro, S. (2003). *Weak first- and
  second-order numerical schemes for stochastic differential equations
  appearing in Lagrangian two-phase flow modeling*. Monte Carlo Methods and
  Applications 9, 93–133. Frozen linear coefficients and weak integration
  with multiple timescales. [DOI](https://doi.org/10.1515/156939603322663312)
- Talay, D., and Tubaro, L. (1990). *Expansion of the global error for
  numerical schemes solving stochastic differential equations*. Stochastic
  Analysis and Applications 8, 483–509. Weak-error expansions and refinement
  for regular problems. [DOI](https://doi.org/10.1080/07362999008809220)
- Bossy, M., Gobet, E., and Talay, D. (2004). *A symmetrized Euler scheme for
  an efficient approximation of reflected diffusions*. Journal of Applied
  Probability 41, 877–889. Weak convergence under the paper's smooth
  reflected-diffusion conditions. [Author copy](https://www-sop.inria.fr/members/Denis.Talay/fichiers-pdf/version-publiee-euler-reflechi.pdf)
- Bou-Rabee, N., and Vanden-Eijnden, E. (2010). *Pathwise accuracy and
  ergodicity of metropolized integrators for SDEs*. Communications on Pure
  and Applied Mathematics 63, 655–696. Invariant sampling and accuracy
  of Metropolis-corrected schemes. [DOI](https://doi.org/10.1002/cpa.20306)
- Leimkuhler, B., and Matthews, C. (2013). *Rational Construction of
  Stochastic Numerical Methods for Molecular Sampling*. Applied Mathematics
  Research eXpress 2013, 34–56. Splitting and invariant-measure error in
  Langevin dynamics. [DOI](https://doi.org/10.1093/amrx/abs010)
- Hottovy, S., McDaniel, A., Volpe, G., and Wehr, J. (2015). *The
  Smoluchowski–Kramers Limit of Stochastic Differential Equations with
  Arbitrary State-Dependent Friction*. Communications in Mathematical
  Physics 336, 1259–1283. State-dependent friction and induced drift in
  a limiting diffusion. [DOI](https://doi.org/10.1007/s00220-014-2233-4)
- Cassiani, M., Stohl, A., and Brioude, J. (2015). *Lagrangian Stochastic
  Modelling of Dispersion in the Convective Boundary Layer with Skewed
  Turbulence Conditions and a Vertical Density Gradient: Formulation and
  Implementation in the FLEXPART Model*. Boundary-Layer Meteorology 154,
  367–390. Skewed velocity PDF and density-aware drift.
  [DOI](https://doi.org/10.1007/s10546-014-9976-5)
- Pisso, I., and co-authors (2019). *The Lagrangian particle dispersion
  model FLEXPART version 10.4*. Geoscientific Model Development 12,
  4955–4997. §2.1 describes boundary-layer turbulence and skewness.
  [DOI](https://doi.org/10.5194/gmd-12-4955-2019)
- Bakels, L., and co-authors (2024). *FLEXPART version 11: improved
  accuracy, efficiency, and flexibility*. Geoscientific Model Development
  17, 7595–7627. Appendix A2.2 describes turbulence and adaptive stepping
  for the model family. The pinned 11.2 source defines the discrete reference.
  [DOI](https://doi.org/10.5194/gmd-17-7595-2024)
