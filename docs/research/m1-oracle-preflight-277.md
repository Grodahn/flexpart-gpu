# Deterministic ERA5 oracle preflight (#277)

**BLOCKED.** Pristine FLEXPART 11.1 retains a PBL-dependent transport path
with `LTURBULENCE=0`. It enters that path immediately for the preregistered
10 m AGL point release. The paired #52 verdict remains
`INPUT_EQUIVALENCE_NOT_DEMONSTRATED`. The [preflight receipt][receipt]
binds the [canonical #51 case][case], staged input hashes, original source
blobs and earlier evidence. No transport execution or candidate trajectory
was used to choose the case.

## Release and time coverage

Release 16 particles at Monterfil (2.000Ã‚Â°W, 48.058Ã‚Â°N) at **1994-10-23
23:30 UTC**. The coordinates come from the [ETEX-1 source record][site].
Use one instantaneous point at 10 m AGL, passive `SPECIES_024` and 16 kg
total, 1 kg per particle. The timestamp, height and inventory define this
probe. The historical ETEX release window and inventory belong to the
observational case. `ZKIND=1` is already AGL in
`initialise_mod.f90:315Ã¢â‚¬â€œ339`. Equal start/end times release all particles
at once. Equal spatial bounds multiply the position draws by zero
(`initialise_mod.f90:189Ã¢â‚¬â€œ213,222Ã¢â‚¬â€œ274`). The mass mapping is the pinned
[#259 forward mass-mode proof][mass] (`LDIRECT=1, IND_SOURCE=1,
MDOMAINFILL=0`). No pressure-height, ASL-to-AGL or inventory conversion is
needed at release.

Use four 900 s forward transport steps, ending **1994-10-24 00:30 UTC**.
The original regional grid has 65 Ãƒâ€” 41 points, 0.25Ã‚Â° spacing, longitude
Ã¢Ë†â€™8Ã‚Â° to +8Ã‚Â° and latitude 43Ã‚Â° to 53Ã‚Â°. No nests or restart.

| Current times, UTC | Original members, UTC | Predictor and terminal coverage |
| --- | --- | --- |
| Oct 23 23:30, 23:45 | Oct 23 21:00 and Oct 24 00:00 | The 23:45 step can use 00:00 as the endpoint of the old bracket |
| Oct 24 00:00, 00:15, 00:30 | Oct 24 00:00 and 03:00 | Rotate at 00:00, advance through 00:30, and maintain the bracket for the terminal output iteration |

`readavailable` admits records within its search window. The one-day
lookback and six-hour forward allowance are acceptance bounds, with no
requirement to fill either (`readoptions_mod.f90:183Ã¢â‚¬â€œ215`,
`par_mod.f90:122Ã¢â‚¬â€œ125`). `getfields` initially requires left Ã¢â€°Â¤ current <
right and rotates whenever current reaches the right member. The retained
three-hour gaps are within the six-hour limit
(`getfields_mod.f90:149Ã¢â‚¬â€œ208,243Ã¢â‚¬â€œ288,323Ã¢â‚¬â€œ325`). Petterssen permits equality
at the old bracket's right endpoint (`advance_mod.f90:299Ã¢â‚¬â€œ306`).
`timemanager` calls `getfields` at the final time before the exit guard
(`timemanager_mod.f90:187Ã¢â‚¬â€œ218,378Ã¢â‚¬â€œ418`).
The 03:00 member is the strict-right support for the second half and the
final iteration. The verified 06:00 file is unnecessary here. No 15:00 or
18:00 weather, duplicate files, or extrapolation are required.

List exactly the three **complete.grib** envelopes in `AVAILABLE`, with
distinct paths and valid times. [#266][reader] binds each envelope to
`fort.15`, the matched surface file and the two genuine ERA5 forecast rain
members assembled in `fluxYYYYMMDDHH`. Rain remains required by the original
reader with wet deposition disabled. Forecast archives, requests, support
intervals, GRIB hashes and reader build are in the [#266 receipts][vertical].
The [#264 handoff][handoff] binds the typed snapshot and motion to those
same prepared inputs and reader arrays. All 15 retained member artifacts
(five per analysis) were independently rehashed for this preflight.

## Original operator selection

Source locations below refer to the unchanged [FLEXPART 11.1 pin][pin].
The comparison uses the [#273 mode contract][mode] and its production
predictor/corrector shader bounds.

| Operator | Original control and effective path | #273 comparison |
| --- | --- | --- |
| Petterssen | `CTL=-5, IFINE=1, LSYNCTIME=900` select fixed sync (`readoptions_mod.f90:645Ã¢â‚¬â€œ653,786Ã¢â‚¬â€œ795`). Correction requires a full step, endpoint within the buffered met pair, no predictor stop and the same grid (`advance_mod.f90:279Ã¢â‚¬â€œ334,690Ã¢â‚¬â€œ704,747Ã¢â‚¬â€œ772`). | Same predictor/corrector intent. Effective wind sampling and boundary equivalence still require evidence. |
| PBL, Hanna and Langevin | `LTURBULENCE=0` bypasses `turbulence_pbl` and zeros its turbulent velocities (`advance_mod.f90:551Ã¢â‚¬â€œ573`). `getfields` still calls `calcpar` (195, 257, 279) and floors mixing height at 100 m (1049 and `par_mod.f90:79`). `advance` interpolates that height and takes `adv_in_pbl` at the 10 m release (194Ã¢â‚¬â€œ213). Its U/V/W and density-profile interpolation (515Ã¢â‚¬â€œ545) remains active. | #273 omits PBL preparation, diagnosis, dispatch and its PBL-dependent branch. |
| Other stochastic motion | `LTURBULENCE=0` also gates the above-PBL perturbations and outer mesoscale block (250Ã¢â‚¬â€œ277, 385Ã¢â‚¬â€œ392). `LTURBULENCE_MESO=0` by pinned COMMAND default and `CBLFLAG=0` from staged COMMAND (`readoptions_mod.f90:555Ã¢â‚¬â€œ556,570,602,628Ã¢â‚¬â€œ650`). Stock initialization and advance still draw RNG even though the point geometry is invariant and these perturbations are gated (`initialise_mod.f90:231Ã¢â‚¬â€œ267,704`, `advance_mod.f90:160`). | Movement kernels do not draw from Philox in this mode. Equal RNG sequences are unnecessary for the point geometry. |
| Convection | `LCONVECTION=0` gates forward convection (`timemanager_mod.f90:368Ã¢â‚¬â€œ370`). | Disabled. |
| Wet/dry deposition and decay | Inert species parameters leave deposition flags false and decay disabled (`readoptions_mod.f90:2285Ã¢â‚¬â€œ2392`, `timemanager_mod.f90:243Ã¢â‚¬â€œ245,587Ã¢â‚¬â€œ594`). `LSUBGRID=0` disables subgrid topography, with PBL diagnosis still active. | Loss operators disabled, incompatible forcing rejected. |
| Sedimentation | `SPECIES_024` has nonpositive particle density. The non-ETA settling update requires `lsettling` **and** positive species density (`advance_mod.f90:394Ã¢â‚¬â€œ427,578Ã¢â‚¬â€œ601,708Ã¢â‚¬â€œ745`). | Zero-velocity passive gas supported. |
| Vertical transport bounds | Original non-ETA predictor and corrector reflect negative height with `min(h-eps2,-z)` (447, 645, 762). `pushpartdown` retains top placement `height(nz)-100*(nxmax/3.e5)` (871Ã¢â‚¬â€œ898). | Predictor and corrector clamp negative AGL to zero. Upper placement uses the same formula on the shared target under #198. Actual boundary activation and matched target/endpoints still require evidence. |
| Release and mass | Fixed AGL point, instantaneous, one inert species, native mass in kg. Read `MASS` then divide it across `PARTS` under the uniform correction (`readoptions_mod.f90:2443Ã¢â‚¬â€œ2448`, `initialise_mod.f90:189Ã¢â‚¬â€œ274`). | Canonical release and device ledger. Verify actual represented point and inventory before scoring. |
| Regional exit and status | `update_xy` sets `nstop` outside its regional limits (`advance_mod.f90:857Ã¢â‚¬â€œ865`), and a predictor stop bypasses Petterssen. | Explicit predictor/corrector exits and ledger retirement. Paired edge decision, time, mass and status evidence still required. |

The retained PBL path precludes equivalence by configuration. The lower
bound differs whenever a step predicts or corrects to a negative AGL
height. No occurrence or numerical size of that difference is inferred
for this case from the source audit. A future paired prerequisite must
either cover the original semantics or independently demonstrate a
justified common transport envelope with equivalent active operators,
including the original PBL wind sampling for this release. Moving the
source or changing flags after reading candidate trajectories would
invalidate the preregistration.

## Frozen comparison and replay boundary

Both sides must verify the exact source identities in the receipt. The
original uses `eta=no` and its own read/height transform on the assembled
GRIB. The candidate needs the [#264 typed handoff][geometry], normalized
scan/index order, #30 geometric W, and the original #272 shared AGL target
shape. Pressure is parameter 134 from the *same* `fort.15` as prepared 77
(interface Pa/s), then W is upward-positive m/s after conversion. Regular
gridded lnsp, raw eta-dot and native parameter 135 are ineligible
substitutes. The case records the 21 UTC original [#272 target][target]
with artificial ground. The candidate must still derive this target
independently at runtime. [#270][production] verifies source admission and
the real GPU driver for its own release. Its Fortran probe calls original
wind interpolants and assembles the interior Petterssen update without
running the full original `advance` path. Its short-step position bounds
apply to that replay. The full original #277 transport comparison still
requires equivalent PBL and boundary semantics.

The receipt freezes U/V/W probe locations, one grid node and off-node
samples, points before and after the midnight rotation, and the two
particle snapshots at **00:00 and 00:30 UTC**. The 1,800 s concentration
windows are centered at 23:45 and 00:15 UTC and sampled every 900 s.
For a future original execution, retain the native release metadata/header
and periodic NetCDF particle output with longitude, latitude, AGL height
and mass enabled in pinned `PARTOPTIONS` (`IPOUT=1, IPOUTFAC=1`).
`timemanager_mod.f90:161Ã¢â‚¬â€œ168,378Ã¢â‚¬â€œ398` puts particle samples at the
window ends. The start-time release declaration and native header establish the requested
initial inventory. The first periodic particle record is at 00:00 and cannot
substitute for a native start-time observation. Inspect particle IDs,
available termination metadata, counts and mass in kg. A missing/masked particle record alone cannot prove the
termination cause, time or inventory. If native artifacts cannot account
for exits, #263 requires independent pinned evidence for them before
scoring. Use existing #259 NetCDF and corpus binary header readers for
their supported fields.

Use the existing #264/#30 packing, pressure and geometry envelopes and
the #272 target-height policy only on their declared field checks. Preserve
exact hashes and categorical invariants. [#263][m1] work package E
requires injected mass to equal airborne mass plus explicit exits per
species and in total, within 1e-4 relative error, with the scaled absolute
checks for small transfers from #38. The [scientific thresholds][thresholds]
supply no deterministic ERA5 trajectory or exit tolerance. That tolerance contract
remains open under #263/#59.

Reproduce the receipt checks and existing #52 refusal from the repository root:

```sh
python scripts/corpus/test_m1_oracle_preflight.py
python scripts/corpus/test_input_equivalence.py
python scripts/corpus/test_audit_corpus_inputs.py
python scripts/corpus/test_write_corpus_manifest_v1.py
python scripts/provenance/test_run_provenance.py
python scripts/etex/test_reader_envelope_provenance.py
```

The focused test stages COMMAND, RELEASES, OUTGRID, AGECLASSES, RECEPTORS
and SPECIES using the existing fixture generator, selects periodic
particle output, and checks their hashes. It verifies that the canonical
gate refuses scoring and detects a Ãƒâ€”1000 mass change and an enabled
turbulence switch, as well as replaced SPECIES bytes. The time check covers
every current and predictor time and the terminal field bracket. The hash checks bind the retained #264/#266/#272/#259
artifacts. [#266 replay][reader] independently regenerates and checks the
three complete reader inputs with its analysis selectors. [#53][provenance]
owns attribution for any future transport run. After an equivalent
execution route is established, retain its command, executable and build
provenance, all options and meteo bytes, streams, exit code and raw/decoded
output hashes. The earlier reader executable and its outputs identify
the reader harness only. This case has no full-model executable, exit
code or transport output receipt.

[case]: ../../fixtures/corpus/cases/M1-ERA5-DET-277.json
[receipt]: ../../fixtures/etex/m1-oracle-preflight-v1.json
[site]: ../../fixtures/etex/PROVENANCE.md
[mass]: ../science/forward-release-mass.md
[reader]: era5-reader-envelope-266.md#replay
[vertical]: ../../fixtures/etex/reader-envelope-v1/vertical-inputs.json
[handoff]: ../../fixtures/etex/eta-w-handoff-v1/handoff-manifest.json
[mode]: ../resident-advection.md#deterministic-forward-mode-v1-273
[pin]: https://gitlab.phaidra.org/flexpart/flexpart/-/tree/c70586c2b7f5258850705325881c61f557ea9bd8/src
[geometry]: era5-eta-w-handoff-264.md
[target]: shared-height-initializer-272.md
[thresholds]: ../../evaluation/thresholds/scientific-thresholds-v1.json
[provenance]: ../agent/repo-map.md#validation-provenance
[m1]: https://github.com/Grodahn/flexpart-gpu/issues/263
[production]: era5-petterssen-270.md#independent-comparison
