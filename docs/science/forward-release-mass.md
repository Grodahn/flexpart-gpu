# Forward RELEASES mass in FLEXPART

The producer corpus and full replay for the retired PBL cases are pinned by [#684](../corpus-pbl-retirement.md).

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

## Timed ETEX release (#392)

The ETEX release is a window from 1994-10-23 16:00 to 1994-10-24 03:40 UTC with
10,000 particles. The unit is the same: native `MASS` is the total inventory in
kilograms. The ETEX configurations now hold `MASS = 3.4000E+02`, the published 340 kg.
They held `3.4000E+05` before, which 11.2 reads as 340,000 kg.

The proof runs the unmodified 11.2 original with the ETEX mini options for the
complete window, once per value. The weather is synthetic.

| Input | Native MASS | Native `m001` per particle | Particles | Sum |
| --- | ---: | ---: | ---: | ---: |
| Declared | 340 | 0.034 kg | 10,000 | 340 kg |
| Historical control | 340,000 | 34 kg | 10,000 | 340,000 kg |

- `initialise_mod.f90:195-206` spreads the particle count over the window. The
  particle mass is still inventory divided by requested count, as in the
  instantaneous case above.
- `FLEXPART.f90:472-473` rounds the window of 42,000 s to `LSYNCTIME`. The original
  releases until 03:45 UTC and completes the inventory. #28 owns the release timing.
- `binary_output_mod.f90:1035` multiplies the mass by 1e12. For a release in
  kilograms, `grid_conc` is therefore in ng/m³. In all four output windows the grid
  mass equals the released mass to within 0.1 %.

The ETEX comparisons read `grid_conc` as pg/m³. The two factors of 1,000 cancelled in
the station values, although the native run held 340,000 kg. The comparisons now convert
ng to pg and reject native output whose release is not 340 kg.

The candidate releases the correct 340 kg. The same comparisons scaled its mass per cell
by 1e12 pg/kg instead of 1e15, so its station values were 1,000 times too small. The
conversion is corrected in the comparison scripts; the candidate itself is unchanged.

This proof decides unit and amount only. It is no ETEX reference (#363), admits no seed
(#362) and makes no statement about input equivalence (#44).

## Replay and retained evidence

[Machine-readable report](../../fixtures/corpus/proofs/forward-mass-v2/report.json) and the native
outputs of the corrected and the historical-scale control in the same directory.
Each NetCDF has a companion native binary `header`. The report records
the pristine revision, image, compiler and executable SHA-256, the case
and consumed input hashes, native output hashes and numerical results.
`python scripts/check_corpus_reference_11_2.py` checks the retained proof, and
`python scripts/corpus/test_input_equivalence.py` the inventory audit.

The timed release has its own [report](../../fixtures/corpus/proofs/etex-release-mass-v1/report.json)
and native outputs. The first command checks them offline. The second repeats the runs with
a verified original build; both output paths must be new:

```bash
python scripts/etex/release_mass_proof.py verify
python scripts/etex/release_mass_proof.py run \
    --build-status target/oracle-11.2/build-status.json \
    --work target/etex-release-mass/work --output target/etex-release-mass/proof
```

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
- The #52 scoring gate rejects reports that used the obsolete mass conversion.
  #28 still owns release sampling and injection parity. The synthetic
  check supplies the mass-unit prerequisite for [M1 #263](https://github.com/Grodahn/flexpart-gpu/issues/263).
  The [M1 acceptance](../research/m1-acceptance-263.md) combines it with the ERA5
  input equivalence and the production transport evidence. ETEX mini remains
  `INPUT_EQUIVALENCE_NOT_DEMONSTRATED` for other reasons than the release mass.
- Every ETEX original run before #392 used native `MASS = 3.4000E+05`. Affected are:
  - the 11.1 ETEX evidence at revision `9634d1b0`;
  - the two ETEX mini runs of 2026-09-16 in the
    [scientific changelog](../scientific-changelog.md) (pressure-level and native ERA5),
    each with 108 station matches, whose candidate station values were also 1,000 times
    too small;
  - all local `target/etex*` outputs.

  These records stay unchanged and must not be rescaled. No output of
  these runs is tracked in Git.
