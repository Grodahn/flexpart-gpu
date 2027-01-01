# Production turbulent release initialization (#650)

The implementation is based on `775ea6c90ee51cb05bae5b4852ebb7287263b8ff`.
[The device registration](../../fixtures/turbulence/release-ensemble-650-v1/device-registration.json)
was committed before device observation. [Phase 1](release-initialization-650.md) owns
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
are releases above the mixing height and backward receptor initialization. The final
ledger-only boundary has no transport interval. The original exits there before
calling `init_particle` (`timemanager_mod.f90:418,477`), so a pending turbulent batch
at that boundary is refused. No adaptive first-step proposal was added.

## Qualification matrix

| Check | Command or retained artifact | Progress |
| --- | --- | --- |
| Frozen phase-1 registration and negative controls | `python scripts/turbulence/test_release_ensemble.py` | Eight offline tests passed |
| Arithmetic, range, release-pair transport, lane and partition identity | `cargo test --lib release_turbulence -- --nocapture --test-threads=1` | MX150: 48 within-PBL original rows, 32 above-PBL refusals, logical slot/partition control, 48 production releases and 256 continued displacements passed |
| Registered distribution and #739 atoms | Capture and evaluator below | See results below |
| Production driver regression | `cargo test --lib gpu::meteorology::advection_production_tests -- --nocapture --test-threads=1` | MX150: 91 passed, 49 failed. Shared legacy-start fixtures need explicit prescribed-state admission or canonical release input |
| Independent software WGSL | Repeat focused qualification on Lavapipe Vulkan | Passed on llvmpipe, Mesa 25.0.7-2+deb13u1 |
| Deterministic base regression | Compare four existing frozen M2 Stage B workloads and dispatch traces against the exact base | Pending |
| #744, #151 | Case-bound release distribution evidence, three regenerated R2 candidate exports and same-run vertical heights | Pending |

The first displacement assertion initially failed because the fixture prescribed
constant winds on model levels and left different 10 m winds in the input. Setting
both wind surfaces to the declared (3, 4) m/s gave the expected result with the
original displacement tolerance. The arithmetic and distribution rules were unchanged.

The registered capture uses the release WGSL stage with payload observation and a
device probe of the step-zero transport normal address. It uses synthetic registered
profiles and is distinct from the canonical driver lifecycle test. It cannot itself
populate a #744 record for an R2 case.

### Registered one-key results

Both captures on source `8942e1f2a00222e5b60cec17c13f06a5affcc2db` used all 983,040 logical IDs.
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

### Reproduction

Build before acquiring the hardware lock. The test binary path is printed by Cargo.
Use the normal shared-lock procedure in [the hardware campaign guide](../benchmarks.md#hardware-campaign-coordination).
For MX150 select `WGPU_BACKEND=vulkan`, `FLEXPART_GPU_SOFTWARE=0` and
`WGPU_FORCE_FALLBACK_ADAPTER=0`. Set `RELEASE_650_CAPTURE` to a new file.
Run just the ignored capture once with the registered key. Retain the raw data and log.

```text
cargo test --locked --lib --no-run
<test-binary> release_turbulence --nocapture --test-threads=1
<test-binary> test_release_turbulence_capture_registered_ensemble --ignored --nocapture --test-threads=1
python scripts/turbulence/evaluate_release_device_650.py --raw <raw> --capture-log <log> --executable <test-binary> --revision <source-revision> --adapter mx150 --output <new-json>
python scripts/check_ci_test_coverage.py --local-commands
```

For the independent software capture use the same commands with
`FLEXPART_GPU_SOFTWARE=1`, the Lavapipe ICD, a separate raw file and
`--adapter lavapipe`. Record the result even if the registered gate fails.

### Outstanding production and input evidence

The legacy-start driver fixtures cover the mass ledger, transport ordering,
horizontal frame, PBL boundaries and backward continuations. Preserve their
assertions. Give them an explicit validation-only way to supply their prescribed
initial state, or migrate those whose assertion depends on an actual release to
admitted canonical weather. Keep the public production refusal and preserve historical
M1 bindings and M2 registrations. Run the existing normal, validation and compaction
matrices and their audits. Also run the frozen Stage B point, spread, spread-batches
and spread-device-budget workloads on both revisions.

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
