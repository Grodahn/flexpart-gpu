# Turbulent Diffusion: Langevin Equation and Hanna Parameterisation

## Overview

Turbulent transport is modelled with a **Markov-chain Langevin equation** for
each velocity component. The statistical parameters that drive the equation —
velocity standard deviations σ and Lagrangian integral timescales T\_L — come
from the **Hanna (1982)** parameterisation of the planetary boundary layer (PBL).

The formulas live next to the code that computes them. This page explains the model
and links the owners; it does not repeat the equations.

| Owner | Content |
|-------|---------|
| [`hanna_profiles.wgsl`](../../src/shaders/hanna_profiles.wgsl) | σ, dσ\_w/dz and T\_L by stability regime, FLEXPART 11.2 routine, differences |
| [`langevin_update.wgsl`](../../src/shaders/langevin_update.wgsl) | Velocity update, drift, substep order, reflection, FLEXPART 11.2 routine, differences |

The production kernel [`langevin_fused.wgsl`](../../src/shaders/langevin_fused.wgsl) computes both
in one dispatch. Validation mode and backward runs use
[`hanna_params.wgsl`](../../src/shaders/hanna_params.wgsl) followed by
[`langevin.wgsl`](../../src/shaders/langevin.wgsl). All three compile the same two owner files. The
CPU modules `src/physics/hanna.rs` and `src/physics/langevin.rs` are diagnostic counterparts.

## 1. Velocity Update

Each turbulent velocity component keeps a memory that decays with its Lagrangian time scale
T\_L and receives Gaussian forcing. For `dt / T_L < 0.5` a first-order form is used, otherwise
the exact Ornstein–Uhlenbeck solution. The Gaussian numbers come from Philox4x32-10 and a
Box–Muller transform. Each number is limited to -3 and 3, as in the original (#739).

The vertical component also has a **drift correction** (Thomson, 1987; density term after Stohl
and Thomson, 1999). Without it, particles would collect where σ\_w is small, and a well-mixed
tracer would not stay well mixed.

The vertical component is integrated as w/σ\_w, and the drift is the one that belongs to this
form. The update is split into `n_substeps` (at most 4). In each substep the particle is displaced
by w. A displacement larger than the mixing height h is first reduced to its remainder after
division by h. The particle is then reflected at most once, at the ground or at h
([comparison](../research/pbl-vertical-boundaries-62.md#reflection-adopted-641)). The next substep
uses the vertical profile at the height before this displacement, as in the original
([comparison](../research/turbulence-substep-500.md)). A reflection does not change w itself. It
reverses the sign of the complete next update, also across time steps
([comparison](../research/pbl-vertical-boundaries-62.md#sign-state-adopted-640)).

After the substeps the model top applies to the particle as it does after the wind
([owner](../../src/shaders/turbulence_model_top.wgsl),
[comparison](../research/pbl-vertical-boundaries-62.md#model-top-adopted-644)).

## 2. Turbulence Profiles

The Hanna scheme gives σ\_u, σ\_v, σ\_w, T\_Lu, T\_Lv, T\_Lw and dσ\_w/dz from the height z, the
mixing height h, the friction velocity u\*, the convective velocity scale w\* and the Obukhov
length L.

| Regime | Condition | Character |
|--------|-----------|-----------|
| Neutral | h/\|L\| < 1 | σ decays slowly with height; σ\_v equals σ\_w (Hanna Eq. 7.26) |
| Unstable | L < 0 | σ\_w follows w\*; σ\_u equals σ\_v |
| Stable | otherwise | σ decreases linearly to the mixing height |

## 3. Scope

- Above the mixing height a particle follows `turbulence_above_pbl` of the original (#643): constant
  horizontal diffusivity below the tropopause, constant vertical diffusivity above it and a band
  between both with a drift ([rule](../../src/shaders/above_layer_turbulence.wgsl),
  [comparison](../research/above-layer-transport-643.md)). Its velocities of the layer wait for its
  return. In the step in which a particle leaves the layer, the original makes one more step above
  it; the fixed step has no such part (#630). A release above the
  mixing height starts with a horizontal pair of 0.3 m/s scale and without a vertical velocity
  ([rule](../research/release-above-layer-650.md)).
- Mesoscale velocity fluctuations and the skewed convective closure are not composed; #63 owns
  the convective closure.

## References

- Hanna, S. R. (1982). Applications in air pollution modeling. In *Atmospheric
  Turbulence and Air Pollution Modelling*, ed. Nieuwstadt & van Dop, 275–310.
- Thomson, D. J. (1987). Criteria for the selection of stochastic models of
  particle trajectories in turbulent flows. *J. Fluid Mech.*, 180, 529–556.
- Wilson, J. D., Thurtell, G. W. and Kidd, G. E. (1981). Numerical simulation
  of particle trajectories in inhomogeneous turbulence. *Boundary-Layer
  Meteorol.*, 21, 423–441.
- Wilson, J. D. and Sawford, B. L. (1996). Review of Lagrangian stochastic
  models for trajectories in the turbulent atmosphere. *Boundary-Layer
  Meteorol.*, 78, 191–210.
- Stohl, A. and Thomson, D. J. (1999). A density correction for Lagrangian
  particle dispersion models. *Boundary-Layer Meteorol.*, 90, 155–167.
- Rodean, H. C. (1996). *Stochastic Lagrangian Models of Turbulent Diffusion*.
  AMS Meteorological Monographs, vol. 26, no. 48.
