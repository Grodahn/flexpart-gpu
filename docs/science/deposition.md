# Deposition

Particles lose mass through two removal processes: **dry deposition** at the
surface and **wet deposition** (scavenging) by precipitation.

## 1. Dry Deposition

The dry kernel takes the deposition velocity as input. The resistance formulas, their
FLEXPART 11.2 origin and the differences are in the module documentation of
[`physics/deposition.rs`](../../src/physics/deposition.rs), which is diagnostic. For gases the
velocity is `1 / (r_a + r_b + r_c)`: transport through the surface layer, molecular diffusion
across the laminar sublayer, and uptake by vegetation, soil or water. Particles also settle.

### Deposition Layer

Only particles below `2 · h_ref` (h\_ref = 15 m by default) experience dry
deposition. The probability formulation avoids removing entire particles:

```
survival = exp(−v_d · |dt| / (2 · h_ref))
mass_new = mass_old · survival
P_dry    = 1 − survival
```

## 2. Wet Deposition

The wet kernel takes the scavenging coefficient λ as input. The diagnostic formulas in
[`physics/wet_scavenging.rs`](../../src/physics/wet_scavenging.rs) are the **FLEXPART 10.x**
scheme, not the scheme of the active reference 11.2. The module documentation describes the 11.2
scheme and lists the differences; #33 owns the replacement.

### Mass Update

```
P_wet    = gr_fraction · (1 − exp(−λ · |dt|))
mass_new = mass_old · (1 − P_wet)
```

`gr_fraction` is the precipitating area fraction at the particle's location.

## Production meteorology boundary (#114)

The production kernels sample no meteorology. They consume caller-supplied
`vdep`, `wetscav` and `grfraction` on the canonical #76/#171 particle
transaction. The CPU resistance and scavenging modules above are diagnostics
and are not used by production. Field-by-field ownership and blockers are in
[the deposition meteorology inventory](../deposition-meteorology-migration.md).

## Source Files

| File | Role |
|------|------|
| `src/shaders/dry_deposition.wgsl` | GPU dry deposition kernel (both paths) |
| `src/shaders/wet_deposition.wgsl` | GPU wet deposition kernel (both paths) |
| `src/physics/deposition.rs` | CPU dry deposition (resistance model, reference) |
| `src/physics/wet_scavenging.rs` | CPU wet scavenging (reference) |
| `src/gpu/deposition.rs` | Dry deposition dispatch |
| `src/gpu/wet_deposition.rs` | Wet deposition dispatch |

## References

- Stohl, A. et al. (2005). *Atmos. Chem. Phys.*, 5, 2461–2474 (Sections 2.5–2.6).
- Laakso, L. et al. (2003). Ultrafine particle scavenging coefficients.
  *J. Geophys. Res.*, 108(D1), 4021.
- Kyrö, E.-M. et al. (2009). Snow scavenging of ultrafine particles.
  *Boreal Env. Res.*, 14, 527–538.
