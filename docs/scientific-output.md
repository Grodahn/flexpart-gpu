# Scientific output contract v1 (#40)

Issue #40 owns the scientific meaning of a **produced** concentration and
deposition dataset. The contract is the [output module](../src/output/schema.rs)
with its [cell geometry](../src/output/geometry.rs), the language-neutral
[JSON Schema](../schemas/scientific-output-v1.schema.json) and the committed
one-cell fixtures. The scientific authority is FLEXPART 11.2, revision
`d511c8cf8877a7fd1e57c48308706d0930687a62`; the
[source crosswalk](../fixtures/output/reference-v1.json) records the immutable
Git blob identities, lines and statements of every semantic below.

This is a pure host-side contract with no gridding, no accumulation kernel and
no file writer. The evidence level is analytical/unit-level.

## Layering

`#51 requested output (grid, window, quantity) -> #41 production accumulation ->
#40 produced dataset -> #42 serialization and paired field parity`

#40 introduces **no second request schema**. A dataset references the requested
output of its #51 case manifest through `requested_output` (case identity, the
hash of the manifest's `output_grid` block, the `LOUTSTEP`/`LOUTAVER`/
`LOUTSAMPLE` triplet and the requested quantity) and must stay consistent with
it. A valid request never implies that a produced dataset satisfies this
contract: the produced time coordinate, geometry, units, species lanes and
ledger reconciliation are checked on their own.

## Produced quantities

Raw additive accumulations and their normalized counterparts are distinct
quantities, so a stored number can never be ambiguous about whether it is a sum
or a normalized field. The unit is a required field and is rejected when it
contradicts the quantity; it is never inferred from a variable name.

| Quantity | Unit | Geometric reference | Window semantics | Pinned origin |
| --- | --- | --- | --- | --- |
| `airborne_mass_residence_time` | kg s | cell | averaging-window integral | `output_mod.f90:805` accumulates `mass * weight` |
| `airborne_mass_concentration` | kg m-3 | cell volume | averaging-window mean | `binary_output_mod.f90:1035` divides by `volume` and `outnum` |
| `airborne_mass_instant` | kg | cell | snapshot at the closing boundary | particle state, deliberately not an average |
| `wet_deposition_mass` | kg | cell | output-interval accumulation | `wetdepo_mod.f90:145` |
| `wet_deposition_area_density` | kg m-2 | horizontal area | output-interval accumulation | `binary_output_mod.f90:1199` divides by `area` |
| `dry_deposition_mass` | kg | cell | output-interval accumulation | `drydepo_mod.f90:344` |
| `dry_deposition_area_density` | kg m-2 | horizontal area | output-interval accumulation | `binary_output_mod.f90:1232` |

Derived fields are audited against the raw field they come from when both are
present:

```text
concentration(x, y, z) = residence_time(x, y, z) / (window_duration_s * volume(y, z))
area_density(x, y)     = deposition_mass(x, y) / area(y)
```

The reference writes `ng m-3` and `1e-12 kg m-2` (`netcdf_output_mod.f90:139,569`).
That factor `1e12` is a presentation choice of the reference writer. This
contract stores SI kilograms and performs no output-side unit scaling.

### Airborne sampling versus instantaneous mass

The reference samples the airborne state every `LOUTSAMPLE` seconds inside an
averaging window centered on the output instant, giving the two endpoint samples
half weight (`output_mod.f90:508-514`). `outnum` is the sum of those weights and
equals `LOUTAVER / LOUTSAMPLE`. The window integral of this trapezoidal
quadrature is the residence-time field; dividing it by the window duration and
the cell volume gives the time-averaged concentration. A final-state particle
snapshot is a different quantity with its own variant and may never be published
as concentration.

### Deposition

Wet and dry deposition are separate variables per species and may not be merged.
They are surface fields: the reference's `wetgridunc` and `drygridunc` carry no
vertical dimension (`unc_mod.f90:76,79`), so a deposition variable that declares
output levels is rejected, and an airborne variable that omits them is rejected.
They accumulate over the complete output interval that ends at the window's write
instant and are reset only after a write (`binary_output_mod.f90:1461-1467`),
which is why each window carries `deposition_accumulation_start_s` in addition to
its averaging bounds.

## Time coordinate

