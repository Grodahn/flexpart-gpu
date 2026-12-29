# Zero surface-stress pairs: contract and originals of FLEXPART 11.2 (#649)

Research and contract for [#649](https://github.com/Grodahn/flexpart-gpu/issues/649). It decides E-2 of the
[PBL migration inventory](../pbl-turbulence-meteorology-migration.md#part-e--open-scientific-decisions).
The implementation is in #113 P5; its device result is [below](#device-result-113). There is no parity verdict.

**Result**

- The ECMWF reader of 11.2 replaces a cell with zero in **both** stress components by the mean of its
  neighbours, component by component, **in place**. Later cells use values that were filled before.
- A cell stays zero if all neighbours are zero when the scan reaches it. That zero is a value: `u*` is 1e-8 m/s.
- Owner: the first step of the PBL derivation **for each source analysis**, on the GPU ([#113 P5](../pbl-turbulence-meteorology-migration.md#p5-derive-the-diagnostics-at-source-times-and-interpolate-the-derived-quantities)).
  It is no provider decoding and no part of the time interpolation. The decoder keeps the raw zeros.
- No analysis of the two real datasets has a pair: 11 of stage B and 171 of Europe.

Evidence level: the unmodified original reader on prescribed GRIB records, and on the 11 complete stage B files.

## Source crosswalk

Original: `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment `resolute-eccodes-2.34.1`.
Lines without a file name are in `windfields_mod.f90`.

| Step | Lines | Rule |
| --- | --- | --- |
| Availability | 1886-1887, 2175-2213 | `hflswitch` is true if any heat flux value is not zero. `strswitch` is true if any value of either stress component is not zero |
| Storage | 1876, 2193-2213 | `ewss` and `nsss` are local binary32 arrays. They are never initialised |
| Global grid | 2311-2317 | the duplicated column is made before the fill |
| Condition of the fill | 2372 | both switches are true. Otherwise no cell is filled |
| Order | 2373-2374 | columns from west to east, in each column rows from south to north |
| Predicate | 2375 | `ewss == 0` and `nsss == 0`, tested with the values that the scan has written so far |
| Interior cell | 2376-2380 | sum of 8 neighbours / 8, for each component |
| Corner, edge | 2381-2405 | sum of the 3 or 5 existing neighbours / 3 or 5 |
| Magnitude | 2407 | `sfcstress = sqrt(ewss**2 + nsss**2)`, directly after the fill of the same cell |
| No flux data | 2412-2438 | the profile method replaces stress **and** heat flux in **every** cell |
| Consumer | `getfields_mod.f90:979-981`, 1703-1736 | `calcpar` once for each analysis: `ustar = max(sqrt(sfcstress/rho), 1e-8)` |
| Chronology | `getfields_mod.f90:188-198, 250-261, 272-282` | `readwind`, then `calcpar`, for each memory slot. Only the derived fields are interpolated in time |

Neighbours are added in the order of the source; `INTERIOR` and `BORDER` in
[the replay](../../scripts/turbulence/zero_stress.py) list it.

Details that decide the result:

- Zero neighbours count in the mean. They are not skipped, and the divisor stays 8, 5 or 3.
- There is one scan. A cell that stays zero is not visited again.
- One nonzero cell in the south-west corner fills a whole grid of zeros. The same cell in the north-east
  corner fills only four cells. The direction of the scan is therefore part of the result.
- Neighbours can cancel. Then the pair was processed and is still zero.
- The components are averaged, not the magnitudes.
- Negative zero is zero. A value of 1e-30 is not, although its square underflows and the magnitude is zero.

## Original cases

[Registration](../../fixtures/turbulence/zero-surface-stress-649-v1/registration.json), written before the first run;
[report](../../fixtures/turbulence/zero-surface-stress-649-v1/report.json);
[receipt](../../fixtures/turbulence/zero-surface-stress-649-v1/oracle.json).

The [driver](../../scripts/turbulence/zero_stress_oracle.f90) appends prescribed records 146, 180 and 181 to the synthetic
prepared analysis (5 x 4 cells) and calls `gridcheck_ecmwf` and `readwind_ecmwf`. It has no stress formula.
The filled components are local to the original, so only the magnitude can be observed. The two cases with
one component of zero everywhere show each component mean alone.

| Case | Shows |
| --- | --- |
| `no-zero`, `one-component` | nothing is filled |
| `isolated`, `corners`, `edges` | 8, 3 and 5 neighbours |
| `cluster`, `corner-cluster`, `zero-neighbourhood` | in-place order; cells that stay zero |
| `single-source-first`, `single-source-last` | direction of the scan |
| `cancelling`, `signed-zero`, `eastward-only`, `northward-only` | predicate and component means |
| `missing-cell` | the original has no test for missing cells: it keeps 9999 N/m² |
| `absent-stress`, `absent-heat-flux` | profile method. Both give the same stress and heat flux |

Results:

- The documented rule, evaluated in binary32 from the decoded words, gives **every word** of the original
  in all 15 cases that use the fluxes. Two runs are byte-identical.
- Each of the seven wrong rules fails in its registered case: no fill, simultaneous fill, scan by rows, mean of magnitudes,
  any component zero, only nonzero neighbours, repeated scans.
- Stage B: 11 analyses with 9801 cells each, no pair, and every magnitude word equal. The decoded components
  equal the [digests of #624](../../fixtures/meteorology/prepared-flex-extract-v1/stage-b-fluxes.json).

- Europe (`20b0f148…`, 171 analyses, 47489 cells each): a local count with the ecCodes Python bindings, on files with the hashes of the
  dataset manifest, found no pair and 206 cells with **one** component of zero. These must stay as they are. The original did not read
  this dataset here.

One registered criterion was amended after the first run. It concerns only how exactly GRIB packing carries the prescribed
decimals; the registration names it.

### Outside the envelope

| Branch | State |
| --- | --- |
| Only one of the records 180 and 181 in the file | The original uses uninitialised memory. There is no reference result, and no case was made |
| Global grid | Source only. The rule is not cyclic, so the duplicated edge columns can become different. The decoder rejects global grids |
| Nests | Source only, 3615-3709: **no fill**, and `strswitch` looks at the northward component alone |
| GFS | Source only, 3196-3199 and 3330: stress is not read and nothing is filled |
| Providers that 11.2 does not read, such as ICON-EU | Not decided here. #303 or its successor must qualify it |

## Decision E-2: owner

**The fill belongs to the PBL derivation for one source analysis. It is its first step.**

| Candidate | Decision |
| --- | --- |
| Provider decoding (#624) | No. The zeros are what the file says. The original fills after all records are read, and only for the magnitude that `calcpar` consumes. A filled canonical component would hide the raw value and could not be compared with an independent decode |
| Time interpolation (#120, #74, #89) | No. A blend of a zero pair and a nonzero pair is not zero, so the predicate is lost |
| Diagnosis of a time step from blended inputs (P4 as it stands) | No, for the same reason |
| Sampled or cropped grids (#76, #171) | No. The rule needs the complete grid and its edges |
| **Derivation at the source time (P5)** | **Yes.** `readwind` and `calcpar` run once for each analysis, before any time interpolation |

### Contract v1

| Item | Rule |
| --- | --- |
| Input | canonical `surface_stress_eastward` and `surface_stress_northward` of **one** analysis: `Instantaneous`, N/m², binary32, complete regional source grid, i from west, j from south. Only the ECMWF reader class |
| Precondition | all values finite; neither the heat flux nor the stress pair is zero everywhere |
| Rule | the crosswalk above: predicate, neighbours, order, one scan, then the magnitude |
| Output | stress magnitude in N/m² for `u*`. It is a derived field. The canonical components stay as decoded |
| Provenance | contract `zero-surface-stress-649-v1`, identity of the source analysis, number of zero pairs before, number of zero magnitudes after |
| Exactly once | the magnitude has one producer. Nothing else fills, and a filled component never returns to a snapshot |
| Placement | GPU. The production path has no host fill |
| Cost | no buffer and no dispatch for an analysis without a pair. The count is known at decoding |

### Zero, missing, invalid

| State | Original | Canonical path |
| --- | --- | --- |
| One component zero | value | value |
| Both zero in a cell | filled | raw zeros stay in the snapshot and are counted; filled only by the owner |
| Still zero after the fill | value, `u*` = 1e-8 m/s | value. It must not select a fallback |
| Both zero everywhere, or heat flux zero everywhere | profile method for all cells | `AbsentFlux` error |
| Record missing | profile method, or undefined if one stress record is there | `MissingRecord` error |
| Missing cell in a record | used as 9999 N/m² | error: the header must say that there is no bitmap |
| Not finite | used | error |

The profile method for absent fluxes is not part of this contract. #63 owns it.

## Handoff to #113

| Obligation | Package | Requirement |
| --- | --- | --- |
| Z-1 | P4 | An analysis with at least one zero pair ends the preparation with an error that names #649. No substitution. `unfilled_zero_stress_cells` in the decoder provenance counts the pairs. **Replaced** by Z-2 and Z-3 |
| Z-2 | P5 | Implement contract v1 as the first step at each source time, then remove the refusal of Z-1. Run the 15 cases on a device and stage B as control. **Done** for the cases; stage B has no pair, so the fill does not run there, and it was not run on a device |
| Z-3 | P5 | `pbl_diagnostics.wgsl` takes a stress of zero for a missing one and estimates `u*` from the 10 m wind. On the canonical path a zero that remains after the fill is a value and gives the floor of `u*`. A missing field is an error before the dispatch. **Done**, with the floor 1e-4 m/s of the candidate; #667 owns the difference to 1e-8 m/s |

Production admission of `Standard` mode on canonical weather (P7) needs Z-1 at least.

Notes for Z-2:

- **Order on a GPU:** the cells with equal `2i + j` do not depend on each other. Working through these groups in
  increasing order gives the words of the scan. This is checked for all cases and for 4095 patterns on
  a 4 x 3 grid. A serial scan in one invocation is also correct. A simultaneous fill is wrong.
- **Predicate:** test the bits (`bits & 0x7fffffff == 0`). WGSL may flush subnormal values, so a comparison could
  fill a cell that the original keeps.
- **Accuracy:** WGSL division and square root are not correctly rounded. P5 registers its rule before the first device value, and
  cells that are filled or stay zero must match exactly. The [device rule](../../fixtures/turbulence/zero-surface-stress-649-v1/device-registration.json) does this.
- **Input:** `fixtures/turbulence/zero-surface-stress-649-v1/output/*.txt`: per cell i, j, then as binary32 words the decoded eastward and
  northward stress and heat flux, the original magnitude and the original heat flux (positive downward).

## Device result (#113)

Implementation: [`surface_stress_fill.wgsl`](../../src/shaders/surface_stress_fill.wgsl), bands of columns in the order of the scan, one invocation for each band.
All 15 cases meet the registered rule. On the MX150 (Vulkan, driver 582.42) the largest difference is 0.113 of its bound; WARP gives
the words of the original.
Filled cells, zeros and the unchanged words of all other cells are exact.

A band must stay below 65,535 loop iterations. Mesa's software drivers count all loops of an invocation together and then end them
without an error (`LP_MAX_TGSI_LOOP_ITERATIONS`, Mesa 23.2.1). On Lavapipe a scan of 361 x 131 cells in one band stopped at column 50
and left 14,844 later cells unfilled that the original fills; bands of 100 columns failed in the same way, small bands not. A count in which every cell
pays for its eight neighbours, also if it needs no fill, gives this position to 45 iterations. The host therefore plans 10 iterations for
a cell and at most 32,768 for a band. It refuses an analysis whose single column needs more (3,277 rows).

[Test](../../src/gpu/meteorology/zero_stress_fill_tests.rs): `cargo test --lib zero_stress_fill_tests -- --nocapture --test-threads=1`.
Level: isolated kernels against the original reader.

## Repeat

Offline, no Docker: `python scripts/turbulence/test_zero_stress.py`. The oracle gate runs the original again and
compares the committed output ([`gate_oracle.py`](../../scripts/gate_oracle.py), group `zero-surface-stress`).

New record, with the [verified build](../reference-environment.md#build-and-execution) and the prepared stage B of #623. Run it for two directories:

```bash
python scripts/oracle_routine_probe.py view --build-status target/oracle-11.2/build-status.json --output target/zero-stress/view
mkdir target/zero-stress/run-1
python scripts/turbulence/zero_stress.py members "$FLEXPART_DATA_ROOT/Prepared/ERA5/m1-scale-b-pbl-fluxes" target/zero-stress/run-1
python scripts/oracle_routine_probe.py run --view target/zero-stress/view --output target/zero-stress/run-1 -- bash /workspace/flexpart-gpu/scripts/turbulence/zero_stress_oracle.sh
python scripts/turbulence/zero_stress.py record --view target/zero-stress/view target/zero-stress/run-1 target/zero-stress/run-2
python scripts/turbulence/zero_stress.py report
```
