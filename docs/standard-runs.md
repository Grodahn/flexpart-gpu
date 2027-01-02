# Forward runs with turbulence on native weather (#113 P7)

`standard-run` runs one declared release with turbulence on a verified
[`dataset.json`](era5-datasets.md#manifest) that has surface fluxes. Every step gets the canonical bracket alone.

**This is no scientific result.** The run shows that the production parts work together on real weather. It has no
comparison with FLEXPART 11.2. These known parts of the turbulence are missing or differ from 11.2, and each receipt lists them:

| Missing part or difference | Owner |
| --- | --- |
| Mesoscale turbulence. It is off by default in 11.2 | #763 |
| Adaptive turbulence time step. The number of substeps is fixed | #630 |
| Rest of an interval in which the wind carries a particle above the mixing height. 11.2 makes one step above the layer in it; here the particle gets no turbulence until the next interval | #630 |
| Height of the first Hanna profile of a step. It is the height after the transport, not the start height | #630 |
| Conditions of the Petterssen corrector. It runs in every step, and the displacement uses the turbulent velocity of the previous step | #630 |

A particle that starts a step above the mixing height gets the turbulence of 11.2 for that place
([#643](research/above-layer-transport-643.md)). A column without a tropopause ends the run if such a particle is in it.
A release may reach over the mixing height ([#650](research/release-above-layer-650.md)).

## Parts

| Part | Owner |
| --- | --- |
| Weather, PBL grids, air density | [native weather loader](native-weather-loader.md) with `with_pbl_surface` (#667) and `with_air_density` (#625) |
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
target/release/standard-run.exe plan fixtures/scale/standard-stage-b-650-v1/workload.json $PREPARED/dataset.json out/plan
```

```powershell
target/release/standard-run.exe simulate fixtures/scale/standard-stage-b-650-v1/workload.json $PREPARED/dataset.json out/run
```

- Start it in the root of the checkout. The folder must not exist.
- This workload releases all particles 10 m above ground. The [workload of #625](../fixtures/scale/standard-stage-b-625-v1/workload.json) (10 to 500 m), where some
  particles start above the mixing height, [runs again](#release-above-the-mixing-height).
- `FLEXPART_GPU_SOFTWARE=0` requires hardware Vulkan, `1` requires a software adapter. Another adapter is an error.

## Workload

Schema `flexpart-gpu.standard-workload.v1`, [example](../fixtures/scale/standard-stage-b-650-v1/workload.json).
An unknown key or value is an error.

| Key in `simulation` | Meaning |
| --- | --- |
| `dataset` | `id` and `dataset_sha256`. Both must agree with the manifest |
| `start_utc`, `end_utc`, `dt_seconds` | Period. Each analysis inside of it must be at a step |
| `physics.model` | Only `gaussian_pbl_turbulence`: `CBLFLAG=0`, no convection, settling, deposition or decay |
| `physics.x_displacement_scaling` | Only `stage_local_latitude` (#743) |
| `physics.density_drift` | Only `sampled_at_particle`: [density pair](research/density-drift-625.md#implementation) at the start of each step (#625). `none` is refused |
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
| [Registered run](../fixtures/scale/standard-stage-b-113-v1/registration.json) on stage B | production composition on native weather. [Result](#result-of-the-registered-run) |

## Result of the registered run

**This run is history.** It had no density drift, and its [workload](../fixtures/scale/standard-stage-b-113-v1/workload.json) is refused by the present
program. Use the revision below to repeat it. The successor is the [run with the density drift](#run-with-the-density-drift).

Two processes on 2026-12-30, NVIDIA GeForce MX150, Vulkan, driver 582.42, clean tree at `865c898ce76f649de068ca29308d7dedf7770424`,
program SHA-256 `1a60831665ce50ae1bd899af03491910c7542f583b7ead773267313db152803e`. **All registered criteria are met.**

| Criterion | Result in both runs |
| --- | --- |
| Composition | COMPLETE, 24 steps, 3 analyses, 3 PBL derivations |
| No host fields | canonical weather alone in every step |
| Mass | ledger audit passed; airborne mass = released mass = 1000.0000149 kg, nothing left the domain |
| Finite state | all 10,000 particles are finite, active and have turbulent velocities; 0.035 to 2068 m above ground, median 414 m |
| Repeatability | `particles.bin` `22fd12efd9e30f6b3ae353ceac0c240a9da068d5bf1ad1c547e21f849be28547`, `ledger.json` `7a8eb6a0458960c7e68c0e154ea3de742b4065c7d6b7ae3b3d8df602f114c316` |
| Device memory | 135,984,320 of 145,741,704 planned bytes |
| Host memory | peak of the process 372 MB and 339 MB, budget 4,000 MB |

**The host peak is above the planned host peak of 234 MB.** The plan counts the weather and the particles. Program, driver and decoder
are not in it; the declared reserve of 1,000 MB is for them.

The same revision passed on this adapter: 28 PBL and native-step tests, 12 deterministic tests, 7 plan tests, 2 regime tests (#668) and
5 program tests. A trial on WARP gave the same ledger and other particle bits, as expected between adapters.

## Run with the density drift

**These runs are history.** Since #650 the particles start with a turbulent velocity. Use the named revisions to repeat them.

The [workload of #625](../fixtures/scale/standard-stage-b-625-v1/workload.json) differs from the registered one only in `density_drift`. It was a
composition check without a registration of its own. Two processes on 2026-12-30, NVIDIA GeForce MX150, Vulkan, driver 582.42, revision `2d507dd1`.
Since the limit of the normal numbers (#739) the particles have other bits, see below the table.

| Item | Result in both runs |
| --- | --- |
| Composition | COMPLETE, all 10,000 particles active and finite |
| Mass | ledger audit passed, `ledger.json` equal to the registered run |
| Repeatability | `particles.bin` `435853ee0e2f3e70a3e1e30e325d7106f88f4015913ef7c0c854bebb170a12be` |
| Height above ground | 0.003 to 2106 m, median 406 m (414 m without the density drift). This says nothing about agreement with 11.2 |
| Device memory | 157,783,792 of 178,439,432 planned bytes. The plan has 32,697,728 bytes more: 80,000 for the lanes, the rest for density and gradient of three analyses |

With the limited normal numbers (#739), two processes on 2026-12-31 at `7036d95b` on the same adapter: `particles.bin` `02bb881fc1d81e8d39da5052be5a5e5667541b03599b9934b8554992c949752a`,
the same `ledger.json`, all 10,000 particles active and finite, the same device memory. Height 0.077 to 1924 m, median 406 m.

With the turbulence along and across the wind (#757), two processes on 2026-12-31 at `93a1b59e` on the same adapter: `particles.bin` `92d61e25fca288628b2ec62ce74a399d2fcbcf6cf8d4f9e42444337c6db143e9`,
the same `ledger.json`, all 10,000 particles active and finite. Height 0.010 to 1937 m, median 404 m. Device memory 158,023,808 of 178,679,448 planned bytes; the plan has
240,016 bytes more for the start winds and their status.

With the exit from the boundary layer (#642), two processes on 2026-12-31 at `71fe13f5` on the same adapter: `particles.bin` `9d5d3ef3c0bcdacf3ba2031b9b213e182c5d9801358e1615f7972a75e373e202`,
the same `ledger.json`, all 10,000 particles active and finite, the same plan. Height 0.010 to 3412 m, median 526 m: particles above the mixing height are no longer moved into
the layer and have only their mean displacement there. 25 particles have no turbulent velocity yet. This says nothing about agreement with 11.2.

With the turbulence above the boundary layer (#643), two processes on 2027-01-01 at `24a4c794` on the same adapter, now with the
[workload of #650](../fixtures/scale/standard-stage-b-650-v1/workload.json) (release at 10 m): `particles.bin` `6848cba6a5f5e7febe17c4e9054f163fadd8efed758a6359dd352d9ef8822d94`,
the same `ledger.json`, all 10,000 particles active and finite. Height 0.085 to 2875 m, median 521 m. `5833305b` gives `05166cd2f7b71e738635bd5ef2f04877718612c9c989c07c02e7db98f21e596f`
for this workload, and 3204 particles differ. The plan has 274,428 bytes more, 178,953,876, for the tropopause of three analyses. This says nothing about agreement with 11.2.

### Release above the mixing height

The workload of #625 (release from 10 to 500 m) again, with [the start velocity above the mixing height](research/release-above-layer-650.md). Two processes on 2027-01-02 at
`106caf1b` on the same adapter: `particles.bin` `18f4c8f5cb8b1cd6eda0b09915077509b1b2c539a9c685767a79ad99b6031501`, `ledger.json` `7a8eb6a0458960c7e68c0e154ea3de742b4065c7d6b7ae3b3d8df602f114c316`
in both, all 10,000 particles active and finite. Height 0.017 to 3438 m, median 530 m. Plan 178,953,876 bytes, allocated 158,180,880. The workload of #650 keeps its bytes. This says
nothing about agreement with 11.2.
