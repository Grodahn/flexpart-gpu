# Focused verification map

Select the matching domain in [the repository map](repo-map.md) before reading
tests. Commands run from the repository root; Python commands need only Python 3
unless the existing runner states additional prerequisites. Shell gates need
Bash/Linux or the documented Docker environment.

Focused checks below are falsification/diagnostic entry points. For Rust/WGSL,
stable final verification remains `cargo fmt --all -- --check`,
`cargo clippy`, the affected tests and those that CI does not run, plus the owning
issue's gates ([who runs what](../agent-validation.md#who-runs-what)).
Some legacy GPU tests return early without an adapter: a green test result alone
is not device evidence. Required execution needs actual WGSL output and adapter
provenance; authoritative oracle comparisons need the issue's pinned raw/decoded
outputs and hashes. Follow [GPU evidence rules](../GPU_CONTRACT.md).
This map does not create new tolerances or upgrade validation levels.

## Compact domain runner

Use `python scripts/agent_tests.py --list` to inspect exact commands and evidence
requirements before selecting a profile. The finite registry in
[the runner](../../scripts/agent_tests.py) is covered by
[orchestration tests](../../scripts/test_agent_tests.py).

| Domain | `focused` | `domain` adds / replaces |
| --- | --- | --- |
| `meteorology-resident` | Full required resident-query integration target | Adds `gpu::meteorology::resident::tests` library corners |
| `transport-advection` | Exact software advection displacement test | Adds delegated `ADV-ANA-001` paired comparison |
| `simulation` | Software preflight and exact required order regression | Preflight, full forward, full forward with `FLEXPART_GPU_VALIDATION=1`, then full backward (blocked pending execution marker) |
| `validation-provenance` | Existing compact wrapper Python tests | Adds input-audit, corpus-manifest, shared-provenance Python tests, `validation::case::` library tests and `validation_case_contract` target |

Examples: `python scripts/agent_tests.py --domain meteorology-resident --level focused`
and `python scripts/agent_tests.py --domain validation-provenance --level domain`.
All Cargo test stages use `--nocapture --test-threads=1` to retain evidence and
serialize device creation. The runner requests `FLEXPART_GPU_SOFTWARE=1` and
records the candidate revision; configure the available software backend as in
[software CI](../../.github/workflows/software-wgpu.yml). Simulation preflight
records adapter identity; required forward markers prove driver execution.
Domain profiles are bounded diagnostics, not all scientific gates for a domain.
Keep the final checks and owner-specific pinned-oracle gates described below.

## Early performance baseline

