# Production turbulent release initialization (#650)

The implementation is based on `775ea6c90ee51cb05bae5b4852ebb7287263b8ff`.
[The device registration](../../fixtures/turbulence/release-ensemble-650-v1/device-registration.json)
was committed before device observation, and [its addendum](../../fixtures/turbulence/release-ensemble-650-v1/device-registration-addendum-1.json)
before the capture of the transport numbers. [Phase 1](release-initialization-650.md) owns
the original evidence from FLEXPART 11.2 at `d511c8cf` in `resolute-eccodes-2.34.1`.

## Call sites and failure handling

The forward timestep resolves the release epoch from the current synchronization
boundary. Canonical allocation timestamps name the nominal release eligibility;
`ForwardReleaseSchedule` writes the actual injection epoch into the particle.
The initialization checks this epoch on the device. At a weather transition, the
stream switches to the bracket whose lower analysis is the current analysis, as
`getfields_mod.f90` does when the second analysis is reached. The initialization
reads both analyses even at a zero time weight because the unweighted mixing height
maximum includes both. It evaluates Hanna at the newly placed height before the
ordinary transport moves the particle.

The release producer encodes the pass after placement, in the same submission.
Then the existing #757 gate turns the initialized horizontal pair for its first
displacement. The shader updates the range of new slots and the parallel release
payload. The payload is available through the existing, ledger-checked validation
download. The kernel raises the existing sticky fatal word on invalid input. Its
execution is demonstrated separately by the pre-transport output and displacement
tests. The 80-byte uniform and its upload are covered by the existing turbulence
allowance. Deterministic runs allocate no new release pipeline, bind group or uniform.

Production releases without canonical PBL analyses or logical IDs are refused, as
are releases above the mixing height and backward receptor initialization. No adaptive
first-step proposal was added.

A release at the last boundary of a run is placed and booked, and stays without a turbulent
start velocity (`turb_*` 0, sign 1). The original does the same: it releases
(`timemanager_mod.f90:353`), leaves the loop (418) and would call `init_particle` only later
(477). The last member of every uniform window that ends with the run is such a release.
Nothing transports it later: the driver refuses further steps, and no run starts from the
particles of another. A future restart must initialize a particle whose release time
`time_mem` is the current time, as line 476 does.

