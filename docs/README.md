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
| [architecture.md](architecture.md) | Project structure, CPU/GPU split, data flow |
| [science/](science/README.md) | Scientific foundations (Langevin, Hanna, deposition, coordinates) |
| [science/simulation-flow.md](science/simulation-flow.md) | Step-by-step execution flow of a timestep |

## Validation & Quality

| Document | Description |
|----------|-------------|
| [validation-report.md](validation-report.md) | GPU vs Fortran comparison (synthetic uniform wind) |
| [evaluation.md](evaluation.md) | Versioned scientific metrics, report schema and evaluation commands |
| [reference-environment.md](reference-environment.md) | Reference selection, FLEXPART 11.2 toolchain and historical 11.1 replay |
| [ci-gates.md](ci-gates.md) | CI gates, reproducible automation, and local corpus reproduction |
| [benchmarks.md](benchmarks.md) | Performance measurement methodology and recipes |
| [scientific-changelog.md](scientific-changelog.md) | Log of physics-affecting changes |

## Benchmark Reports

| Document | Description |
|----------|-------------|
| [benchmarks/benchmark-fortran-vs-gpu-current.md](benchmarks/benchmark-fortran-vs-gpu-current.md) | Canonical Fortran serial vs GPU production baseline (replicated 1M campaign) |
| [benchmarks/benchmark-fortran-vs-gpu-10m-production-20260307.md](benchmarks/benchmark-fortran-vs-gpu-10m-production-20260307.md) | Replicated Fortran serial vs GPU production campaign at 10M particles |
| [benchmarks/benchmark-1m-fortran-vs-gpu0.md](benchmarks/benchmark-1m-fortran-vs-gpu0.md) | Scientific comparison at 1M particles: partposit alignment, COM, vertical profile |
| [benchmarks/benchmark-scientific-validation.md](benchmarks/benchmark-scientific-validation.md) | Physics validation: advection, Langevin, Hanna, aligned module inventory |
