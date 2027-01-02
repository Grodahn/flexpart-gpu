# Release ensembles for the scored pairs of the revised PBL cases (#744)

Status 2027-01-02: the tools are qualified with two realizations of each case on two adapters. **The final records are made
later**, on the frozen revision after #643 and #650. This is no R2 evidence and no parity verdict.

Rule: [registration](../../fixtures/corpus/release-records-744-v1/registration.json), committed before the code and before every
ensemble below. Requirements of the gate: [random states of the scored runs](../input-field-evidence.md#random-states-of-the-scored-runs).
The tests and limits are those of [#650](release-initialization-650.md), without a change.

## Ensembles of the original

[`seeded_release_ensemble.py`](../../scripts/turbulence/seeded_release_ensemble.py) runs the driver of #650 with the objects of the
[seed instrument](../oracle-stochastic-identity-11.2.md) that writes the scored runs. Without an identity the output has the bytes of the #650 ensemble. Two runs are equal.

| Identity | Tests failed (of 285) | Smallest p (limit 3.5e-6) |
| --- | --- | --- |
| 1 | 0 | 0.0071 |
| 2 | 0 | 0.0048 |
| 3 | 0 | 0.0042 |
| 4 | 0 | 0.00010 |
| 5 | 0 | 0.0083 |
| 6 | 0 | 0.0037 |
| 7 | 0 | 0.012 |
| 8 | 0 | 0.0039 |
| 9 | 0 | 0.0044 |
| 10 | 0 | 0.0027 |

Every identity was evaluated once. One run of the pristine state and the ten identities takes 50 s.

## Ensembles of the candidate

`corpus-run --release-ensembles FOLDER` makes them after an observed run, in the same process and on the same adapter. The production release stage
draws the velocities from declared values of 15 cells. The fused transport kernel then does the first local step, once unchanged and once with the numbers
made visible; both have to leave the same state. It changes no byte of the run.

The resources of the run still exist then. So the program checks before the run that the capture (90 MB) and the planned peak of the run fit together into the
budget of the run without its reserve. Otherwise it stops and writes nothing. If the capture fails later, the files of the run stay, the
ensembles get no receipt, and the program ends with exit code 1.

- The ensemble depends on key, counter and vertical substeps, not on the case: the three cases give the same bytes for the same realization. So ten
  realizations are ten random samples, not thirty.
- The realization 0 has the registered key. One ensemble serves for both demands.
- [`check_release_ensembles_744.py`](../../scripts/turbulence/check_release_ensembles_744.py) calculates all 983,040 release numbers and first transport numbers again with numpy, from the key in the receipt. This is
  a check of the tool and no part of the gate.

## Qualification of the tools

Revision 1c74f4c1 (after #852), one release program (`88e73f50...`) for both adapters, realizations 0 and 1 of each case, original identities 1 and 2. A first campaign at ee9c5287, before the draws were exported, gave the same ensembles and verdicts.

| Check | WARP | MX150 |
| --- | --- | --- |
| Particles of the case equal the first releases of the ensemble (1000, 500, 1000) | 6 of 6 runs, largest relative gap 1.0e-7 | 6 of 6 runs, 1.0e-7 |
| numpy calculation: largest difference of a mean | 4.7e-7 | 9.1e-7 |
| numpy calculation: releases in another class, of 983,040 | 12 | 5 |
| The same with the next key, as a control | 0.037 and 36,407 | 0.037 and 36,408 |
| Smallest p, realization 0 and 1 | 0.0024, 9.9e-5 | 0.0024, 9.9e-5 |
| The gate repeats the comparison of the draws and the sums of the first cell | 6 of 6, equal bits | 6 of 6, equal bits |
| `representation_differences` | equivalent in 6 of 6 pairs | equivalent in 6 of 6 pairs |
| #52 report | `INPUT_EQUIVALENT`, 21 of 21 fields, 6 of 6 | `INPUT_EQUIVALENT`, 21 of 21 fields, 6 of 6 |

The #58 summary stays `BLOCKED`: two members are no declared ensemble, and the candidate writes no output grid
([ensemble statistics](../ensemble-statistics.md)). Nothing was scored.

Controls on these real pairs. Each one has correct hashes in the record, and each is refused as an integrity error:

- the release files of another realization, of another case and of the other adapter; the ensemble of another realization or the registered one in place
  of the scored one; two exchanged rows;
- with a receipt that matches them: the registered ensemble labelled as the scored one, the ensemble of the other realization with and without its draws,
  the draws of another case, the scored ensemble of the other adapter, and a failing row `F` before the passing one.

## What the rule sees at the size of a case

Smallest difference that one test finds with probability 0.99 at the registered level, by number of releases (`check_release_ensembles_744.py sizes`):

| Releases | Mean | Sigma | Correlation |
| --- | --- | --- | --- |
| 65,536 (one cell of the ensemble) | 0.027 sigma | 1.9 % | 0.027 |
| 10,000 (ten members, stable or unstable) | 0.069 sigma | 4.8 % | 0.070 |
| 5,000 (ten members, neutral) | 0.098 sigma | 6.8 % | 0.098 |
| 1,000 (one member, stable or unstable) | 0.22 sigma | 15 % | 0.22 |
| 500 (one member, neutral) | 0.31 sigma | 22 % | 0.31 |

So the particles of a case cannot replace the ensemble, and no criterion is made from them. The link between both is the address: the
particles of the case are the first releases of the ensemble.

**Not covered:** sigma at 50 m (the arithmetic rule of #500 and #650; two cases release below the lowest registered cell), the start positions,
dependence between realizations, and the concentrations.

## Commands for the final records

One checkout with LF files, without a change between the first and the last command. `git ls-files --eol | grep w/crlf | grep eol=lf` has to be empty.

```bash
cargo build --release --locked --features eccodes --bin corpus-run
# For each CASE and N = 0 to 9: evidence with release ensembles
python scripts/corpus/trajectory_heights.py run --program target/release/corpus-run --case CASE --seed-index N --output EVIDENCE/CASE/seed_00N
# Writes the records; the original needs new heights if the trajectories changed (docs/research/trajectory-heights-151.md)
python scripts/corpus/trajectory_heights.py record EVIDENCE/CASE/seed_00? --original HEIGHTS --original-run RAW
python scripts/turbulence/check_release_ensembles_744.py numbers EVIDENCE/CASE/seed_00?/release/CASE
python scripts/corpus/candidate_ensemble.py run --case CASE --adapter hardware --backend vulkan --name NAME --evidence EVIDENCE/CASE
python scripts/corpus/oracle_ensemble.py run --case CASE --members prescribed --candidate NAME
python scripts/corpus/paired_inputs.py --candidate CANDIDATE_INDEX --original ORIGINAL_INDEX --output PAIRS/CASE
```

Expected time for ten realizations of all three cases:

| Step | MX150 | WARP |
| --- | --- | --- |
| Evidence, 30 runs | 5 min (7 to 11 s each) | 55 min (81 to 140 s each) |
| Records, CPU only | 5 min | 5 min |
| Candidate ensembles | 2 min | 8 min |
| Original ensembles with evidence, Docker, CPU only | 5 min | 5 min |
| Pairs, CPU only | 3 min | 3 min |

The ensembles of the original are committed and need no new run, as long as the #323 instrument stays the same:

```bash
python scripts/turbulence/seeded_release_ensemble.py check
# New runs, with Docker and the built original (docs/reference-environment.md)
python scripts/turbulence/seeded_release_ensemble.py view --build-status STATUS --output VIEW
python scripts/oracle_routine_probe.py run --view VIEW --output RUN -- bash /workspace/flexpart-gpu/scripts/turbulence/seeded_release_ensemble.sh 1 2 3 4 5 6 7 8 9 10
```