- Device instrumentation: `cargo test --bin bench-canonical`; rejects legacy-bracket construction from v2 inputs, the legacy diagnostic timestep and missing or geometric W on the driver, and preserves the [canonical driver regression gate](../resident-advection.md#verification-and-retained-evidence).
- The [11.2 diagnostic report and replay](../benchmarks/early-11.2-diagnostics-v1.md) cover the separate GPU and modern original timing series. #199 owns the paired baseline: `python scripts/benchmarks/test_early_paired.py` checks the [paired workload](../benchmarks/early-11.2-paired-v1.md), its #52 admission and its refusals offline. The archival original receipts are checked by `python scripts/check_corpus_reference_11_2.py` from the [pinned historical checkout](../corpus-pbl-retirement.md).
- Integrated transport benchmark (#199, #466, #535, #574): `python scripts/benchmarks/test_integrated_transport.py` (needs numpy) checks the receipts of the three campaigns, the main numbers of the V2 and V3 reports and the helper scripts offline. The [V2](../benchmarks/integrated-transport-v2.md#receipts-and-reproduction) and [V3](../benchmarks/integrated-transport-v3.md#method-receipts-and-reproduction) reports list the hardware commands.
- M1-SCALE (#466): `cargo test --bin m1-scale-run`. The [report](../benchmarks/m1-scale-466-v1.md) lists the paired, capacity and timing commands. They need the prepared data, Docker and a hardware adapter, and revisions before #471 can reset the driver of a 2 GiB card at 100,000 particles. `m1_scale.py repeat` compares a run bitwise with an earlier one.
- Host readback of the runner (#549): `cargo test --bin m1-scale-run`, `cargo test --lib terminal_failure_tests` (needs an adapter) and offline `python scripts/scale/test_m1_scale_readback.py` (needs numpy). The [report](../benchmarks/readback-policies-549-v1.md#receipts-and-reproduction) lists the hardware commands.
- Cost of the meteorology preparation (#570): `cargo test --bin m1-scale-run` (needs an adapter) and offline `python scripts/scale/test_meteorology_preparation_cost.py`. The [report](../research/meteorology-preparation-cost-570.md#reproduction-on-the-laptop) lists the hardware commands.
- Step architecture (#487): `python -m unittest scripts.benchmarks.test_step_architecture` checks the aggregation and reproduces the registered aggregate from its process receipts offline. The [report](../benchmarks/step-architecture-487-v1.md#10-receipts-and-reproduction) lists the hardware commands for the archived revision.
- Vertical coordinate formats (#405): `python scripts/benchmarks/test_vertical_coordinate.py` audits the committed record against the pinned Git blobs offline. The [report](../research/vertical-coordinate-precision-405.md#reproduction) lists the historical host and device commands. The production #538 handoff is covered by `cargo test --lib cell_fraction_tests` and `cargo test --test meteorology_resident`.
- Optional capabilities of `wgpu` 31 (#601): `wgpu-capability-probe checks <new.json>` compares one kernel per capability with the host. It needs an adapter and exits with an error if a check fails. The [report](../research/wgpu-31-capabilities-601.md#reproduction) lists the commands.
- Fixed step cost (#472): `python scripts/scale/test_m1_step_cost.py` (needs numpy). The [report](../benchmarks/m1-step-cost-472-v1.md) lists the hardware commands.

## GPU runtime

- Fast host falsification: `cargo test --lib gpu::evidence::tests`.
- Device evidence: `cargo run --bin gpu-preflight -- --software --json-output target/gpu-preflight.json`; require passed smoke and correct adapter class.
- Backend selection (#427): `cargo test --test backend_selection -- --nocapture --test-threads=1`. It checks Vulkan, DX12, Metal and OpenGL against the adapters of the host; a backend that is not available must fail. Vulkan and DX12 together need a Windows host.
- Refused submissions (#599): `cargo test --lib -- gpu::buffers::tests refused_submission`. They need a device, and a missing submission index must never become a wait for all work.
- Readback past the 59 s limit of a device wait: `cargo test --lib gpu::buffers::tests` (includes a really stalled queue with a short limit) and, with the production limit, against a really stalled queue (about 60 s, Vulkan or DX12), `cargo test --test readback_timeout -- --ignored --nocapture --test-threads=1`.
- Device wait without a readback past the same limit (#459): `cargo test --lib simulation::timeloop::error::tests` and, on the production time loops and one dispatch helper with a stalled queue (about 60 s, Vulkan or DX12), `cargo test --test device_wait_timeout -- --ignored --nocapture --test-threads=1`.
- Final infrastructure gate: [software WGSL workflow](../../.github/workflows/software-wgpu.yml). Smoke proves runtime transfers/execution, not physics.
- CI orchestration: `python scripts/check_ci_test_coverage.py`, `python scripts/test_check_ci_test_coverage.py` and `python scripts/test_software_wgpu_evidence.py`; every offline suite: `python scripts/run_offline_tests.py`. [Contract and failure diagnosis](../ci-gates.md#7-ci-contract-and-software-wgsl-evidence). After an intended workflow edit run `python scripts/ci_contract.py --write`.

## Meteorology

- ERA5/ETEX native GRIB (#237/#253): `cargo test --locked --features eccodes --lib io::era5_etex` for GRIB and source-lineage mutations and `cargo test --locked --features eccodes --test era5_etex_decoder` for six paired snapshots and the canonical reference slice. Run `python3 -I scripts/fixtures/check_era5_etex_native_values.py` for independent model-level and surface-pressure ecCodes reproduction. [Profile and source-pair evidence](../era5-etex-native-decoder.md).
- Prepared flex_extract analyses (#540): `cargo test --locked --features eccodes --test prepared_flex_extract`, `cargo test --locked --features eccodes --bin m1-scale-run prepared_decoder` and `python3 -I scripts/fixtures/prepared_flex_extract.py check` with ecCodes on Linux. On Windows x64 `python scripts/windows/decoder_checks.py` after the [setup](../windows-eccodes.md) (#602). The vendored binding: `cargo test --locked --features eccodes --test eccodes_binding`; its source, patch and package lock: `python scripts/windows/test_decoder_checks.py` offline. The full stage B comparison needs local data ([commands](../prepared-flex-extract-decoder.md#local-acceptance)). Decoder level only.
- Declared simulations on generic datasets (#612): with ecCodes and any adapter `cargo test --release --locked --features eccodes --bin m1-scale-run -- dataset_run host_memory --test-threads=1`. It compares the ordinary driver, partitions, cache settings and outputs. The stage B runs on hardware need local data ([commands](../dataset-simulations.md#stage-b-on-hardware)).
- Cache of prepared analyses (#572): on a required adapter `cargo test --test weather_stream weather_cache`, `cargo test --lib weather_cache` (foreign entries, cohort runs and the host plan). Offline `python scripts/scale/test_m1_scale_cohorts.py`. [Contract](../weather-cache.md).
- Host memory of the weather (#573, #662): `cargo test --lib weather_host_plan` for budgets, limits and overflow without a device; with ecCodes and any adapter `cargo test --release --features eccodes --bin m1-scale-run -- dataset_run --test-threads=1`. [Contract](../weather-host-plan.md).
- Host cache between cohort passes (#662): on a required adapter `cargo test --test weather_stream host_cache`, `cargo test --lib host_cache -- --test-threads=1`; with ecCodes `cargo test --release --features eccodes --bin m1-scale-run -- host --test-threads=1`. The canonical stage B batches need local data: add `--ignored` and `FLEXPART_GPU_662_DATASET`. [Contract](../weather-cache.md#host-cache-662).
- Lookahead for the coming analysis (#573): on a required adapter `cargo test --test weather_stream`, `cargo test --lib lookahead -- --test-threads=1`. [Contract](../weather-lookahead.md).
- Native weather loader (#579): `cargo test --test weather_stream` (needs an adapter) for coverage, lifetime and failures. With ecCodes on Linux `cargo test --locked --features eccodes --test prepared_weather_dataset` and, with an adapter, `cargo test --locked --features eccodes --bin m1-scale-run native_weather`. Offline `python scripts/scale/test_compare_weather_sources.py`. The stage B hardware comparison needs local data ([commands](../native-weather-loader.md#local-acceptance)).
- Historical ERA5 datasets (#578): `python scripts/scale/test_era5_dataset.py` offline with the standard library. `python3 scripts/scale/test_prepare_era5_dataset.py` needs ecCodes 2.34.1 and the original routines through `CALC_ETADOT` and `FLEX_EXTRACT`; [the workflow](../../.github/workflows/era5-etex-decoder.yml) builds them. Synthetic values, no parity gate. The real stage B check is [local](../era5-datasets.md#local-acceptance).
- Shared ETEX raw inputs (#267): `python scripts/etex/test_shared_data_root.py -v` checks the real download and prepare dispatch across worktrees, staged publication, request/file validation, and local/mini compatibility offline. Requires Bash (Git Bash on Windows) and NumPy. [Storage contract](../meteorological-data-storage.md), [offline tests](../../scripts/etex/test_shared_data_root.py).

- M2 operational meteorology analysis (#32): `python scripts/scale/test_met_volume_model.py` compares the calculated meteorology bytes with the registered stage B workloads and the retained #473/#466 receipts, and requires the reported tables in [the analysis](../research/m2-operational-meteorology.md). Offline, standard library only. Research evidence; no decoder, GPU or parity gate.

- IFS Open provider audit (#238): `python -I scripts/provider/test_ifs_open_audit.py` (offline real-byte identity and semantic mutations, required ecCodes/numpy, regenerated value diagnostics) and `cargo test --test ifs_open_provider_contract` (all canonical fields and checksummed source/decoder evidence). Full independent value reproduction follows [the research note](../research/ifs-open-provider-238.md#reproduction-and-checks). Research only; no decoder, GPU or parity gate.

- Precipitation time sampling (#119): `cargo test --lib precipitation_temporal -- --test-threads=1`, then `cargo test --test precipitation_temporal_gpu -- --test-threads=1` on software WGSL and hardware GPU. [Contract, original replay and final matched-input gate](../precipitation-time-sampling.md#validation-and-retained-evidence); [auditor mutation tests](../../scripts/precipitation/test_check_precipitation_temporal.py). The final acceptance requires both adapters with fresh unchanged-original matched-input comparisons; synthetic arithmetic alone does not satisfy it. The library filter exercises the production arithmetic and fatal-status regression. The [#306 operation trace](../research/precipitation-rounding-306.md#5-historical-source-and-readback-verification) is archived.

- Resident precipitation sampling (#227): `cargo test --lib precipitation_resident -- --test-threads=1`, then `cargo test --test precipitation_resident_gpu -- --test-threads=1` on hardware and software WGSL; audit with `python scripts/precipitation/check_genuine_production_replay.py --resident <report> --software|--hardware` and [mutation tests](../../scripts/precipitation/test_check_precipitation_resident.py). Final acceptance: `--resident --both target/ci-gate/precipitation-resident` with both fresh matched-input original runs ([contract](../precipitation-resident-sampling.md#validation-and-retained-evidence)). Also rerun `precipitation_temporal_gpu` when touching #119 or #207.

- Precipitation member mapping (#202): `cargo test --test precipitation_member_mapping` locks the decision and its decoded evidence offline. It is research evidence only, not a GPU or production check. Regenerating the original evidence follows [the decision note](../research/precipitation-interval-mapping-202.md#phase-4--executed-example).

- GRIB-packing decreases (#216): `cargo test --test grib_packing_decision` locks the decision offline: three independent GRIB1 decoders, exact bound, policy controls and the unchanged #75 rejection without records. It is research evidence only, not a GPU or production check. Regeneration is in [the decision note](../research/grib-packing-accumulation-216.md#reproduction).
- #216 admission (#219): `cargo test --test accumulation_contract packing_216` replays all 32 controls through the production classifier and the genuine #75 admissions; `cargo test --test accumulation_gpu packing_216` and `cargo test --test meteorology_composition test_meteorology_216 -- --test-threads=1` prove mode 2 and #76 `+0.0` on the device. The genuine replay is `test_precipitation_members_genuine_production_replay_same_encoder` below; audit both adapters with `python scripts/precipitation/check_genuine_production_replay.py --both target/ci-gate/precipitation-members` after running each adapter on a clean commit.

- #232 admission (#240): `cargo test --test accumulation_contract component_sum_232` replays all 47 controls and 8 genuine rows through the production classifier and #75; `cargo test --test accumulation_gpu component_sum_232` uploads and samples the genuine rows on the device (reports in `target/ci-gate/accumulation-gpu-240/`). FLEXPART has no ICON oracle.
- Precipitation members (#207): `cargo test --lib precipitation_members`, then `cargo test --test precipitation_members_gpu -- --test-threads=1` on software (`FLEXPART_GPU_SOFTWARE=1`) and hardware adapters; reports in `target/ci-gate/precipitation-members/`, including `genuine-production-replay-<adapter class>.json` (#219). Oracle regeneration and the #216 admission evidence are in [the contract](../precipitation-members.md#evidence).
- GRIB2 CP units (#334, #346): `cargo test --test grib2_cp_units` locks the decision, the admission (`REJECT`) and its decoded evidence offline. Research evidence only, not a GPU or production check; [decision note](../research/grib2-cp-units-11.2-334.md).

- ICON-EU provider audit (#230): `python -I scripts/provider/test_icon_eu_audit.py` (offline, raw fixtures plus negative integrity mutations; ecCodes/libaec cross-checks run when installed) and `cargo test --test icon_eu_provider_contract` (contract lock against `FIELD_SPECS`). Research evidence only, not a decoder, GPU or parity check; regeneration follows [the decision note](../research/icon-eu-provider-230.md#reproduction).
- ICON-EU native product via external CDO (#302): `python -I scripts/provider/test_icon_eu_cdo_302.py` (offline: hash bindings, v3 request expansion and fetch retry, target vs #230 geometry, evidence invariants, carry-over coverage, fail-closed handoff validator mutations) and `cargo test --test icon_eu_cdo_302_decision` (decision lock, admitted operator, target = #230 canonical grid). Research evidence only, not a decoder, GPU or parity check; the CDO replay and evaluation follow [the decision note](../research/icon-eu-cdo-regridding-302.md#reproduction).
- ICON-EU averaged surface fluxes (#233): `python -I scripts/provider/test_icon_eu_flux_audit.py` (offline formulas, mutated-octet identity rejections, decision/evidence/hash consistency) and `cargo test --test icon_eu_flux_decision` (decision lock against `FIELD_SPECS` and the #230 contract). Research evidence only, not a decoder, GPU or parity check; regeneration follows [the decision note](../research/icon-eu-surface-fluxes-233.md#reproduction).
- ICON-EU flux point values (#244): `python -I scripts/provider/test_icon_eu_flux_points_244.py` (offline: hash bindings, schedule-derived boundary classes, point bound, synthetic and `deacc_fluxes` edge records, frozen cell replay; bitwise pinned `dapoly` replay with `FLEX_EXTRACT_GIT`) and `cargo test --test icon_eu_flux_points_decision` (decision lock against `FIELD_SPECS`, #233 and the observed schedule). Research evidence only, not a decoder, GPU or parity check; regeneration follows [the decision note](../research/icon-eu-flux-point-reconstruction-244.md#reproduction).
- ICON-EU vertical geometry (#231): `python -I scripts/provider/test_icon_eu_vertical_231.py` (offline summarizer refusals and analytical geometry) and `cargo test --test icon_eu_vertical_geometry` (decision/evidence hash lock, per-column offline re-derivation, FLEXPART replay vs pinned routine output, #243 runtime geometry). Research evidence only, not a decoder, GPU or parity check; regeneration follows [the decision note](../research/icon-eu-vertical-231.md#reproduction).
- ICON-EU interface pressure (#242): `python -I scripts/provider/test_icon_eu_interface_pressure_242.py` (offline analytical `diag_pres` columns, refusals, evidence regeneration) and `cargo test --test icon_eu_interface_pressure_decision` (decision/evidence/source hash lock, offline re-derivation of identity residuals and candidate spreads). Research evidence only, not a decoder, GPU or parity check; regeneration follows [the decision note](../research/icon-eu-interface-pressure-242.md#reproduction).
- ICON-EU precipitation admission (#232): `cargo test --test icon_eu_precipitation_decision` (offline lock: independent predicate over all controls and genuine rows, evidence invariants, raw octets) and `python -I scripts/provider/test_icon_eu_precipitation_decision.py` (the ecCodes/libaec two-decoder re-decode runs when both are installed). Research evidence only, not a decoder, GPU or parity check; regeneration follows [the decision note](../research/icon-eu-precipitation-232.md#reproduction).
- ICON-EU precipitation forcing time (#235): `python -I scripts/provider/test_icon_eu_precipitation_time.py` locks the raw checksums, cadence and halo cases, and original outputs. The [reproduction commands](../research/icon-eu-precipitation-time-235.md#reproduction) rerun the pinned flex_extract and FLEXPART routines.

- Shared-height W preparation: `cargo test --test shared_height_w_gpu`; then `python scripts/interpolation/check_shared_height_w_gpu.py target/ci-gate/interior-w-gpu/comparison.json --hardware` for the hardware proof. Required software CI uses `--software`; direct oracle/reproducibility and unsupported routes are defined in [the preparation handoff](../shared-height-w-preparation.md).

- Real ERA5 shared target (#272): required hardware target `cargo test --test shared_height_era5_gpu -- --ignored --nocapture --test-threads=1` compares all 138 levels with the 11.2 original; the ordinary test run leaves the external-data gate opt-in.
- Shared-height U/V preparation: `cargo test --test shared_height_gpu -- --test-threads=1`; [evidence audit](../../scripts/interpolation/check_shared_height_gpu.py). Required actual device execution; compare all #118 rows, then repeat with the freshly regenerated direct oracle. [Lifecycle and unsupported routes](../shared-height-preparation.md).

Choose the subdomain; do not run every row for one field edit.

| Surface | Fast focused check | Required device/oracle evidence |
| --- | --- | --- |
| Canonical metadata | `cargo test --lib meteorology::field::tests` and `cargo test --lib meteorology::snapshot::tests`, then `cargo test --test meteorology_contract` | Host schema and compact/pretty serialized-byte regression only; [contract](../meteorology-contract.md). |
| Terrain-following source schema v2 (#241) | `cargo test --test meteorology_contract --test icon_eu_vertical_geometry --test vertical_geometry_contract` | Bitwise round trips from all seven pinned #231 columns, typed rejection tests and schema-v1 byte/provenance preservation; [contract](../meteorology-contract.md#schema-v2-terrain-following-source-geometry). |
| Horizontal | `cargo test --test horizontal_gpu test_gpu_interior_matches_oracle -- --exact` | Stable full `cargo test --test horizontal_gpu`; fresh horizontal report tied to revision and interpolation pin. |
| Vertical / W | `cargo test --test vertical_gpu` | Use `FLEXPART_GPU_REQUIRE_VERTICAL=1` for required execution; per-scenario reports checked by software CI. [Private owners and focused evidence](#gpu-vertical), [spatial contract](../interpolation-contract.md). |
| Instantaneous time | `cargo test --test temporal_gpu test_gpu_linear_interior_interpolation -- --exact` | `cargo test --test temporal_gpu test_gpu_vs_oracle_parity -- --exact`; temporal report and paired row evidence. |
| Accumulated intervals | `cargo test --test accumulation_contract` | `cargo test --test accumulation_gpu`; interval/cell evidence and pinned numpf contract. |

- Canonical metadata validation lives in the private owners linked by the [repository map](repo-map.md#meteorology); snapshot boundary tests exercise grid/coordinate/time checks through the supported facade. Sampling/device tests retain their public entry points.
- Composition regression: `cargo test --test meteorology_composition -- --test-threads=1`; [existing composition tests](../../tests/meteorology_composition.rs).
- Surface-flux time eligibility (#120): `cargo test --test temporal_interpolation test_temporal_surface_flux_instantaneous_semantics_and_rejections -- --exact`; device: `cargo test --test surface_flux_temporal_gpu -- --test-threads=1`, then `python scripts/interpolation/check_surface_flux_temporal_gpu.py target/ci-gate/surface-flux-temporal-gpu/report.json [--software]`; oracle: `python scripts/interpolation/test_surface_flux_temporal_oracle.py`. Pinned memory-slot evidence only, not PBL/deposition parity.
- Nonuniform-column originals (#118, #186): `python scripts/interpolation/test_shared_height_oracle.py`, `python scripts/interpolation/test_interior_w_oracle.py`; fresh run: `python scripts/gate_oracle.py originals`. Direct pinned-routine evidence, not GPU execution or consumer adoption.
- RRINT=1 / `numpf=3` timing original (#212): `python scripts/precipitation/test_rrint1_timing.py`; audit: `python scripts/precipitation/rrint1_timing.py verify`. Offline derivation from retained original output, not GPU evidence.
- Host geometry has its own [focused verification entry](#vertical-geometry); [direct oracle driver](../../scripts/vertical/direct_oracle_driver.f90) and [production W driver](../../scripts/interpolation/w_production_oracle.sh) are owned by the linked geometry/spatial contracts.
- Broader gates: [software WGSL workflow](../../.github/workflows/software-wgpu.yml) for device fixtures; [technical gate](../../.github/workflows/validation-gate.yml) for pinned geometry/flex_extract oracles. Kernel evidence does not prove #76/#77 production adoption.

## Resident meteorology

- Shared-height U/V/W adoption: `cargo test --test shared_height_vector -- --nocapture --test-threads=1`; [complete-vector audit](../../scripts/interpolation/check_shared_height_vector.py). All 15 full #186 QUERY rows through #76/#171 plus the atomic vector fixture; require both software and hardware adapters. [Identity and lifetime contract](../shared-height-vector.md).

- Shared-height U/V adoption: `cargo test --test shared_height_query -- --nocapture --test-threads=1`; [complete query/status audit](../../scripts/interpolation/check_shared_height_query.py). Compare all 36 public #76/#171 U/V query results with #118, and require both software and hardware execution. [Ownership, statuses and scope](../shared-height-query.md).

- Focused required device proof: `cargo test --test meteorology_resident -- --nocapture --test-threads=1`; [test](../../tests/meteorology_resident.rs). Missing adapters fail.
- Evidence: `target/ci-gate/meteorology-resident/report.json` records source/grid/#30 identities, split inputs, capacities/prefixes, stages, status, adapter and one-submission/no-intermediate-D2H proof. Tests gate fixture writes on-device and compare fatal-state bytes.
- Scientific gates remain the existing horizontal/vertical/temporal rows above, using their pinned oracles and unchanged tolerances. [Software CI](../../.github/workflows/software-wgpu.yml) requires this chain and those existing gates. This is #171 composition evidence, not #112â€“#115 migration or a new parity claim.

## Vertical geometry

Start at the [stable facade](../../src/meteorology/vertical.rs) and select its
[responsibility owner](repo-map.md#vertical-geometry).

| Responsibility | Focused check | Test surface |
| --- | --- | --- |
| Hybrid pressure, local surface anchor and storage direction | `cargo test --lib meteorology::vertical::pressure::tests` | [pressure](../../src/meteorology/vertical/tests/pressure.rs) |
| Model-level integration and surface thermodynamics | `cargo test --lib meteorology::vertical::model_levels::tests` | [model levels](../../src/meteorology/vertical/tests/model_levels.rs) |
| Logarithm words of the pinned `logf` (#424) | `cargo test --lib meteorology::vertical::pinned_logf::tests`; `python scripts/vertical/test_pinned_logf.py` | [pinned logf](../../src/meteorology/vertical/tests/pinned_logf.rs) |
| W/interface construction and derived ASL validity | `cargo test --lib meteorology::vertical::interfaces::tests` | [interfaces](../../src/meteorology/vertical/tests/interfaces.rs) |
| Provider half-level heights, no interface pressure (#243) | `cargo test --lib meteorology::vertical::terrain_following::tests`; `cargo test --test icon_eu_vertical_geometry` for the seven real #231 columns | [terrain following](../../src/meteorology/vertical/tests/terrain_following.rs), [real columns](../../tests/icon_eu_vertical_geometry.rs) |
| Motion kind/unit/sign/staggering and rejection | `cargo test --lib meteorology::vertical::motion::tests` | [motion](../../src/meteorology/vertical/tests/motion.rs) |
| Bits, errors and bounds for each number of workers (#588) | `cargo test --lib meteorology::vertical::workers::tests`; `cargo test --test weather_stream` (needs an adapter); `python scripts/scale/test_geometry_workers.py` (needs numpy) | [workers](../../src/meteorology/vertical/tests/workers.rs) |
| Validation-only calc_etadot | `cargo test --lib meteorology::vertical::eta_dot::tests` | [eta-dot](../../src/meteorology/vertical/tests/eta_dot.rs) |
| Terrain, release heights and AGL/ASL validity | `cargo test --lib meteorology::vertical::terrain::tests` | [terrain](../../src/meteorology/vertical/tests/terrain.rs) |
| Derived-state shape rejection | `cargo test --lib meteorology::vertical::runtime::tests` | [runtime](../../src/meteorology/vertical/tests/runtime.rs) |
| Versioned content identity ([format](../meteorology-content-identity.md)) | `cargo test --lib content_identity` and `python scripts/test_meteorology_identity.py` | [identity](../../src/meteorology/content_identity/tests.rs), [independent encoder](../../scripts/test_meteorology_identity.py) |
| Snapshot/motion provenance binding | `cargo test --lib meteorology::vertical::provenance::tests` | [provenance](../../src/meteorology/vertical/tests/provenance.rs) |

- Complete relocated host suite: `cargo test --lib meteorology::vertical::` (all 24 original regressions).
- Public facade serialization/runtime identity: `cargo test --test vertical_geometry_contract`; hashes captured before #127 cover model levels and W/interfaces, both storage directions and single/multiple columns with nonzero and below-sea-level terrain.
- Runtime/release handoff: `cargo test --test integration vertical_runtime`; model-level and #80 interface-W oracle regressions: `cargo test --test integration vertical_sampling`; frozen #80 verdict/provenance: `cargo test --test w_production_oracle`.
- GPU consumer check: `cargo test --test vertical_gpu` with `FLEXPART_GPU_REQUIRE_VERTICAL=1` and actual device evidence. This does not change or complete #128/#88.
- Final: normal Rust checks and navigation audit; [technical CI](../../.github/workflows/validation-gate.yml) runs `scripts/ci-gate.sh --particles 1000 --require-flex-extract-oracle`, including fresh pinned #30 synthetic/real columns, calc_etadot and #80 evidence reproduction; [software CI](../../.github/workflows/software-wgpu.yml) requires actual WGSL execution. Existing fixtures/tolerances/verdicts remain authoritative, including #80 `not_equivalent`; these checks do not create a new parity claim.

## Configuration

- First preservation checks: `cargo test --lib config::`, then `cargo test --test config_contract`.
- Select the owner for narrower inspection: `cargo test --lib config::command::tests`, `cargo test --lib config::output::tests`, or `cargo test --lib config::species::tests`. Aggregate configuration and required file-path checks use `cargo test --test config_contract`.
- Release allocation (#169): `cargo test --lib release::allocation`, then `cargo test --test release_allocation`. Evidence is in `target/ci-gate/release-allocation/`. This is an analytical contract with no injection or device evidence; see [the contract](../release-allocation.md#acceptance-mapping).
- Release injection (#27): `cargo test --test forward_timeloop test_forward_timeloop_verified_release_injection_production -- --nocapture`. Required device integration; exact artifacts and #53 candidate-only evidence are retained in `target/ci-gate/release-injection/`.
- Release corners just below a cell edge (#565): `cargo test --lib -- fraction to_relative --test-threads=1` covers the split, the admission at the domain edges, and the sampling of host and device releases. Required adapter.
- Release normalization and compatibility (#26): `cargo test --test config_contract release_spec` exercises the real RELEASES parser, canonical serialization, species binding and the #51 adapter. The [ReleaseSpec crosswalk](../release-spec.md) defines the input claim and downstream handoffs.
- Public boundary evidence: the pre-decomposition transcript checks compact/pretty serialized bytes, defaults, aliases/precedence, timestamps, sentinels/conversions, process predicates, rejected inputs/error text, validation order and Serde round trips. File-loading tests check required-path failures and sorted species ownership. These are configuration preservation checks, not scientific parity evidence.
- Representative OUTGRID task: `cargo test --lib config::output::tests::test_output_grid_inferred_spacing_and_zero_dimensions_are_preserved -- --exact`; [source context comparison](config-decomposition.md#final-layout-and-representative-context).
- Broader: formatting, Clippy, full Cargo tests, [navigation checks](#navigation-only-changes), and existing [software WGSL](../../.github/workflows/software-wgpu.yml) / [technical gate](../../.github/workflows/validation-gate.yml). The technical gate also runs the public config transcript and ReleaseSpec contract tests. No new numerical/oracle contract is introduced by decomposition.

## GPU vertical

- First/focused check: set `FLEXPART_GPU_REQUIRE_VERTICAL=1` and run `cargo test --test vertical_gpu -- --nocapture --test-threads=1`. Set `FLEXPART_GPU_SOFTWARE=1` for required software WGSL execution; missing adapters fail closed.
- Model-level oracle: `cargo test --test vertical_gpu gpu_model_matches_71_vertical_model_levels -- --exact`; real column: `cargo test --test vertical_gpu gpu_model_matches_71_real_era5_column -- --exact`.
- W production oracle: `cargo test --test vertical_gpu gpu_w_two_stage_matches_80_pristine_oracle -- --exact`; caller-owned composition: `cargo test --test vertical_gpu gpu_encode_composes_two_stages_without_intermediate_submit -- --exact`.
- Actual shader arithmetic: `cargo test --test vertical_gpu gpu_wgsl_arithmetic_determines_output -- --exact`; model execution evidence: `cargo test --test vertical_gpu gpu_model_evidence_proves_device_execution -- --exact`.
- Evidence: [identity/hash owner](../../src/gpu/vertical/provenance.rs), [paired report validator](../../src/gpu/vertical/evidence.rs), the three per-scenario reports under `target/ci-gate/vertical-gpu/`, and [software CI report checks](../../.github/workflows/software-wgpu.yml). Preserve oracle pins, five bindings, shader bytes, f32 policy and report meaning.
- Shared-resource consumer: `cargo test --test meteorology_composition -- --test-threads=1`; it must retain caller-owned submission and zero intermediate readbacks. Host-only checks: `cargo test --lib gpu::vertical::tests`.
- Broader: final Rust checks, [software WGSL](../../.github/workflows/software-wgpu.yml), [technical oracle gate](../../.github/workflows/validation-gate.yml), [navigation checks](../../scripts/check_agent_navigation.py). [Inventory/context](gpu-vertical-decomposition.md). These preserve #88 evidence and do not add a scientific claim.


## Simulation

- Canonical driver preparation (#173): `cargo test --test canonical_timeloop_meteorology -- --nocapture --test-threads=1`; [integration target](../../tests/canonical_timeloop_meteorology.rs), [handoff/lifetimes](../canonical-timeloop-meteorology.md). Required real WGSL U/V/center-W readiness evidence is `target/ci-gate/canonical-timeloop-meteorology/report.json`; negative preflight, reuse, transitions and both signed time selections are covered. Keep the existing #171 and pinned stage gates; this is preparation, not migrated advection.
- Time resolution of an adopted bracket (#475): `cargo test --lib meteorology::temporal::tests` on the host and `cargo test --lib step_time_tests` on a required adapter. They count complete field reads, compare every resolved step with `resolve_temporal_bracket`, and reject nonfinite winds and steps outside the bracket. [Cost and decision](../benchmarks/step-time-resolution-475-v1.md).
- Memory of a bracket adoption (#541): `cargo test --test bracket_adoption_memory -- --nocapture` on a required adapter. Host bytes that do not depend on the grid and no device buffer. [Cost and decision](../benchmarks/bracket-resources-541-v1.md).
- Release of the native uploads (#542): `cargo test --test shared_height_w_gpu test_native_uploads -- --nocapture` on a required adapter. An unsubmitted and a failed preparation release nothing. [Cost and decision](../benchmarks/native-uploads-542-v1.md).
- Resident cohorts (#577): `cargo test --lib cohort_tests` on the host and `cargo test --lib cohort_run_tests -- --nocapture` on a required adapter, both with the production driver as reference. Offline: `python scripts/scale/test_m1_scale_cohorts.py`. [Contract](../cohort-scheduler.md), [Stage B hardware acceptance](../benchmarks/cohort-scheduler-577.md).
- M2 hardware campaign (#154, phase F): offline `python scripts/benchmarks/test_m2_campaign.py` with synthetic programs and receipts. `python scripts/benchmarks/m2_campaign.py check` compares the registry with the frozen workloads. [Contract](../benchmarks/m2-hardware-campaign.md).
- Europe campaign (#613): offline `python scripts/scale/test_europe_scale.py`. It checks the frozen workload, repeats the retained report from its receipts, and checks that incomplete or foreign receipts are refused. [Protocol](../benchmarks/europe-48h-50m-613.md).
- Europe campaign over 21 days (#614): offline the same suite, and `python scripts/scale/test_europe_run.py` for the guarded start with a program in place of the runner. Synthetic receipts, no device. [Protocol](../benchmarks/europe-21d-50m-614.md).
- Cohort and memory plan (#575): `cargo test --lib cohort_plan` on the host and `cargo test --test cohort_plan_gpu -- --nocapture` on a required adapter. The host tests use artificial limits and budgets. The device test compares the plan with the counted buffer memory of two production drivers and of a staggered `CohortRun`. [Model](../cohort-planning.md), [lifetimes](../cohort-resource-lifetimes.md).
- Plans for memory classes (#664): with ecCodes, without an adapter, `cargo test --release --locked --features eccodes --bin m1-scale-run -- memory_class_plans` calculates the [committed matrix](../../fixtures/scale/memory-class-plans-664-v1/matrix.json) again. [How to renew it](../benchmarks/memory-class-plans-664.md#reproduce).
- Snapshot identity at bracket adoption (#473): `cargo test --lib meteorology::identity::tests` on the host and `cargo test --lib bracket_identity_tests` on a required adapter. They count the complete hashes and reject changed values, heights, times, geometry, fields and resources. [Cost and decision](../benchmarks/bracket-adoption-473-v1.md).
- Snapshot identity during preparation (#486): `cargo test --lib preparation_identity_tests` on a required adapter. It counts the complete hashes of geometry, U/V upload and W upload, compares the prepared winds bit by bit, and rejects a changed wind value, level coordinate and time stamp. [Cost and evidence](../benchmarks/snapshot-preparation-486-v1.md).
- One validation of an immutable snapshot (#586): `cargo test --lib meteorology::identity::tests` on the host and `cargo test --lib identity_tests` on a required adapter. They count the complete validations of the weather stream and of the adoption, and reject invalid, changed and loaded data, missing fields, and another device, target, time or grid. [Checks, cost and decision](../benchmarks/snapshot-validation-586-v1.md).
- Packing of the wind lanes (#571): `cargo test --lib lane_packing` on the host compares lanes and first rejections with the column order. [Cost and evidence](../benchmarks/meteorology-packing-571-v1.md).
- Hash of large meteorological data (#587): `cargo test --lib content_digest`, and all compared implementations with `cargo test --release --manifest-path scripts/scale/sha256_benchmark/Cargo.toml`. [Report](../benchmarks/sha256-587-v1.md).
- Cost of the content identities (#547, #553): `cargo test --bin m1-scale-run identity_cost` on the host checks the compared variants. [Cost of the JSON text](../benchmarks/snapshot-identity-547-v1.md), [binary identity](../benchmarks/meteorology-identity-553-v1.md).
- Focused production check: `cargo test --test forward_timeloop test_forward_timeloop_synthetic_uniform_wind_is_deterministic -- --exact`; backward changes: `cargo test --test backward_timeloop`.
- Deterministic forward M1 (#273): `cargo test --lib deterministic_forward -- --nocapture --test-threads=1`. Set `FLEXPART_273_REQUIRE_HARDWARE=1` for the required hardware run. The existing software production suite also runs the test in fused, separated and compaction configurations. See [retained evidence](../resident-advection.md#deterministic-forward-mode-v1-273).
- Operator structure: `cargo test --test forward_timeloop test_forward_timeloop_operator_call_order_is_preserved -- --exact`.
- Required driver device/order regression: `cargo test --test forward_timeloop test_forward_timeloop_transport_precedes_deposition_and_reports_precede_advance -- --exact --nocapture`.
- Deferred host/output boundary: `cargo test --test forward_timeloop test_forward_timeloop_deferred_readback_preserves_gpu_output_and_cached_host_mass -- --exact --nocapture`.
- Enabled and disabled deposition operators (#546): `cargo test --test forward_timeloop deposition_ -- --nocapture` and `cargo test --lib deterministic_forward_tests`. The device counts its buffers and pipelines.
- Fail-closed preparation/retry: `cargo test --test forward_timeloop test_forward_timeloop_preparation_errors_preserve_release_and_retry_state -- --exact --nocapture`.
- Forward GPU cases serialize device creation within the test binary to avoid the observed concurrent WARP crash.
- Run the full forward/backward targets; repeat forward with `FLEXPART_GPU_VALIDATION=1` for separated operators. The new device regressions fail on missing adapters. [Software CI](../../.github/workflows/software-wgpu.yml) runs both forward variants and backward.
- Required evidence: actual driver GPU execution, forcing/release identity and owning case outputs. These tests are deterministic integration checks, not pinned scientific parity.
- Broader: `cargo test --test integration physics_validation`, then the issue-owned corpus/oracle gate.

## Transport-advection

- Original upper transport action and zero-carrier stop lifecycle (#198/#214): `cargo test --lib gpu::meteorology::advection_production_tests::transport_top_tests -- --nocapture --test-threads=1`, then `python scripts/transport/check_transport_top.py --report target/ci-gate/transport-top/validation-0-compaction-0/report.json --software` and `python scripts/transport/test_check_transport_top.py`. The same target requires all 64 #213 rows, mixed stops/fatal peers and two-step inactivation. Qualified 11.2 fixture audit: `python scripts/transport/top_boundary_fixture.py`. Host route checks: `cargo test --lib simulation::timeloop::settling::tests -- --test-threads=1`. Repeat real software/hardware adapters and validation/compaction configurations; [scope, raw evidence and precision exclusions](../transport-top.md). Scenario 8 placement precision on 11.2 (#375): `python scripts/transport/check_placement_precision.py` and `python scripts/transport/test_check_placement_precision.py`; [decision and replay](../research/transport-precision-11.2-375.md).

- Shared-vector production adoption (#197): `cargo test --lib gpu::meteorology::advection_production_tests -- --nocapture --test-threads=1`; repeat software/hardware and validation/compaction configurations. [Exact commands and supported envelope](../shared-advection.md); [device and genuine replay auditor](../../scripts/transport/shared_advection_evidence.py). Missing device, source or complete status is a failure. #198 adds the separately verified ordinary upper-boundary action.

- Settling/sticky-stop contract (#203): `python scripts/transport/check_settling_stop_contract.py --matrix docs/research/settling-stop-203-matrix-v2.json --checkout <pristine-pin>` and `python scripts/transport/test_check_settling_stop_contract.py`; [decision](../research/settling-stop-203.md). Contract consistency only, never settling or transport parity.

- Direct and flagged top-boundary originals (#180, #213): `python scripts/transport/top_boundary_fixture.py` and `python scripts/transport/test_top_boundary_fixture.py`; stop contract: `python scripts/transport/check_settling_stop_contract.py --checkout <pristine-flexpart>`; fresh run: `python scripts/gate_oracle.py originals`. [Scope of #180](../research/transport-top-180.md), [scope of #213](../research/flagged-top-213.md). Original evidence, not GPU parity.


- Stage-local regional X scaling (#286): `cargo test --lib deterministic_forward -- --nocapture --test-threads=1` covers same-lane stage latitudes, injected predictor-state faults, the fixed default and admission. The opt-in hardware gate `cargo test --features era5-petterssen-replay --lib test_m1_frozen_petterssen_x_displacement -- --nocapture --test-threads=1` with `FLEXPART_286_REPORT` set compares all eight frozen #284 increments.

- Real ERA5/ETEX forward production replay (#270): the opt-in hardware tests need the M1 inputs of the data root and check original-routine U/V/W, shared AGL heights, current and predicted queries, particle states and ledger publication; [commands and results](../research/m1-rebaseline-11.2-325.md).

- Transport wind sampling (#471): `cargo test --lib shared_wind -- --nocapture --test-threads=1` requires the bits of the scalar #171 route at 4, 13 and 138 levels, rejection of a failed source outside every stencil, and equal scratch at 13 and 138 levels.
- Cell index order (#618): `cargo test --lib cell_index_order -- --nocapture --test-threads=1` compares both orders on an adapter, for the kernels and for complete stage B runs. `cargo test --lib sampling_order`, `cargo test --lib cohort_plan` and `cargo test --test cell_index_order_admission` check admission, the qualified runs and the plan without one. With ecCodes and without an adapter `cargo test --release --features eccodes --bin m1-scale-run order_follows` checks which order each canonical workload gets. The [complete stage B data](../benchmarks/cell-index-order-618.md) need two ignored tests.
- Transport failure ends the run (#510): `cargo test --lib transport_status -- --test-threads=1` covers sampling and corrector failures with two later steps in one submission, both drivers, and a rejected clear or exchange of the status.
- Reused transport buffers (#548): `cargo test --lib transport_scratch -- --test-threads=1` compares reused, poisoned and new buffers over two brackets, three releases and two capacities, and covers several steps in one submission, a stale predictor state and a missing pass.
- Cell fractions below one (#538): `cargo test --lib cell_fraction -- --test-threads=1` runs both position kernels on displacements around every cell edge, compares them with the former arithmetic and with binary64, and samples again after such a crossing. `python scripts/scale/m1_scale_edge_stress.py` runs ten predeclared seeds with 1,000,000 particles.
- Qualification of prepared winds once per bracket (#476): `cargo test --lib qualif -- --test-threads=1` covers failed, missing, incomplete and stale verdicts, lent buffers, and the forward driver over two brackets. [Report](../benchmarks/wind-qualification-476-v1.md).
- M1 regression of a changed implementation (#471): `python scripts/corpus/m1_regression.py <accepted #446 run> <new directory>` on the registered hardware; controls: `python scripts/corpus/test_m1_regression.py`. It replaces no registered run.
- Canonical production adoption: `cargo test --lib gpu::meteorology::advection_production_tests`; repeat with validation and compaction environments, retaining [real-driver evidence](../resident-advection.md). Legacy diagnostic timeloop checks do not replace it. After the real-driver target, run
  `python scripts/test_check_resident_advection_evidence.py` to reject incomplete status,
  stale/missing evidence, nonfinite samples and loss of mixed-lane atomicity coverage.

- `integration` target, process crashes: a new GPU test there takes a guard from [gpu_lock](../../tests/integration/gpu_lock.rs) before it creates a context; [cause and evidence](../integration-crash-307.md) (#307).
- Any target under `tests/`: open a context through [gpu_context](../../tests/support/gpu_context.rs), which keeps one NVIDIA device alive; [check](../../scripts/test_gpu_test_contexts.py), [cause and thread counts](../nvidia-context-lifecycle.md#test-targets-under-tests-307) (#307).
- Library tests on NVIDIA Vulkan: `cargo test --lib -- --test-threads=1`; test builds keep the first device alive because of a [driver defect](../nvidia-context-lifecycle.md) (#347).
- Several GPU tests on llvmpipe with the Ubuntu 22.04 Vulkan loader: one test thread, as CI sets it; [loader race](../linux-llvmpipe-crash-307.md) (#307).
- Focused analytical device check: `cargo test --test integration software_advection::test_sw_wgpu_advection_001_constant_wind_displacement -- --exact`; explicitly select the software adapter as in [CI](../../.github/workflows/software-wgpu.yml).
- Focused paired corpus: `python scripts/agent_validation.py --check comparison --case ADV-ANA-001` (retained 11.2 original of `ADV-ANA-001-FP112`).
- Evidence: analytical displacement/device marker; paired runner inputs, raw oracle/candidate outputs and manifest. Corpus scientific verdict remains diagnostic.
- Broader: software workflow and owning production/oracle gate.

## PBL-turbulence

- Shared options identity/default/profile contract: `cargo test --test pbl_options_contract`; [public-path regressions](../../tests/pbl_options_contract.rs) freeze all eight default bits, exercise CPU/driver consumers and require real WGSL results through all three aliases. Set `FLEXPART_GPU_SOFTWARE=1` for required software execution; absence is a failure.
- CPU preparation remains separate: `cargo test --lib io::pbl_params::tests`. Candidate mapping: `cargo test --lib validation::candidate_physics::tests`. GPU diagnostics: `cargo test --lib gpu::pbl::tests -- --test-threads=1`; pair with the required-adapter options regression and [software workflow](../../.github/workflows/software-wgpu.yml). Forward/backward preservation uses the [simulation entry](#simulation).
- Typed separated handoff/prefix: `cargo test --lib gpu::hanna::tests::test_hanna_langevin_capacity_output_serves_active_prefix -- --exact --nocapture --test-threads=1`; [stage tests](../../src/gpu/hanna.rs) compare typed/raw WGSL output at capacity=8, active=1/3/8, substeps=0/4 and retain inactive-tail sentinels/counters.
- Typed/raw fail-closed bounds: `cargo test --lib gpu::hanna::tests::test_hanna_langevin_undersized_prefix_fails_before_submission -- --exact --nocapture --test-threads=1`; logical then physical undersizing precede timestep validation and binding. Run both Hanna and [Langevin module tests](../../src/gpu/langevin.rs) and the existing software-WGSL compaction x validation matrix.
- Vertical substep against original 11.2 routines (#500): `cargo test --test turbulence_substep_500 -- --nocapture` (production and separated kernels, all profiles that the original used, negative control with the former exponents of #648; device required) and `python scripts/turbulence/test_substep_attribution.py` (stored evidence); original profiles for small u* (#746): `python scripts/turbulence/test_ustar_floor.py` (stored evidence, no device); [report](../research/turbulence-substep-500.md). [Test](../../tests/turbulence_substep_500.rs).
- Vertical boundaries against original 11.2 routines (#62): `cargo test --test turbulence_boundaries_62 -- --nocapture` (unchanged production kernels, and the fused one with registered random numbers and a reflection counter; device required) and `python scripts/turbulence/test_vertical_boundaries.py` (stored evidence); [report](../research/pbl-vertical-boundaries-62.md). [Test](../../tests/turbulence_boundaries_62.rs).
- Release of the reflection sign and its way across time steps (#640), and the heights at the ground and at the mixing height (#641): `cargo test --lib turbulence_sign_tests -- --test-threads=1` ([production forward driver](../../src/gpu/meteorology/turbulence_sign_tests.rs), device required).
- Model top after the turbulence (#644): `cargo test --lib turbulence_top_tests -- --nocapture --test-threads=1` ([pass against the original rows, forward and backward driver](../../src/gpu/meteorology/turbulence_top_tests.rs), device required).
- Original initial turbulent velocity and its metrics (#650): `python scripts/turbulence/test_release_ensemble.py` (stored 11.2 evidence, no device); [report](../research/release-initialization-650.md).
- Common turbulent release state (#635): `cargo test --test turbulence_release_state_635 -- --nocapture` (device readback before the first turbulence dispatch, device required) and `python scripts/turbulence/test_release_state.py` (stored evidence); [report](../research/common-release-state-635.md). [Test](../../tests/turbulence_release_state_635.rs).
- PBL grids of canonical analyses, derived once for each and then interpolated (#113 P4, P5; #667): `cargo test --lib pbl_surface_tests -- --nocapture --test-threads=1` ([both production drivers, the native weather stream, the order and the refusals](../../src/gpu/meteorology/pbl_surface_tests.rs), device required); [contract](../canonical-timeloop-meteorology.md#surface-input-of-the-pbl-diagnosis-113).
- Diagnostic timestep route (#630): `cargo test --test turbulence_timestep_630 -- --nocapture` (local steps against the original `advance`, time ledger and random addresses, device required) and `python scripts/turbulence/test_timestep_route.py` (stored evidence); [report](../research/timestep-route-630.md). [Test](../../tests/turbulence_timestep_630.rs).
- Original zero stress pairs (#649): `python scripts/turbulence/test_zero_stress.py` (stored 11.2 evidence and device rule, no device), `cargo test --lib zero_stress_fill_tests -- --nocapture --test-threads=1` ([fill, both drivers and resources](../../src/gpu/meteorology/zero_stress_fill_tests.rs), device required); [contract](../research/zero-surface-stress-649.md).
- PBL values at the particles (#113 P6): `python scripts/turbulence/test_particle_pbl.py` (stored 11.2 evidence and device rule, no device), `cargo test --lib gpu::pbl_sample::tests -- --nocapture --test-threads=1` ([sampler against the original and its refusals](../../src/gpu/pbl_sample_tests.rs), device required).
- Original PBL derivation, convective closure and `CBLFLAG` semantics (#63): `python scripts/turbulence/test_convective_pbl.py` (stored 11.2 evidence, no device); [crosswalk](../research/convective-pbl-63.md). Device derivation against it (#667): `python scripts/turbulence/test_calcpar_device.py` (rule, no device), `cargo test --lib calcpar_oracle_tests -- --nocapture --test-threads=1` ([10 columns and the failure](../../src/gpu/meteorology/calcpar_oracle_tests.rs), device required). Real ERA5 columns (#667): `python scripts/turbulence/test_calcpar_real.py` (rule and originals, no device) and, with ecCodes and the prepared stage B with fluxes, the ignored [census and comparison](../../src/gpu/meteorology/calcpar_real_tests.rs).
- Original transport above the boundary layer and the state across it (#643): `python scripts/turbulence/test_above_pbl.py` (stored 11.2 evidence, no device); [report](../research/above-pbl-references-643.md).
- Original conversion of the turbulent horizontal displacement (#743): `python scripts/turbulence/test_turbulent_x.py` (stored 11.2 evidence, no device); [report](../research/turbulent-x-scaling-743.md).
- Original tropopause height (#651): `python scripts/meteorology/test_tropopause.py` (stored 11.2 evidence, no device); device producer: `cargo test --lib gpu::tropopause::tests -- --nocapture --test-threads=1` and `cargo test --test tropopause_651 -- --nocapture --test-threads=1` on a required adapter (isolated preparation, and the weather stream with cache, plan and missing columns); [contract](../research/tropopause-height-651.md).
- Original air density and gradient (#625): `python scripts/turbulence/test_density_gradient.py` (stored 11.2 evidence); device producer and resident samples: `cargo test --test density_gradient_625 -- --nocapture --test-threads=1` on a required adapter; adoption: `cargo test --lib density_adoption_tests -- --test-threads=1` and `cargo test --test weather_stream`; sampler of the bracketing heights (#647): `cargo test --lib shared_density_sample -- --nocapture --test-threads=1` requires the bits of the scalar route at 4, 13 and 138 heights; [contract](../research/air-density-gradient-625.md).
- Active PBL selection and historical bindings (#684): `python scripts/corpus/test_pbl_history.py` and `cargo test --test integration corpus_run_lists_only_current_pbl_cases`. [Replay and hashes](../corpus-pbl-retirement.md).
- Evidence for single fields of the #52 gate (#673): `python scripts/corpus/test_field_evidence.py` and, for the initial turbulent velocities (#744), `test_release_distribution.py` (offline); [requirements and state](../input-field-evidence.md).
- Resolved inputs of the original (#151): `python scripts/corpus/test_original_resolved_inputs.py` (offline); [report](../research/pbl-input-equivalence-151.md#resolved-inputs-of-the-original).
- Inputs of the revised PBL cases (#151): `python scripts/corpus/test_pbl_case_inputs.py` (stored 11.2 evidence, #52 gate) and `cargo test --test corpus_pbl_inputs_151 -- --nocapture` (device required); [report](../research/pbl-input-equivalence-151.md). [Test](../../tests/corpus_pbl_inputs_151.rs).
- Fast equation diagnostics: `cargo test --lib physics::hanna::tests` (CPU analytical level).
- Production integration: `cargo test --test integration physics_validation`. No paired 11.2 comparison is admitted for the stochastic PBL cases ([owners](../open-findings.json)).
- Evidence: issue-owned stable/neutral/unstable Hanna and ensemble metrics, seeds, device provenance and pinned oracle when required; one trajectory or CPU/GPU agreement is insufficient.
- Broader: relevant three PBL corpus cases and [corpus gate policy](../corpus-matrix.md), not an inferred parity verdict.

## Convection

- Focused diagnostic: `cargo test --test convection_chain`.
- Evidence level: analytical matrix/mass checks and CPU/GPU mixing diagnostic. No full pinned convection parity gate is wired by this test.
- Final: normal Rust checks; the owning integration/oracle issue must supply production evidence before such a claim.

## Wet-deposition

- Fast analytical mass evolution: `cargo test --test integration deposition_decay::deposition_mass_evolution_cpu_matches_analytical_exponential_decay -- --exact`.
- Device diagnostic: `cargo test --lib gpu::wet_deposition::tests`. No paired 11.2 comparison is admitted for WET-008 yet ([owner](../open-findings.json)).
- Evidence: species/scavenging/precipitation identities, GPU execution, retained paired budgets and inert calibration dependency. [Corpus thresholds](../../fixtures/corpus/thresholds.json) are diagnostic.
- Broader: owning deposition production gate; canonical rate/consumer changes additionally use the meteorology row.
- #114 boundary: `cargo test --test deposition_meteorology_inventory` (inventory/binding lock, offline), then `cargo test --lib deposition_production_tests -- --nocapture --test-threads=1` on hardware and with `FLEXPART_GPU_SOFTWARE=1`; reports in `target/ci-gate/deposition-meteorology/report-<adapter_class>.json`. Software CI step "Prove canonical deposition consumer boundary (#114)" runs both in the production, separated-validation and compaction driver modes. Production-path boundary and atomicity evidence only; no migrated field or deposition parity. Windows WARP works too ([#348](../warp-crash-348.md)).

## Dry-deposition-settling

- Fast resistance diagnostics: `cargo test --lib physics::deposition::tests`.
- Device diagnostic: `cargo test --lib gpu::deposition::tests`. No paired 11.2 comparison is admitted for DRY-007 yet ([owner](../open-findings.json)).
- Settling gate: set `FLEXPART_GPU_REQUIRE_SETTLING=1` and run `cargo test --test settling_gpu`; fixture audit: `python scripts/settling_oracle.py` and `python scripts/test_settling_oracle.py`.
- Evidence: deposition needs mapped species/velocity, actual GPU mass removal and paired budgets. #35 settling needs all 32 canonical rows, pinned raw-output/input/driver identities, downward velocities, unchanged device particle masses and actual WGSL adapter evidence; constant dry velocity does not prove settling physics.
- Broader: owning deposition gate and required software-WGSL CI. The standalone #35 gate does not prove #37 timeloop composition, ground handling or deposition resistance.

## Decay-mass-ledger

- Resident production ledger: `cargo test --lib test_forward_mass_ledger_production -- --nocapture --test-threads=1`. Requires WGSL execution. The test replays injection and horizontal exit and records two-species closure and transition faults in `target/ci-gate/forward-mass-ledger/report.json`. The same filter runs the accuracy cases with 100,000 particles (`scale-*.json`) and the booking, bias, lost-particle and long-run tests of #509; `FLEXPART_GPU_LEDGER_PARTICLES=1000000` selects 1,000,000 on a hardware adapter.
- Terminal failures of a forward run (#511): `cargo test --lib terminal_failure_tests -- --nocapture --test-threads=1`, and `cargo test --lib pass_completion_tests -- --nocapture --test-threads=1` for passes or a mass audit that did not run (#530). Both require WGSL execution. The memory test measures device allocations and needs an adapter with 1 GB.
- Stable ledger record audit: `cargo test --test mass_ledger`. Check the pinned source anchors with `python scripts/check_mass_ledger_reference.py --checkout <pristine-flexpart>`. [Scope and remaining production handoffs](../mass-ledger.md).
- Fast conservation diagnostic: `cargo test --lib physics::species::tests::decay_mass_step_conserves_mass -- --exact`.
- Device diagnostic: `cargo test --lib gpu::decay::tests`; integration: `cargo test --test integration mass_conservation` and `cargo test --test integration scientific_invariants`.
- Evidence: per-species decay and released/remaining/removed mass under issue-owned tolerances; adapter execution and full driver budgets for production claims.
- Broader: owning species/decay or production budget gate; no independent full-decay pinned parity gate is implied here.

## Gridding-output

- Focused analytical device check: `cargo test --lib gpu::gridding::tests::gpu_concentration_gridding_simple_particle_pattern_matches_expected_cells -- --exact`.
- Integration: `cargo test --test integration scientific_invariants::concentration_gridding_gpu_matches_cpu_reference_with_outheights -- --exact`.
- Evidence: actual GPU accumulation, cell volume/output-height identity, mass and averaging semantics; CPU comparison is diagnostic.
- Broader: owning output/corpus case and [technical gate](../ci-gates.md); NetCDF changes need the feature-enabled writer checks defined by their issue.
- Produced-output contract (#40): `cargo test --test scientific_output` and `cargo test --lib output::` check units, cell geometry reconstruction, window and sampling bounds, wet/dry separation, ledger reconciliation and the fail-closed envelope. `python -I scripts/output/one_cell_fixtures.py verify` re-derives the analytic fixtures; `python scripts/check_scientific_output_reference.py --checkout <pristine-flexpart>` resolves the source anchors against the pin. Analytical contract evidence only; it is neither GPU execution nor parity evidence.
- Cohort accumulation contract (#170): `cargo test --test output_accumulation` and `cargo test --lib output::accumulation` check the additivity classification, the cohort-boundary invariant for monolithic, equal, uneven, per-particle and reversed partitions, species and wet/dry lane independence, window invariance, small and bound-filling contributions, explicit overflow, the supported 10M/50M/100M envelopes and the dataset metadata. `cargo test --test output_accumulation_hardening` covers the #484 boundaries: transactional merge, conservative bound and scale, refused accuracy and declared contribution limits. Analytical contract evidence only; #41 owns the production accumulation path.

## Validation-provenance


Choose the artifact contract being changed.

- Reference selection (#317): `python scripts/test_oracle_reference.py` (retired selections and variables, wrong version/commit, missing pin and stale run-reference controls; identity only).
- Fresh originals (#327): `python scripts/gate_oracle.py environment`, `originals`, `vertical` and `corpus` run in `scripts/ci-gate.sh`; controls: `python scripts/test_gate_oracle.py`. Images and build: `python scripts/test_oracle_ci_images.py`, `python scripts/test_oracle_build_cache.py`.
- Toolchain environment (#358): `python scripts/test_oracle_environment.py` (offline: receipts plus cross-environment, relabel, library, definitions, object and recipe controls). With Docker and the locked image: `python scripts/oracle_environment.py qualify`. Original build and execution identity only.
- flex_extract 7.1.2 producer (#359): `python scripts/test_flex_extract_environment.py` (offline: receipts, route derivation, and image, library, script, output, missing-stage and relabel controls). Fresh execution needs Docker, both locked producer images and the data root: [commands](../reference-environment.md#flex_extract-712-producer). Producer evidence only; no FLEXPART reader.
- Original stochastic identity (#323): `python scripts/test_oracle_seedable_release.py` and the [35-invocation qualification experiment](../oracle-stochastic-identity-11.2.md#reproduction-and-handoff). Original execution identity only.
- Native particle masses (#564): `python scripts/corpus/test_native_mass_closure.py` (offline: retained transcripts, receipts and MASS on/off comparison) and `NativeMassClosureTest` in `scripts/evaluate/test_invariants.py` (synthetic controls). New runs with Docker: [commands](../../fixtures/corpus/proofs/native-mass-closure-564-v1/README.md#repeat).
- Oracle ensembles (#57): `python scripts/corpus/test_oracle_ensemble.py` (offline: request, receipt, index and artifact controls on synthetic runs, plus the committed receipts of the real runs). With Docker and the data root: [commands](../oracle-ensembles.md#commands). Original execution identity only, no statistic.
- Candidate ensembles (#56): `python scripts/corpus/test_candidate_ensemble.py` (offline: request, receipt, index, substitution and repetition controls on synthetic runs, plus the committed receipts of the real runs) and `cargo test --bin corpus-run` (realization selection, successor identity, exact raw heights). With an adapter: [commands](../candidate-ensembles.md#commands). Execution identity only, no statistic.
- Reference inventory, open findings and qualification: `python scripts/reference_inventory.py` and `python scripts/test_reference_inventory.py`. After an intended fixture change run it with `--write` and review the changed family hash.
- Routine originals (MET-A, MET-B, MET-C, settling, GRIB2 matrix): `python scripts/check_original_fixtures.py` derives goldens and reports again from the raw outputs, offline; controls: `python scripts/test_check_original_fixtures.py`. `cargo test --test grib2_cp_units --test precipitation_member_mapping` locks the precipitation decisions. Original-routine evidence only, not GPU parity.
- Historical original corpus migration (#324, [v1 checkout](../corpus-pbl-retirement.md)): `python scripts/check_corpus_reference_11_2.py` (shared original inputs/outputs and receipt coverage) and `python scripts/test_check_corpus_reference_11_2.py` (offline negative controls). #335 adds `python scripts/check_corpus_stochastic_11_2.py` and `python scripts/test_check_corpus_stochastic_11_2.py` for the shared native outputs, exact case/seed admission and negative controls. The #364 restart decision: `python scripts/check_corpus_restart_admission_11_2.py` (offline; `--checkout` compares the quoted lines with the pinned source) and `python scripts/test_check_corpus_restart_admission_11_2.py`.
- Native ETEX release mass (#392): `python scripts/etex/test_release_mass.py` (offline: committed proof, thousandfold-mass controls, rejected historical output) and `python scripts/etex/test_oracle_comparison.py` (NumPy).
- ETEX seed qualification (#362, #444): `python scripts/etex/test_seed_qualification.py` (offline: committed original-only campaigns, version 1 rejected, version 2 admitted, wrong reference, identity, options, native output and call surface).
- ETEX original reference (#363): `python scripts/etex/original_reference.py verify` (offline; `--shared-root` also checks the complete native output) and `python scripts/etex/test_original_reference.py` (wrong revision, admission, instrument version, identity, mass, weather, native output and metadata). Original-only evidence.
- FLEXPART 11.2 M1 reference (#320): `python -m unittest discover -s scripts/corpus -p test_m1_reference_11_2.py` (handoff admission, support re-derivation from the 11.2 trace, preflight semantics and the wrong-reference, missing member/level/stencil and mixed-artifact controls). `python scripts/corpus/m1_reference_11_2.py verify --data-root "$FLEXPART_DATA_ROOT"` also rehashes the data-root outputs.
- ERA5 trajectory registration (#292): `python scripts/corpus/test_m1_registration.py` derives every limit again from the committed fields and runs the negative controls for the exit pad, bound sources, execution identity and acceptance (#445). The [archived publication shader check](../research/m1-trajectory-registration-292.md#reproduce) requires its pinned Git object locally.
- Registered M1 execution (#446): `python scripts/corpus/test_m1_registered_score.py` (synthetic evidence: joins, units, budgets, tube, ceiling, fate, mass, projection, repeats) and `python scripts/corpus/test_m1_registered_run.py` (permit, identity, stale receipts, timeouts). Hardware controls without a registered case: `cargo test --locked --features era5-petterssen-replay --lib test_m1_registered -- --test-threads=1`. The original route: `m1_registered_run.py stage --qualification` and `qualify` reproduce the #320 trace. `python scripts/corpus/m1_registered_run.py verify` scores the committed evidence of the five cases again.
- M1 acceptance (#263): `python scripts/corpus/m1_acceptance.py verify` (offline replay of the decision; `--history` also needs the full Git history) and `python scripts/corpus/test_m1_acceptance.py` (a changed or missing piece of evidence per gate). No new execution or score.
- M1 11.2 rebaseline (#325): `python -m unittest discover -s scripts/corpus -p test_rebaseline_m1_11_2.py` (libtest pass counting, harness-lock identity against #320, same-point and X exceedance/foreign-original/software-adapter controls, tampered-fixture rejection, rescored later reruns #422 and #424) and `python scripts/corpus/rebaseline_m1_11_2.py verify`. Hardware refresh: `stage`, `execute` (real adapter, clean checkout) and `compare` with `FLEXPART_DATA_ROOT`.
- W slope attribution (#313): `python docs/w-slope-attribution-313/test_attribute.py` (needs `numpy`; [decoder CI](../../.github/workflows/era5-etex-decoder.yml) runs it).
- Focused wrapper: `python scripts/test_agent_validation.py`; retained 11.2 original and paired binding (#379): `python scripts/corpus/test_retained_original.py`.
- Corpus launcher: `bash scripts/test_run_corpus_shell.sh`; [one `corpus-run` process per case](../corpus-run-context-409.md#supported-process-layout) (#409).
- Input equivalence: `python scripts/corpus/test_audit_corpus_inputs.py`.
- Shared provenance: `python scripts/provenance/test_run_provenance.py`.
- Evaluation report and deterministic invariants (#54): `python scripts/evaluate/test_evaluate.py` and `python scripts/evaluate/test_invariants.py` (positive, adversarial, contract-mutation and CLI exit-code cases).
- Distributional metric contract (#55): `python scripts/evaluate/test_distributional.py` (analytical particle/grid/paired cases, adversarial states, contract mutation, CLI and aggregation handoff), with `python scripts/evaluate/test_metrics.py` for the shared formulas.
- Ensemble statistics (#58): `python scripts/evaluate/test_ensemble_statistics.py` (analytical samples, published t values, small, constant and incomplete ensembles, invariant failures, refused pairing and #52 reports). Statistics only, no verdict.
- Scientific verdict (#59): `python scripts/evaluate/test_scientific_verdict.py` (synthetic rules with positions of the interval that can be checked by hand, every verdict state, changed summaries, rewritten and late rules).
- Canonical case validation: `cargo test --lib validation::case::` (all eight private responsibility modules).
- Focused case checks: choose the owner below; use [shared fixtures/schema helper](../../src/validation/case/test_support.rs) only when needed to interpret a test.

| Case responsibility | Focused check |
| --- | --- |
| Root domain/integration, units, physics consistency | `cargo test --lib validation::case::manifest::tests` |
| Document/schema parsing and serialization | `cargo test --lib validation::case::document::tests` |
| Release geometry, inventory/species, chronology | `cargo test --lib validation::case::release::tests` |
| Meteorology identity and profile | `cargo test --lib validation::case::meteorology::tests` |
| Output timing/direction and grid | `cargo test --lib validation::case::output::tests` |
| Candidate/oracle RNG identity | `cargo test --lib validation::case::stochastic::tests` |
| Oracle COMMAND configuration | `cargo test --lib validation::case::oracle::tests` |
| External reference/artifact handoff | `cargo test --lib validation::case::handoff::tests` |

- Boundary regressions: `cargo test --lib validation::case::output::tests::sampling_interval_exceeding_averaging_window_rejected -- --exact` and `cargo test --lib validation::case::stochastic::tests::direct_serde_deserialization_requires_nullable_oracle_state_fields -- --exact`. These belong to the output and RNG owners even when parsing/serialization is part of the assertion.
- Public facade/compact and pretty serialized-byte regression: `cargo test --test validation_case_contract`; [pre-decomposition snapshot](../../tests/fixtures/validation-case-serialization-v2.txt).
- Consumer check for supported cases: `python scripts/agent_validation.py --check comparison --case ADV-ANA-001`; other cases use their existing documented entry.
- Evidence: fail-closed missing/stale input/output and hash checks, actual subprocess statuses, manifest and comparison report. `PASS` describes execution; `DIAGNOSTIC_NO_PARITY_VERDICT` remains the current corpus verdict.
- Broader: `bash scripts/ci-gate.sh --particles 1000 --require-flex-extract-oracle` when changing its consumed contracts; full corpus/ETEX only when required by the owning issue. [Existing policy](../agent-validation.md) governs prerequisites/cache reuse.

## Navigation-only changes

- `python scripts/check_agent_navigation.py` audits inline/reference links, real heading anchors, command targets and named exact-test selectors without executing those commands.
- `python scripts/test_check_agent_navigation.py` covers broken links/references/anchors, missing command targets and renamed exact-test selectors.
- Review root-rule preservation, skill frontmatter and the complete diff; run `git diff --check`.
- No scientific computation changes: Cargo/oracle checks do not prove navigation quality. Checker/workflow changes require these executable checks and [navigation CI](../../.github/workflows/agent-navigation.yml).
