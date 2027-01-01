# Seedable original ensembles for the PBL R2 cases (#848)

The active PBL cases are scientific revisions in
[case-revisions.json](../../fixtures/corpus/case-revisions.json). Their
Fortran input directories belong to the revisions. The unchanged-input
`reference_successors` registry continues to serve the reference-version
migration.

[The case-specific admission](../../fixtures/corpus/proofs/pbl-r2-seed-848-v1/admission.json)
binds the explicit #51 stochastic declaration to the revised case hash and
[qualification receipt](../../fixtures/corpus/proofs/pbl-r2-seed-848-v1/qualification.json).
The case's default oracle and #57 `declared` selection remain pristine.
The #57 runner resolves the approved seedable declaration for explicitly
requested `--members prescribed` ensembles. The full-executable
runner checks the case, entire Fortran fixture, consumed options, pathnames
and weather hashes before executing. The #57 consumer rechecks the run's
admission and qualification hashes. The weather cache verifies the exact
producer input and payload maps, and #53 records the byte digest of the
actual cache receipt for #57 to recheck. JSON key order and line endings in
that receipt can vary across hosts. AVAILABLE and the GRIB files must
match the qualified bytes. An input revision calls for a new qualification.

## Pinned random consumers

This audit follows FLEXPART 11.2 at
`d511c8cf8877a7fd1e57c48308706d0930687a62`, in the unchanged
[#413 single-thread environment](../corpus-stochastic-environment-admission-11.2-v1.json).
The [v1 patch](../../reference/flexpart-11.2-seedable.patch) controls the
initial `iseed1` and `iseed2` states and the seed used to fill the
Gaussian table (`FLEXPART.f90:191–234`). These cases exercise cold,
instantaneous point releases of inert species 24 and Gaussian turbulence
with CTL 5 and IFINE 4.

| Consumer | Pinned source | R2 reachability |
| --- | --- | --- |
| Release location and class | `initialise_mod.f90:223–274` | Each point-release extent is zero, so the exact coordinates are assigned without the separate `ran1` stream. One uncertainty class fixes its index. |
| Turbulent release velocity | `initialise_mod.f90:638–877` | The seeded `iseed1` selects the starting cursor and the seeded Gaussian table supplies the velocity. |
| Adaptation, above-PBL and mesoscale turbulence | `advance_mod.f90:158–269`, `turbulence_mod.f90:59–263` | Each outer step obtains a seeded cursor. The Gaussian updates and optional paths consume the same table. Meteorology changes the profile and consumption count, with both streams under the v1 identity. |
| Skewed CBL and convection | `initialise_mod.f90:768–843`, `turbulence_mod.f90:91–145`, `FLEXPART.f90:387–394` | CBLFLAG and LCONVECTION are both zero. The corrected unstable flux cannot activate these paths. |
| Domain fill, restart and resampling | `initialise_mod.f90:483–637,879–1880`, `initdomain_mod.f90:755–863`, `netcdf_output_mod.f90:2516,2931` | MDOMAINFILL and IPIN are zero, with no imported particle positions or new boundary particles. Own-domain advection across or above the mixing layer consumes the existing table. |

The #151 original weather observations establish the intended stable,
neutral and unstable Hanna inputs for the exact archived weather. The
qualification rehashed the native options, pathnames, AVAILABLE and both
GRIB members against the registration. It verified the locked image, every
build artifact and the applied v1 identity.

## Executed qualification

For each case, the two pristine and default controls had identical native
concentrations and identical logical particle variables. The pristine
concentrations also reproduced the archived #151 run. The ten prescribed
identities yielded ten distinct native concentration/particle signatures
and the four extra repetitions of identity 3 reproduced the same logical
values. All 48 executions completed. NetCDF checks use variable bytes to
omit container metadata. Raw outputs, runtime profiles, decoded grids,
NetCDF variable transcripts and model logs reside under
`FLEXPART_DATA_ROOT/Target/issue-848/qualification-v1`.

The #57 canonical route subsequently completed ten members each for
stable, neutral and unstable R2. The [canonical indexes](../../fixtures/corpus/proofs/pbl-r2-seed-848-v1/ensembles.json)
bind these executions and their #53 receipts. The first canonical invocation
stopped before launching any model because Windows CRLF conversion of two
weather producer sources changed the weather cache receipt. The corrected
checkout preserves their pinned LF bytes and reuses the hash-identical
#151 weather cache. The refused attempts are in the shared corpus evidence
and `Target/m3-qualification/logs/848-ensembles.log`.

This qualification establishes the seed identity mechanism on these
three inputs. It does not establish statistical independence or agreement
with another model.

## Reproduce the qualification

Retrieve the exact #630 input lock from registration commit
[`06a2a626`](https://github.com/Grodahn/flexpart-gpu/commit/06a2a626bd79cb3a93576486054aa1952b5bb795)
in PR #847. Keep Git's LF bytes when exporting it. With that commit fetched
and the archive and qualified build available under `FLEXPART_DATA_ROOT`,
use a shell on the qualification host. The qualified image must be
available to Docker. On a shared machine, use its required heavy-job
launcher for the Python invocation and place temporary files and logs on
the data drive.

```bash
work="$FLEXPART_DATA_ROOT/Target/issue-848"
mkdir -p "$work"
inputs="$work/registered-inputs.json"
git show 06a2a626bd79cb3a93576486054aa1952b5bb795:docs/research/turbulence-timestep-630-original-r2-inputs.json > "$inputs"
python -B scripts/corpus/qualify_pbl_r2_seed.py --input-lock "$inputs" \
  --output "$work/qualification-replay"
```

The expected SHA-256 of the exported lock is recorded as `input_lock_sha256`
in the qualification receipt. The replay writes into a new directory.
