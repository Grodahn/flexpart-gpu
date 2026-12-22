# FLEXPART 11.2 physics reference regeneration (#322)

This record documents the regeneration of the inventoried transport and
physics reference families (#319, packages 322-A to 322-C) against FLEXPART
11.2. It is part of the migration epic #316.

- **Evidence level:** genuine original routine executions (direct probes)
  and source traces of the pinned release. This is not candidate parity,
  not production-path validation and not an 11.1/11.2 comparison campaign.
- **Machine-readable handoff:** [physics index v1](../../fixtures/oracle-11.2/physics-index-v1.json),
  checked by [the index checker](../../scripts/oracle_physics_index.py).
- **Inventory:** each successor is a `REGENERATED` family in
  [the inventory](../reference-inventory-v1.json). It names its 11.1
  family in `successor_of` and plans every active consumer of that family
  in `planned_consumers` (the #332 successor contract). The 11.1 family
  stays immutable and replayable.

## Basis

| Item | Identity |
| --- | --- |
| Target | FLEXPART v11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`, selected with `oracle_reference.py target` |
| Historical | FLEXPART v11.1 `c70586c2b7f5258850705325881c61f557ea9bd8`, selected explicitly for re-traces only |
| Build | #318 shared cache entry `922efdd43f2284811d6f7fe4335f41d7e900c61d81a93ab2f6e31a859b1d24e5` (`REUSED`), locked image `sha256:0ebf93dab66258911176fd8a9534bc8a78edfe986a1391a84a69dcf879316411`, gfortran 11.4.0 |
| Probe runner | [oracle_release_probe.py](../../scripts/oracle_release_probe.py) |

The probe runner validates the cache entry against the qualified release
identity before each use. It links issue-owned drivers against the cached
original objects with no network, read-only build and repository mounts,
and the eight-variable OpenMP profile of the 11.2 pin. Each probe family
also runs on an **independent fresh build**: the qualified recipe is
compiled again in scratch storage outside the cache. That build must match
the cache entry byte for byte. Each regeneration writes a #53 oracle-only
receipt. The receipt is `PARTIAL` because a direct probe has no #51 case and
no candidate.

## Results

| Package | Successor family | Artifacts | Original execution | Result against 11.1 |
| --- | --- | --- | --- | --- |
| 322-B | `PHYS-SETTLING-035-V2` | `fixtures/settling/*-v2.*` | `get_settling`/`part0` driver, 32 canonical vectors; cache and fresh build | Raw output byte-identical to `oracle-output-v1.txt` |
| 322-B | (same) | `sampling-probe-v2.txt`, `sampling-semantics-v2.json` | Focused sampling probe, 8 observations | 11.2 samples the nearest column and slot `memind(1)` (see below) |
| 322-A | `PHYS-TOP-180-V3`, `PHYS-TOP-213-V3` | `fixtures/transport/top-boundary-v3/` (`direct-180/` with the shared run evidence; `flagged-213/`) | #180 driver (24 PUSH, 72 ADVANCE rows) and #213 wrapped/unwrapped links (64 cases); cache and fresh build | Raw outputs and decoded observations byte-identical to v1/v2; observer transparency holds |
| 322-A | `PHYS-STOP-203-V2` | `settling-stop-203-matrix-v2.json` | Source re-trace of 23 anchors | 18 unchanged, 4 moved, 1 changed (`settling.inputs`, re-described) |
| 322-C | `PHYS-LEDGER-038-V2` | `fixtures/mass-ledger/reference-v2.json` | Source re-trace of 27 anchors | 24 unchanged, 3 moved, statements identical; tolerances unchanged |
| 322-C | `PHYS-DEPO-INV-114-V2` | `fixtures/deposition/meteorology-consumer-inventory-v2.json` | Source re-trace of 23 citations | 16 unchanged, 5 moved, 2 textual changes decided as semantics-preserving |

The line mappings come from
[the source re-trace](../../fixtures/oracle-11.2/physics-source-retrace-v1.json).
It aligns the lines of the two pinned source blobs. A `CHANGED` anchor is
never re-pointed automatically. It needs an explicit 11.2 decision in its
successor, and `oracle_source_retrace.py audit` enforces this.

### Not regenerated

- **`PHYS-PREC-204`** (`REQUIRES_CONTRACT`). Its Scenario 8 authority is
  the #180 run. That run's 11.2 raw output is byte-identical, and
  `advance_mod.f90` has the same blob in both releases. The re-decision
  under the unchanged rule also needs the `M1-TRAJ-280` successor (#320).
  The candidate side of the placement comparison is the #326 rerun. The
  blockers record both. No threshold changed. #375 has since made the
  re-decision as [`PHYS-PREC-204-V2`](transport-precision-11.2-375.md).
- **Hanna/PBL turbulence, convection, release injection, decay and output
  kernels.** As #319 found, no original-derived isolated fixtures exist
  for these. Their only oracle evidence is the full-executable corpus
  (#324). The 11.2 source changes that touch them are routed below.
- **Analytical references** (`PHYS-LEDGER-ANALYTICAL`) stay unchanged. The
  ledger statements they rely on are unchanged in 11.2.
- **Out of scope:** M1 data (#320), stochastic identity (#323) and full
  corpus runs (#324).

## FLEXPART 11.2 semantics for the inventoried contracts

The upstream diff served only as a diagnostic tool. The table lists every
11.2 change that touches a #322 contract or the scope named in the issue.
For each change it gives the evidence for its 11.2 meaning and the owner of
any follow-up. No GPU physics or tolerance changed here.

| Contract | 11.2 source | 11.2 semantics | Evidence | Routing |
| --- | --- | --- | --- | --- |
| Settling air state (`get_settling`) | `settling_mod.f90:162-163,189-193` | T/ρ come from the nearest column (`nint`) in wind-field slot `memind(1)`, the earlier bracketing field, without time interpolation. 11.1 used `int` (south-west column for positive coordinates) and the fixed slot 1. | Probe: all 8 observations match `nearest_column`/`memind_1` | The GPU kernel takes explicit T/ρ per query (`SettlingQuery`), and no production producer exists yet. The #37 producer and #326 must adopt the 11.2 sampling. The #203 matrix v2 records it. |
| Settling velocity (`part0`, sphere drag) | `settling_mod.f90`, `drydepo_mod.f90:607-728` | Unchanged for the canonical domain | Probe: raw bytes identical | #326 adoption only |
| Upper boundary, Petterssen and sticky stop | `advance_mod.f90` (same blob), `interpol_mod.f90` | Unchanged for the #180/#213 rows | Probe: raw bytes identical, two builds | #326 adoption only |
| Horizontal index clamping and end-of-run time weights | `interpol_mod.f90:139-201`; same guard in `conv_mod`, `plume_mod`, `initialise_mod` | Indices are clamped to the domain. When `memtime(1)=memtime(2)`, the field at `memind(1)` is used with weight 1 instead of dividing by zero. | Source trace; not exercised by #322 rows | Interpolation families (#321). Full-run effect: #324 |
| Particle slot reuse | `particle_mod.f90:345-347` | A respawned slot zeroes its per-particle `wetdeposit`/`drydeposit` when deposition is on | Source trace; ledger anchors unchanged | Ledger semantics and corpus mass receipts: #324/#326 |
| `MQUASILAG` release point | `initialise_mod.f90:260-265`, `timemanager_mod.f90:598-599` | `npoint` is the release point; the mass-fraction check is skipped only for domain filling | Source trace | Release/mass behavior with MQUASILAG is unsupported here. Corpus: #324 |
| Hanna1 convective `sigw` | `turbulence_mod.f90:479` | `zeta = 1` now takes the `0.37 wst` branch (`le` instead of `lt`) | Source trace; no original-derived Hanna fixture | The GPU Hanna port (`hanna_params.wgsl`) does not implement `hanna1`. PBL corpus: #324 |
| Dry-deposition resistances | `drydepo_mod.f90:320,1470`; `readoptions_mod.f90:1264-1274` | `karman` becomes `vonkarman` (both 0.4, the same binary32 value). The Wesely table is now read list-directed, which fixes a column-13 scale error. | Source trace | `DRY-VDEP` stays BLOCKED on #36/#37; #36 must use the 11.2 table semantics |
| Convection | `conv_mod.f90` | Storage layout, pressure print and the end-of-run time guard change | Source trace | No original-derived fixture. Corpus: #324 |
| Output flux | `outgrid_mod.f90:327-330` | The downward flux (direction 6) is also zeroed on restart | Source trace | Output kernels have no isolated fixture. Corpus/restart: #324 |
| Fatal paths | several modules | `stop` becomes `error stop`, so the exit status is non-zero | Source trace | Process exit status only; no scientific contract change |

## Consumers and handoff to #326

This issue rebinds no consumer. Every active consumer keeps its 11.1
fixture or revision constant until adoption in the #326 regression
campaign. The default switch is #327. The physics index lists the
predecessor's active consumers for each successor. The index checker keeps
that list equal to the inventory.

| Successor | Consumers to rebind at adoption |
| --- | --- |
| `PHYS-SETTLING-035-V2` | `tests/settling_gpu.rs`, `src/gpu/settling.rs` (`SETTLING_ORACLE_REVISION`), the settling step of `.github/workflows/software-wgpu.yml`, `scripts/test_generate_settling_oracle.py` |
| `PHYS-TOP-180-V3`, `PHYS-TOP-213-V3` | `src/gpu/meteorology/transport_top_tests.rs`, `scripts/transport/check_transport_top.py`, `scripts/transport/verify_flagged_top_boundary_oracle.py`, `.github/workflows/transport-top-oracle.yml` |
| `PHYS-STOP-203-V2` | `scripts/transport/check_settling_stop_contract.py` (already supports `--matrix …-v2.json`) |
| `PHYS-LEDGER-038-V2` | `src/gpu/meteorology/advection_production_tests.rs` (revision constant) |
| `PHYS-DEPO-INV-114-V2` | `tests/deposition_meteorology_inventory.rs` |

Since the regenerated values are byte-identical, adopting the probe
fixtures changes no expected value, only the revision identity. #326 must
still run the device consumers against the successors. A green adoption
run is not parity evidence beyond the existing consumer contracts.

## Reproduction

From the repository root in Bash with Docker and the shared data root. The
11.1 checkout is needed only for the source re-trace.

```bash
export FLEXPART_DATA_ROOT=/absolute/path/to/shared/flexpart-data
export FLEXPART_DIR=/absolute/path/to/flexpart-11.1-checkout
python scripts/generate_settling_oracle_v2.py --audit
python scripts/transport/regenerate_top_boundary_11_2.py --audit
python scripts/oracle_source_retrace.py check
python scripts/oracle_physics_index.py check
python scripts/transport/check_settling_stop_contract.py \
  --matrix docs/research/settling-stop-203-matrix-v2.json \
  --checkout "$FLEXPART_DATA_ROOT/Target/oracle-cache/sources/flexpart-11.2"
python scripts/check_mass_ledger_reference.py --version v2 \
  --repository "$FLEXPART_DATA_ROOT/Target/oracle-cache/sources/flexpart-11.2"
```

The technical gate runs the offline part on every change: the index check
and the unit and mutation tests of the new tooling are discovered through
its existing `scripts/test_oracle_run_manifest.py` invocation, so the
frozen workflow is unchanged (see
[the test map](../agent/test-map.md#validation-provenance)).

Regeneration writes only new, versioned paths and refuses to overwrite an
existing successor. Delete the successor only to reproduce it deliberately.

```bash
python scripts/generate_settling_oracle_v2.py
python scripts/transport/regenerate_top_boundary_11_2.py
python scripts/oracle_source_retrace.py report
```

## Limits

- The probe drivers fix their inputs (constant two-level air state, the
  #118 profiles). Agreement on these rows does not establish other 11.2
  behavior.
- The source re-trace classifies line identity, not meaning. Every
  semantic statement above comes from reading the cited 11.2 code or from
  the sampling probe.
- The two builds share the locked image and toolchain. They prove a
  reproducible compilation and execution, not independence from that
  toolchain.
