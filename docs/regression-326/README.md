# FLEXPART 11.2 regression and discrepancy ledger (#326)

The [closing report](consolidation.md) gives the current result of all ten
packages. The sections below keep each package as it was recorded.

Each child issue owns `plan-<issue>.json` and `result-<issue>.json`. A plan
lists the concrete checks and their existing comparison policies, keyed by
family, inventoried consumer and check. Independent packages can add files
without editing one another's results. The reference inventory retains the
original planned consumer handoff and records effective adopted bindings and
the child issue.

The result locks its plan SHA-256 and declares the exact tested candidate
revisions. Rows include original version, revision, receipt and artifact
identities; validation level; existing comparison policy; measured metrics;
verdict; evidence and reproduction command. FAIL, BLOCKED and OUT_OF_SCOPE
require a first failing or unavailable stage, a finite classification and
a concrete owning issue. A package coverage PASS indicates that its obligations
are represented honestly. The scientific aggregate remains NONPASSING while
any row is unresolved or outside the admitted scope. The global check fails
until every active inventory consumer (or family without a consumer) is
covered. No global selection change follows from a ledger result.

Each package retains its own compact evidence in `evidence-<issue>/`. Existing
GPU calculation/production reports preserve their original schemas. Raw
candidate input, device and output artifact hashes and local retained report
paths are linked from the package evidence; machine-readable receipts and
qualified original fixtures retain their established provenance schemas.

## Reproduction and checks

```bash
python scripts/check_regression_ledger.py --package 344
python scripts/check_regression_ledger.py --package 344 --require-pass
python scripts/check_regression_ledger.py
python scripts/check_regression_consolidation.py
python -m unittest discover -s scripts -p test_check_regression_ledger.py
```

The second command fails on any nonpassing row. The third command is the
campaign closure coverage gate and fails while later packages are missing.
Package plans must cover all consumers of each admitted family and every
family assigned to that child in the inventory. The checker rejects malformed
or missing evidence, mixed undeclared candidate revisions, stale plans,
wrong reference versions, missing/duplicate results, absent owner assignments,
and missing hardware adapter identity where required.

#344 adopts six #322 successors and unchanged analytical ledger records.
The immutable 11.1 settling gate remains in CI. The added required 11.2
gate runs the same policy with explicitly selected v2 artifacts; both
reports are retained and audited by the existing software-WGSL aggregator.
The original flagged verifier is itself hashed by the #322 receipts;
the v3 successor auditor is the effective current binding and the original
source verifier remains available for historical replay. The 11.1 transport
CI original-run steps remain available. The protected fresh-original technical
gate explicitly sets the historical transport reference for that step; its
pre-existing commands and evidence assertions are preserved. Target source
checks use matrix v2.

