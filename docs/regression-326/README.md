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

## MET-B package result (#371)

#371 adopts the three #333 MET-B successors (`MET-SHH-118-V2`,
`MET-INTW-186-V2`, `MET-SFLUX-120-V2`) in their 22 planned consumers.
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
19 PASS and 3 OUT_OF_SCOPE rows. The scientific aggregate remains NONPASSING.
The candidate is `f6124154a09b139dd1de6050f6f871b93a2b3810`. All device rows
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
- The #188/#190 Python auditors `check_shared_height_w_gpu.py` and
  `check_shared_height_vector.py` are not inventoried consumers. They bind
  the frozen v1 report through the v1 producer `compare_interior_w_builds.py`
  and reject target records. The Rust device comparisons pass, and the
  historical audits pass. Follow-up #377.
- The local 11.1 shared-advection replay was not re-run. It stays the
  validation-gate CI step against its fresh 11.1 build.

The historical 11.1 replay is explicit: leave the selection unset or set
`FLEXPART_GPU_MET_B_REFERENCE=11.1`. Neither setting changes the repository's
active FLEXPART selection (#327).
