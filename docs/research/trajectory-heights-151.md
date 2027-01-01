# Sample heights that the particles of a run determine (#151)

The vertical check of #52 compares both programs at the higher one of their two highest particles, and midway between it and the next lower knot
(stored height, release height or ground), among other heights. These two heights are known after a run only.
The candidate samples at heights that are fixed before the run, so both exports of the stable case in PR #841 lack them.
Every change of the production physics moves them again. This procedure obtains the samples without a new list of fixed heights.

[Registration](../../fixtures/corpus/trajectory-heights-151-v1/registration.json), committed before the code and before the first new candidate value.

**State:** the tool is qualified on revision `af168b7b`. This is not the final R2 evidence: #650 and #643 will change the trajectories. No case is
`INPUT_EQUIVALENT`, because the release state and the limitations that the cases name stay open.

## Procedure

One realization runs three times with one executable on one adapter:

| Run | Observation | Gives |
| --- | --- | --- |
| `plain` | none | proof that the observer changes nothing |
| `discovery` | registered heights of #520 | highest particle and stored heights |
| `observation` | registered heights and those of the height request | the missing samples |

```bash
# Adapter by environment: WGPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0, or WGPU_BACKEND=dx12 FLEXPART_GPU_SOFTWARE=1 for WARP.
# The checkout needs no changed tracked file, and the program has to be built from it.
cargo build --release --locked --features eccodes --bin corpus-run
python scripts/corpus/trajectory_heights.py run --program target/release/corpus-run --output RUNS --case PBL-STABLE-004-R2 --seed-index 0
python scripts/corpus/trajectory_heights.py check RUNS --output report.json
python scripts/corpus/trajectory_heights.py record RUNS     # the same check, then RUNS/<case>.record.json for a scored run
```

If the original lacks a sample, `check` refuses and names the height. One run of the original (18 short executions, about 3 minutes) serves any number of requests:

```bash
python scripts/corpus/trajectory_heights.py original RUNS [RUNS_OF_ANOTHER_ADAPTER ...] --output ORIGINAL
python scripts/corpus/original_resolved_heights.py --registration ORIGINAL observe --data-root "$FLEXPART_DATA_ROOT" --output RAW
python scripts/corpus/original_resolved_heights.py --registration ORIGINAL report RAW
python scripts/corpus/trajectory_heights.py check RUNS --original ORIGINAL --original-run RAW --output report.json
```

`observe` needs a checkout without changes and without new files, so these folders belong outside of it.

## Who decides what

- **Heights:** `comparison_heights` in [`field_evidence.py`](../../scripts/corpus/field_evidence.py), the function that the vertical check itself calls. It was
  inside the check before; the rule is the same. [`trajectory_heights.py`](../../scripts/corpus/trajectory_heights.py) has no height of its own.