**A release above the mixing height ends the run until #643.** This affects the standard
workload of #625, which releases from 10 to 500 m above ground: it ran before #650 and now
ends at step 0. The file is unchanged. [A workload that runs](../../fixtures/scale/standard-stage-b-650-v1/workload.json)
releases at 10 m ([commands](../standard-runs.md#commands)). The error names the release
step and #643. It cannot tell this from another refusal of the same step, because the run
status has one word for all of them. An exact cause needs an own value of that word in the
shaders, which fits into #643.

## Qualification matrix

| Check | Command or retained artifact | Progress |
| --- | --- | --- |
| Frozen phase-1 registration and negative controls | `python scripts/turbulence/test_release_ensemble.py` | Nine offline tests passed, one of them checks the stored device results |
| Evaluator: addresses, metadata, retained columns | `python scripts/turbulence/test_release_device_650.py` (numpy) | Seven offline tests passed |
| Numbers that the transport consumes | `cargo test --lib release_turbulence`, stage and driver test | 256 IDs in reversed slots and 304 lanes of a driver run over two weather brackets. A wrong key, a wrong counter and a transport that reads the release block are refused |
| Analyses, time weights, key and block of the release in the driver | The same driver test | 48 releases at three times. Each of these changes makes the test fail: exchanged analyses, exchanged time weights, Philox process of the release positions, transport counter that does not advance |
| Invalid and missing inputs | The same filter | 14 invalid profile values, wrong release time, other identity, two invalid heights, no PBL grids, no logical IDs, backward: each refused, particles unchanged |
| Release at the last boundary | The same filter | Passed: window over the whole run, ledger closed, no further step |
| Device wait of the forward time loops (#459) | `cargo test --test device_wait_timeout -- --ignored --nocapture --test-threads=1` | Passed on the MX150: step and end of the forward loop and the decay end after 59 s. The backward case is refused before its submission |
| Arithmetic, range, release-pair transport, lane and partition identity | `cargo test --lib release_turbulence -- --nocapture --test-threads=1` | MX150 and Lavapipe: 48 within-PBL original rows, nine #635 releases, 32 above-PBL refusals, negative controls, logical slot/partition control, 48 production releases and 256 continued displacements |
| Registered distribution and #739 atoms | Capture and evaluator below | See results below |
| Production driver regression | `cargo test --lib gpu::meteorology::advection_production_tests -- --nocapture --test-threads=1` | MX150 normal mode at `e27d742e`: 144 passed. Independent transport controls use explicit test-only prescribed starts. The 11 focused release checks and the 12 tests of `forward_timeloop` with the #308 verified injection pass in all three modes. |
| Independent software WGSL | Repeat focused qualification on Lavapipe Vulkan | Passed on llvmpipe, Mesa 25.0.7-2+deb13u1 |
| Deterministic base regression | Compare four existing frozen M2 Stage B workloads and dispatch traces against the exact base | All four Stage B workloads at `9e2df633` and the #273 dispatch comparison at `e27d742e` passed on MX150. Since `9e2df633` only refusals, error texts, one condition for turbulent releases and tests changed. |
| Production resource accounting | `cargo test --test cohort_plan_gpu test_cohort_plan_covers_device_memory_of_a_run_with_turbulence -- --nocapture` | MX150: passed for 20,000 and 43,680 particles |
| Native weather smoke | `standard-run simulate`, #625 workload with fixed 10 m AGL release | MX150: complete, 10,000 particles over 6 h. [Evidence](../../fixtures/turbulence/release-ensemble-650-v1/device-results/native-smoke.json) |
| Host verification | `cargo fmt --all -- --check`, `cargo clippy --locked --offline --lib`, navigation and CI coverage audits, #744 offline replay | Passed. Clippy emitted repository warnings. |
| #744, #151 | Case-bound release distribution evidence, three regenerated R2 candidate exports and same-run vertical heights | Pending |

The first displacement assertion initially failed because the fixture prescribed
constant winds on model levels and left different 10 m winds in the input. Setting
both wind surfaces to the declared (3, 4) m/s gave the expected result with the
original displacement tolerance. The arithmetic and distribution rules were unchanged.

The registered capture uses the release WGSL stage with payload observation. The fused
production transport kernel then runs on the same particle buffer, and a test build of it
stores the first three numbers that it consumes in the unused `vel_*` fields. In each cell
it leaves the same state bits as the unchanged kernel. The first captures had no transport:
they calculated these numbers in the release shader, so they could not show what the
transport uses. The capture uses synthetic registered profiles and is distinct from the
canonical driver lifecycle test. It cannot itself populate a #744 record for an R2 case.
The observation covers the fused kernel only, not the separated kernels of the validation mode.

The prescribed-profile test records a GPU-contract comparison of 144 velocity
values against the pinned P rows. The [MX150](../../fixtures/turbulence/release-ensemble-650-v1/device-results/prescribed-mx150.json)
and [Lavapipe](../../fixtures/turbulence/release-ensemble-650-v1/device-results/prescribed-lavapipe.json)
records bind the execution adapters, shader, inputs and oracle. Set
`FLEXPART_GPU_CANDIDATE_REVISION` to the test checkout revision and run
`cargo test --lib test_release_turbulence_prescribed_profile_matches_original -- --nocapture`
to emit the record.

### Registered one-key results

**The transport consumes the registered numbers, and all rules hold.** Each adapter was captured once
after the addendum, with the same key and all 983,040 logical IDs.

| Check | MX150 | Lavapipe |
| --- | --- | --- |
| Registered tests, smallest p (limit 0.001/285) | 285 of 285, 0.0024411 | 285 of 285, 0.0024417 |
| Scaled range, raw support, six endpoint tests | passed | passed |
| Release numbers at `2 * 2^64 + id`: rows, largest gap (bound 1e-5) | 983,040, 2.13e-6 | 983,040, 1.82e-6 |
| Transport numbers at `2 * id`: rows, largest gap | 983,040, 1.96e-6 | 983,040, 1.84e-6 |
| Rows that agree with a wrong key, the next counter or the other block | 0 | 0 |
| State and release numbers against the first raw file | equal bytes | equal bytes |
| Source revision | `f0994c9a` | `e27d742e` |

The two revisions differ in host code of the ledger readback and in two driver tests, not in a shader or in
the capture. The transport numbers also have the same bytes as the probe of the first captures.

- [MX150 result](../../fixtures/turbulence/release-ensemble-650-v1/device-results/addendum-1/mx150.json)
- [Lavapipe result](../../fixtures/turbulence/release-ensemble-650-v1/device-results/addendum-1/lavapipe.json)
- Prescribed profile again, with LF digests: [MX150](../../fixtures/turbulence/release-ensemble-650-v1/device-results/addendum-1/prescribed-mx150.json), [Lavapipe](../../fixtures/turbulence/release-ensemble-650-v1/device-results/addendum-1/prescribed-lavapipe.json)

The raw files, logs and test programs are in `Target/m3-timestep/data/650` and `Target/m3-timestep/logs/650`
below the local data folder.

#### First captures, historical

They stay valid for the release columns. Their first-transport columns are a probe of the
addresses and no observation of the transport. Both captures on source `8942e1f2a00222e5b60cec17c13f06a5affcc2db` used all 983,040 logical IDs.
All 285 tests and the registered scaled range passed on each adapter. Minimum p-values
were 0.0024411440 (MX150) and 0.0024416748 (Lavapipe) against 0.001/285. All six
signed atom tests passed per adapter at 0.001/12. The raw support was exactly [-3, 3].
The endpoint counts were the same on both adapters, with (negative, positive)
counts (1333, 1363), (1325, 1249) and (1347, 1313) in u, v and w respectively.

- [MX150 result](../../fixtures/turbulence/release-ensemble-650-v1/device-results/mx150.json)
- [Lavapipe result](../../fixtures/turbulence/release-ensemble-650-v1/device-results/lavapipe.json)

The reports retain all metrics, counts, bounds, executable and shader identities,
and raw capture hashes. The corresponding 35,389,440-byte raw files are
`target/release-650-mx150.raw` and `target/release-650-lavapipe.raw` in the
implementation worktree, beside the capture logs. The recorded reference negative
controls remain part of the unmodified phase-1 calibration. Declaration of the key
preceded both observations. No additional key or statistical retry was used.
The first reports hashed a CRLF working copy of the device registration
(`d609ba30ebb20ba230061c1e615fc1a8aeaca53e6aae4261d60f9130cd3fe4bf`).
Re-evaluating the retained raw captures against the LF bytes committed before the
capture changed only the device registration digest in each report. The raw
captures, metrics, and verdicts are identical.

The shader digests in these first files, and in `prescribed-mx150.json` and
`prescribed-lavapipe.json`, belong to sources with CRLF line ends. The same sources with LF:

| Digest | CRLF, as stored | LF |
| --- | --- | --- |
| Production release shader | `624639be…` | `647b5ce4…` |
| First capture shader | `28fde909…` | `d65d64eb…` |

New records hash LF text, so they do not depend on the checkout.

### Deterministic evidence

The four frozen Stage B workloads (point, spread, spread-batches, and
spread-device-budget) on dataset `m1-scale-b` completed on MX150 Vulkan driver 582.42.
Base and candidate have identical particle and ledger files, production plans,
cohort and batch execution, transport order, particle-step counts, and sampled
device allocation and reservation peaks.
[Comparison and receipt hashes](../../fixtures/turbulence/release-ensemble-650-v1/device-results/deterministic-stage-b.json).
No Europe campaign was run.

Build `m1-scale-run` with `cargo build --offline --locked --release --features eccodes --bin m1-scale-run`
in both worktrees using the pinned [Windows ecCodes package](../windows-eccodes.md).
From the checkout root and under the hardware lock, run:

```text
<runner> simulate fixtures/scale/deterministic-stage-b-<workload>-v1.json <prepared-b>/dataset.json <new-output-directory>
```

The local dataset was `FLEXPART_DATA_ROOT/Target/issue-579/windows-acceptance-cde1a048/prepared-b`.
The [#273 dispatch receipt](../../fixtures/turbulence/release-ensemble-650-v1/device-results/deterministic-dispatch.json) also records identical trace, query and particle words, failure variant and ledger against the exact base. Run `cargo test --lib test_deterministic_forward_device_dispatch_and_repeatability -- --nocapture` in both checkouts.

The original receipts and logs are under `target/release-650-stage-b`. The output
timings describe these deterministic runs and do not measure release initialization overhead.

### Reproduction

Build before acquiring the hardware lock. The test binary path is printed by Cargo.
Use the normal shared-lock procedure in [the hardware campaign guide](../benchmarks.md#hardware-campaign-coordination).
For MX150 select `WGPU_BACKEND=vulkan`, `FLEXPART_GPU_SOFTWARE=0` and
`WGPU_FORCE_FALLBACK_ADAPTER=0`. Run the focused controls without
`RELEASE_650_CAPTURE`. To reproduce the registered capture, set that variable to
a new file and run the partition control once. Retain the raw data and log. The evaluator
needs the first raw file of the same adapter; the addendum has its hash. The first results
belong to the evaluator at `be86d8b5`.

```text
cargo test --locked --lib --no-run
<test-binary> release_turbulence --nocapture --test-threads=1
<test-binary> test_release_turbulence_slot_and_partition_keep_logical_state --nocapture --test-threads=1
python scripts/turbulence/evaluate_release_device_650.py --raw <raw> --retained-raw <first-raw> --capture-log <log> --executable <test-binary> --revision <source-revision> --adapter mx150 --output <new-json>
python scripts/check_ci_test_coverage.py --local-commands
```

For the independent software capture use the same commands with
`FLEXPART_GPU_SOFTWARE=1`, the Lavapipe ICD (`VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/lvp_icd.json`), a separate
raw file and `--adapter lavapipe`. The captures used Debian 13 with `mesa-vulkan-drivers` 25.0.7-2+deb13u1 (LLVM 19.1.7)
in a container. Another Mesa version may give other bits, and then the comparison with the first raw file fails. Record the result even if the registered gate fails.

### Outstanding production and input evidence

The initial driver run recorded 49 failures where independent fixtures entered
the stricter release admission. The rerun kept those assertions and supplied
their existing initial states through explicit test-only admission. The #308
integration now derives canonical PBL inputs. Its last release is at the end of the run, as before.
The release time, mass, per-ID coordinates and fresh/persisted byte comparisons retain their assertions.

Repeat the full hosted software matrices and audits before merge. In the ignored
#459 timeout test the forward cases run again. The backward case cannot reach its
device wait, because the start is refused. It now checks this refusal and fails when
#113 admits the start, so that its wait check comes back. Until then the device-wait
limit of the backward loop has no test. No backward or multi-cohort operational claim is made.

To reproduce the native smoke, use [this workload](../../fixtures/scale/standard-stage-b-650-v1/workload.json).
It has the content of `workload` in `device-results/native-smoke.json`. Build the runner with
`cargo build --offline --locked --release --features eccodes --bin standard-run`.
Under the MX150 lock set each of `FLEXPART_GPU_PROFILE`, `FLEXPART_GPU_PBL_CPU`,
`FLEXPART_GPU_VALIDATION`, `FLEXPART_GPU_COMPACTION` and `FLEXPART_GPU_SOFTWARE` to 0.
Run `standard-run simulate <workload> <FLEXPART_DATA_ROOT>/Prepared/ERA5/m1-scale-b-pbl-fluxes/dataset.json <new-output-directory>`.
The retained run is under `target/release-650-native-smoke-admitted`. It demonstrates
admission and lifecycle on real input. The run was repeated at `e27d742e` with the same ledger and particle bytes.
The workload of #625 on the same dataset ends at step 0 with the error that names the release.

For #151, regenerate the stable, neutral and unstable R2 candidate exports through
`corpus-run --canonical-weather` at the new candidate revision. First obtain each
adapter and case's actual trajectory maximum, then derive the exact top, midpoint and
any other required heights with the existing #52 selector. Export those samples using
the same configuration and verify the resulting trajectory and heights agree with the
discovery run. Use the original v3 observations where they cover the selected heights
and extend them through the #151 observer if necessary. The old stable top and midpoint
are historical values and should not be inserted into a new export. Associate any #744
distribution record with actual case release data, provenance, the registered metrics
and a passing bound original record. The existing seed-0 PBL exports alone do not
supply that ensemble. No full R2 ensemble was launched.
