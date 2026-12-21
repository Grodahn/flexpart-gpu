# FLEXPART 11.2 regression and discrepancy ledger (#326)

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
contract). Scenario 8 remains outside the admitted package, pending #325.

The broad serial Cargo suite exits with 0xc0000005; unchanged main also
reproduces a serial crash at an earlier GPU production test (#347). All
three isolated requested-WARP #114 configurations exit with 0xc0000005,
and unchanged main reproduces the isolated 0/0 failure (#348). These four
technical failures remain explicit; focused hardware results passed. The
local format, all-target Clippy (warnings retained), reference inventory,
physics index, source-anchor, CI-contract and coverage mutation checks pass.
The required CI backend is Linux Lavapipe; CI evidence remains separate
from Windows WARP diagnostics.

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
with 36 PASS, 9 BLOCKED, 5 OUT_OF_SCOPE and 2 FAIL rows. The scientific
aggregate remains NONPASSING. All rows were checked at one candidate
revision. The evidence levels are kept apart:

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
- **Paired original (BLOCKED, #379).** The corpus comparison is
  diagnostic only (`DIAGNOSTIC_NO_PARITY_VERDICT`, overlap 0.083,
  correlation 0.154, end-state snapshot vs. a time-averaged window).
  `thresholds.json` versions no oracle parity gate (#59). The evaluator
  fails closed with CASE_ID_MISMATCH because `corpus-run` emits only
  the predecessor identity. `agent_validation.py` and `agent_tests.py`
  have no retained-original 11.2 mode.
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
  errors, reproduced on unchanged main (#380).

`check_corpus_stochastic_11_2.py` ran read-only as a consumer of
`CORPUS-SYNTH-GRIB`. No file of the stochastic, ETEX, restart, MET-B,
MET-C, M1 or #354 packages is edited.