- **Values:** the unchanged rules of the gate, for the discovery run and for the observation run.
- **Samples of the candidate:** the unchanged device pass of [the observer](candidate-export-520.md#what-is-read).
- **Samples of the original:** the v3 files, or a run of the unchanged [`original_resolved_heights.py`](../../scripts/corpus/original_resolved_heights.py).

## Height request

The heights reach the program in a file, [`height-request-v1`](../../schemas/height-request-v1.schema.json), with `corpus-run --height-request`. The
[program](../../src/bin/corpus-run/height_request.rs) does not trust it:

- It counts only for a run with the same case version, dataset, seed index, registration, revision, executable and adapter with driver.
- Every added height has to be one that the request declares as required and that the registration lacks. No required height may stay without a sample.
- At most 256 heights can be added. Each one costs a lane on the device and a readback in each step, and two programs with 38 stored heights require at most 155.
- The registered heights are sampled in every case. The receipt names the hash of the request and the added heights in `observation.height_request`, apart
  from `registration_sha256`. `candidate_export.py` refuses such a folder if nobody gives it the request. So an added height never passes as a registered one.
- The program does not derive the heights. The check forms the request again from the discovery run and compares every entry.

Other ways were rejected. A command line with numbers would leave no trace of their origin. A selector in Rust would be a second owner of the rule. A new
registration for each run would make fixed heights again. One run that observes again after its end has no lanes of the earlier steps, so its samples would come from another path.

## What is compared

| Runs | Equal |
| --- | --- |
| plain, discovery | seed file, final particle words, ledger, counters of the random stream, plan without the rows of the observer, all other entries of the receipt |
| discovery, observation | the same; a digest of the positions of all particles in each step (`observation.step_positions_sha256`, new in the receipt); highest particle; required heights; weather, release state and ranges; every sample at a registered height in every step |
| acquired original, v3 | the trace without the new samples has the hash of the v3 trace; the export follows from the raw trace again; every v3 sample keeps its words; same build and observer |

A difference ends the check. A required height without a sample ends it too. The tool has no code that calculates a sample.

## Negative controls

| Control | Refused by |
| --- | --- |
| Request of another seed index, executable, revision, adapter or dataset; one height missing | the real program (`test_height_request_adds_samples_and_changes_nothing_else`) and the check |
| Request of another case, registration or discovery run | the check; the program has the same comparison as a unit test |
| A missing sample, on each side | the check |
| Other position in one step, other final particle, ledger or counter | the check |
| Observer that changes the state | the check, against the run without observation |
| Foreign executable in the observation run | the check |
| Changed sample | the hash in the receipt. With a new hash: at a registered height the discovery run, at an added height the rule of the gate, see [the bound](#a-forged-value) |
| Interpolated value in the discovery run | the list of heights. The rules of the gate would accept the value, so they cannot be this control |
| Changed sample in an acquired original | the raw trace |

The tests are in [`test_trajectory_heights.py`](../../scripts/corpus/test_trajectory_heights.py) with constructed runs, in `corpus-run` and in
[`corpus_candidate_export_520.rs`](../../tests/corpus_candidate_export_520.rs).

## A forged value

Whoever can write the files and all their hashes can write false values. At a registered height the discovery run refuses them. At an added height
the gate still bounds them: it compares each sample with the exact interpolation of the candidate's own stored levels (18 epsilon for density, gradient
and wind, epsilon = 2^-23), and these levels have to equal those of the discovery run. In the review of PR #845 a forgery by 16 ulp passed and one by 64 ulp was
refused, for density, gradient and U; the device itself is about 2 ulp from the exact interpolation. So a false value that passes is at most
about 20 ulp wrong and cannot hide a physical difference. What is lost is the proof that the value was measured.

**Rule for the final R2 evidence:** repeat the observation run with the same request, executable and adapter, and compare the hashes of all its documents.
`run` into a second folder does this, because an equal discovery run gives an equal request. The folders `requests` and `observation` of both have to be
equal in every byte (`diff -r`). A difference, also in the request, refuses the evidence. The qualification below has no such repetition.

## Result

One release executable of revision `af168b7b` (`22016a9a...`) on a GeForce MX150 (Vulkan, driver 582.42) and on WARP (DX12, driver 10.0.26100.10248).
"By rounding" means inside the bounds that were registered before, not equal in bits. The other fields have the state of
[PR #841](candidate-export-520.md#result) in every run.

| Case, seed index | Highest particle, MX150 and WARP [m] | Required heights | Added for the candidate | New in the original | `vertical_coordinate`, discovery -> observation |
| --- | --- | --- | --- | --- | --- |
| Stable, 0 | 483.8963317871094, 483.89630126953125 | 21 | 474.3436279296875 and the highest particle | none, v3 has them | not demonstrated -> equivalent by rounding |
| Neutral, 0 | 1409.85791015625, 1409.8582763671875 | 39 | none, the original is higher | none | by rounding -> by rounding |
| Unstable, 0 | 2054.67431640625, 2054.673828125 | 43 | none, the original is higher | none | by rounding -> by rounding |
| Stable, 1 | 481.80572509765625, 481.8056335449219 | 21 | the highest particle and 473.29833984375 (MX150), 473.29827880859375 (WARP) | the same four heights | not demonstrated -> equivalent by rounding |

- All 12 steps give the same states. `representation_differences` stays open in every case, so **no case is `INPUT_EQUIVALENT`**.
- In all eight realizations the three runs were the same run in the sense of the table above.
- At seed index 0 the final particles, ledger, counters and registered samples have the words of PR #841.
- Seed index 1 was registered for one purpose: a real acquisition from the original. One run of the original served both adapters. Without it the check refused. A changed sample in a copy of its exports was refused, too.
- [Stored](../../fixtures/corpus/trajectory-heights-151-v1/): the three runs of the stable case at seed index 0 on both adapters, and the reports of all eight realizations. The other runs and the raw original run are not in Git; the reports hold the hashes of their receipts.

## Limits

- The samples cover the required heights of **one** realization on **one** adapter. The two adapters have different highest particles, in the last digit only, and need
  different samples. An ensemble needs the procedure [for each realization](../canonical-corpus-route.md#each-realization-needs-its-own-evidence).
- The highest particle of the candidate is that at the start of a step and at the end of the run, as the registration of #520 says. Positions inside a step, such as the second
  stage of the transport, are not read back. The export of the original contains its local steps. #630 has to look at this again.
- Between the required heights nothing is measured. The midpoints test that both samplers are linear there.
- The run without observation has no positions of single steps. Its witnesses are the final particles, the ledger and the counters.
- A file cannot prove that its values were measured; [the bound](#a-forged-value) limits what a false one can hide.
  That values come from the device is shown by [the tests of the observer](candidate-export-520.md#why-these-are-device-values), not here.
- Above the mixing height of the original, particles are moved without the density pair that the observer samples. The gate asks for it there all the same. The report and a new
  registration name such heights. A rule for them belongs to #643 and #151.
- The program of these runs compared only seven of its source files with the checkout. [Later ones](../canonical-corpus-route.md#build) compare all of them.

## Removal

`--height-request` and the tool belong to the observer and go with it, see [candidate-export-520.md](candidate-export-520.md#removal).
