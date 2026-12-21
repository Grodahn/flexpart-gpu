# FLEXPART 11.2 original corpus handoff (#324)

The [versioned handoff](corpus-reference-11.2-v1.json) covers all eleven #324
families from the [locked #319 inventory](reference-inventory-v1.json).
It is the original-only input list for #326. The current legacy corpus
remains explicitly replayable through its existing 11.1 entry.

## Executed references

- [ADV-ANA-001-FP112](../fixtures/corpus/cases/ADV-ANA-001-FP112.json) is a
  registered successor of ADV-ANA-001. Its #51 physical fields are identical,
  and only the case identity and explicitly selected execution profile change.
  The original consumes the existing normalized Fortran options and the same
  synthetic GRIB cache. The [#53 receipt](../fixtures/corpus/proofs/corpus-11.2-v1/ADV-ANA-001-FP112/run_manifest.json)
  binds the case, pristine source/build, inputs, runtime, native output and
  decoder. The original process completed with exit 0; the decoder emitted
  two concentration slices at 00:30 and 01:00 UTC. The resolved COMMAND records
  turbulence and convection disabled, release mass 1024 kg and 1024
  particles. The original logged that dry and wet removal were disabled.
  The existing RECEPTORS warning applies to optional receptor output; the
  required gridded native outputs are present.
- The [forward-mass-v2 proof](../fixtures/corpus/proofs/forward-mass-v2/report.json)
  replays the two #259 controls, confirming native kg and 1 versus 1000 kg
  per particle, with exact aggregate masses of 1024 and 1024000 kg.
- The [11.2 species source identities](../reference/species-physics/flexpart-11.2-sources-v2.json)
  record changed upstream bytes, and the original retained historical
  SPECIES_024 input was accepted with inactive deposition. The upstream
  aerosol example changes its species name and shape-length representation;
  no depositing input is newly admitted on that basis.
- The [early-11.2 original-only series](../fixtures/benchmarks/early-11.2-oracle-v1-receipts/report.json)
  completed all five processes for each of the existing 100000 and 1000000
  particle counts. The only physical overrides are PARTS and MASS, at one kg
  per particle. Each receipt includes actual spawned/alive/terminated counts,
  native and decoded hashes and the qualified executable. The timing was
  recorded by the existing full-executable worker; local verification tasks
  also ran during the campaign, so the recorded timings are diagnostic.
  Historical timing series are preserved. No paired speedup is reported.

The shared directory names are relative to FLEXPART_DATA_ROOT in the
handoff. The benchmark native and decoded products remain under that shared
root, with compact source-bound receipts tracked in Git. Deterministic
native and decoded products and mass-control native output are also tracked.
The upstream source tree and meteorology cache are reused rather than copied. The exact captured output and execution-receipt directories have a byte-preserving Git policy; normalized case and workload definitions retain the canonical LF policy.

## Stochastic and blocked references

The handoff enumerates each blocked case and its historical input hashes.
#335 has registered and generated all seven Wind/PBL/deposition
successors under the #323 instrument. See the [case admission, original
run receipts and #326 handoff](corpus-stochastic-11.2.md).

Two families remain BLOCKED. Each row names a separate open owner, so
closing #324 does not leave an unsupported path without an owner. The
checker rejects a blocked row that has no owner, that #324 owns itself,
or whose owners differ from the inventory blockers.

- **CORPUS-ETEX-MINI-013 (unsupported original profile).** The
  historical release is a timed window from 1994-10-23 16:00 to
  1994-10-24 03:40 UTC, 5-15 m above ground and run at LSYNCTIME=900.
  In 11.2, `initialise_mod.f90:150-270` spreads the release over the sync
  steps and draws the x, y, class and z positions with `ran1`. These
  draws are interleaved with the turbulence `ran3` draws
  (`advance_mod.f90:160`). The #323 qualification and the #335 admissions
  cover only instantaneous, zero-extent point releases, so this profile
  has unqualified RNG. Also, `scripts/run-etex.sh` resolves only
  `reference/flexpart-11.1.json`. #362 owns the seed-instrument
  admission (qualify or reject). #363 owns the version-aware original-only
  runner and the `ETEX-MINI-013-FP112` successor. The inventory
  classifies the family as REQUIRES_CONTRACT, so #363 can register a
  REGENERATED successor. The #52 input-equivalence blocker remains.
- **CORPUS-RESTART-010 (not an admitted case).** `fixtures/corpus/corpus.json`
  lists RESTART-010 as blocked. No historical 11.1 original output, receipt
  or threshold exists, so there is nothing to regenerate. The retained
  inputs are only the IPIN=0 first stage. The IPIN=1/LOUTRESTART
  continuation, the restart file contract and the re-seeded RNG state are
  undefined; restart files carry no RNG state, and IPIN other than 0 is
  outside the #323 envelope. Admitting the case would add a new case,
  which the #324 stop rule excludes. The missing candidate restart API
  only prevents a paired run. #364 owns the admission decision. No restart
  implementation belongs to #324.

The independent ETEX observation data and analytical synthetic GRIB profile
remain unchanged. M1 belongs to #320, REPEAT-009 to #323, and the legacy
unexecuted large workloads to #116.

## Handoff to #326

The `completion` block of the [handoff](corpus-reference-11.2-v1.json) is
the finite #326 input list. The checker requires it to match the family
states exactly.

| State | Families | #326 treatment |
| --- | --- | --- |
| GENERATED | CORPUS-ADV-001, CORPUS-MASS-PROOF, CORPUS-SPECIES, BENCH-EARLY-V2, CORPUS-WIND-002-003, CORPUS-PBL-004-006, CORPUS-DEPO-007-008 | Bind the listed successor cases, #53 receipts and raw/decoded hashes; obtain its own candidate/device and input-equivalence evidence |
| UNCHANGED | CORPUS-SYNTH-GRIB, ETEX-OBS | Keep the existing analytical/independent references |
| BLOCKED | CORPUS-ETEX-MINI-013 (#362, #363), CORPUS-RESTART-010 (#364) | Record as BLOCKED with these owners; never PASS |

The outside-scope rows (M1 #320, REPEAT-009 #323, DECAY-011/CONV-012,
#116 workloads) are listed with their owners. Benchmark timing is
diagnostic and supports no speedup claim. This handoff establishes no
paired verdict, threshold or input-equivalence result.

## Reproduction and integrity

Run from the repository root with the shared data root set and the qualified
#318 cache available. Use a fresh output directory for each invocation.

```bash
bash scripts/run-corpus.sh oracle ADV-ANA-001-FP112 --reference target
python scripts/corpus/prove_forward_release_mass.py --qualified-run PATH_TO_NEW_CORPUS_RUN --output-dir target/forward-mass-11.2
python scripts/benchmark_early.py --oracle-only-target --output /absolute/path/to/new-benchmark-run
python scripts/check_corpus_reference_11_2.py --shared-root "$FLEXPART_DATA_ROOT"
python scripts/test_check_corpus_reference_11_2.py
python scripts/reference_inventory.py
```

The mass proof uses the existing netCDF4 Python dependency. The integrity
check includes the shared original options, weather, native/decode hashes,
receipt identities and finite case coverage, with missing or wrong revision,
missing metadata and stale or missing native/decoded output rejected.
A successful integrity check establishes the retained reference set only;
the historical threshold contracts and future paired verdicts are untouched.

Local verification retained under `target/issue-324/` includes the
reference/benchmark/provenance tests, Cargo formatting, Clippy, 124 case
unit tests and the public case serialization contract. The legacy fixture
generator suite exhibits the same ten failed assertions and two errors on
the unchanged #318 baseline and the final branch. The explicit new successor
passes its schema check. Full GPU/candidate comparison runs are outside #324.