To replay settling explicitly use `FLEXPART_GPU_SETTLING_REFERENCE=11.1`
(or `11.2`, the settling test's default). For transport production replay
use `FLEXPART_GPU_TRANSPORT_TOP_REFERENCE=11.1` and
`check_transport_top.py --reference 11.1`; target mode is the default.
Neither setting changes the repository's active FLEXPART selection.

This package's source/test candidate revision is recorded at each check.
The historical settling assertion repair is restricted to that test; prior
device results remain valid for unchanged production callers and validators.

## Physics package result

The local #344 coverage check passes with 24 PASS, 6 BLOCKED, 4 FAIL and
1 OUT_OF_SCOPE rows. The paired #35 kernel and #198/#214 production matrices
pass on NVIDIA GeForce MX150 Vulkan (driver 582.42); #35 also passes on
the explicit Windows software WGSL adapter. The #38 forward ledger and
#114 hardware coefficient boundary pass. Both historical 11.1 device
replays pass. The scientific aggregate remains NONPASSING.

The six blocked capabilities route to #37 (sampling and nonzero-settling
lifecycle), #345 (deposited slot reuse), #36 (dry-deposition resistance/table
semantics), #33/#34 (wet rates and reservoirs) and #212 (numpf=3 timestamp
contract). Scenario 8 remains outside the admitted package; #375 decides its
placement precision in [the M1 package](#scenario-8-placement-precision-375).

The broad serial Cargo suite exits with 0xc0000005; unchanged main also
reproduces a serial crash at an earlier GPU production test (#347). All
three isolated requested-WARP #114 configurations exit with 0xc0000005,
and unchanged main reproduces the isolated 0/0 failure (#348). These four
technical failures remain explicit; focused hardware results passed. The
local format, all-target Clippy (warnings retained), reference inventory,
physics index, source-anchor, CI-contract and coverage mutation checks pass.
The required CI backend is Linux Lavapipe; CI evidence remains separate
from Windows WARP diagnostics.

## MET-ANALYTICAL package result (#384)

See [package-384.md](package-384.md). The unchanged `MET-SYNTH-ANALYTICAL`
family has no FLEXPART reference; its rows keep analytical correctness, GPU
execution and paired validation apart.

## MET-A package result (#365)

#365 adopts the four #332 MET-A successors (`MET-INTERP-071-V2`,
`MET-ACC-075-V2`, `MET-WPROD-080-V2`, `MET-ERA5-OMEGA-257-V2`) in their
existing consumers. `FLEXPART_GPU_MET_A_REFERENCE=11.2` selects the v2
contracts, W report, omega decision and 11.2 oracle identities; unset or
`11.1` replays the unchanged v1 evidence and any other value fails closed.
The repository's active selection and all comparison policies and
tolerances are unchanged. Contract v2 writes integral grid sizes, levels and
indices as JSON floats (`1.0`); consumers accept only exactly integral values,
so no golden value changes.

`python scripts/check_regression_ledger.py --package 365` passes coverage with
32 PASS, 9 BLOCKED and 3 OUT_OF_SCOPE rows; the scientific aggregate remains
NONPASSING. Horizontal, temporal, vertical, accumulation, composition and
resident device rows pass in both selections on NVIDIA GeForce MX150 Vulkan;
the eccodes decoder rows pass in a Linux container. Invalid selections fail.

The reproduced #80 `not_equivalent` W verdict (max |dW| 0.057 m/s) is
OUT_OF_SCOPE as original semantics owned by #73, not a physical PASS. Real-data
W and the native omega-to-W handoff remain BLOCKED by #32. The protected
software-WGSL steps, cache audit and `ci-gate.sh` keep replaying 11.1 until a
CI-executable 11.2 original exists (#327). The ICON-EU time oracle remains on
11.1 for #321; the ETA-W geometry and member-mapping producers keep their
historical 11.1 pins (#327).

## M1 package result (#373)

#373 adopts the #320 original-only M1 references (`M1-*-V2` successors of
#264/#266/#272/#277/#280/#284/#293/#294/#311/#270) and the #325 rebaseline
results (`M1-DEV-*-V2`, `M1-GEOM-293-CMP-V2`, `M1-WIND-294-CMP-V2`,
`M1-PAIRED-288-V2`, `M1-IEQ-291-V2`), together with the unchanged
`M1-SOURCE-ERA5` provider bytes and the `PHYS-PREC-204` decision, which
[#375](#scenario-8-placement-precision-375) renewed for 11.2. In #373 itself, no
FLEXPART build or run, ERA5 retrieval, candidate re-execution, production
change or tolerance change is part of the package.

#373 adopted a consumer (32 `adopted_consumers` entries, issue 373) only where
its own logic already consumed the 11.2 artifacts: imported by an 11.2 driver
that evaluated them (`m1_reference_11_2.py`, `decode_m1_reference_11_2.py`, the
`m1_rebaseline_11_2_compare.py` stage of `rebaseline_m1_11_2.py`), or a harness
with its own explicit 11.2 selection (`era5_forward_tests.rs`,
`shared_height_era5_gpu.rs`). The corpus case contract tests already list
`M1-ERA5-DET-320`. Each adoption and its proof is listed in
[`evidence-373/adoption.json`](evidence-373/adoption.json); the predecessors
keep these paths as `historical` for explicit 11.1 replay.

The remaining 31 bindings (16 consumers) are adopted by
[#374](#m1-consumer-selection-374) with an explicit selection in their own
code. The #325 field results of the other hardware harnesses stay scored at
their recorded candidate revision.

`python scripts/check_regression_ledger.py --package 373` passes coverage with
90 PASS, 3 FAIL, 2 BLOCKED and 1 OUT_OF_SCOPE rows (96 obligations); the
scientific aggregate remains NONPASSING and this is not an M1 acceptance:

- PASS (#325, NVIDIA GeForce MX150 Vulkan, driver 582.42, candidate
  `d656a5ee…ff85`): #272 initializer, #293 native geometry, #281 same-point
  wind, #286 stage-local X, #270 forward replay, the #288 mass, termination
  and repeat checks, and prepared U, U10/V10, omega, geometric and zero-slope W.
- FAIL `input_mismatch`: prepared shared V (2 points) → #312; full W and the
  X/Y slope contribution (100/90/54 points) → #313; the #52 verdict
  `INPUT_MISMATCH` is preserved → #313 (with #312).
- BLOCKED: the paired trajectory and the not-demonstrated representation
  differences → #292 (no preregistered tolerance; the millimetre residuals are
  diagnostic only).
- OUT_OF_SCOPE: `retrieve_reader_precipitation.py` is a provider retrieval
  tool. #374 decided against a rebind: the hourly ERA5 rain request does not
  depend on the FLEXPART version, and the tool keeps its frozen #266 receipt.
- `M1-SOURCE-ERA5`: all 21 consumers PASS the reuse/byte-identity obligation.
  The eight data-root reader members preregistered by the #320 preflight
  rehash equal (`scripts/corpus/rehash_m1_source_11_2.py`), and the tracked
  `fixtures/etex/native-mini` bytes (GRIB, npz, requests) are unchanged since
  the #320 merge; the row metrics are read from those two runs.

The hardware rows reuse the #325 executions at their recorded candidate
revision. #373 had no fresh hardware replay because the #264 handoff and #270
staged members were no longer available locally
(`hardware-rerun-staging` in `evidence-373/runs.json`). Offline checks ran at
`73b78c83…7aab4`: the #320 verifier with data-root rehash and its unit
controls, the #325 verifier and controls, the source rehash and its controls,
`meteorology_contract`, `validation::case` and the historical 11.1 M1 Python
and offline Rust tests (all exit 0; `test_m1_wind_decision` needs `netCDF4`).
Logs are retained under `$FLEXPART_DATA_ROOT/Target/issue-373/runs/`.

```bash
python scripts/check_regression_ledger.py --package 373
python scripts/corpus/rebaseline_m1_11_2.py verify
python scripts/corpus/m1_reference_11_2.py verify --data-root "$FLEXPART_DATA_ROOT"
python scripts/corpus/rehash_m1_source_11_2.py
python -m unittest discover -s scripts/corpus -p test_rehash_m1_source_11_2.py
```

### M1 consumer selection (#374)

`FLEXPART_270_REFERENCE`, the existing selector of the #270 replay, selects one
release for the whole M1 chain. Unset or `11.1` replays the frozen receipts of
`M1-ERA5-DET-277`; `11.2` binds the #320 originals and the #325 rebaseline of
`M1-ERA5-DET-320`; every other value, including an empty one, fails closed.
`src/reference/m1.rs` and `scripts/corpus/m1_selection.py` join the existing
#320/#325 owner checks: handoff hashes, pin, case, recorded executions and the
binding of every #325 candidate execution to the #320 reference. Mixed releases
and changed or missing artifacts are rejected in both languages.

- All 31 rows run the consumer unset and with `11.2` at the revision in
  `evidence-373/runs.json` (`374-*` runs).
- The #281, #286, #288, #293 and #294 harnesses also ran on the NVIDIA GeForce
  MX150 (Vulkan) in both selections. The #264 pairs and #270 members were
  rebuilt from the local #266 bytes and equal the frozen hash locks; nothing was
  retrieved and no FLEXPART build ran. Every device value equals the retained
  #325 report; only release, executable, device-context and timing records
  differ. These replays prove the binding only. The scored field rows keep their
  #325 evidence.
- `compare_m1_pressure_correction.py` recomputes the retained 11.2 decision from
  its raw words and exits 3 (`INPUT_MISMATCH`), as recorded by #325.
- The archived #288 replay source is attested at its recorded candidate
  revision, because the harness itself gained the selection.
- `test_m1_wind_decision.py` runs without `netCDF4`: no test decodes the raw
  NetCDF export, and any attempt still fails.

Adoption is a reference binding, not an M1 acceptance: the #52 verdict stays
`INPUT_MISMATCH`, the M1 verdict stays `NOT_ACCEPTED`, and 11.1 stays the
default until #327.

```bash
FLEXPART_270_REFERENCE=11.2 python scripts/corpus/test_m1_paired_production.py
FLEXPART_270_REFERENCE=11.2 cargo test --locked --features era5-petterssen-replay --lib -- \
  m1_ petterssen_x frozen_originals regional_x reference:: \
  --skip test_m1_paired_production_trajectory --skip test_m1_frozen_petterssen_x_displacement
```

### Scenario 8 placement precision (#375)

`PHYS-PREC-204-V2` replaces the BLOCKED `PHYS-PREC-204` row with a PASS: the
[11.2 decision](../research/transport-precision-11.2-375.md) is `RETAINED`
under the unchanged #204 rule. The plan row now requires a production-path run
on hardware; its policy text is unchanged.

- The #198/#214 production matrix ran on the NVIDIA GeForce MX150 (Vulkan) at
  `d3dccb0e…9c49`. All eight Scenario 8 rows pass for both original U operand
  pairs that are consistent with the 11.2 observations (16 evaluations).
- FLEXPART was not run. `M1-TRAJ-280-V2` confirms the assumed original
  placement arithmetic bit for bit; no candidate trajectory is scored.
- `evidence-373/runs.json` (`375-*` runs) also records three hardware repeats
  and one Windows software run that ended with an access violation (#347,
  #348). They wrote no report and support no verdict.

The PASS covers the one-step Scenario 8 envelope on that adapter. The paired
trajectory stays BLOCKED on #292 and the M1 verdict stays `NOT_ACCEPTED`.

```bash
python scripts/transport/decide_placement_precision_11_2.py --audit
python scripts/transport/test_decide_placement_precision_11_2.py
```

## MET-B package result (#371)

#371 adopts the three #333 MET-B successors (`MET-SHH-118-V2`,
`MET-INTW-186-V2`, `MET-SFLUX-120-V2`) in their 22 planned consumers;
#377 added the two #188/#190 device-evidence auditors.
`FLEXPART_GPU_MET_B_REFERENCE=11.2` selects the `shared-height-v2`,
`interior-w-v2` and `surface-flux-temporal-v2` reports and the 11.2 oracle
identities. Unset or `11.1` replays the unchanged v1 evidence, and any other
value fails closed. `src/reference/met_b.rs` and
`scripts/interpolation/met_b_reference.py` reject a report whose schema
version, pin, family, checkout cleanliness or raw-input identity contradicts
the selection, so consumers cannot mix releases. Transport-top keeps its #344
selection: `check_transport_top.py` binds the #118 controls of
`FLEXPART_GPU_TRANSPORT_TOP_REFERENCE`. The repository's active selection,
all comparison policies, tolerances and protected CI steps are unchanged.

`python scripts/check_regression_ledger.py --package 371` passes coverage with
21 PASS and 3 OUT_OF_SCOPE rows. The scientific aggregate remains NONPASSING.
The candidate is `f6124154a09b139dd1de6050f6f871b93a2b3810`, except for the two
#377 auditor rows (`9c7c2643c97bd81781d04be2014e2d850f12fea5`). All device rows
ran on NVIDIA GeForce MX150 Vulkan (driver 582.42) in both selections:
#184/#185 shared-height U/V, #188 four-control W, #190 U/V/W query and
#120 surface flux. All three #198/#214 transport-top driver modes ran in the
target selection, plus one historical replay. The shared-advection
`rebuild_on_target` replay links the unchanged #186 driver against a
receipt-verified `oracle_routine_probe.py` view of the #318 11.2 build. Its
96 #197 production queries pass the #80 policy (max |dW| 3.8e-6 m/s).

Deviations and owners:

- The four receipt-hashed #322 11.2 transport tools still name
  `shared-height-v1/input.txt`. Editing them would invalidate the
  top-boundary-v3 `tools_sha256` receipt, and fixing that means regenerating
  the receipt. `check_transport_top.py` is their effective binding and fails
  unless the v1, v2 and v3 input bytes are identical.
- The 11.1 pristine-checkout producers (`top_boundary_oracle.sh`,
  `flagged_top_boundary_oracle.sh` and `shared_height_oracle.sh`) keep their
  11.1 pin. They are OUT_OF_SCOPE and owned by #327.
- #377 closed the #188/#190 auditor gap. `check_shared_height_w_gpu.py` and
  `check_shared_height_vector.py` were not inventoried and rejected target
  records at the #371 candidate. They are now `MET-INTW-186-V2` consumers and
  bind the selected release: 11.1 through the unchanged
  `compare_interior_w_builds.py`, 11.2 through the #333 family check with its
  #53 manifests and two independent builds. Fresh hardware records pass in
  both selections, and each selection rejects the other release's records.
  Because this package owns the family, the rows and runs (`*-377`) are
  recorded here; raw logs and reports are retained under `target/issue-377/`.
- The local 11.1 shared-advection replay was not re-run. It stays the
  validation-gate CI step against its fresh 11.1 build.

The historical 11.1 replay is explicit: leave the selection unset or set
`FLEXPART_GPU_MET_B_REFERENCE=11.1`. Neither setting changes the repository's
active FLEXPART selection (#327).
## CORPUS-DET package result (#376)

#376 binds the deterministic #324 references. The inventory registers
the REGENERATED successors `CORPUS-ADV-001-V2` (`ADV-ANA-001-FP112`),
`CORPUS-MASS-PROOF-V2` (forward-mass-v2), `CORPUS-SPECIES-V2` (11.2
upstream SPECIES identities) and `BENCH-EARLY-V2-FP112` (original-only
early-11.2 series). Each successor is bound to its #53 receipt and plans
every active predecessor consumer. Some consumers already select the
11.2 artifact explicitly: the `run-corpus.sh ... --reference target`
runner, the successor-aware #53 writer and its tests, the case-schema
successor tests and the byte-preserving receipt policy. These are
recorded as adopted. The analytical `CORPUS-SYNTH-GRIB` family stays
unchanged. No production, shader, tolerance or default-selection change
is made, and the historical 11.1 artifacts, bindings and evidence are
unchanged.

`python scripts/check_regression_ledger.py --package 376` passes coverage
with 40 PASS, 5 BLOCKED, 5 OUT_OF_SCOPE and 2 FAIL rows. The scientific
aggregate remains NONPASSING. The five paired rows were re-run at the #379
revision; all other rows keep their original candidate revision. The
evidence levels are kept apart:

- **Reference integrity (source_contract).** These checks pass:
  `check_corpus_reference_11_2.py`, a re-decode of the retained native
  output that is identical to the receipted summary, forward-mass-v2
  (1024 kg corrected, 1024000 kg legacy control), and the fail-closed
  runner selection.
- **Input equivalence (#52).** `audit_corpus_inputs.py
  --reference-successor ADV-ANA-001-FP112` gives INPUT_EQUIVALENT with
  the original inputs preserved. An unregistered successor is rejected.
  The candidate input audit against the retained 11.2 output passes
  22 checks.
- **Analytical / isolated GPU.** On NVIDIA GeForce MX150 (Vulkan), ADV-ANA-001
  moves 35999.87 m east against an expected 36000 m (threshold 360 m).
  North drift and vertical change are zero and mass is conserved.
  The synthetic GRIB regenerated in the pinned oracle runtime matches
  the bytes that the 11.2 original consumed. A host ecCodes 2.48 build
  produces different bytes, so only the pinned runtime is authoritative.
- **Paired original (bound by #379; acceptance BLOCKED, #59).**
  `agent_validation.py --reference target` runs the candidate as
  `ADV-ANA-001-FP112` on NVIDIA GeForce MX150 (Vulkan) against the
  hash-verified retained original; FLEXPART is not run. Inputs are
  INPUT_EQUIVALENT, one #53 manifest binds both executions, and the
  evaluator reports paired scoring ELIGIBLE. The entry-point rows pass
  under their diagnostic policy only. The comparison stays
  `DIAGNOSTIC_NO_PARITY_VERDICT` with unchanged metrics (overlap 0.083,
  correlation 0.154, end-state snapshot vs. a time-averaged window). The
  `corpus-run` scoring row stays BLOCKED: `thresholds.json` versions no
  oracle parity gate, the invariant contract admits the analytic bound
  only for `ADV-ANA-001`, and FLEXPART output has no kilogram ledger.
  Unregistered or stochastic successors and mixed 11.1/11.2 identities
  are rejected. The default 11.1 replay passes unchanged.
- **Benchmark.** The early-11.2 series is original-only: 10 processes,
  `ORACLE_ONLY`, no speedup. Its timing is diagnostic, so no correctness
  or performance claim follows. A paired candidate timing series is
  out of scope (#327).

The remaining rows have these owners:

- The CI gate report and the #49 original repeatability stay on 11.1
  (#327). The legacy v1 manifest writer tests skip without the sibling
  11.1 checkout (OUT_OF_SCOPE, #327).
- The M1 reuse of the ADV-ANA-001 tracer belongs to #373.
- The admission of depositing species belongs to the stochastic
  package of #326.
- `test_generate_fortran_fixtures.py` fails with 10 failures and 2
  errors, reproduced on unchanged main (#380,
  [follow-up result](#fixture-generator-suite-follow-up-380)).

`check_corpus_stochastic_11_2.py` ran read-only as a consumer of
`CORPUS-SYNTH-GRIB`. No file of the stochastic, ETEX, restart, MET-B,
MET-C, M1 or #354 packages is edited.

## MET-C package result (#372)

#372 adopts the three #334 MET-C successors (`MET-PRECIP-MAP-202-V2`,
`MET-PRECIP-TIME-119-V2`, `MET-CP-211-V2`) in their planned consumers and
records the active consumers of the unchanged independent references
`MET-DARAIN-207` and `MET-GRIBPACK-216` and the consumer-less blocker
`MET-RRINT-212`. `FLEXPART_GPU_MET_C_REFERENCE=11.2` selects
`precipitation-temporal-v2`, the 11.2 `interpol_rain` identity, the v2 member
evidence and the v2 GRIB2 CP decision with the #346 admission; unset or `11.1`
replays the unchanged 11.1 artifacts and any other value fails closed. The
repository's active selection and all comparison policies are unchanged.

The #202 decision is the decision of both releases; under 11.2 it binds only
through the #334 confirmation, whose decoded rows must equal 11.1. The
#207/#216 producers verify that chain before writing and still produce
byte-identical artifacts; nothing is regenerated. The frozen #216 decision
keeps its 11.1 reader-clip anchor; the 11.2 consumer crosswalk binds the
unchanged `lt.0 -> 0` clip at `windfields_mod.f90:2152-2173` of the recorded
11.2 blob. Under 11.2 the #346 `REJECT` admits only `fe712-grib1` without any
conversion, and `tests/grib2_cp_units.rs` now audits every `plan-*.json` so
that no package pairs an excluded GRIB2 CP class at a paired, GPU or
production level.

`python scripts/check_regression_ledger.py --package 372` passes coverage with
23 PASS, 5 BLOCKED and 1 OUT_OF_SCOPE rows; the scientific aggregate remains
NONPASSING. The #119 temporal and #227 resident production compositions, the
#207 members replay and their offline audits pass on NVIDIA GeForce MX150
Vulkan (driver 582.42) in both selections. The #306 kernel regression passes
three hardware repeats and the explicit Windows software WGSL adapter under the
#119/#71 policy adopted by #370. Full device reports stay at the retained
`target/issue-372/runs/` paths; `evidence-372/` keeps their #91 evidence
excerpts and hashes.

Open items: the fresh matched-input 11.2 original and the CI target gate
(#327; `temporal_oracle.py` runs only the 11.1 image and the protected
software-WGSL steps replay 11.1), the unresolved GRIB2 CP classes (#357),
operational CP decoding (#32), the numpf=3 qualification (#212) and the
remaining #306 reproduction record and measured attribution (#306,
OUT_OF_SCOPE here).

## MET-PROVIDER package result (#386)

#386 records the unchanged independent provider and flex_extract references:
`MET-ERA5-NATIVE-237`, `VERT-CALC-ETADOT`, the nine `ICON-*` families and
`IFS-OPEN-238`. The package covers all 41 active consumer pairs of the
inventory and the consumer-less `ICON-W-234` and `ICON-PTIME-235`. These
families have no FLEXPART original (`original.version` is `none`), so nothing
is adopted, regenerated or relabelled as 11.2. All 12 artifact sets are
blob-identical to the #368 merge
([identity](evidence-386/artifact-identity.json)).

`python scripts/check_regression_ledger.py --package 386` passes coverage with
58 PASS, 12 BLOCKED and 2 OUT_OF_SCOPE rows; the scientific aggregate remains
NONPASSING. The candidate is `1caa194d33b7f1572e90e94fab829414175b8d68`. Every row names its `evidence_basis`:

| `evidence_basis` | Meaning |
| --- | --- |
| `independent_provider` | Provider bytes, independent decoders and decision locks |
| `independent_flex_extract` | Paired with pinned flex_extract 7.1.2 (`calc_etadot`, `dapoly`), not with FLEXPART |
| `consumer_contract` | Canonical contract or fail-closed behaviour of the consumer |
| `flexpart_11_2_bound` | The consumer checks the unchanged input against an 11.2 successor |
| `flexpart_11_2_source_review` | The #321 321-D source-anchor review, consumed without repeating it |
| `flexpart_11_1_historical` | 11.1 evidence or gate, never a target PASS |
| `open_production_route` | Missing production route, always BLOCKED |

No row compares ICON-EU or IFS data with FLEXPART 11.2: neither release has an
ICON reader, and the 11.2 reader stops on IFS Open input without LSP.

The frozen verdicts are listed in
[preserved-decisions.json](evidence-386/preserved-decisions.json) and stay in
force. Their missing production routes are BLOCKED:

- #32: ICON-EU and IFS Open `NO_GO`, ICON W and interior interface pressure
  `UNSUPPORTED`, precipitation time `REQUIRES_NEW_ORACLE`/`REJECT`, ingestion of
  the restricted #302 product, native ERA5 omega `REQUIRES_PREPROCESSING`.
- #243: runtime HHL height geometry. #240: component precipitation admission.
  #303: GPU `dapoly` point values for #233/#244.
- #327: the CI gate that still builds the 11.1 original.

OUT_OF_SCOPE are the 11.1 `interpol_rain` control of #235 (#327) and the 11.1
`oracle_reference` in the ERA5 slice provenance (#32); both stay historical.
The #365 row for `icon_eu_precipitation_time.py` still names #321 as owner.
321-D has since kept that control as 11.1 evidence; the #365 files are not
edited here.

Limits:

- The host lacks libaec and `FLEX_EXTRACT_GIT`, so three provider tests skip
  there. They ran without skips in the `flexpart-fortran` container, including
  the bitwise pinned `dapoly` replay. The native ERA5 decoder ran in the
  `flexpart-237-local` container.
- Raw provider archives outside the repository were not replayed, and no
  producer, CDO or FLEXPART run was started.
- No CI workflow runs the ICON-EU/IFS Rust decision locks or the
  `scripts/provider` tests. This evidence is local until they are wired in.

## CORPUS-STOCH package result (#385)

#385 adopts the stochastic 11.2 references qualified by #323 and #335.
The inventory registers the REGENERATED successors
`STOCH-IDENTITY-050-V2` and `CORPUS-REPEAT-009-V2` over the existing #323
artifacts and plans every active consumer of these two families and of
`CORPUS-WIND-002-003-V2`, `CORPUS-PBL-004-006-V2` and
`CORPUS-DEPO-007-008-V2`. No original ensemble was rerun. No seed,
threshold, production, shader or default-selection change is made, and
the historical 11.1 artifacts and evidence are unchanged.

`python scripts/check_regression_ledger.py --package 385` passes coverage
with 61 PASS, 22 BLOCKED and 5 FAIL rows. The scientific aggregate remains
NONPASSING. All rows were checked at one candidate revision. Three
statements are kept apart:

- **Repeatability: shown, separately for each model.** The seven cases
  retain 112 original runs. Repeated seed-1 runs are logically equal, the
  instrument default equals the pristine build, and each case has 11
  distinct logical realizations (default and identities 1-10). Re-decoding
  all 112 native outputs reproduces their receipted summaries. The
  candidate `REPEAT-009` members are bit-identical, and all 72 candidate
  member files are byte-identical across two process series. `REPEAT-009`
  has no original run, and the 11.2 runner refuses one. PBL-NEUTRAL-005 has
  only 6 distinct concentration hash sets; its realizations differ in the
  full NetCDF contents.
- **Statistical agreement: BLOCKED (#58, verdict rules #59).** Distinct
  seed identities are not a proof of independence, and no
  candidate/original ensemble statistic was computed.
- **Scientific parity: BLOCKED.** The #52 audit reports
  `INPUT_EQUIVALENCE_NOT_DEMONSTRATED` for all seven cases. The unresolved
  fields are both meteorology transformations, the domain grid, the
  vertical coordinate and the representation differences. **WET-008 also
  has unequal species physics**: the candidate runs wet deposition only,
  while the original aerosol also settles and deposits dry
  (`species_physics_contract`, `input_mismatch`). `evaluate_case.py` and
  `compare_corpus.py` refuse to score any of the seven cases.

The candidate ensembles (10 members per case) pass the existing budget,
mass and PBL-confinement thresholds on NVIDIA GeForce MX150 (Vulkan).
`corpus-run` uses the legacy diagnostic timestep, so these rows are
isolated GPU evidence and not production-path evidence (#117).

One `corpus-run` process that was asked for all eight cases ended with an
access violation after the first of 72 members. Evidence was then collected
with one process per case, and all 16 of these processes completed. The
cause is not known; the failed run is kept as a FAIL row.

| Open obligation | Owner |
| --- | --- |
| WIND input equivalence and parity | #7 |
| PBL input equivalence / parity | #151 / #64 |
| DRY-007 input equivalence and parity | #37 |
| WET-008 species representation, input equivalence and parity | #34 |
| Ensemble statistics | #58 |
| Canonical candidate path of `corpus-run` | #117 |
| 11.1-bound CI gate report and paired agent runner | #327 |
| Stale `test_generate_fortran_fixtures.py` assertions (10 failures, 2 errors) | #380 ([result](#fixture-generator-suite-follow-up-380)) |
| Access violation in the multi-case process | #347 |

Compact evidence is in `evidence-385/`. Candidate states and full logs stay
in the local `target/issue-385/` and are bound by hash.

## Fixture-generator suite follow-up (#380)

`python scripts/corpus/test_generate_fortran_fixtures.py` now exits 0 with 113
tests, one of them an expected failure (#391). The change is confined to that
test file. Generator, schema, fixtures and reference selection are unchanged.
The FAIL rows of #376 and #385 stay as records of their candidate revisions.

| Package | Families of the recorded rows | Result |
| --- | --- | --- |
| CORPUS-DET (#376) | ADV-ANA-001, CORPUS-SYNTH-GRIB | Suite passes; ADV-ANA-001 and its 11.2 successor reject invalid input before any write |
| CORPUS-STOCH (#385) | WIND-002/003, PBL-004/006, DEPO-007/008, REPEAT-009 | Suite passes; the seven registered 11.2 successors reject invalid input before any write. REPEAT-009 has no successor manifest and is covered by the shared suite |

No rejection was lost with schema v2. Eleven of the twelve results came from
stale assertions or test setup. The twelfth is a validator defect that has
existed since the test was added: a release exactly on the exclusive upper grid
boundary is accepted for decimal spacings such as 0.1 degrees (#391). No
checked-in case is affected. The repair also uncovered the undecided ETEX mini
`MASS` value (340000 against 340 kg), owned by #392. This is test
infrastructure evidence and makes no parity claim.

The boundary defect is fixed by #391 and the suite has no expected failure
left. Both case validators now compare a release with the exactly evaluated
decimal boundary, rounded once to the precision of the coordinate, instead of
a rounded cell quotient. The Rust validator had the same defect: it accepted
12.6 as a box longitude on that grid. No fixture, reference or runtime grid
boundary changed.

## CORPUS-REMAINING package result (#397)

#397 records the last three uncovered families: `CORPUS-ETEX-MINI-013` (25
consumers), `CORPUS-RESTART-010` (5) and `ETEX-OBS` (4). Neither model was run,
nothing was retrieved or regenerated, and the inventory is unchanged.

`python scripts/check_regression_ledger.py --package 397` passes coverage with
4 PASS and 38 BLOCKED rows. With this package the global check covers every
inventoried consumer for the first time. The scientific aggregate remains
NONPASSING, and #326 stays open.

| Family | Result |
| --- | --- |
| `CORPUS-ETEX-MINI-013` | 30 BLOCKED. No 11.2 original exists |
| `CORPUS-RESTART-010` | 6 BLOCKED. The case was never admitted and has no original in any release |
| `ETEX-OBS` | 4 PASS, 2 BLOCKED. Observations are byte-identical to the #324 handoff |

The ETEX and restart consumer tests pass offline. That is recorded in the row
metrics only: these tests check the 11.1 case, the pending status or a refusal,
not an 11.2 reference. A PASS on an 11.1 family is rejected by the checker.

| Open obligation | Owner |
| --- | --- |
| 11.2 seed admission for the timed, vertically extended ETEX release | #362 |
| ETEX successor case, version-aware original-only runner and original output | #363 |
| Restart admission (stage-2 options, file contract, RNG state) | #364 |
| Native ETEX release mass unit | #392 |
| ETEX input equivalence and the comparison with observations | #44 |
| Candidate restart capability | #19 |

**ETEX release mass (#392).** Native `MASS` is 340000 and the case declares
340 kg. #259 proved kilograms for an instantaneous forward release, which would
make this input 340000 kg. `audit_input_equivalence.py` divides by 1000 and
reports agreement, the #52 audit keeps the field `NOT_DEMONSTRATED`, and
`PROVENANCE.md` states grams. The rows record the conflict and do not decide it.
Any 11.1 ETEX concentration result is affected until #392 is decided.

**Observations.** All 3105 source records and 168 stations are parsed without
change. The published 340 kg and the measurements do not depend on the native
unit. `PROVENANCE.md` calls the measurement file `mea95t1.txt`; the file is
`meas-t1.txt`. The document is part of the hashed reference and is not edited.

Limits:

- `audit_corpus_inputs.py` skips both blocked cases by name. Its exit status
  carries no information about them. Its 43 findings belong to the synthetic
  cases recorded by #385.
- The only paired ETEX mini evidence is the 11.1 diagnostic in the
  [scientific changelog](../scientific-changelog.md). Its outputs are not
  retained, so no row uses its numbers.
- The GPU pipeline mode of the synthetic ETEX scaffold was not run.
- The global check failed on Windows checkouts because two `reference/` JSON
  files of the #376 rows are checked out as CRLF. The checker now hashes
  `reference/` JSON independently of line endings, as it already did for
  Fortran and research files. Forcing LF by attribute would break the retained
  #335 receipts, which bind the CRLF bytes of `synthetic-grib-v1.json`.

`evidence-397/collect.py` rebuilds `reference-state.json` from the committed
files and the parsed observations. Full logs stay in the local
`target/issue-397/runs/` and are bound by hash.
