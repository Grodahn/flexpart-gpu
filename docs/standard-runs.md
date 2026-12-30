# Forward runs with turbulence on native weather (#113 P7)

`standard-run` runs one declared release with turbulence on a verified
[`dataset.json`](era5-datasets.md#manifest) that has surface fluxes. Every step gets the canonical bracket alone.

**This is no scientific result.** The run shows that the production parts work together on real weather. It has no
comparison with FLEXPART 11.2. These parts of the turbulence are missing or differ from 11.2, and each receipt lists them:

| Missing part or difference | Owner |
| --- | --- |
| Density drift (`density_drift: "none"`) | #625 D |
| Turbulence above the boundary layer and the way there, mesoscale part | #642, #643 |
| Tropopause height as input of the transport | #651 |
| Turbulent velocity at the release. It starts at zero | #650 |
| Adaptive turbulence time step. The number of substeps is fixed | #630 |
| Horizontal turbulent displacement along and across the mean wind. It is added as (x, y) | #757 |
| Lower limit of u\* only in the neutral profiles. It applies to all of them | #746 |

## Parts

| Part | Owner |
| --- | --- |
| Weather and PBL grids | [native weather loader](native-weather-loader.md) with `with_pbl_surface` (#667) |
| Values at the particles, turbulence | [canonical time loop](canonical-timeloop-meteorology.md#boundary-layer-values-at-the-particles-113) |
| Memory plan | [one cohort with turbulence](cohort-planning.md#one-cohort-with-turbulence) |
| Declaration, checks, receipt | [`run.rs`](../src/bin/standard-run/run.rs) |

`m1-scale-run` stays the program of the deterministic runs and is not changed. `standard-run` has one driver and one
cohort. It repeats a small part of the declaration and of the report of `m1-scale-run`. [#758](https://github.com/Grodahn/flexpart-gpu/issues/758)
owns the merge of both.

## Commands

```powershell
cargo build --release --locked --features eccodes --bin standard-run
```

```powershell
$env:WGPU_BACKEND='vulkan'; 'PROFILE','PBL_CPU','VALIDATION','COMPACTION','SOFTWARE' | ForEach-Object { Set-Item "env:FLEXPART_GPU_$_" 0 }
```

```powershell
target/release/standard-run.exe plan fixtures/scale/standard-stage-b-113-v1/workload.json $PREPARED/dataset.json out/plan
```

```powershell
target/release/standard-run.exe simulate fixtures/scale/standard-stage-b-113-v1/workload.json $PREPARED/dataset.json out/run
```

- Start it in the root of the checkout. The folder must not exist.
- `FLEXPART_GPU_SOFTWARE=0` requires hardware Vulkan, `1` requires a software adapter. Another adapter is an error.

## Workload

Schema `flexpart-gpu.standard-workload.v1`, [example](../fixtures/scale/standard-stage-b-113-v1/workload.json).
An unknown key or value is an error.

| Key in `simulation` | Meaning |
| --- | --- |
| `dataset` | `id` and `dataset_sha256`. Both must agree with the manifest |
| `start_utc`, `end_utc`, `dt_seconds` | Period. Each analysis inside of it must be at a step |
| `physics.model` | Only `gaussian_pbl_turbulence`: `CBLFLAG=0`, no convection, settling, deposition or decay |
| `physics.x_displacement_scaling` | Only `stage_local_latitude` (#743) |
| `physics.density_drift` | Only `none` |
| `physics.vertical_substeps`, `physics.philox_key` | Substeps of one step, key of the random numbers |
| `particles`, `mass_kg`, `species` | One species without settling, deposition and decay |
| `release` | Uniform box at the start of the run |

`resources` has the four budgets of the [deterministic workloads](dataset-simulations.md#memory-policy).

## Output

Exactly one report: `plan.json`, `receipt.json` or `failure.json`. A receipt exists only if

- the device accepted every step and the mass ledger passes its audit,
- all particles are finite, and the active ones lie in the domain and carry the mass of the ledger,
- the process stayed within its budgets.

The receipt compares the allocator peak with the planned peak, but a larger peak does not end the run: some adapters
round each buffer to large blocks. `particles.bin` has the complete record of every slot, 96 bytes. `ledger.json` has
all boundaries.

## Checks

| Check | Level |
| --- | --- |
| `cargo test --lib standard_native_tests -- --nocapture --test-threads=1`: equal bits with and without host fields, refusals before the release | production driver, synthetic weather |
| `cargo test --release --locked --features eccodes --bin standard-run -- --test-threads=1`: complete program, repeat, refusals | program on a small native dataset, no weather evidence |
| [Registered run](../fixtures/scale/standard-stage-b-113-v1/registration.json) on stage B | production composition on native weather. **Not run yet** |