| Field | Meaning | Pinned origin |
| --- | --- | --- |
| `center_s` | output instant, `loutnext` | `output_mod.f90:588` |
| `start_s` | `loutnext - loutaver/2` | `output_mod.f90:589` |
| `end_s` | `loutnext + loutaver/2`, the write instant | `output_mod.f90:590` |
| `sample_weight_total` | `outnum`, the half-weighted sample total | `output_mod.f90:510-514` |
| `deposition_accumulation_start_s` | start of the deposited interval | `binary_output_mod.f90:1461` |

Windows are validated as a chronology: index equals position, the averaging span
equals the requested `LOUTAVER`, the window is centered on its instant, the
weight total equals the quadrature total, consecutive centers differ by the
requested `LOUTSTEP`, and each deposition interval starts where the previous one
ended. The timing triplet itself is checked against FLEXPART's own admission
rules (`readoptions_mod.f90:1031,1046`).

## Grid, coordinates and cell geometry

The horizontal grid is a regular latitude/longitude grid on a sphere of the
declared radius. `lon0_deg`/`lat0_deg` are the south-west **edges** of the first
cell, matching the reference, which writes cell centers at
`outlon0 + (i - 0.5) * dxout` (`netcdf_output_mod.f90:625`). The declared
longitude convention is explicit, so a dataset cannot leave `[-180, 180)` and
`[0, 360)` ambiguous.

Vertical levels are the **upper** bounds of each output layer in meters above
ground level (`netcdf_output_mod.f90:414`), strictly increasing, with the lowest
layer spanning the surface to the first bound. A particle belongs to the first
layer whose upper bound exceeds its height (`output_mod.f90:725`). Above-sea-level
output levels are rejected: no conversion semantics are implemented.

Cell area and volume are reconstructible from the metadata alone:

```text
area(row)          = 2 * pi * R * extent(row) * dlon / 360
extent(row)        = R * | sin(lat_north) - sin(lat_south) |      (R * dlat_rad across the equator)
volume(row, level) = area(row) * (upper(level) - lower(level))
```

This is `outgrid_mod.f90:211-228`. Stored `cell_area_m2` and `cell_volume_m3`
arrays are optional and are **audited** against that reconstruction rather than
trusted; a disagreement beyond `1e-12` relative is fatal.

## Species

Species are bound to the immutable #10 particle mass lanes: identity and mass
slot are both required, unique and within `MAX_SPECIES`. Every produced variable
names its species, so lanes stay independently attributable. Radioactive species
fail closed in version 1: a positive decay constant and the
`window_center_projected_v1` deposited-field time reference both require #39's
deposited-stock lifetime and output-reference projection, which no accepted
issue has proven yet.

## Relationship to the #38 mass ledger

Every window and species carries one reconciliation entry quoting the
authoritative ledger artifact named by `provenance.mass_ledger_sha256`. The
ledger values are never recomputed from gridded fields.

- `ledger_airborne_window_mean_kg` is the half-weighted window mean of the
  airborne stock. The gridded check is `sum(residence_time) / window_duration_s`,
  which is the same quadrature.
- `ledger_wet_deposited_kg` and `ledger_dry_deposited_kg` are the credits of the
  deposition interval; the gridded check is the sum of the respective mass field.
- `domain_coverage` decides the rule. `complete` requires equality within the
  declared tolerance. `partial` requires the gridded total **not to exceed** the
  ledger value, because leaving the output grid is not a model exit
  ([mass ledger](mass-ledger.md)).
- The declared tolerance must lie in `(0, 1e-4]`. A dataset cannot widen #38's
  closure ceiling.

## Provenance

A produced dataset is attributable without reading the repository: case identity
and case-manifest hash (#51), run and execution identity (#53), candidate
revision, normalized candidate input hash, executed shader hash, meteorological
source/product/retrieval hash, candidate stochastic identity and seed, the
adapter record of [the GPU evidence schema](../src/gpu/evidence.rs), the #169
release-allocation hash and the #38 ledger hash. The calculation path must be
`wgsl_device`: a CPU-replaced or non-executed path can never carry produced
scientific output ([GPU contract](GPU_CONTRACT.md)).

## Fail-closed envelope

Version 1 supports exactly one mode, `forward_concentration_deposition_v1`:
forward direction, mother grid only, mass sampling without density division
(`ind_samp = 0`, `output_mod.f90:706`). Everything else is absent from the
contract and therefore rejected at parse time rather than silently reinterpreted:

- nested output grids and receptor/satellite output;
- backward residence-time output (`grid_time`) and inversion output;
- mixing-ratio output (`iout` 2 or 3), chemistry-mode ratio output
  (`llcmoutput`) and particle-count output (`lparticlecountoutput`);
- above-sea-level output levels;
- unknown fields, unknown enum variants and unknown schema versions;
- missing units, species, dimensions, windows or ledger entries;
- negative or non-finite field values;
- a declared layout that truncates or invents output levels.

`representation` is a deliberate extension point: unknown variants are rejected,
and #170 adds the device fixed-point variant together with its accumulator and
overflow contract.

## Dependency resolution

#40 formally depends on the open tracking epics #11 (multi-species release and
source terms), #12 (production meteorology ingestion) and #15 (decay and complete
mass accounting). The dataset contract is definable without them because it
describes meaning, not physics:

