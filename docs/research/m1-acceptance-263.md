# Acceptance of milestone M1 (#263)

**Decision: PASS.** All eight gates of [#263](https://github.com/Grodahn/flexpart-gpu/issues/263) are met for five
registered cases. The claim is:

> Deterministic regional forward transport on the normal GPU Petterssen path with real ERA5 meteorology agrees with
> FLEXPART 11.2 inside the registered configuration of the five cases.

The project status stays `NONPASSING`, because other scientific obligations are open. This is no FLEXPART 11.2 parity.

The machine-readable decision is [`acceptance.json`][record]. [`m1_acceptance.py`][tool] derives it from the committed
evidence and scores nothing. The verdict of the trajectories is the one of [#446](m1-validation-446.md).

## Scope

| Item | Accepted configuration |
| --- | --- |
| Meteorology | ERA5 Complete analyses of 1994-10-23 21:00, 1994-10-24 00:00 and 03:00 UTC, 137 levels, 138 interfaces |
| Grid | 65 x 41 points, 0.25 degrees, 8° W to 8° E, 43° N to 53° N; wind coordinate in metres (`eta=no`) |
| Transport | forward, deterministic advection only, `StageLocalLatitude`, 900 s steps |
| Release | one point at one instant, 16 identical particles of 1 kg, one inert species (`SPECIES_024`), height above ground |
| Duration | 4 to 16 steps (1 to 4 hours) |
| Boundary | one exit through the east edge in a predictor stage; no other boundary is reached |
| Hardware | NVIDIA GeForce MX150, Vulkan, driver 582.42 |

**Not covered:**

- other weather, domains, time steps, durations, boundary conditions or GPU adapters
- turbulence, full PBL physics, deposition, radioactive decay and convection
- agreement with ETEX observations, full FLEXPART 11.2 parity and the performance of a 48 h Europe run

The registration lists the [excluded envelope][registration] in full. The deviations below are differences between two
programs. They say nothing about the accuracy of a forecast.

## Gates

| Gate of #263 | State | Main result | Evidence |
| --- | --- | --- | --- |
| Source identity | PASS | Both programs consumed the same three qualified analyses. The original reader check passes, and the winds vary in time. | [reader check][reader], [source requests][sources], [identity][identity] |
| Release identity | PASS | #52 gives `INPUT_EQUIVALENT` for all five cases. The original executable proves kg. Both programs start at the exact registered point. | [#52 reports][equivalence], [mass proof][mass], [evidence][evidence] |
| Vertical science | PASS | Native geometry, U, V, W and slopes have no value outside their policy. Wind heights are bit-identical. | [#424 report](m1-pinned-logf-424.md), [field receipt][receipt] |
| Real GPU execution | PASS | `ForwardTimeLoopDriver` ran in two processes on the hardware adapter, without a software fallback. | [identity][identity], [manifest][manifest], [GPU loop][loop] |
| Trajectory evidence | PASS | All 1,568 predictor and corrector positions pass. Exit decisions agree. | [registration][registration], [verdict][verdict] |
| Mass conservation | PASS | The relative error is zero in all 57 ledger rows; the limit of #263 is 1e-4. | [evidence][evidence], [ledger tests][ledger] |
| Reproduction and machine verdict | PASS | The #53 attribution is `VERIFIED` for 35 executions. All repeats are identical. | [manifest][manifest], [handoff][handoff] |
| Scoped scientific claim | PASS | The claim above names only the registered configuration. | this report, [record][record] |

### Notes on the gates

**Source identity.** U, V, T and q come from the native ERA5 retrieval, and W from eta-dot through the pinned
preprocessing. The analyses for 15:00, 18:00 and 06:00 UTC of #263 are verified too, but no case uses them.

**Real GPU execution.** The harness calls the normal driver for every step. The observers read device buffers after a
step and replace no calculation. The scorer requires the operator list of every step: the release in step 1, then the
resident Petterssen transport and the ledger.

**Trajectory evidence.** The maintainer [accepted the registration][acceptance] on 2026-12-23 at 23:00 UTC. The first
permit is from 2026-12-24, 04:41 UTC. Every execution consumed a permit that names the accepted registration hash.

**Exit of case D.** The GPU stores no position of a stopped predictor. Its device words record the horizontal exit, the
inactive particle and the 16 kg exit in the ledger. Only the name of the edge is derived, from the stored wind and
X scale. This is sufficient for #263, which requires equal termination decisions and not a stored outside position:

- The derived X is 64.12879, as in the original. The edge is at 64, so the overshoot is 0.128 cells. The registered
  local defect is 4.4e-6 cells.
- Every other boundary is at least 10 cells away.
- Neither program queries a second wind in step 10.

**Mass conservation.** The campaign moves 16 kg at once and tests no small transfer. The small-transfer controls are
separate evidence: analytical tests, and a GPU test with injections, exits and seeded ledger errors. Both passed on
2026-12-24; the GPU test ran on the hardware adapter.

## Cases

| Case | Verdict | Largest error east / north / vertical | Largest share of a budget | Fate of both programs | Mass at the end |
| --- | --- | --- | --- | --- | --- |
| A | PASS | 0.60 mm / 0.84 mm / 0.0007 mm | 27.7 % | airborne | 16 kg airborne |
| B | PASS | 10.2 mm / 4.8 mm / 0.15 mm | 17.2 % | airborne | 16 kg airborne |
| C | PASS | 2.5 mm / 4.4 mm / 0.27 mm | 10.5 % | airborne | 16 kg airborne |
| D | PASS | 4.4 mm / 4.5 mm / 1.3 mm | 42.7 % | east exit in the predictor of step 10 | 16 kg horizontal exit |
| E | PASS | 24.1 mm / 21.6 mm / 2.5 mm | 27.5 % | airborne | 16 kg airborne |

The largest errors are 24.1 mm on a horizontal axis and 2.5 mm in height, both in case E.

## Work packages

| Package | State | Closed by |
| --- | --- | --- |
| A, mass and source equivalence | complete | #259, #392 |
| B, vertical and surface meteorology | complete for the M1 profile | #264, #266, #293, #294, #422, #424 |
| C, production wiring | complete for the M1 profile | #270, #272 |
| D, paired transport | complete for the five cases | #280, #281, #286, #292, #320, #325, #445, #446 |
| E, mass ledger and reproducibility | complete for stable mass and horizontal exits | #446, on the ledger of #38 |
| F, artifacts and verdict | complete | #446 and this record |

#38 itself stays open for deposition, decay and other reservoirs. #263 excludes them.

## Identities

| Item | Value |
| --- | --- |
| Registration | `1e5ed607428d37909f688a8cce4286f4ec261fd8b4926327931b1e1a70c5311f`, reviewed at `1ae12df198c6732473ecb3cca83b1fb72036f643` |
| Original | FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`, `resolute-eccodes-2.34.1`, one thread |
| Original executable | `904211d6497d46e8e37a02691e35225f123ccb5206b3166cb238e003ad7303d1` |
| Candidate | `e9991aad7fe007ffeac89edf9f50f34f5bf7a525`, clean checkout |
| Candidate executable | `4b9a1dcb61b9f536e578bf30a19de7ba31c7c69a5067d14c263b7ec0d3db4b0f` |
| #53 run | `f44815f77d96c9632ef51dab0b902f9e0fae7dacea439a09e5d2de95d1a82322` |

[`identity.json`][identity] holds the option, analysis and field hashes. The acceptance belongs to this candidate
commit. After a later change of a transport source, `m1_registration.py verify --for-execution` reports a changed
bound source, and new evidence is needed for that code.

## Verification

```bash
python scripts/corpus/m1_acceptance.py verify
```

This one offline command replays the decision. It runs the verifiers of #292, #446, #320 and #424, reads the gates off
their evidence, and compares the result with the record and with [`open-findings.json`](../open-findings.json). It exits
with 0 only for PASS. A failed check gives FAIL (1). Missing or malformed evidence gives BLOCKED (2).

| Command | Checks |
| --- | --- |
| `python scripts/corpus/m1_acceptance.py verify --history` | also that the reviewed registration is older than the executed commit; needs the full Git history |
| `python scripts/corpus/m1_registration.py verify` | the registration follows from the field evidence |
| `python scripts/corpus/m1_registered_run.py verify` | the #446 verdict follows from the published evidence |
| `python scripts/corpus/test_m1_acceptance.py` | negative controls for every gate |
| `cargo test --test mass_ledger` | small-transfer controls, analytical |
| `cargo test --lib test_forward_mass_ledger_production -- --test-threads=1` | the ledger controls on a GPU |

A new execution of both programs needs the data root; see the [order of a run](m1-validation-446.md#order-of-a-run). The
[native fixture](../../fixtures/etex/native-mini/README.md) describes the ERA5 retrieval.

For this decision the raw data of the #446 run were also hashed again and match its manifest. A separate script joined
the positions from the raw rows without the scorer and found the same largest errors. That script is not published.

## Known limits of the evidence

- **One adapter.** Another adapter needs its own evidence. The open WARP and Linux driver problems of #307 are not
  solved. They do not touch this path: both processes completed on the NVIDIA driver.
- **Particles are no sample.** The 16 lanes of a case are identical and serve as consistency checks.
- **Projection.** The harness projects GPU positions with a crate function. No product writer is tested.
- **Raw data.** The large raw outputs are only in the data root. The repository holds the scored evidence and all hashes.
- **Reader check.** It dates from an earlier toolchain (ecCodes 2.24.2). The #446 runs read the same files with 2.34.1.
- **Case manifests.** They name a run manifest that is now only in the Git history (`9634d1b0`). The analyses are
  identified by the hashes that both programs consumed.

## Historical findings

These results keep their original verdicts. None is scored again, and none is an M1 requirement.

| Finding | State | Why it does not block M1 |
| --- | --- | --- |
| `M1-ERA5-DET-320` (#288, #325, #424) | `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`, trajectory without a verdict | It ran before any limit was registered, so its residuals can never be scored. #263 requires margins that were fixed before the outcome was seen. The five registered cases supply them. |
| Registration #292 | contract complete | The five cases are registered, accepted and executed. [#465](https://github.com/Grodahn/flexpart-gpu/issues/465) now owns the three open checks of the historical case. |

The ETEX stochastic reference (#363), multi-release injection, complete provider support, further mass reservoirs and
performance belong to later milestones.

[record]: ../../fixtures/etex/m1-acceptance-263-v1/acceptance.json
[tool]: ../../scripts/corpus/m1_acceptance.py
[registration]: ../../fixtures/etex/m1-registration-292-v1/registration.json
[receipt]: ../../fixtures/etex/m1-registration-292-v1/receipt.json
[equivalence]: ../../fixtures/etex/m1-registration-292-v1/input-equivalence/
[acceptance]: https://github.com/Grodahn/flexpart-gpu/pull/463#issuecomment-8012192477
[reader]: ../../fixtures/etex/m1-reference-11.2-v1/reader/comparison.json
[sources]: ../../fixtures/etex/reader-envelope-v1/vertical-inputs.json
[mass]: ../../fixtures/corpus/proofs/forward-mass-v2/report.json
[identity]: ../../fixtures/etex/m1-validation-446-v1/identity.json
[evidence]: ../../fixtures/etex/m1-validation-446-v1/evidence.json
[verdict]: ../../fixtures/etex/m1-validation-446-v1/verdict.json
[manifest]: ../../fixtures/etex/m1-validation-446-v1/run-manifest.json
[handoff]: ../../fixtures/etex/m1-validation-446-v1/handoff.json
[loop]: ../../src/gpu/meteorology/m1_paired_production.rs
[ledger]: ../../tests/mass_ledger.rs
