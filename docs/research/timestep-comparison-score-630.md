# Offline scoring for the registered #630 comparison

The [scorer](../../scripts/turbulence/timestep_comparison_score_630.py) reads one
R2 case from nine fixed arms and the adaptive Original. It applies the
[#630 registration](turbulence-timestep-630-registration.md) and #64 margins.
Its verdict covers this registered comparison. Production parity and the
timestep architecture decision have their own acceptance obligations.

```sh
python scripts/turbulence/timestep_comparison_score_630.py \
  Baseline.json A.json B.json C.json D.json H300.json H60.json H20.json M60.json Original.json \
  --admission admission.json
python scripts/turbulence/test_timestep_comparison_score_630.py
```

The JSON report goes to stdout. Exit status is 0 for PASS, 1 for FAIL, 2
for INTEGRITY_ERROR, 3 for BLOCKED or BLOCKED_MISSING_EVIDENCE, and 4 for
INCONCLUSIVE. A blocked or refused intake emits no scientific rule rows.

## Export and admission

Each [arm export](../../schemas/timestep-comparison-arm-v1.schema.json) contains
the case ID and canonical JSON SHA-256 of its existing case manifest, the arm
name, the local step in seconds (0 for adaptive), vertical substeps and route
(`timestep-route-630-fixed` or `flexpart-11.2-adaptive`). It identifies the
revision, hashed executable, adapter (backend, name and device ID, or null for
Original), and the SHA-256 of the common normalized input record. The
candidate exports share the revision and adapter. The adaptive arm has the
pinned original revision. The admission verifies that this executable uses the
registered environment and options.

Each arm lists the twelve output times in elapsed seconds. It gives each of
the ten members in seed order, repeating its actual execution metadata and
giving its #53 execution ID. Fixed arms give the case's declared Philox key
and counter. Original gives requested original seed identities 1 through 10,
one execution per identity. Each snapshot gives a time, AGL heights in metres
and corresponding native particle masses in kg for all released particles.
Optional per-particle mixing heights use the same vertical datum and order.
Snapshots can be embedded or supplied as a referenced JSON array. Original
also gives the admitted AGL output layer tops for each time, starting from
ground level and increasing strictly. These are native output layer
boundaries, independent of the wind levels and mixing heights.

An artifact reference has a relative forward-slash path and SHA-256 of the
file bytes. The base is the directory of the document containing the reference.
The scorer checks the referenced bytes. Canonical JSON hashes use the
repository's #58 canonicalization.

The supplied [admission](../../schemas/timestep-comparison-admission-v1.schema.json)
is an evidence intake boundary for the person responsible for admitting the
R2 campaign. It binds the ten arm file hashes to reviewed proofs, with
`status: "ADMITTED"` and a hashed evidence file for each item.

- `initialization` covers the equivalent initial turbulent velocity in both
  physical and normalized coordinates.
- `snapshots_and_boundaries` covers complete native capture, correspondence
  of per-particle fields, boundary incidence and handling, identity of the
  #53 producers and their exports, and failed or repeated run receipts.
- `local_and_outer_timing` covers the fixed and adaptive routes, the #500
  candidate base, the pinned Original environment, separate clocks and the
  common physical switches and operator boundaries.
- `original_layers` covers the native output geometry at each time.

The scorer checks those attestations and file hashes. The campaign owner
reviews the evidence and its attribution to the arm documents. In addition,
the scorer runs #58's execution-bound #52 verifier using the hashed
`equivalence_bindings` file in the existing
[bindings format](../ensemble-statistics.md). Every execution in both
engines needs coverage. An absent, incomplete or unproven #52 comparison is
BLOCKED. A foreign or contradictory comparison is an integrity error.
Snapshot mass, count and disabled-process closure checks use #54 at each
seed and time. The admission and intake checks cover the timing and output
geometry of these vertical snapshot exports.

Above-BLH scoring additionally requires both `mixing_height` attestations
(`boundary_qualification` under #62 and `equivalent_mixing_heights` for the
sampled comparison inputs) and complete mixing heights. Otherwise that rule
has a stated NOT_APPLICABLE status. The three current R2 manifests declare
pristine oracle seeds. Future admitted exporters must supply the registered
#57 identities and their #53 receipts.

## Readings of the registration

- Compare the ensemble means of **per-seed** mass-weighted AGL statistics
  independently at each of the twelve times. Use all seven canonical #55
  quantiles and the unpaired #58 95% Welch interval for each difference.
  Common identity labels do not pair samples. The percentage uses the
  magnitude of the reference ensemble mean of that scalar, from Original
  for parity and from the finer arm for halving. The entire interval must
  fit. A wholly outside interval fails, and a crossing is inconclusive.
- Parity edges are inclusive. Halving edges are strict on both sides.
  For a relative vertical metric with a zero reference, only an exact
  interval of [0, 0] can pass. #58 withholds an interval if either
  stochastic sample has no measured spread. Equal constant samples
  therefore remain inconclusive, except for the fraction described below.
- For a quantile, use the layer containing its Original ensemble mean at
  that time. At an interior layer edge take the thinner adjacent layer.
  Ground and the final top have one adjacent layer. Above the final top
  the layer margin is unavailable and the quantile cannot pass.
- Above means strictly higher than the local mixing height. Use each
  seed's fraction of snapshot particle mass in that region. #55 names this
  output but its particle extractor has no BLH evaluator. This scorer uses
  the admitted local BLH values and the exactly rounded particle mass total. The margin is
  0.03 in fraction units.
- **Fraction above the mixing height without spread.** Early in a run all
  particles of all seeds can stay below it. #58 then has no interval, and the
  registered rule could never pass. Only for this fraction, and only if all
  ten seeds give exactly 0 or exactly 1, the exact binomial interval
  (Clopper-Pearson, 95%) of the pooled particles replaces the missing seed
  interval. Particles have equal mass and independent random numbers in both
  programs. The two sides combine as `[L1 - U2, U1 - L2]`, which is wider than
  a joint interval. 0 of 10,000 particles gives at most 0.037%. The margin of 3
  percentage points is unchanged. Decided on 2027-01-01 before any result of an arm was seen.
  Rejected: INCONCLUSIVE in every such case, which makes the rule
  undecidable, and counting equal constants as exact equality, which claims
  more than a sample shows.
- The verdict at the top is that of the worst arm. A failed coarse arm is an
  expected result there. Read the decision for one arm from its entry in `arms`.
- Every applicable row must pass. Any failing row fails its group. A
  halving failure applies to both named arms as a pair-level result. Keep
  each arm's Original parity result alongside that outcome. B/C and C/M60
  have no registered margins and report Welch contrasts as diagnostics.
  Original has no self-comparison verdict.
- The seed statistics at each output time give the time evolution. Height,
  variance and standard deviation use m, m² and m respectively. Layer and
  above-top outputs are mass fractions using the same time-specific
  Original layers in all arms. The layer indices are zero-based. Seed
  uncertainty comes from #58, with explicit reasons for unavailable
  intervals. Velocity distributions and boundary-event diagnostics depend
  on the separate run evidence.

## Optional analytical work

`--work` takes a JSON document with schema
`flexpart-gpu.timestep-comparison-work.v1`, the same `arm_sha256` map and a
nonempty `ledgers` array. Each ledger identifies `arm` and `execution_id`
and gives twelve `intervals` in order. Each interval contains `time_s`
and one entry in `lanes` per particle in physical slot order. Each lane
contains `elapsed_s` (300), `local_steps` in the turbulence loop, and
`substeps` in that loop. A complete interval can include above-PBL time
with zero turbulence work. The scorer reuses #825 grouping for padding at
widths 32 and 64, including a partial final group. Padding is extra substep
slots beyond useful work. The table normalizes by released particles for
the registered hour. It has no timing, ranking or selection criterion.
