# Original R2 timestep ensemble admission (#630)

All three cases were rejected before the first FLEXPART launch. The
[registration](turbulence-timestep-630-original-r2-registration.md) was
committed as `06a2a626` before the checks.
The [input lock](turbulence-timestep-630-original-r2-inputs.json) binds
the R2 case files, Fortran fixtures, exact archived native options and
cached weather, including both GRIB members and AVAILABLE. The options,
pathnames and weather were rehashed against the historical original
receipts. These bytes specify the intended inputs for a future run.

## Rejections

For each case, `python -B scripts/corpus/oracle_ensemble.py run --case <CASE>
--members prescribed` exited 1 with
`ORACLE_ENSEMBLE_REJECTED: <CASE>: no unique registered successor`.
The [#57 resolver](../../scripts/corpus/oracle_ensemble.py) requires a unique
`reference_successors` entry. The [corpus index](../../fixtures/corpus/corpus.json)
lists the R2 cases as current case revisions, and their case manifests
declare the pristine default.

The unchanged `require_seedable_case` check in the
[oracle runner](../../scripts/write_oracle_run_manifest.py) independently
rejected all three with `seedable 11.2 instrument case is not qualified`.
The [v1 case admission](../corpus-stochastic-admissions-11.2-v1.json)
covers the retired PBL inputs. Its hashes bind those inputs and cannot
admit R2. The [#151 handoff](pbl-input-equivalence-151.md) identifies R2
seed admission as a prerequisite.

The [preflight receipt](turbulence-timestep-630-original-r2-preflight.json)
records each failure and the SHA-256 of the raw stderr under
`FLEXPART_DATA_ROOT`. The ensemble requires both an explicit seed admission
for the exact R2 inputs and a canonical manifest-driven route that accepts
those declarations. All 30 registered realizations remain pending, along
with particle snapshots, timestep and grid-cell traces, observer passivity
and repeatability checks, and vertical and timing statistics.
