# FLEXPART 11.2 original-only M1 reference (#320)

Evidence level: genuine original 11.2 routines and full executable,
original-only. This is not a candidate comparison, not an 11.1-versus-11.2
study and not an M1 verdict. No tolerance is introduced.

- Fixture and handoff: [m1-reference-11.2-v1](../../fixtures/etex/m1-reference-11.2-v1/handoff.json)
- Publisher, verifier and negative controls: [m1_reference_11_2.py](../../scripts/corpus/m1_reference_11_2.py),
  tests in [test_m1_reference_11_2.py](../../scripts/corpus/test_m1_reference_11_2.py)
- Container stages: [m1_reference_11_2_original.sh](../../scripts/corpus/m1_reference_11_2_original.sh);
  host driver: [m1_reference_11_2_run.sh](../../scripts/corpus/m1_reference_11_2_run.sh)

## Reference and build

The target selection (#317) resolves FLEXPART 11.2 at
`d511c8cf8877a7fd1e57c48308706d0930687a62` with profile
`flexpart-11.2-single-thread` v1. All original code comes from the #318 cache
entry `922efdd4…24e5`. `oracle_release_build.py prepare --reference target`
reported `REUSED`; no FLEXPART build or download was repeated. Before use, every
cached object and the executable (`3bf6d793…2f8`) is rehashed against the
#318 receipt. The pristine v11.2 checkout stays clean before and after every
stage.

Two executables run the model:

| Executable | Flags | Use |
| --- | --- | --- |
| #318 pristine `FLEXPART` | qualified `-O3 … -march=x86-64 -fopenmp` | Pristine run and repeat (#53 oracle executions) |
| Observation build of the same pinned source | the qualified flags with `-O0` and `-g` only, asserted for every compile line | Untraced observation run, #280 GDB trace, ground controls, #284 update-xy |

The observation image adds only GDB 12.1 to the locked #318 image
([Dockerfile](../../scripts/corpus/m1_reference_11_2_observer.Dockerfile)).

## Probes execute the unchanged 11.2 routines

The seven repository probes are reused unchanged: #266 reader, #264 direct
column, #272 initializer, #293 geometry, #294 prepared wind, #311 attribution
and #270 Petterssen. Each is compiled at `-O0` and linked against the cached
11.2 objects (all except `FLEXPART.o`). For every required routine, the
publisher requires a relocation in the driver object and the resolved `T`
symbol in the linked binary. The routines are `gridcheck_ecmwf`,
`readwind_ecmwf`, `verttransform_init`, `verttransform_ecmwf`,
`verttransform_ecmwf_heights`, `verttransform_ecmwf_windfields`,
`interpol_wind` and `interpol_wind_short`. Driver bytes must equal the
repository blobs.

## Successor case

`M1-ERA5-DET-320` ([case.json](../../fixtures/etex/m1-reference-11.2-v1/case.json))
binds the unchanged #277 v2 declaration by hash. The #277 case file and every
11.1 artifact are untouched. The unchanged generator, applied to the 11.2
`options` tree, regenerates options that are byte-identical to the six #277
physical option receipts. Only 11.2 ancillary files (`sfcdata.t`,
`sfcdepo.t`, `IGBP_int1.dat`, `PARTOPTIONS`) come from the pin. The #52
static audit remains `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`.

The [11.2 preflight](../../fixtures/etex/m1-reference-11.2-v1/preflight-11.2.json)
parses the namelist echoes written by the pristine 11.2 run and checks them
fail-closed against the declaration. It covers direction, start/end, 900 s
sync, `CTL=-5`, `IFINE=1`, disabled turbulence, mesoscale turbulence,
convection and subgrid terrain, output steps, the point release at 10 m AGL,
16 kg in 16 particles and species 24. The run reports wet removal, dry
deposition and scavenging as off. It samples exactly the 21, 00 and 03 UTC
members. The 06 UTC member is reader-admitted but never sampled. The PBL
branch with h-based reflection is taken at every step.

The canonical #51 v2 successor manifest
[`M1-ERA5-DET-320.json`](../../fixtures/corpus/cases/M1-ERA5-DET-320.json)
uses the 11.2 execution profile that #324 registered. It follows #324's
successor rule: it equals the frozen #277 manifest with only `case_id` and
`execution_profile` replaced. `canonical_successor_case()` enforces this
fail-closed at stage, publish and verify. The Rust case contract loads,
validates and round-trips it. The #53 run manifest binds this canonical
manifest, as #324 does for `ADV-ANA-001-FP112`. M1 is not added to the
`corpus.json` `reference_successors` registry: that registry and
`require_successor_case` cover corpus-runner cases with a
`fixtures/corpus/fortran` fixture and no oracle seed object, and M1 has
neither.

## Original observations

| Observation | Result |
| --- | --- |
| #266 reader, 21/00/03/06 UTC | PASS for exact independent decode; every missing-rain control stops with exit 1 and the 11.2 diagnostic `precipitation fields missing in wind field file` (11.1: `Conditions for precipitation interpolation not fulfilled!`) |
| #264 direct columns | 24 column outputs (12 actual, 12 unit-motion) on the frozen #264 inputs, whose tokens equal the v1 lock |
| #272 initializer | Unique column (44, 0) on the 21 UTC member, 138 shared AGL heights; ordering/first/no-match controls retained |
| Trajectory | Pristine run and repeat exit 0 with byte-identical outputs; 16 kg released, 16 alive, 0 terminated at both outputs; native particles identical across pristine, repeat, observation, trace and update-xy runs; ground controls hit their intended paths and change the native export |
| Support | Derived only from the 128 original 11.2 `current_pbl`/`endpoint` queries plus the 11.2 initializer column: bilinear cells (24,20), (24,21), (25,20), (25,21) for all three members; it equals the hard-coded #294 probe columns |
| #293 geometry, #294 prepared wind | Full-grid geometry per member (data root, hashed) and support-cell extraction; prepared-wind run and repeat byte-identical |
| #311 attribution | The instrumented copy of `verttransform_mod.f90`, compiled with the qualified flags, gives the same output bytes as the pristine probe; 138 trace rows |
| #270 Petterssen, #284 update-xy | Original outputs and 8 update-xy rows |

[byte-identity-11.1.json](../../fixtures/etex/m1-reference-11.2-v1/provenance/byte-identity-11.1.json)
records, as provenance facts only, which freshly regenerated files have the same
bytes as their frozen 11.1 counterparts. No 11.1 value was reused to produce
or admit any 11.2 artifact.

Recorded 11.2 source facts relevant to consumers, not studied here:
`windfields_mod` now stops on missing precipitation fields, sets
`lprecint=(numpf.gt.1)` and drops the GRIB2 CP/SD ×1000 conversion (#211
contract). `interpol_mod` clamps grid indices. `par_mod` removes `karman`.
11.2 reports that the staged `RECEPTORS` file cannot be opened and continues
without receptor output; the case declares no receptor quantity.

## Handoff for #325 and #292

[handoff.json](../../fixtures/etex/m1-reference-11.2-v1/handoff.json) binds
every fixture file and the large data-root outputs (full geometry grids, reader
slots and GRIB, Petterssen fields) by SHA-256, and binds the
[#53 run manifest](../../fixtures/etex/m1-reference-11.2-v1/run-manifest.json).
That manifest passes `require_run_reference` for the 11.2 selection. Its oracle
executions are the pristine run and repeat. Observation and probe runs are
validation records because they use other executables built from the same pin.
A final publish record binds every published fixture file. The attribution
state is `PARTIAL` only because no candidate execution exists.

`verify_handoff` admits the fixture only for the 11.2 selection. It
re-derives the support from the published 11.2 trace and requires 138 shared
levels, all three members, the four stencil cells and the run-manifest
bindings. The recorded
[negative controls](../../fixtures/etex/m1-reference-11.2-v1/negative-controls.json)
are all rejected:

- the 11.1 selection;
- an 11.1 run manifest relabelled into the fixture;
- a removed support member;
- a removed shared level;
- a removed stencil cell;
- v1 files mixed in, both resealed and unsealed.

#325 receives the case, preflight, trajectory stages, native export, support,
support geometry, prepared wind, shared target, reader slots, columns,
Petterssen, update-xy and attribution observations. #292 receives only the
reference, profile and case; `tolerances` is explicitly absent.

## Reproduction

```bash
python scripts/oracle_release_build.py prepare --reference target \
    --status-output target/oracle-11.2/build-status.json   # REUSED
docker build -t flexpart-320-observer:11.2 \
    -f scripts/corpus/m1_reference_11_2_observer.Dockerfile scripts/corpus
FLEXPART_DATA_ROOT=D:/Dev/FLEXPART-GPU \
ORACLE_11_2_SOURCE=$FLEXPART_DATA_ROOT/Target/oracle-cache/sources/flexpart-11.2 \
ETA_W_HANDOFF=<#264 typed snapshot/motion handoff directory> \
    bash scripts/corpus/m1_reference_11_2_run.sh "$FLEXPART_DATA_ROOT/Target/issue-320/run-4"
python scripts/corpus/m1_reference_11_2.py publish --run "$FLEXPART_DATA_ROOT/Target/issue-320/run-4" \
    --build-status target/oracle-11.2/build-status.json --source "$ORACLE_11_2_SOURCE" \
    --observer-image <image id> --decoder-image <image id>
python scripts/corpus/m1_reference_11_2.py verify --data-root "$FLEXPART_DATA_ROOT"
python -m unittest discover -s scripts/corpus -p test_m1_reference_11_2.py
```

Publishing refuses an existing fixture directory and a run whose recipe or
probe sources changed after staging.

## Blockers and limits

- The #52 input equivalence remains not demonstrated; paired transport
  forcing belongs to #325.
- The large raw outputs live in `FLEXPART_DATA_ROOT/Target/issue-320/run-4`.
  CI tests use only the committed fixture.
