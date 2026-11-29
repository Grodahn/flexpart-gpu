# Forward RELEASES mass in FLEXPART 11.1

For a non-domain-filling forward run with `LDIRECT=1` and `IND_SOURCE=1`,
the native RELEASES `MASS` is the total species inventory in kilograms.
The two loss-free ADV-ANA-001 controls use the same instantaneous
2024-01-01 00:00 UTC point release, 1,024 particles, inert SPECIES_024,
synthetic GRIB meteorology and single-thread OpenMP profile.

| Input | Native MASS | First sample | Native `m001` per particle | Sum of 1,024 values |
| --- | ---: | ---: | ---: | ---: |
| Corrected | 1,024 | 1,800 s | 1 kg | 1,024 kg |
| Historical scale control | 1,024,000 | 1,800 s | 1,000 kg | 1,024,000 kg |

The decoder sums the first complete particle record from the original
NetCDF file in its declared `kg` units. The binary `header` independently
records the same release inventory. The candidate's normal ADV-ANA-001
run reported 1,024 kg at initialization. The fixture audit accepts the
corrected inventory and reports `INPUT_MISMATCH` for 1,024 kg versus
1,024,000 kg. The comparison run is diagnostic.

The pinned `readoptions_mod.f90:685–692` sets `ind_rel=0` in forward mass
mode, and lines 2446–2448 copy the namelist values into `xmass`.
`initialise_mod.f90:240–251` assigns the particle mass from that inventory
and the requested count, with unity temporal correction in this case.
`output_mod.f90:305–308,430–435` passes actual particle mass to the
NetCDF writer. `netcdf_output_mod.f90:2057–2072` declares kg on the periodic
mass variable, and `binary_output_mod.f90:129–134` writes `xmass` to the
binary header. The probe establishes the scale for this mode. Activity,
backward runs, mass mixing ratios and domain filling require their own
unit and source-semantics evidence.

## Replay and retained evidence

[Machine-readable report](../../fixtures/corpus/proofs/forward-mass-v1/report.json),
[corrected native NetCDF](../../fixtures/corpus/proofs/forward-mass-v1/corrected/partoutput_20240101000000_init.nc)
and [historical-scale native NetCDF](../../fixtures/corpus/proofs/forward-mass-v1/legacy/partoutput_20240101000000_init.nc).
Each NetCDF has a companion native binary `header`. The report records
the pristine revision, image, compiler and executable SHA-256, the case
and consumed input hashes, native output hashes and numerical results.
Remaining output files and complete run logs are produced by the replay.

With Docker, a pristine pinned checkout at `$FLEXPART_DIR`, and Python
with `netCDF4` installed, run from the repository root:

```bash
export FLEXPART_DIR=/absolute/path/to/pinned/flexpart
python scripts/agent_validation.py --check oracle --case ADV-ANA-001
python scripts/corpus/prove_forward_release_mass.py \
  --oracle-checkout "$FLEXPART_DIR" --output-dir target/forward-mass-proof
python scripts/corpus/test_input_equivalence.py
```

The replay reuses the gate's oracle executable, meteorology and options.
It selects periodic particle output (`IPOUT=1`) and enables `MASS` in
`PARTOPTIONS`. Both controls use these same output settings. Native output
is retained as written. The postconditions compare exact particle counts,
masses, sample times and the binary header inventory. Build and output
hashes identify the retained run. Build paths and runtime metadata can
affect file bytes, so the numeric checks also run on each replay.

## Impact on prior evidence

- The generator rewrites `RELEASES` and `INPUT_DERIVATION.json` for
  ADV-ANA-001, WIND-UNI-002, WIND-SHEAR-003, PBL-STABLE-004,
  PBL-NEUTRAL-005, PBL-UNSTABLE-006, DRY-007, WET-008 and the
  oracle-only RESTART-010 configuration. REPEAT-009 has candidate inputs.
- Preserve historical raw outputs, decoded summaries, manifests and
  comparison results. Regenerate those artifacts with the corrected inputs
  before using them as evidence of input equivalence. This includes the
  pristine repeatability runs (#49), the WIND-UNI-002 seedable runs (#50),
  and DRY-007/WET-008 comparisons and their ADV-ANA-001 inert calibration.
  Earlier within-oracle repeatability remains evidence for the historical
  inputs. Shape-normalized diagnostics can mask the inventory mismatch.
- The frozen [Stage A benchmark](../benchmarks/early-11.1-stage-a-20261021.md)
  records its historical inputs. Its scientific verdict remains
  `NON_COMPARABLE`. Rerun any benchmark used to compare equal inventories.
- The #52 scoring gate rejects reports that used the obsolete mass conversion.
  #28 still owns release sampling and injection parity. The synthetic
  check supplies the mass-unit prerequisite for [M1 #263](https://github.com/Grodahn/flexpart-gpu/issues/263).
  M1 still needs independently verified ERA5/ETEX input equivalence and
  production transport evidence. ETEX mini remains
  `INPUT_EQUIVALENCE_NOT_DEMONSTRATED` pending an independent source-input audit.
