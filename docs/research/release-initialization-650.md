# Initial turbulent velocity of a release (#650)

Phase 1 of [#650](https://github.com/Grodahn/flexpart-gpu/issues/650): what FLEXPART 11.2 does to the turbulent velocity of a
released particle, and how a later candidate will be judged. There is no candidate here, no device result and no parity
verdict. When this report was written, the production release started with zero turbulent velocity. The implementation and its
evidence are in the [handoff](release-initialization-650-handoff.md).

- **Reference.** FLEXPART 11.2, commit `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment `resolute-eccodes-2.34.1`,
  `eta=no`, CTL >= 0.1, CBLFLAG 0, unmodified routines.
- **Registration.** [`registration.json`](../../fixtures/turbulence/release-ensemble-650-v1/registration.json), committed in
  `dcb787cd` before the first output: cases, metrics, false-alarm level, wrong rules and candidate rules.
- **Evidence level.** Isolated original routines on synthetic fields. "Source" below means read, not run.

## Rule of the original

| Step | Rule | Source | Evidence |
| --- | --- | --- | --- |
| When | Once, if the release time is the current time, and for every living particle at model time 0. After release and convection, before `advance` of the same interval | `timemanager_mod.f90:353,368-370,473-478,516` | Three model runs of #630: 2500 particles, 2500 calls, 30,000 particle intervals |
| Sign | `icbt = 1` | `initialise_mod.f90:705` | #635, here |
| Table index | One `ran3` number; `advance` draws another one for the first step | 707, `advance_mod.f90:160` | #635, here |
| Mixing height | Largest of the four grid points and both analyses, not interpolated | 734-741 | here, section P |
| Branch | In the layer if `z/h <= 1` | 743, 751 | here |
| Profile | u\*, w\* and 1/L bilinear, then linear in time; L is the reciprocal; `hanna` at the release height | 753-769, `interpol_mod.f90:722-748` | here; Hanna values #500 |
| Numbers | Three consecutive entries: u, v, w | 778-781 | #635, here |
| Scale | `u = r1 sigu`, `v = r2 sigv` in m/s, along and across the wind. `w = r3` is w/sigw, without unit | 779-781 | #635, here |
| First proposal | `INT(min(tlw, h/(2 abs(w)), 0.5/abs(dsigwdz), 600 s) / CTL)`, at least 1 s | 799-813 | #635, here |
| Above the layer | `u`, `v` = 0.3 m/s times two numbers, `w = 0`, sign 1, proposal = LSYNCTIME | 844-851 | here |

With CTL < 0.1, and with CBL on for `-h/L <= 5`, `w` is in m/s (782-792). With CBL on for `-h/L > 5` it comes from
`init_cbl_vel`, which can give NaN ([#678](https://github.com/Grodahn/flexpart-gpu/issues/678)). Both are outside the supported
branch.

**Continuation and restart (source).** A living particle keeps `u`, `v`, `w` and the sign; no weather change resets them. `restart.bin`
stores the velocities (`restart_mod.f90:98-106,231-239`). Particles that are released at the time of the restart file were not yet
initialized; the restarted run does it. A run that starts from a particle dump begins at time 0 and therefore draws
all velocities again.

## New evidence

[#635](common-release-state-635.md) already proves the arithmetic for nine releases in constant fields and the start of real model
runs. #500 owns the Hanna values. Three gaps were left. A [driver](../../scripts/turbulence/release_ensemble_oracle.f90) fills them; two
independent links and runs gave equal bytes ([receipt](../../fixtures/turbulence/release-ensemble-650-v1/oracle.json),
[report](../../fixtures/turbulence/release-ensemble-650-v1/report.json)).

| Section | Cases | Result |
| --- | --- | --- |
| T, number table | All 5,999,999 start positions | Limited to -3 and 3 (0.27 % of the entries). Mean 7.2e-4 and second moment 0.99567; the ideal values are 0 and 0.99501. This is 1.8 and 1.2 standard errors away |
| E, ensemble | Stable, neutral, unstable at 0.05, 0.2, 0.5, 0.8 and 0.95 h; 65,536 releases each | All 983,040 states have the bits of three consecutive entries times `sigu`, `sigv` and 1. All 285 registered tests pass; the smallest p-value is 0.0083 |
| P, non-uniform fields | 80 releases, 32 of them above the layer | All rows follow the table above with equal bits. The five registered wrong rules are rejected |

What follows for a candidate:

1. **The distribution is a normal one that is limited to 3 standard deviations.** Its second moment is 0.9950. The normal numbers of the candidate
   had no limit at that time (now they have, #739). The registered rule follows the original, so the initial draw needs a clamp to -3 and 3.
2. **Particles of the original share numbers.** The table has 6,000,000 entries. The 983,040 releases use only 904,970 different start positions.
   For many more particles than table entries, the mean of the original does not converge to 0 but to the mean of the table. This limits every
   comparison with very large original ensembles (#64).
3. **The initial number and the first step are independent draws.** A candidate must not reuse a number of the transport.

## Metrics for the candidate

The candidate is compared with the ideal limited normal distribution, not with the accidental moments of the table. One cell is one
profile and height with 65,536 particles.

| Test | Number | Finds |
| --- | ---: | --- |
| Mean, second moment | 90 | shifted or wrongly scaled numbers, also by the sigma of another height |
| Shape, chi-square over 34 classes | 45 | another distribution |
| Products of two components, also of their squares | 90 | shared numbers of u, v and w |
| Products of consecutive logical IDs | 45 | shared numbers of two particles |
| All cells together: mean, second moment, product with the first local step | 15 | small errors, reuse of a transport number |
| Range, without probability | - | a number above 3 (1 + 1e-4) |

- **False alarms.** A correct implementation fails for one of 1000 keys. This level is a convention. Each of the 285 tests gets 0.001/285 = 3.5e-6. One
  declared key is evaluated once. A failed test is a finding; there is no second key.
- **Sensitivity**, with probability 0.99: a mean of 0.027 sigma or a sigma error of 1.9 % in one cell, 0.007 sigma and 0.49 % in all cells together. A smaller
  error of sigma is the task of the arithmetic rule (1e-4 relative, #500).
- **Check of the metrics.** 400 [simulated](../../fixtures/turbulence/release-ensemble-650-v1/calibration.json) correct implementations gave 114 of 114,000 p-values below 0.001 (expected 114) and no
  false alarm. All eight registered wrong implementations are rejected. Numbers without the limit are found only by the range rule, not by the tests.
- **Other rules**: arithmetic with prescribed numbers, addresses, order and cohort invariance, "once", rejection of missing input, unchanged deterministic
  runs, software and physical adapter. They are in `candidate_rules`.

## Random addresses

[`logical_population_v1`](../logical-particle-identity.md) uses two ranges of the Philox counter, relative to the base counter, for population N:

| Range | Use |
| --- | --- |
| 0 to 2^64 | turbulence, all steps |
| 2^64 + ID | release position, one block, step 0 |
| 2^64 + N + ID | **free**: the same process with step 1 |
| 2 * 2^64 + ID | **free**: no process |
| 2^96 and above, with base counter 0 | diagnostic route of #630, not production |

**Free addresses exist; no draw of the transport has to be reused.** The test suite checks the ranges as integers up to N = 2^31. The
position block itself is no source: only its fourth number is unused, and it is drawn only for a source with its own seed. The second block of an ID is
the position block of the next ID.

One block gives four uniform numbers, so four normal numbers. Three are needed: u, v, w, in this order. The smallest option is
**one new process with one block per logical ID at 2 * 2^64, step 0**, with the run key and not with the key of the release source.

- All existing addresses and results stay. The address depends only on the logical ID, not on time, slot or cohort.
- "Step 1" of the position process needs no new range, but it gives the step a second meaning, and the contract says that this process always uses step zero.
- It needs a population with logical IDs. The historical path without one adds no offset to the base counter; it must be refused.

This is a design, not an implementation. The addresses for #643 and #630 are still open there; each needs its own range.

## Production handoff

One pass on the released batch, after its placement and before the first turbulence dispatch of the same step: sample the PBL values at the
release position and time, evaluate the Hanna profile, draw one block, limit, write `turb_u`, `turb_v`, `turb_w` and the sign. Only the
slots of the batch are written. A run without turbulence has no such pass.

| Prerequisite | Needed for | Owner | State on 2026-12-30 |
| --- | --- | --- | --- |
| Carried sign | sign 1 at release | [#640](https://github.com/Grodahn/flexpart-gpu/issues/640) | closed, adopted |
| w/sigw as state | normalized w | #500 | adopted |
| Hanna profile | sigma values | #500, [#648](turbulence-substep-500.md#original-exponents-648) | adopted, isolated kernels |
| Values at the particle: h from four points and two analyses, u\*, w\*, 1/L | profile at release | [#113](https://github.com/Grodahn/flexpart-gpu/issues/113), P6 | integrated with M3 |
| PBL fields in a weather stream run | production input | #113, P7 | integrated with M3 for one cohort, forward |
| u\*, 1/L, mixing height and w\* as in `calcpar` | correct profile values | [#667](https://github.com/Grodahn/flexpart-gpu/issues/667) | integrated with M3 |
| Release above the mixing height | second branch | [#643](https://github.com/Grodahn/flexpart-gpu/issues/643) | originals recorded, no candidate. The step of #650 must refuse such a release until then. Today it is accepted, and the turbulence moves the particle into the layer. The initial state itself does not read the tropopause ([#651](https://github.com/Grodahn/flexpart-gpu/issues/651)); the steps after it do |
| First step proposal | adaptive steps only | [#630](https://github.com/Grodahn/flexpart-gpu/issues/630) | blocked. The fixed step of the candidate does not read it |
| Turbulent velocities along the wind | meaning of `turb_u`, `turb_v` | [#757](turbulence-wind-frame-757.md#implementation) | implemented for canonical weather: both are along and across the wind, so the release writes them without a turn |

## Decision: equal initial states for #151

Two independent random draws never have equal bits. The maintainer chose option B on 2026-12-29, because it is closest to the original:
**two draws count as equal if both meet the registered distribution rule above.** Both programs run as in production. "Equal input" then means
equal distribution, not equal bits, and the ensembles of #64 must carry the additional spread.

The [input evidence check](../input-field-evidence.md#initial-turbulent-velocities-744) accepts such a pair since
[#744](https://github.com/Grodahn/flexpart-gpu/issues/744). The ensemble of the candidate needs the production initialization of #650, so no case has a
record yet.

| Considered alternative | Why not |
| --- | --- |
| A. One prescribed state for both programs | No difference at the start, but both programs need an injection, so the original run is no longer the pristine start. The production draw would need its own proof |
| C. The initial state is no input but part of the turbulence model | Only the ensembles of #64 could then find an error of the initial state, mixed with all other effects |

## Findings outside this package

The two suspected defects of the original are recorded in [#740](https://github.com/Grodahn/flexpart-gpu/issues/740), the transport numbers in
[#739](https://github.com/Grodahn/flexpart-gpu/issues/739).

- **Suspected defect of the original (source, not run).** `restart.bin` does not contain `icbt`. The type gives it no default value (`particle_mod.f90:70-71`),
  and only `init_particle` and the turbulence step assign it. After a restart, a continued particle in the layer multiplies its first vertical update by an
  undefined sign (`turbulence_mod.f90:90-151`). The candidate has no restart of particles. Nothing was corrected.
- **Suspected defect of the original (source, not run).** The restart file is written after the release of the same time (`timemanager_mod.f90:353,414-415`). The restarted
  run calls `releaseparticles` for this time again (`initialise_mod.f90:152-225`). No guard was found, so particles of a running release could be released twice.
- **Transport of the candidate, corrected in #739.** The transport numbers had no limit of 3. If the first uniform number is 0 (probability 2^-24 for each pair), the
  clamp to 1.2e-38 gave a radius of 13.2 standard deviations; the next largest is 5.8.

## Repeat

Offline, no Docker: `python scripts/turbulence/test_release_ensemble.py`. The oracle gate runs the original again
([`gate_oracle.py`](../../scripts/gate_oracle.py), group `release-ensemble`). New record, with the
[verified build](../reference-environment.md#build-and-execution):

```bash
python scripts/oracle_routine_probe.py view --build-status target/oracle-11.2/build-status.json --output target/ensemble/view
python scripts/oracle_routine_probe.py run --view target/ensemble/view --output target/ensemble/run-1 -- bash /workspace/flexpart-gpu/scripts/turbulence/release_ensemble_oracle.sh
python scripts/oracle_routine_probe.py run --view target/ensemble/view --output target/ensemble/run-2 -- bash /workspace/flexpart-gpu/scripts/turbulence/release_ensemble_oracle.sh
python scripts/turbulence/release_ensemble.py record --view target/ensemble/view target/ensemble/run-1 target/ensemble/run-2
python scripts/turbulence/release_ensemble.py calibrate   # needs numpy
python scripts/turbulence/release_ensemble.py report
```
