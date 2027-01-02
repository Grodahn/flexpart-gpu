# Canonical route of the revised PBL cases (#520)

`PBL-STABLE-004-R2`, `PBL-NEUTRAL-005-R2` and `PBL-UNSTABLE-006-R2` run in `corpus-run` on the canonical production
step with regional native weather. Every scored comparison of them uses this route only. This page says what a run
names, and how its input evidence is bound to it. The [registration](../fixtures/corpus/canonical-route-520-v1/registration.json)
owns the names and the rules and was committed before the code.

**State:** the tools are qualified. No case is `INPUT_EQUIVALENT`, and no score of these cases exists.
[#643](https://github.com/Grodahn/flexpart-gpu/issues/643) (turbulence above the layer) changes the production result again, so the final runs come after it.

## Which route a case takes

| Command | Revised PBL case | Other case |
| --- | --- | --- |
| no `--route` | canonical | diagnostic (`legacy-diagnostic-timestep`, or the isolated kernel for ADV-ANA-001) |
| `--route canonical` | canonical | refused, no registered weather ([#682](https://github.com/Grodahn/flexpart-gpu/issues/682)) |
| `--route legacy-diagnostic` | diagnostic, never comparable | diagnostic |

The canonical route needs a build with the feature `eccodes`. A build without it refuses the command before it writes anything. There is no fallback.

```bash
cargo build --release --locked --features eccodes --bin corpus-run
target/release/corpus-run --case PBL-STABLE-004-R2 --seeds 10           # several realizations, weather decoded once
scripts/run-corpus.sh candidate PBL-STABLE-004-R2                       # the same, builds with ecCodes
```

Several realizations give `seed_NNN.json` with a receipt `run_NNN.json` each. `--seed-index I` gives `seed_III.json` and `run.json`.
A realization does not depend on the others in its process: the files are equal byte by byte.

## What a run names

The receipt `flexpart-gpu.corpus-canonical-run.v2` holds route, registration, case, dataset, seed index, execution, build, adapter, integration
(step length, steps, vertical substeps), memory plan, digests of the particles and of the ledger, random counters and the hash of every file.
`candidate_route` of the [#53 record](run-provenance.md) holds the part that version 1 of that record has no entry for.

### Build

A revision in a file shows what the checkout was, not what the program is. So [`build.rs`](../build.rs) gives the library a digest of everything that the compiler
reads for it: Rust files, shaders, the embedded fixtures, vendored crates, `Cargo.toml`, `Cargo.lock`, and `build.rs` itself. It adds profile, optimization level,
target, features, `RUSTFLAGS` and compiler. [`build_identity`](../src/build_identity.rs) compares this digest with the checkout:

- changed tracked file in the checkout: no revision;
- untracked Rust file or shader below `src`: another digest, no revision;
- sources of the program other than those of the checkout: no revision;
- built from another version of the sources: no revision, with the command that rebuilds.

The digest has no revision in it. A revision would compile the library again after every commit and would be missing in a build without Git, while the digest proves
the same: the program has the sources of the clean revision. Sources of a program are compared by the program itself, so an edit in `src/bin` does not
compile the library again. `corpus-run --build-identity` prints the result and fails if there is none. A debug build runs, but its receipt is no evidence.

## What is bound

The gate compares the receipt of the input evidence with the record of the scored run. A missing entry is refused like a wrong one.

| Entry | Compared in |
| --- | --- |
| Route, registration, case, dataset, integration, release build | [`canonical_route.py`](../scripts/corpus/canonical_route.py), `check_receipt` against the registration |
| Case, realization, revision, executable, adapter, route, registration, dataset, build, integration | the same, `require_same_run` |
| Result: the run with observation and the scored run wrote the same seed file | the same. The observer changes nothing, so equal bytes are expected |
| Documents of all steps | [`field_evidence.py`](../scripts/corpus/field_evidence.py). Each one is an input of the scored run, and each has to be equivalent |
| Route of the seeds in a comparison | `evaluate_case.py` (`EXECUTION_BINDING_MISMATCH`) and `compare_corpus.py`, as soon as an original is given |

Receipts of version 1, their records and reports keep bytes and verdict. `candidate_export.py` reads them. No scored run accepts them.

### Each realization needs its own evidence

The particles of a realization decide up to which height both programs have to read equal values, and this height differs between
realizations. The [ensemble statistics](ensemble-statistics.md) demand an `INPUT_EQUIVALENT` report for every member anyway. So the registered rule is *each*: evidence of one realization says
nothing about another one. One run of the original can serve many realizations.

## Ensemble with evidence

The evidence exists before the scored run, because it is an input of that run.

```bash
# Plain, discovery and observation run of each realization; the last one also writes the release ensembles of #744
python scripts/corpus/trajectory_heights.py run --program PROGRAM --case CASE --seed-index 0 --output EVIDENCE/seed_000
# Check them and write EVIDENCE/seed_000/CASE.record.json; --original, if the trajectories need new heights of the original
python scripts/corpus/trajectory_heights.py record EVIDENCE/seed_000
# Scored members with the same program
python scripts/corpus/candidate_ensemble.py run --case CASE --adapter hardware --evidence EVIDENCE
```

PROGRAM has to come from `cargo build --release --locked --features eccodes --bin corpus-run`, the command of the ensemble. `cargo test` links another `corpus-run` to the same
path, because Cargo then adds the features of the test dependencies. Both have the same source digest but another hash, so evidence of one is refused for the other. Do not run `cargo test` between evidence and ensemble.

`candidate_ensemble.py` refuses evidence of another build, route, case or realization before the first member, and a member with another result after it. It copies the evidence into the
ensemble. Without `--evidence` the ensemble is complete too, but its index says `evidence: null`, and nothing can be scored with it. The index has [version 2](../schemas/candidate-ensemble-index-v2.schema.json) for these cases.

### The corpus index comes first

`fixtures/corpus/corpus.json` is an input of every member and a source of `corpus-run`. `evaluate_case.py` and `compare_corpus.py` refuse a score as long as it says `INPUT_EQUIVALENCE_NOT_DEMONSTRATED` for
the case. So every change of the index or of the status of a case comes **before** the release build of the final runs (#60). The new word must not claim equal inputs, because only the #52 report of each member decides that.

After a later change, members stay verifiable if the former index is registered in `fixtures/corpus/pbl-r1-history.json`, and every output keeps its hash. A new member then needs a new build and new evidence.

## Limitations that the case files name

The case files describe the diagnostic route: no density term, another convective velocity scale, a start at rest. They keep their bytes, because evidence and admission of the
original are bound to their hashes. A record of the canonical route can [resolve these limitations](input-field-evidence.md#limitations-of-the-diagnostic-route-520) with evidence of its own run.

## Another integration

The route has no option for the step length or the number of substeps. Both come from the case and the physics profile, and the receipt names them. So a run with another
integration can never use the evidence of this one. [#630](https://github.com/Grodahn/flexpart-gpu/issues/630) needs such runs and has to register them as cases of their own or extend the registration.

## Qualification of the tools

2027-01-01, revision `d7cd2b0d`, release build, WARP (Dx12) and NVIDIA GeForce MX150 (Vulkan, driver 582.42). Seed indices 0 and 1 of each case, one new run of the original for the heights of all twelve runs.
**This is no R2 evidence**, because #643 changes the production result.

| Check | Result on both adapters |
| --- | --- |
| Files of one process with three realizations against separate processes, and against the evidence runs | equal bytes in all cases |
| Gate for each of the twelve records | four fields `equivalent`, `representation_differences` open. The only reason is `INITIAL_TURBULENT_STATE` without a #744 record |
| Ensemble of two members with evidence | six of six `COMPLETE`. The inputs count as not judged |
| Evidence with exchanged realizations, and that of another case | refused before the first member |
| Evidence of a program that `cargo test` had linked | refused |

Three realizations in one process need 2.1 to 2.5 s on the MX150, one needs 1.9 to 2.4 s, because most of the time is start and decoding.

## What stays open

- The evidence has to exist before the original runs, because it is among its inputs. New evidence of a candidate therefore needs [new runs of the original](oracle-ensembles.md#members-for-scored-pairs).
- The registration names one route and the time step of the case. A run with another local step, such as the arms of [#630](research/timestep-comparison-score-630.md), gets no input evidence from it.
- The final [release ensembles](input-field-evidence.md#random-states-of-the-scored-runs) of each realization, on the revision of the final runs. The tools exist.
- `physics_profile_sha256` is version 1, which the cases name (#682).
- Crates are identified by `Cargo.lock` only. Shared system libraries, such as ecCodes, are not identified at all. A wrongly decoded weather would change the exported inputs, which the gate compares with the original.
- Whoever can write the files and all their hashes can forge them. See [the bound](research/trajectory-heights-151.md#a-forged-value).
