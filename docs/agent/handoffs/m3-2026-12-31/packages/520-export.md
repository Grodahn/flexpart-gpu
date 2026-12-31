# #520/#151 slice: export of the inputs that the candidate used
Model: claude-opus-5-6. PR https://github.com/Grodahn/flexpart-gpu/pull/841 (open, not reviewed, CI not awaited), branch feat/520-candidate-export, head dd53f6ac, everything pushed.
Worktree D:/dev/worktree/flexpart-gpu/m3q-b is clean. No lock held. origin/main 3adeaf99 (#834, #832, #836) is merged in, PR 835 is not.
Commits: b26284b1 registration, 7d7eb809 code, 6de62de5 stale program check, 919627d1 test, 97e1d763 first evidence, 12acf32b empty folder, f8ca7728 sign of the mixing height (revision of the stored evidence), then repeated evidence, test-only edit, merges.
Files bound to M1, files of #642, registrations and historical fixtures: unchanged.
Logs in logs/520-export/: final-warp, final-mx150, last, offline (exit 1, line ends), decoder-checks, local-checks-1 (exit 1, the empty folder), run-{warp,mx150}-3, build-release-3.

The rest is the text of the PR.

Part of #520. Part of #151.

`corpus-run` can now run one realization of `PBL-STABLE-004-R2`, `PBL-NEUTRAL-005-R2` or `PBL-UNSTABLE-006-R2` on the canonical production route and export the inputs that this route used on the device, in the form that `scripts/corpus/field_evidence.py` reads. Report: `docs/research/candidate-export-520.md`.

**Decision before coding.** The old `corpus-run` could not do this: it had one synthetic column, copied surface values and a density quotient of zero. All library parts existed, so this PR adds an explicit second route (`--canonical-weather`, feature `eccodes`). The default route keeps its behaviour. Moving the default route and its consumers is a package of its own and is not started.

## Result (seed index 0, GeForce MX150 on Vulkan and WARP on DX12, one release executable of `f8ca7728`)

| Field | Stable | Neutral | Unstable |
| --- | --- | --- | --- |
| `meteorology.oracle_transformation` | equivalent | equivalent | equivalent |
| `meteorology.candidate_transformation` | by registered rounding | by registered rounding | by registered rounding |
| `domain_grid` | equivalent | equivalent | equivalent |
| `vertical_coordinate` | **not demonstrated** | by registered rounding | by registered rounding |
| `representation_differences` | **not demonstrated** | **not demonstrated** | **not demonstrated** |

The same on both adapters and in all 12 steps. **No case is `INPUT_EQUIVALENT`**, and there is no parity claim. No registered rule refused a value. No rule, bound or registration was changed.

- Stable, vertical: a candidate particle is at 483.90 m, the original has no sample above 468.12 m (2 of 21 required heights are missing).
- Representation: the candidate starts at rest (#650). The cases also name limitations of the default route.

## What is proven, and at which level

| Claim | Evidence |
| --- | --- |
| Values are device readbacks of what the step used | In every exported step (production path): the extra pass has the words of the density pair and of W of the step in every particle lane, else the run ends. U and V: only in a library test, against the first transport stage. W is zero in these cases, so there it shows only that the pass ran |
| Another source changes the export; a missing pass, another step or another bracket fails | `test_input_observer_*` (library, synthetic weather that changes in space, height and time) |
| Passive | All six pairs with and without observer: equal seed file, particles, ledger, random counters, and plan without the observer rows. 36,672 to 70,944 bytes on the device, equal to the plan rows |
| Binding | Case, dataset, registration, clean checkout, executable, adapter, hash of every file. Foreign dataset, other case version, stale program, no adapter and an existing folder are refused |
| Gate result | `scripts/corpus/test_candidate_export.py` recomputes both reports from the stored exports, offline |

The registration (`b26284b1`) was committed before the code and before the first value. **Please merge without squash or rebase.**

## Failed on the way

- The program test failed once: a run without observation left an empty folder `resolved_inputs`. The code was wrong and is corrected (`12acf32b`); the assertion is unchanged. All exports were repeated with the corrected program, with equal values.
- The same test first expected different winds in the three cases. They have the same wind, so it now compares the density only (`919627d1`). This was found from the first exported values. It is no registered rule, but the registered control "dataset of another case" can therefore show density and surface only.

## Checks on the final code

| Check | Result |
| --- | --- |
| `cargo fmt --check`, clippy with and without `eccodes` | clean, no new warning in changed code |
| `--test corpus_candidate_export_520` | 2 of 2 on MX150 and WARP |
| `--lib input_observer` | 5 of 5 on MX150 and WARP; on WARP also with `FLEXPART_GPU_VALIDATION` and `FLEXPART_GPU_COMPACTION` (before the last test-only edit) |
| `--lib input_observer standard_native cohort_plan` 45, `--test cohort_plan_gpu` 7, `--bin corpus-run` 26, `--test integration corpus` 11, `--bin standard-run` 5, `--bin m1-scale-run` 42 (10 ignored, they need local datasets) | pass on WARP |
| `scripts/run_offline_tests.py` | **104 of 105.** `scripts/windows/test_decoder_checks.py` fails on this Windows checkout because of line ends. It passes with `core.autocrlf=false` |

**Not run:** Lavapipe (the new CI step in `era5-etex-decoder.yml` runs it for the first time), the complete library and integration suites on this branch, the merge with PR #835, realizations other than seed index 0, any new run of the original. CI was not awaited. No independent review has taken place.

## Look at first

1. `src/simulation/timeloop/forward/input_observer.rs` and `observation.rs`: is the pass really the one of the step, and is the limit for U and V acceptable?
2. `src/bin/corpus-run/canonical.rs`: composition against `standard-run/run.rs`. The program knows no revision of its build. It compares six compiled source files with the checkout; for all others the build has to follow the checkout.
3. `physics_profile_sha256` is version 1, which the cases name. The receipt lists what the canonical route does instead.
4. The gate does not see the route of a run: a scored diagnostic run of the same executable could be paired with a canonical export.

## Open

| Open point | Owner |
| --- | --- |
| Original samples above 468.12 m for the stable case. In all three cases the highest sample lies below the mixing height, so other realizations can need it, too | #151 |
| Release state of the candidate | #650 |
| Canonical route as default of `corpus-run`, its consumers (`run-corpus.sh`, `candidate_ensemble.py`, evaluator), route check of the gate, limitations named in the case files, scored ensembles | #520 |
| Physics profile version 2 | #682 |
| Local time steps and passes | #630 |
| Merge with PR #835 (#642): a trial merge has no conflict; **not built, not run**. By reading, the exported fields and samples cannot change, and no particle was above the mixing height. After the merge run the commands below again and compare `particle_words_sha256` in `run.json` | the second of both PRs |

## Commands

```bash
# build with ecCodes (docs/windows-eccodes.md on Windows), on a checkout without changed files
cargo build --release --locked --features eccodes --bin corpus-run
# card: WGPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0    WARP: WGPU_BACKEND=dx12 FLEXPART_GPU_SOFTWARE=1
C=PBL-STABLE-004-R2; W=fixtures/corpus/regional-weather-520-v1/$C/dataset.json
target/release/corpus-run --case $C --seed-index 0 --canonical-weather $W --observe-resolved-inputs --out-dir out/observed
target/release/corpus-run --case $C --seed-index 0 --canonical-weather $W --out-dir out/plain
python scripts/corpus/candidate_export.py out/observed/$C --without-observer out/plain

cargo test --locked --features eccodes --test corpus_candidate_export_520 -- --nocapture --test-threads=1
cargo test --locked --lib input_observer -- --nocapture --test-threads=1
python scripts/corpus/test_candidate_export.py
```

## Files that exist only on the machine of the author

Nothing in the repository needs them. The complete exports of both adapters are in `fixtures/corpus/candidate-export-520-v1/evidence.zip`. Below `D:/Dev/FLEXPART-GPU/Target/m3-qualification/`:

| Path | Content | Produce again |
| --- | --- | --- |
| `logs/520-export/` | build, test and run logs, `mx150-3`, `warp-3` (stored), `mx150-2`, `warp-2` (first runs, equal values), small scripts around the commands above | commands above |
| `data/520/` | readbacks of PR #831 and two preparations of the regional weather | `docs/research/regional-weather-520.md`, "Reproduce" |
| `data/151/heights-a/` | raw run of the original for all heights (PR #833) | `docs/research/pbl-input-equivalence-151.md`, "Further sample heights". The next observation above 468.12 m uses the same procedure |

🤖 Generated with [Claude Code](https://claude.com/claude-code)