| Semantic | Status |
| --- | --- |
| Units, cell bounds, coordinate and AGL reference, cell area and volume, time coordinate, averaging and sampling bounds, wet/dry separation, species lanes, provenance | **Fully defined** by the pinned reference and the completed #51/#169/#38 contracts, and tested here. |
| Production values of those fields | **Defined but not yet produced.** #41 owns the GPU accumulation path; the one-cell fixtures are its numerical contract. |
| Air-density sampling (`ind_samp = -1`), mixing ratio, nested grids, receptors, backward residence time | **Open semantics.** Excluded from the mode envelope and rejected; they need their own owning issues (#12 supplies the density field, #16 would need an accepted extension). |
| Radioactive decay of deposited stock and its output-reference projection | **Open semantics owned by #39** (under #15). Rejected rather than approximated. |

No physics was implemented to satisfy a formal dependency.

## Acceptance mapping

| #40 criterion | Surface | Check |
| --- | --- | --- |
| Residence-time/period averaging distinguished from instantaneous mass | `ProducedQuantity`, `WindowSemantics` | `test_output_schema_quantities_fix_unit_reference_and_window_semantics`, `test_scientific_output_one_cell_airborne_matches_analytic_values` |
| Wet and dry stay distinct per species with their deposition time semantics | surface-field layout, `RemovalPath`, `deposition_accumulation_start_s` | `test_scientific_output_one_cell_deposition_separates_species_and_paths` |
| Metadata reconstruct cell area, volume and the sampling interval | `OutputGridGeometry`, `RequestedOutputRef` | `test_scientific_output_rejects_stored_geometry_that_contradicts_metadata`, geometry unit tests |
| Units dimensionally checked, never omitted or inferred | `PhysicalUnit`, `ProducedQuantity::unit` | `test_output_schema_rejects_unit_that_contradicts_the_quantity`, missing-field rejections |
| Level count, domain and grid explicit; unsupported requests fail before execution | `validate_layout`, `OutputMode`, `VerticalRef` | `test_scientific_output_rejects_unsupported_output_configurations`, `test_output_schema_rejects_truncated_vertical_layout` |
| One-cell analytic fixtures define expected values for #41 | `fixtures/output/one-cell-*.json` | the two analytic fixture tests |
| Round trip preserves every physics-relevant field | document envelope | `test_scientific_output_round_trip_preserves_physics_metadata` |
| Nested grids and receptors explicitly unsupported | mode envelope, `deny_unknown_fields` | `test_scientific_output_rejects_unsupported_output_configurations` |

## Handoffs

- **#41** reproduces the one-cell fixtures on the production GPU accumulation
  path, consumes the window and deposition-interval semantics above, and emits
  datasets that satisfy this contract. It must not re-derive units, geometry or
  window semantics.
- **#170** classifies these quantities as additive or derived and owns the
  accumulator representation, range and overflow behavior behind
  `representation`; see [the accumulation contract](output-accumulation.md),
  which adds the `device_fixed_point_q64_v1` variant and its lane metadata.
  #484 hardened it as contract version 2 and states what #41 still has to prove.
- **#42** serializes a validated dataset and proves the round trip and paired
  FLEXPART 11.2 field comparison. Storage precision and file format are its
  concern, not this contract's.
- **#39** owns the deposited-stock lifetime and decay projection that version 1
  rejects.

## Reproduce

```text
cargo test --test scientific_output
cargo test --lib output::
python -I scripts/output/one_cell_fixtures.py verify
python scripts/check_scientific_output_reference.py --checkout <pristine-flexpart>
```

The fixture auditor regenerates both analytic fixtures and fails on any
difference; the crosswalk checker resolves every anchor against the Git objects
of the pin. Neither runs FLEXPART: this contract is analytical evidence, not
paired parity.
