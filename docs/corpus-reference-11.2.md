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

## Blocked references

The handoff enumerates each blocked case and its historical input hashes.
The #323 contract is merged and qualifies WIND-UNI-002 for the seedable
original instrument. Its qualification receipts already contain the ten
requested identities; these are linked in the handoff and can be adopted
by #335 after versioned successor registration. The other six Wind/PBL/
deposition cases remain blocked on explicit eligibility for their physical
inputs and process configurations. ETEX-MINI-013 also consumes randomness,
including a timed, vertically extended release.
Its original execution profile requires a qualified #323 identity and a
version-aware oracle-only ETEX runner. The existing #52 input-equivalence
blocker remains. RESTART-010 has no admitted equivalent run.

The independent ETEX observation data and analytical synthetic GRIB profile
remain unchanged. M1 belongs to #320, REPEAT-009 to #323, and the legacy
unexecuted large workloads to #116.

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
