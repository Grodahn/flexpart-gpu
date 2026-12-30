# Documentation Index

Complete documentation for the `flexpart-gpu` project.

Project-level entry points:

- [../ROADMAP.md](../ROADMAP.md) — production-readiness roadmap and current milestone status
- [../CONTRIBUTING.md](../CONTRIBUTING.md) — contribution workflow and review expectations

## Getting Started

| Document | Description |
|----------|-------------|
| [quickstart.md](quickstart.md) | Run your first ETEX simulation (GPU-only quickstart) |
| [development.md](development.md) | Build environment, Docker, testing, contributing |

## Architecture & Design

| Document | Description |
|----------|-------------|
| [GPU_CONTRACT.md](GPU_CONTRACT.md) | Normative repository-wide GPU execution, composition, transfer and validation contract |
| [GPU_PIPELINE.md](GPU_PIPELINE.md) | Current and target end-to-end GPU data/calculation flow, residency and issue ownership |
| [cohort-planning.md](cohort-planning.md) | Memory model and API that split a particle population into cohorts |
| [cohort-resource-lifetimes.md](cohort-resource-lifetimes.md) | Lifetime of each planned resource, and which ones never coincide |
| [cohort-scheduler.md](cohort-scheduler.md) | Execution of a population in cohorts: invariants, ledger, failures, limits |
| [dataset-simulations.md](dataset-simulations.md) | Declared deterministic simulations on any prepared ERA5 dataset: workload, memory policy, receipt |
| [architecture.md](architecture.md) | Project structure, CPU/GPU split, data flow |
| [science/](science/README.md) | Scientific foundations (Langevin, Hanna, deposition, coordinates) |
| [science/simulation-flow.md](science/simulation-flow.md) | Step-by-step execution flow of a timestep |

## Validation & Quality

| Document | Description |
|----------|-------------|
| [evaluation.md](evaluation.md) | Versioned scientific metrics, report schema and evaluation commands |
| [ensemble-statistics.md](ensemble-statistics.md) | Statistics and uncertainty of candidate and oracle ensembles |
| [scientific-verdicts.md](scientific-verdicts.md) | Registered acceptance rules and the verdict on one ensemble summary |
| [reference-environment.md](reference-environment.md) | FLEXPART 11.2 reference, toolchain, build cache and routine probes |
| [research/m1-acceptance-263.md](research/m1-acceptance-263.md) | Acceptance of milestone M1: decision, scope, gates and evidence |
| [research/m3-integration-status.md](research/m3-integration-status.md) | State of the M3 integration: packages, hardware runs and regression |
| [research/m3-integration-review.md](research/m3-integration-review.md) | Independent review of the M3 integration: findings, decisions, corrections |
| [ci-gates.md](ci-gates.md) | CI gates, reproducible automation, and local corpus reproduction |
| [benchmarks.md](benchmarks.md) | Performance measurement methodology and recipes |
| [scientific-changelog.md](scientific-changelog.md) | Log of physics-affecting changes |
