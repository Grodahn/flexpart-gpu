# wgpu 31 Windows hardware qualification (#600)

PR #605 compares wgpu 24.0.5 at `d61864ae858ade500d5ee924168601b3d9381ed9` with
wgpu 31.0.1 at `06bcbe1b33895be120c70ed33d0150c01db0b9bc`. The latter was the open
PR head and the former its main base at campaign start. The seven GitHub checks were
successful for that head. The revisions have byte-identical WGSL files and Stage B
workloads. The migration changes host-side GPU submission, waiting, error scopes and
backend setup. See the [migration report](../wgpu-31-migration-599.md) for the source audit.

## DX12 coverage recheck

The cohort-plan test now accounts for the device's staging allocation granularity,
the separately allocated DX12 control buffers and the bracket's one-word qualification
buffer. The production planner continues to use the same buffer requests, limits and
safety margins. The repaired test passed on the MX150 under DX12 and Vulkan. On DX12
the first release had an exact 30,998,528-byte cohort total after separating the
65,536-byte allocation for the bracket's qualification word. After both drivers were
dropped, the qualification allocation was the only buffer that remained.

Focused receipts are stored under
`FLEXPART_DATA_ROOT/Target/issue-600/w2-dx12-repair-20261226-124516`. The SHA-256 of
`dx12-cohort-plan.log` is `bfaf1b907337269a3b11153de0dd10c9f50688684cbd4776a30fa39b70705e6a`.
The SHA-256 of `vulkan-cohort-plan.log` is
`d04530682c46a52c87515bccdebc67f7737570b419f3e34daa465e8d371c706e`.
Release verification also requires the full serial DX12 suite and software checks
for the final PR head. [PR #605](https://github.com/Grodahn/flexpart-gpu/pull/605)
records their status. The rest of this report records the initial campaign.

## Machine and build provenance

Windows x64, Intel Core i7-9850H, NVIDIA GeForce MX150 with 2,048 MiB, PCI
`10de:1c90`. NVIDIA driver 582.42 reports as `32.0.15.8242` on DX12. The two
retained release runners were built with Rust 1.98.1 (`48a229cea`), Cargo 1.98.1
(`797e8a9bc`) and the native MSVC target in separate worktrees and build directories.

| Program | wgpu 24 SHA-256 | wgpu 31 SHA-256 |
| --- | --- | --- |
| `m1-scale-run.exe` | `4a5871004108ac14399b200a88d2b7049a4b74d938efae85e9ce4ee6c8732776` | `3d9b75f6b5891ffeceebbba8d24f7c88b77a1f7803be82579a68cb4a8a2f300d` |
| `gpu-preflight.exe` | `63e0ed0afef49c4c67ace5f3ca2b194d6de38ae7060e2e28f5a5bc83b6288c69` | `f5d4d9dd5c12b267f4383798e943ec44bbbe73ed1ac9c52b02649dece591aa52` |

The all-target test builds use `cargo build --release --locked --all-targets` with
`CARGO_PROFILE_RELEASE_LTO=off`. The initial Thin-LTO build was stopped during
linking. Timing uses the original pinned release executables before this change.
The Stage B preparation and the historic executables, receipts and registrations
stay in their original locations.

## V3 production transport on Vulkan

The [point and spread workloads](integrated-transport-v3.md) used 1,000,000 particles,
24 hours, 96 transport steps of 900 s, and the complete ledger. Spread uses seed 3.
There were three timed processes per workload and version, reversing version and
workload order each repetition, after one excluded warm-up for each pair. The
campaign held `Target/gpu-measurement.lock` on AC power. The timed runs used the
bundled `member.f32` input and produced zero full particle checkpoints.
The reported process time includes launching the NVIDIA sensor logger. The first
attempt stopped when the local harness attempted to create a receipt twice. Its
warm-ups and first full point run were excluded from the restarted campaign.

| Median | Point 24 | Point 31 | Spread 24 | Spread 31 |
| --- | ---: | ---: | ---: | ---: |
| Complete process, s | 5.784 | 5.850 | 13.300 | 12.921 |
| Model, s | 5.255 | 5.318 | 12.775 | 12.385 |
| Weather including adoption, s | 2.802 | 2.784 | 2.791 | 2.762 |
| Bracket adoption, s | 0.062 | 0.065 | 0.063 | 0.060 |
| Transport including ledger, s | 2.407 | 2.511 | 9.941 | 9.583 |
| Active million particle-steps/s | 39.89 | 38.23 | 6.62 | 6.87 |
| Dispatched million particle-steps/s | 39.89 | 38.23 | 9.66 | 10.02 |
| Host peak working set, MiB | 824 | 587 | 824 | 588 |

Point transport increased 4.35%. Spread transport decreased 3.60%. Graphics-clock
medians were 1,708–1,721 MHz and the maximum sampled temperatures were 64 °C
on wgpu 24 and 65 °C on wgpu 31. Exact cross-version comparisons of all twelve
timed receipts passed for the observed adapter, workload, preparation, output
heights and complete ledgers. Every run had nine prepared analyses.

## Vulkan shader and API diagnostics

One instrumented process per version and workload ran the same bound inputs
and reproduced the plain run's ledger. The existing #472 probe was adapted
to wgpu 31's API in a disposable copy of the upstream crate. Shader safety
checks stayed enabled. Timings below are GPU timestamp sums over 97 step
encoders and are separate from the plain process medians.

| GPU time, ms | Point 24 | Point 31 | Spread 24 | Spread 31 |
| --- | ---: | ---: | ---: | ---: |
| Wind sampling, both stages | 363.98 | 373.62 | 7,995.64 | 7,537.78 |
| Particle query | 433.70 | 470.08 | 430.40 | 470.05 |
| Predictor | 619.82 | 638.67 | 558.22 | 606.46 |
| Corrector | 446.63 | 453.51 | 403.03 | 407.16 |
| Mass audit including reduction | 227.39 | 238.27 | 224.94 | 238.15 |
| Final audit and ledger pass, included above | 20.22 | 38.33 | 20.17 | 38.33 |
| Whole device step | 2,193.32 | 2,277.73 | 9,714.89 | 9,366.64 |

The point increase is concentrated in the particle query, predictor and
final audit pass. Faster wind sampling accounts for most of the spread
improvement and offsets cost increases elsewhere. The final audit pass
was about 18 ms slower over the complete day. These four instrumented
processes do not establish which compiler or driver change caused a
particular pass difference.

All four runs recorded 223 submissions, 214 host waits, and 117 readbacks
totaling 858,336 bytes. The timestamp probe counts `Queue::write_buffer`
calls separately and recorded none. That counter does not measure mapped
buffer initialization or total host-to-device DMA.
## Retained #577 cohort comparison

The accepted wgpu 24 cohort baseline is `86d4691b834de4c17f535fbfbb6acd0fd9cb0f44`,
executable SHA-256 `c621d641390ae5ddd29c617d67cfb194d85f637724e93aa977d13592f834d613`.
The scheduler, GPU shaders, workload and production transport sources are the same
between that revision and the pinned wgpu 24 base. #602 changed the optional
ecCodes path, which these bundled runs did not enable. Both campaigns selected
the same physical Vulkan adapter and driver, and the staged preparation and
workload hashes agree.

Every arm matched the final logical-ID-ordered particles
(`d29ff2eac946c15b8f95125a40749049faa21b61ae06384b6a546774132292c3`)
and all 97 ledger boundaries
(`8a01c69f13ca2c109743ac11204debec7d52cb120e69fed5a981107716dba299`),
including final inventory, the complete live population and analysis sequence.
The partitions were 1,000,000, one resident batch of 400,000/400,000/200,000,
and three batches with those same sizes. Preparation counts were 9, 9 and 27.

| Arm | Transport 24 → 31, s | Planned device bytes | Dedicated 24 → 31, MiB | Shared 24 → 31, MiB | Combined 24 → 31, MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| One | 9.954 → 12.709 | 729,975,388 | 348 → 426 | 278 → 79 | 626 → 505 |
| Three resident | 10.418 → 12.882 | 733,137,816 | 478 → 460 | 278 → 79 | 756 → 539 |
| Three sequential | 10.309 → 13.105 | 361,297,704 | 279 → 426 | 150 → 79 | 429 → 505 |

The time columns are medians of three processes in each of two campaigns. The
memory columns are peak samples from one separate process per arm and version.
The combined peak uses dedicated and shared bytes from the same observation.
These sampled process counters include allocator and driver behavior. They are
different quantities from the planner's simultaneous buffer-request estimate.
The provisional cohort transport increases of 24–28% were measured in different
campaigns and motivated an alternating recheck for attribution.


The alternating recheck ran three processes per arm and version with the
pinned V3 release runners on the same adapter. Every process applied the
same exact cohort, ledger, chronology and final-particle checks.

| Arm | Process 24 → 31, s | Model 24 → 31, s | Transport 24 → 31, s |
| --- | ---: | ---: | ---: |
| One | 13.999 → 13.545 | 13.360 → 12.970 | 9.959 → 9.600 |
| Three resident | 14.458 → 13.875 | 13.861 → 13.311 | 10.415 → 9.851 |
| Three sequential | 20.513 → 20.250 | 19.955 → 19.686 | 10.306 → 10.060 |

The original cohort slowdown did not reproduce. The newest matched transport
medians were 3.6%, 5.4% and 2.4% faster, respectively. The retained campaign
lacks the paired clock and temperature logs needed to attribute its slower
candidate timings. Both result sets remain in the evidence archive.
## Vulkan allocator and memory observations

The separate counter-enabled processes used the unmodified production
allocation policy. They recorded all explicit buffer creation requests
and sampled the HAL and allocator counters at completed wait boundaries.
The OS values above remain a separate measurement of GPU process memory.

| Quantity | One, wgpu 24 | One, wgpu 31 | Three resident, wgpu 24 | Three resident, wgpu 31 |
| --- | ---: | ---: | ---: | ---: |
| Explicit buffer creations | 741 | 741 | 1,963 | 1,963 |
| Cumulative requested buffer bytes | 911,316,432 | 911,316,432 | 913,752,572 | 913,752,572 |
| Largest single requested buffer, bytes | 96,000,000 | 96,000,000 | 38,400,000 | 38,400,000 |
| Maximum observed HAL buffer bytes | 401,617,600 | 360,630,544 | 493,743,040 | 362,677,120 |
| Maximum allocator bytes in use | unavailable | 360,630,768 | unavailable | 362,677,376 |
| Maximum allocator bytes reserved | unavailable | 637,534,208 | unavailable | 805,306,368 |
| Device planner batch-peak estimate, bytes | 729,975,388 | 729,975,388 | 733,137,816 | 733,137,816 |

The wgpu 24 Vulkan allocator does not expose a comparable block report.
The maximum allocation-count counter reported 9 and 14 for the two wgpu
24 runs, and zero on wgpu 31 even with live buffers and a populated
allocator report. The reserved bytes in the last two wgpu 31 columns of
the comparison represent 608 MiB with one cohort and 768 MiB with
three resident cohorts. The 160 MiB increase in reported reservation
accompanies an increase of about 2 MiB in observed HAL buffer bytes.
The resident reservation exceeds the planner's request estimate by
72,168,552 bytes. It does not show that those bytes were physically
resident at the same time.

The retained OS host working-set samples moved from 701 to 365 MiB
for one cohort, from 693 to 364 MiB for three resident cohorts and
from 457 to 356 MiB for three sequential batches. Those are sampled
process peaks. The archive also contains exact OS peak working-set
counters for the alternating cohort runs.

For #163 and #572, buffer requests, allocator reservation, and combined
dedicated plus shared process memory need their own observations when
qualifying additional resident cohorts or cached analyses. This campaign
keeps the existing 2 GB policy and configured margins. It provides
no basis for a universal allocator reserve.
## Scientific regression on Vulkan

- **#446** — Both executable-bound observations reproduced the five accepted
  device observations. The matched builds agreed on observed winds, predictor
  and corrector states, fates, retirement, represented masses, ledger and
  scientific operator order. The three prepared wind field files matched in
  bytes. These observations use the unregistered successor test and carry
  separate source, executable, observation and prepared-field identities.
- **#466** — The existing repeat command matched all 24 cases and 2,304
  particle-steps across the two revisions. Each side ran twice. The comparison
  covers prepared winds, analysis and workload identities, heights, trajectories
  and complete ledgers. The retained #466 report supplies the historical anchor.
- **Corpus** — All 17 output files from nine supported cases were identical
  after replacing the recorded candidate revision. The stochastic cases used
  two seeds. The benchmark and science checks establish migration regression
  evidence on this adapter.

## Physical preflights and failure tests

All four preflight smoke computations returned 47 on the expected MX150, with
no software fallback requested. Both versions requested `FLOAT32_FILTERABLE`
on both backends. wgpu 31 additionally reported its implicit `CORE_FEATURES_AND_LIMITS` feature on the opened device.

| Backend and version | Maximum buffer bytes | Maximum storage-binding bytes | Storage buffers per shader stage |
| --- | ---: | ---: | ---: |
| Vulkan 24 | 18,446,744,073,709,551,615 | 2,147,483,647 | 1,048,576 |
| Vulkan 31 | 4,292,870,144 | 2,147,483,644 | 524,288 |
| DX12 24 | 2,147,483,647 | 2,147,483,647 | 262,144 |
| DX12 31 | 2,147,483,647 | 2,147,483,644 | 262,144 |

The 2,000,000,000-byte application policy still constrains the plan.

The native stalled readback and all four time-loop and decay child cases
passed on both backends at the productive 59 s limit. The readback had a
110 s outer watchdog and the driver cases used the fixture's 150 s outer
deadline. The tests confirmed terminal refusal and prevented incomplete
results from being committed. The focused error-scope, terminal-failure
and cohort-ownership suites passed on both backends.

One Vulkan short-test attempt returned the correct timeout but failed its
strict comparison of host elapsed time to the 200 ms API timeout. The
short test passed in the full Vulkan library suite and in the DX12 target.
The production-limit readback returned after 58.9996621 s on Vulkan, showing
why the API timeout result must decide completion rather than a host
stopwatch boundary. The short test exercises ordinary context drop in
an isolated child. The production-limit cases exit after validating the
error path. All of these processes ended within their outer bounds.

The full local Vulkan command reached the integration target and stopped
on two tests explicitly requiring a software Vulkan adapter that the
Windows installation did not provide. Their required software CI ran on
Lavapipe for this same revision. The broad DX12 command was interrupted
after more than 18 minutes in the library tests to unblock the remaining
paired qualification. Its focused native error-path results stand on their
own.

The unchanged candidate DX12 cohort-planning test measured 31,064,064
allocated HAL buffer bytes after the first cohort release. Its request
estimate was 29,473,100 bytes, plus 92,500 bytes of the test's rounding
allowance. This exceeded the asserted bound by 1,498,464 bytes. The
Vulkan test passed with 29,466,464 bytes at the same boundary. This is
a discrepancy in the DX12 coverage check and requires attribution
before release. The matched wgpu 24 DX12 test also failed, earlier in the shared bracket: it counted 5,111,808 bytes against an estimate of 4,984,848 and zero modeled rounding. This establishes that baseline DX12 planner coverage was already unproven.
A second diagnostic collected the allocator's allocation names and sizes
at both release boundaries, while leaving the production planner and the
original failing tests unchanged. The two versions had equal multisets
of new allocations at each boundary, including the 65,536-byte staging
and control allocations. Their HAL deltas were exactly 31,064,064 bytes
for the first release and 30,736,384 bytes for the second. Both kept
65,536 bytes at batch drop, where the fixture expects at most 1,024.
At the first release the allocator reported 384 MiB reserved on wgpu 24
and 256 MiB on wgpu 31. This isolates the release discrepancy to the
coverage model and its staging, control and alignment accounting on
DX12. The diagnostic is independent evidence and did not waive the
original planner assertions.

The focused Vulkan forward and backward targets passed on both versions.
The candidate also passed the separated forward and forward compaction
checks. A separate 1M point output run for each version matched #549
and both timed ledgers. The final particle SHA-256 was
`77cd286b7340eecc028b37c88218163d719d0862654597a575d4b65e473335fb`.

## Native GRIB

Both pinned revisions compiled with the checked ecCodes 2.34.1 Windows
provisioning. The #579 functional comparison used a 1,000-particle
forward point release across the same Stage B day with each reader.
Each native report matched its same-executable bundled counterpart
on output heights, all mass ledger boundaries and final particles.
The two native reports matched each other on all nine loaded analyses,
snapshot and native motion identities and final particles. The shared
final particle SHA-256 was
`2e0fe7510b10fc8c282adf7c0a07a297ffed35212577688b83bfc203b24f0056`.
Measured performance used the bundled path throughout.
## Polling and resource lifetime

The pinned API defines three `PollError` variants.

- `Timeout` means the target work has no confirmed completion. It becomes a
  terminal run error. Readback maps report the dedicated timeout even if their
  callback succeeds. The timed-out queue is retained to avoid an unbounded
  wait in the wgpu queue destructor.
- `WrongSubmissionIndex` rejects a requested index beyond the device's last
  successful submission. Production waits use the index returned by that
  context's successful submit, or explicitly target all accepted work. The
  wrapper returns `DeviceWait` and forward's pending index is cleared only
  once waiting succeeds. This indicates an invalid wait request.
- `CantWait` is the browser WebGPU backend's refusal of synchronous waiting.
  The native Vulkan and DX12 paths use wgpu-core and do not produce it.
  The wrapper propagates it as `DeviceWait`.

A refused submission becomes `SubmissionFailed` and is terminal for the
driver. A successful wait for older work lacks confirmation of the refused
submission. The first terminal error is retained by the driver. This makes
the context unsuitable for repeated timeout recovery in a long-lived service:
each affected queue and its retained allocations can live until process exit.
This qualification covers application-process exit. A service recovery policy
and lifetime boundary require separate work.

## Initial release decision

**Hold PR #605 open.** The matched Vulkan scientific, throughput and
cohort runs and the targeted 59 s failure paths completed. The
DX12 memory-coverage check still fails, and the complete local DX12
suite did not finish. Required software CI was green for the measured
candidate, independently of these native gates.

For the follow-up, qualify the #575 DX12 fixture against the matching
allocation names and sizes at bracket preparation, each release,
residency and batch drop. Account for the 64 KiB-aligned staging and
small control resources explicitly. Require the exact fixture to
pass on the MX150 and keep the existing policy ceiling and safety
margins unless a separately owned measurement justifies a change.
The short Vulkan test also needs to check the returned timeout and
bounded process exit independently of sub-millisecond stopwatch
rounding.
## Raw evidence

The retained cohort source is `FLEXPART_DATA_ROOT/Target/issue-577/wgpu24-86d4691b`.
The initial W2 campaign is `FLEXPART_DATA_ROOT/Target/issue-600/w2-06bcbe1b`.
The latter's `cohort-comparison.json` SHA-256 is
`ef463dd5b826bb81e28e2ef9b041c4455dfe5673e845b6e6e1950dd5ab42b34e`.
The complete paired raw directory is `FLEXPART_DATA_ROOT/Target/issue-600/w2-paired-20261226-112520`. It contains staged identities, per-process sensor logs,
run logs, complete reports, and `paired-v3-summary.json` with SHA-256
`c608569d5348c7a2ba385cdeb972a2efeb8bf0f8ffd1a32d3c89697ea5c42920`.






The [compact evidence record](wgpu-31-hardware-600.json) links the raw receipts and SHA-256 digests.
