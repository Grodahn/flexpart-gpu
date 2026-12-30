# FLEXPART-GPU

FLEXPART-GPU is an experimental, open-source reimplementation of the
[FLEXPART](https://www.flexpart.eu/) Lagrangian particle dispersion model in
Rust and WGSL, using `wgpu` for portable GPU compute. Its goal is to make
scientifically validated atmospheric dispersion practical on GPUs across
vendors while preserving a reproducible connection to the original model.

The project's only reference is **FLEXPART 11.2** (upstream release `v11.2`,
pinned at [`d511c8cf`](https://gitlab.phaidra.org/flexpart/flexpart/-/commit/d511c8cf8877a7fd1e57c48308706d0930687a62))
in the toolchain environment `resolute-eccodes-2.34.1`, with flex_extract 7.1.2
as preprocessor ([reference environment](docs/reference-environment.md)). Evidence
for the former 11.1 reference is available only in the Git history.

This is an independent, unofficial project. It is not affiliated with or
endorsed by the official FLEXPART development team.

## Project status

**Research software under active development; not a scientifically
interchangeable replacement for FLEXPART or an operational dispersion model.**

The initial scientific milestone, deterministic forward transport with real
regional ERA5 meteorology (M1), is
[accepted for five registered cases](docs/research/m1-acceptance-263.md).
It is not FLEXPART parity. M2 (scalable deterministic transport) has
completed 48-hour and 21-day Europe-scale benchmarks
([#614](https://github.com/Grodahn/flexpart-gpu/issues/614)). Its formal
acceptance is a pending maintainer decision, because one registered performance
gate stays failed ([#810](https://github.com/Grodahn/flexpart-gpu/issues/810)). M3 covers canonical
turbulence and PBL transport ([#807](https://github.com/Grodahn/flexpart-gpu/issues/807)). Its
[integrated packages](docs/research/m3-integration-status.md) are a development
state without scientific acceptance. Subsequent work covers full physics,
scientific outputs, release validation and full-physics production scaling.

| Area | Current state |
| --- | --- |
| Reference and validation | FLEXPART 11.2 is the one reference of every runner, fixture and CI gate. The regression campaign is complete but not passing: open scientific obligations keep their owner issues. |
| Real meteorology | Real ERA5 decoding, hybrid vertical geometry, and shared-height wind preparation are implemented for the bounded M1 profile. Additional operational input profiles require separate qualification. |
| Deterministic transport | M1 is accepted: on one hardware adapter, the GPU production driver agrees with 11.2 in five real-ERA5 cases within error budgets that were fixed before the runs. Other cases, step lengths, durations, boundaries and adapters are not covered. |
| Additional physics | GPU turbulence, settling, deposition, decay and related execution paths exist at different levels of integration and validation. Full process-level equivalence and production closure are not established. |
| Scientific outputs and validation | Species-resolved output, release/source-term and loss-reservoir contracts remain in progress. Final ETEX-I and radionuclide validation is pending. |
| Performance and scaling | Replicated paired deterministic benchmarks and VRAM-budgeted deterministic cohort execution exist. The 48-hour Europe workload with 50 million logical particles completed twice on an MX150, and the 21-day workload once, without a sustained load. Sustained load over many days, full-physics comparisons, full-physics cohort support and production hardware envelope remain open. |

Open scientific FAIL and BLOCKED results are listed with their owner issues in the
[open findings](docs/open-findings.json). The project status stays `NONPASSING`; the M1 acceptance does not change that.

### Selected reproducible evidence

- **Real-ERA5 transport (M1):** the [paired run (#446)](docs/research/m1-validation-446.md)
  executes five [registered cases](docs/research/m1-trajectory-registration-292.md)
  of 1 to 4 hours in FLEXPART 11.2 and on an NVIDIA GeForce MX150 (Vulkan).
  All cases pass. The largest difference is 24.1 mm on a horizontal axis and
  2.5 mm in height, at most 42.7 % of the registered error budget. Exit
  decisions, mass and repeats agree. These are differences between two
  programs, not forecast errors. See the
  [acceptance report](docs/research/m1-acceptance-263.md) for the exact scope.
- **Earlier diagnostic case:** `M1-ERA5-DET-320`
  ([#325](docs/research/m1-rebaseline-11.2-325.md),
  [#424](docs/research/m1-pinned-logf-424.md)) ran before any limit was
  registered. It stays `INPUT_EQUIVALENCE_NOT_DEMONSTRATED` and unscored
  ([#465](https://github.com/Grodahn/flexpart-gpu/issues/465)).
- **Original reference corpus:** [deterministic reference runs](docs/corpus-reference-11.2.md)
  and [stochastic original executions](docs/corpus-stochastic-11.2.md) retain
  versioned case, build, seed and output evidence. Original-only execution
  does not establish candidate parity.
- **Precipitation input research:** the [GRIB2 CP unit investigation (#334)](docs/research/grib2-cp-units-11.2-334.md)
  documents a reproducible factor-of-1000 discrepancy for a specific
  flex_extract 7.1.2 / ecCodes 2.24.2 encoding combination read by FLEXPART
  11.2. The affected input class is not admitted for 11.2 pending an explicit
  compatibility decision; the original oracle is unchanged.
- **Performance:** [#199](https://github.com/Grodahn/flexpart-gpu/issues/199) has
  a paired synthetic deterministic timing series at 100,000 and 1,000,000
  particles, with demonstrated input equivalence and exact final position,
  height and mass. The [integrated V1 report](docs/benchmarks/integrated-transport-v1.md)
  and its [V2 successor](docs/benchmarks/integrated-transport-v2.md) also retain
  exploratory real-ERA5 timings. Model times exclude GPU initialization; the
  original uses the documented CPU thread counts. These narrow comparisons do
  not establish a general GPU speedup or full-physics scientific parity.
- **Deterministic scaling (M2):** the [48-hour Europe benchmark (#613)](docs/benchmarks/europe-48h-50m-613.md)
  completed 50 million logical particles in 29 sequential batches, twice in
  about 41.2 minutes on the 2 GiB MX150, with byte-identical complete mass
  ledgers. The 21-day run ([#614](https://github.com/Grodahn/flexpart-gpu/issues/614))
  completed once in about 2 h 51 min with all 2,017 ledger boundaries closed. Most
  particles leave the domain, so only 21.6 % of its dispatched particle-steps were
  active: it shows duration and stability, not sustained load. These are bounded
  engineering results, not a paired trajectory or full-physics verdict, and no
  general speedup is claimed.

The [reference inventory](docs/reference-inventory.json) assigns every reference
file to one family and locks its bytes.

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
python scripts/oracle_reference.py
```

Build and run the pinned **11.2 original** on an existing synthetic corpus
case (requires Python and Docker; see the reference environment for setup):

```bash
bash scripts/run-corpus.sh oracle ADV-ANA-001
```

This is an oracle-only execution. It does not run or scientifically accept
the GPU candidate.

The [ETEX quickstart](docs/quickstart.md) is a diagnostic workflow. No 11.2
original of the ETEX mini case is admitted yet, and it is not the M1
validation route.
`python scripts/corpus/m1_acceptance.py verify` checks the M1 acceptance offline.
See the [#446 report](docs/research/m1-validation-446.md#order-of-a-run) for the
real-ERA5 reproduction procedure. Use
[`FLEXPART_DATA_ROOT`](docs/meteorological-data-storage.md) to reuse verified
meteorological inputs and original build artifacts.

## Roadmap

The current development priorities are:

1. Close the open obligations of the FLEXPART 11.2 regression campaign.
2. Close the canonical production meteorology, source/release and particle
   identity contracts.
3. Validate the remaining transport physics, deposition, decay, mass
   accounting and scientific outputs.
4. Complete pre-registered ETEX-I and radionuclide validation, then
   characterize the production-scale workload and hardware envelope.

See [ROADMAP.md](ROADMAP.md) for the broader workstreams and milestone links.
GitHub `TRACKING` issues own the current milestone scope and acceptance evidence.
The initial regional forward radionuclide envelope remains
[#4](https://github.com/Grodahn/flexpart-gpu/issues/4).
The separate long-term milestone
[M_11.2 (#805)](https://github.com/Grodahn/flexpart-gpu/issues/805) targets complete
scientific and user-facing compatibility with FLEXPART 11.2. Its extended
[feature register (#763)](https://github.com/Grodahn/flexpart-gpu/issues/763)
and the [admission decisions (#19)](https://github.com/Grodahn/flexpart-gpu/issues/19)
do not expand the current baseline acceptance gate. Inventory, research and
closed implementation tasks alone do not establish supported feature parity.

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
