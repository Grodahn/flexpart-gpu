# FLEXPART-GPU

FLEXPART-GPU is an experimental, open-source reimplementation of the
[FLEXPART](https://www.flexpart.eu/) Lagrangian particle dispersion model in
Rust and WGSL, using `wgpu` for portable GPU compute. Its goal is to make
scientifically validated atmospheric dispersion practical on GPUs across
vendors while preserving a reproducible connection to the original model.

The project targets **FLEXPART 11.2** (upstream release `v11.2`, pinned at
[`d511c8cf`](https://gitlab.phaidra.org/flexpart/flexpart/-/commit/d511c8cf8877a7fd1e57c48308706d0930687a62)).
The migration from 11.1 is in progress; the repository's active legacy
reference selection is still 11.1, and some validation paths remain bound
to historical artifacts. Reference versions are selected explicitly and
historical evidence is preserved.

This is an independent, unofficial project. It is not affiliated with or
endorsed by the official FLEXPART development team.

## Project status

**Research software under active development; not a scientifically
interchangeable replacement for FLEXPART or an operational dispersion model.**

The initial scientific milestone is deterministic forward transport with
real regional ERA5 meteorology (M1). Subsequent milestones include full
physics, scientific outputs, release validation and production-scale execution.

| Area | Current state |
| --- | --- |
| Reference and validation | A reproducible 11.2 build, explicit reference selection, stochastic execution identity, and versioned original-only reference artifacts are established. Consumer adoption and regression testing are ongoing. |
| Real meteorology | Real ERA5 decoding, hybrid vertical geometry, and shared-height wind preparation are implemented for the bounded M1 profile. Additional operational input profiles require separate qualification. |
| Deterministic transport | The GPU production driver has been compared with 11.2 on a frozen real-ERA5 case. Prepared-wind discrepancies and the independent trajectory acceptance contract remain open. |
| Additional physics | GPU turbulence, settling, deposition, decay and related execution paths exist at different levels of integration and validation. Full process-level equivalence and production closure are not established. |
| Scientific outputs and validation | Species-resolved output, release/source-term and loss-reservoir contracts remain in progress. Final ETEX-I and radionuclide validation is pending. |
| Performance and scaling | Preliminary replicated benchmark campaigns exist. Equivalent full-physics workloads, the production hardware envelope and VRAM-budgeted particle cohorts remain future work. |

Track the current reference migration in [#316](https://github.com/Grodahn/flexpart-gpu/issues/316),
the regression campaign in [#326](https://github.com/Grodahn/flexpart-gpu/issues/326),
the default-reference cutover in [#327](https://github.com/Grodahn/flexpart-gpu/issues/327)
and M1 in [#263](https://github.com/Grodahn/flexpart-gpu/issues/263).

### Selected reproducible evidence

- **Real-ERA5 transport:** the [11.2 M1 rebaseline (#325)](docs/research/m1-rebaseline-11.2-325.md)
  compares 16 co-located 1 kg inert particles over four 900 s steps on an
  NVIDIA GeForce MX150 (Vulkan). The maximum horizontal position difference
  is 1.646 mm and the maximum vertical difference is 1.76 µm against the
  original internal trajectory. Mass and repeatability checks pass.
  Input equivalence remains `INPUT_MISMATCH` because of prepared-wind
  discrepancies; this is a diagnostic result, **not scientific M1 acceptance**
  or a bound on other trajectories.
- **Original reference corpus:** [deterministic reference runs](docs/corpus-reference-11.2.md)
  and [stochastic original executions](docs/corpus-stochastic-11.2.md) retain
  versioned case, build, seed and output evidence. Original-only execution
  does not establish candidate parity.
- **Precipitation input research:** the [GRIB2 CP unit investigation (#334)](docs/research/grib2-cp-units-11.2-334.md)
  documents a reproducible factor-of-1000 discrepancy for a specific
  flex_extract 7.1.2 / ecCodes 2.24.2 encoding combination read by FLEXPART
  11.2. The affected input class is not admitted for 11.2 pending an explicit
  compatibility decision; the original oracle is unchanged.
- **Performance:** the [early 11.1 benchmark series](docs/benchmarks/early-11.1-v2-20261215.md)
  records real GPU and original executable timings. The measured workloads
  are not equivalent, so these results do not establish a speedup.

The [reference inventory](docs/reference-inventory-v1.json) and
[regression ledger](docs/regression-326/README.md) distinguish regenerated
original evidence, actual candidate comparisons and unresolved obligations.

## Goals and architecture

The project aims to reproduce the applicable FLEXPART scientific behavior
through a standalone implementation rather than a Fortran FFI wrapper:

- Rust handles configuration, meteorological I/O, releases, orchestration
  and validation-facing host logic.
- `wgpu` manages GPU resources and dispatch across supported compute backends.
- WGSL implements the GPU scientific calculation path, with device-resident
  intermediate state where supported.
- Analytical checks and diagnostic CPU implementations complement, but do
  not replace, validation against the original FLEXPART executable and routines.

Production calculations must not silently fall back to the CPU. Unsupported
inputs or unavailable device capabilities are reported explicitly. Scientific
correctness and reproducibility take precedence over performance.

See the [architecture](docs/architecture.md) and
[GPU execution contract](docs/GPU_CONTRACT.md).

## Validation model

The preferred validation path is a paired comparison:

```text
canonical case / meteorology
           |
           +--------------------------+
           |                          |
           v                          v
 pinned FLEXPART reference       flexpart-gpu
 (target: 11.2)                    candidate
           |                          |
           v                          v
      raw outputs                 raw outputs
           |                          |
           +------------+-------------+
                        |
                        v
         input equivalence / provenance
            normalized comparison
             metrics / verdicts
```

Validation uses explicit case definitions, input-equivalence checks,
pinned source and execution identities, retained raw and decoded outputs,
and predeclared comparison policies. Stochastic comparisons require an
appropriate statistical contract rather than identical random sequences.

Missing evidence, mismatched inputs, stale artifacts, unsupported execution
and failed required checks must remain visible as nonpassing obligations.
A successful execution, isolated kernel comparison or green technical CI
does not by itself establish scientific equivalence.

See the [reference environment](docs/reference-environment.md),
[evaluation model](docs/evaluation.md), [CI gates](docs/ci-gates.md) and
[scientific changelog](docs/scientific-changelog.md).

## Getting started

The following commands are entry points for development and reproducible
validation, not a validated operational forecasting workflow. Run them from
the repository root using Bash.

Check the GPU adapter and execution path (requires the Rust toolchain and a
supported `wgpu` backend):

```bash
bash scripts/gpu-preflight.sh local
```

Inspect the reference selection (requires Python 3):

```bash
python scripts/oracle_reference.py target
python scripts/oracle_reference.py active
python scripts/oracle_reference.py historical --version 11.1
```

Build and run the pinned **11.2 original** on an existing synthetic corpus
case (requires Python and Docker; see the reference environment for setup):

```bash
bash scripts/run-corpus.sh oracle ADV-ANA-001 --reference target
```

This is an oracle-only execution. It does not run or scientifically accept
the GPU candidate.

The existing [ETEX quickstart](docs/quickstart.md) is a legacy diagnostic
workflow using FLEXPART 11.1; it is not the 11.2 M1 validation route.
See the [11.2 M1 report](docs/research/m1-rebaseline-11.2-325.md) for the
current real-ERA5 reproduction procedure. Use
[`FLEXPART_DATA_ROOT`](docs/meteorological-data-storage.md) to reuse verified
meteorological inputs and original build artifacts.

## Roadmap

The current development priorities are:

1. Finish reference adoption and regression against FLEXPART 11.2.
2. Resolve remaining M1 input-equivalence and numerical discrepancies,
   register an independent precision contract and complete M1 validation.
3. Close the canonical production meteorology, source/release and particle
   identity contracts.
4. Validate the remaining transport physics, deposition, decay, mass
   accounting and scientific outputs.
5. Complete pre-registered ETEX-I and radionuclide validation, then
   characterize the production-scale workload and hardware envelope.

See [ROADMAP.md](ROADMAP.md) for the broader milestone plan and the issue
tracker for current acceptance obligations. Historical 11.1 references
remain available; they are not silently promoted to 11.2 evidence.

## Contributing

Contributions from atmospheric science, scientific computing, Rust,
GPU/HPC, validation, reproducibility and technical writing are welcome.

The repository uses bounded issue contracts, explicit proof obligations
and reviewable validation evidence. AI-assisted implementation and review
are part of the development process and an engineering research interest
of the project. AI assistance does not substitute for scientific evidence,
independent verification or attribution.

Start with [CONTRIBUTING.md](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md).
The [documentation index](docs/README.md) provides further entry points.

## Upstream relationship and attribution

This project reimplements and, in places, derives algorithmic structure
from FLEXPART. Primary credit for the underlying model, physical schemes
and historical validation belongs to the FLEXPART developers and the
scientific community. The upstream implementation is the external reference,
not a component silently replaced or modified by this project.

- FLEXPART home page: <https://www.flexpart.eu/>
- FLEXPART v11 source: <https://gitlab.phaidra.org/flexpart/flexpart>
- Bakels et al. (2024), *Geoscientific Model Development* 17, 7595–7624:
  <https://doi.org/10.5194/gmd-17-7595-2024>

See [NOTICE.md](NOTICE.md) for attribution and distribution notes.

## License

FLEXPART-GPU is published under `GPL-3.0-or-later`, consistent with the
applicable upstream licensing obligations. See [LICENSE](LICENSE) and
[NOTICE.md](NOTICE.md).

## Maintainer

Andre Schmitz  
Email: `andre_schmitz@web.de`
