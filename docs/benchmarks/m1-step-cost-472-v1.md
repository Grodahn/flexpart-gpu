# Fixed cost of a resident transport step (#472)

A step of `ForwardTimeLoopDriver` with `StageLocalLatitude` costs about 0.2 s on the MX150, for 1 particle and for 1,000. This report attributes that time. It is a diagnosis of revision `aff674092043f2f08a6a7d019ea5555de09de615` and changes no production code. It makes no scientific or parity claim.

## Result

| Share of a warm step | 1 particle | 1,000 particles | Part of the step |
| --- | ---: | ---: | ---: |
| (a) Preparation-status scan | 8.6 ms (8.5 to 24.7) | 6.2 ms (6.2 to 24.6) | 4 % |
| (b) Pipeline construction | 4.1 ms (4.1 to 4.1) | 4.0 ms (4.0 to 4.0) | 2 % |
| (c) Rest | 190 ms (190 to 192) | 169 ms (169 to 207) | 87 to 94 % |
| Step with timestamps | 219 ms (219 to 221) | 180 ms (179 to 236) | |

Each value is the median over the 11 warm steps of one process, then the median (minimum to maximum) of 3 processes. The medians of the shares need not add up to the median step. Within every step they do.

- The two candidates named in #472 explain only about 6 % of the step.
- Most of the rest comes from the sampling design: it treats each of the 138 levels as a separate query. That gives 1,656 horizontal passes, about 5,000 buffer copies and 5,100 new buffers per step. #471 replaces this path.
- A third cause was not known before. The host reads all U and V values of both snapshots 10 times per step to resolve times. This takes 15.7 ms, more than (a) and (b) together. It is now [#475](https://github.com/Grodahn/flexpart-gpu/issues/475).

## Method

- Data: the frozen stage B workload of [#466](m1-scale-466-v1.md), 121 x 81 nodes, 138 levels, first 3 h bracket, 12 steps of 900 s. 1 and 1,000 particles.
- 3 fresh processes per arm and particle count, in alternating order. No build ran in the window and the machine was 9 to 14 % busy, including the runner.
- The production source is unchanged. A [patch of `wgpu` 24.0.5](m1-step-cost-472-v1/wgpu-step-probe.patch) records each API call of the runner.

| Arm | What it adds |
| --- | --- |
| `plain` | nothing, unmodified executable |
| `host` | host timers at the `wgpu` calls |
| `gpu` | also a device timestamp at the begin and end of every compute pass and of the step encoder |

- Host timers never contain each other. Their sum plus the named remainder is the step.
- GPU times are differences of consecutive timestamps in one command buffer, so they do not overlap either.
- **The host and GPU tables below overlap in time and must not be added.** The device works while the host is in `device wait`.
- The probe does not change the result. The final 1,000 particles of the `plain` and `gpu` arms are byte-identical.

Receipt: [`step-cost.json`](../../fixtures/scale/m1-step-cost-472-v1/step-cost.json).

### Limits

- **GPU clock.** The laptop GPU changes its clock during a run. The command buffer then takes about 52, 78 or 100 to 105 ms for the same work. This explains the wide ranges, and why the unmodified arm looks slower at 1,000 particles (216 ms) than the `host` arm (162 ms). Differences between particle counts below 1,000 are not resolved.
- **Cost of the measurement.** At 1 particle the step takes 196 ms (175 to 201) in `plain`, 203 ms in `host` and 225 ms in `gpu`. Shares are therefore approximate to some 10 %.
- **Timestamps** are written when all earlier work is complete. A copy between two passes is measured together with its barriers.
- One adapter, one driver version, one grid.

## Host time per warm step

`host` arm, milliseconds:

| Part | Calls | 1 particle | 1,000 particles |
| --- | ---: | ---: | ---: |
| Command encoding | 1,744 passes, 4,983 copies | 54.3 (54.0 to 57.0) | 56.6 (56.2 to 56.9) |
| of this: horizontal sampling passes | 1,656 | 43.5 | 45.4 |
| Time resolution, reads all U and V values | 10 | 15.7 (15.6 to 16.5) | 15.7 (15.7 to 15.7) |
| Buffer allocation and release | 5,134 | 7.6 (7.4 to 8.0) | 9.0 (8.5 to 9.1) |
| Bind groups | 1,744 | 6.5 (6.4 to 7.1) | 6.7 (6.6 to 7.0) |
| Submit | 2 | 4.6 (4.4 to 4.6) | 4.4 (4.4 to 4.5) |
| Pipeline construction | 12 | 4.0 (4.0 to 4.1) | 4.0 (4.0 to 4.1) |
| Other host code | | 6.6 (6.5 to 7.0) | 6.9 (6.8 to 7.0) |
| Device wait, contains the GPU work | 7 | 74.7 (74.3 to 75.4) | 52.0 (51.4 to 108.9) |
| **Step without the probe's own writing** | | **198.0** (196.1 to 200.4) | **155.2** (154.1 to 212.9) |

- The new buffers hold 0.1 MB at 1 particle and 73 MB at 1,000.
- Time resolution was found as 7 long gaps between `wgpu` calls. A direct timer in a separate copy of the source confirmed it: 10 calls per step, about 1.6 ms each.
- The wait exceeds the GPU time by 13.5 ms at 1 particle and 17.1 ms at 1,000. Submission delay and the release of resources are likely causes. They were not separated.

## GPU time per warm step

`gpu` arm, milliseconds:

| Part | Intervals | 1 particle | 1,000 particles |
| --- | ---: | ---: | ---: |
| Preparation-status scans | 36 | 6.9 (6.9 to 23.7) | 5.0 (5.0 to 23.5) |
| Copies of prepared wind planes, 65 MB | 12 | 20.4 (20.4 to 26.2) | 10.2 (10.2 to 26.2) |
| Horizontal sampling passes | 1,656 | 13.6 (13.6 to 13.6) | 8.6 (8.6 to 14.2) |
| Vertical sampling passes | 12 | 0.1 | 0.1 |
| Other sampling passes | 33 | 4.5 (4.5 to 5.3) | 3.4 (3.4 to 7.6) |
| Other copies and barriers | 1,733 | 32.4 (32.4 to 32.5) | 24.3 (24.2 to 33.3) |
| Predictor and corrector | 5 | 0.1 | 0.1 |
| Release and mass ledger | 2 | 0.05 | 0.05 |
| **Command buffer** | | **80.5** (78.4 to 100.3) | **51.7** (51.6 to 105.2) |

The transport itself takes 0.1 ms. Copies and barriers take about two thirds of the device time.

## How often each cost occurs

| Scope | Cost |
| --- | --- |
| Per simulation | GPU context 370 ms, driver 20 ms, preparer 3 ms |
| Per analysis | geometry 596 ms, upload and encoding 904 ms, reading and hashing the input 124 ms, wait and status 14 ms |
| Per bracket | adoption 3,148 ms (3,101 to 3,235). Not split here, #473 owns it |
| Per step | pipelines 4 ms, 4 of the 10 time resolutions 6.4 ms, transport and ledger 0.15 ms of GPU time |
| Per Petterssen stage, 2 per step | half of the sampling: 828 horizontal passes, 18 scans, 828 plane copies, 3 time resolutions. Derived from the counts, not timed per stage |
| Per particle | not resolvable between 1 and 1,000. #466 measured 0.40 s per step at 10,000 |

The terminal ledger step does no transport. It takes about 6 ms, of which 4 ms build pipelines that it does not use.

## What FLEXPART 11.2 does

Source: `d511c8cf8877a7fd1e57c48308706d0930687a62`.

- **Fields.** `getfields` runs in every synchronisation step. If the right fields are in memory it only compares two times (`getfields_mod.f90:159-165`). At a bracket change it swaps indices, reads one new analysis and transforms it once.
- **Validation.** Wind fields are not checked again per step or per query. Success of the preparation is a precondition of the time loop.
- **Sampling.** `interpol_mod.f90` finds the two levels around the particle and reads only these, for 2 times and 3 components. The wind is interpolated twice per step, in the predictor and in the corrector.
- **Work arrays** of the interpolation are allocated once per run.

Scientifically necessary per step are therefore two wind samples per particle, on two levels and at two times, and the checks that depend on the particle position. Scans of unchanged fields, pipelines, per-level buffers, plane copies and repeated value checks on the host are products of the GPU architecture. The CPU structure of the original is no template. What transfers is the lifetime: prepare and validate once per analysis, sample per particle.

## Repair recommendations

| Operation | Frequency | Measured cost per step | Scientifically required? | Necessary lifetime | Possible elimination or reuse | Expected benefit | Owner |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Horizontal sampling per level: passes, bind groups, buffers, copies | 1,656 per step | 64 to 68 ms host, 43 to 66 ms GPU with all copies and barriers | No, only 2 levels per particle and analysis | Particle state: step. Resources: driver | One kernel per stage that reads only the bracketing levels | Largest share, on host and GPU | [#471](https://github.com/Grodahn/flexpart-gpu/issues/471) |
| Copies of prepared planes | 1,656 per step, 65 MB | 10 to 26 ms GPU, contained in the row above | No | Bracket | Bind the prepared buffers directly | Contained above | [#471](https://github.com/Grodahn/flexpart-gpu/issues/471) |
| Value scan on the host for time resolution | 10 per step | 15.7 ms host | No, values are immutable after adoption | Bracket | Check once at adoption, then resolve times only | 6.4 ms after #471, else 15.7 ms | [#475](https://github.com/Grodahn/flexpart-gpu/issues/475) |
| Preparation-status scan | 36 per step, 6 distinct resources | 5 to 24 ms GPU, 1 ms host | Yes, but once per prepared resource | Bracket | 6 scans per step (#471), later once per bracket with a device-side verdict | 5/6 with #471. The rest is about 1 ms, estimated | [#471](https://github.com/Grodahn/flexpart-gpu/issues/471), then [#476](https://github.com/Grodahn/flexpart-gpu/issues/476) |
| Pipeline construction | 12 per step, also in the terminal step | 4.0 ms host | No | Driver | Build once with the driver | 4 ms | [#471](https://github.com/Grodahn/flexpart-gpu/issues/471) |
| Submission delay, release of resources | per step | 13 to 19 ms wait beyond GPU time | No | | Fewer resources per command buffer | Not predictable, measure after #471 | [#471](https://github.com/Grodahn/flexpart-gpu/issues/471), then #309 |
| Small uniform buffers and bind groups of the passes that are not per level | 88 passes per step | below 1 ms, estimated from the counts | No | Driver | Reuse | Low on this path | [#156](https://github.com/Grodahn/flexpart-gpu/issues/156) |
| Bracket adoption | per bracket | 3,148 ms per bracket, 262 ms per step at 12 steps | Identity check yes, its form no | Bracket | See #473 | Up to 262 ms per step | [#473](https://github.com/Grodahn/flexpart-gpu/issues/473) |
| Status of cells, fractions, domain and samples, stage status, mass ledger | per stage or step | 0.15 ms GPU with the transport, plus part of the other sampling passes | Yes | Step | None, keep | None | |

### Answers to the questions of #472

**Can immutable pipelines be created once?** Yes. They depend only on the device and the shader source. The constructors already ask for this in their documentation, but `operators.rs` and `backward.rs` call them in every step. #471 moves the sampling pipelines to the driver.

**Can meteorology be validated at preparation instead of in every query?** Yes, for everything that depends only on the prepared resource. The preparation shaders already check their values and write a status per column. The later scan proves again that status and values are valid. One scan per bracket is enough if the prepared buffers stay immutable, the verdict stays on the device and every step still reads it. A missing verdict must count as a failure.

**Which status checks must stay dynamic?** All checks that depend on particles or on the step: grid cell and fractions, domain and model top, finite sampled values, the status of both Petterssen stages, the guard before publication, and the mass ledger. Matching the resource identity and the time coverage of a step also stays. It is cheap.

**Which costs should disappear with #471?** The per-level passes, buffers, bind groups and copies, the per-step pipelines, 30 of 36 scans, and 6 of 10 time resolutions if the new path no longer uses `prepare_resident`. This is the plan of #471, not a measurement. What remains by name: 4 time resolutions (#475), 6 scans (#476), bracket adoption (#473).

None of these repairs may weaken the fail-closed behaviour. The follow-up issues carry negative tests for it.

## Reproduction

The frozen stage and the prepared data come from the [#466 commands](m1-scale-466-v1.md#receipts-and-reproduction). Run in Git Bash, with `REPO` as this repository and `WORK` as an empty folder on the data drive:

```bash
git -C "$REPO" archive --prefix=source/ aff674092043f2f08a6a7d019ea5555de09de615 | tar -x -C "$WORK"
cp -r ~/.cargo/registry/src/*/wgpu-24.0.5 "$WORK/wgpu-probe"
cd "$WORK/wgpu-probe"
sed -i 's/\r$//' src/api/*.rs src/lib.rs
patch -p1 --binary < "$REPO/docs/benchmarks/m1-step-cost-472-v1/wgpu-step-probe.patch"

mkdir "$WORK/bin" && cd "$WORK/source"
export CARGO_TARGET_DIR="$WORK/cargo"
cargo build --release --locked --bin m1-scale-run
cp "$CARGO_TARGET_DIR/release/m1-scale-run.exe" "$WORK/bin/plain.exe"
cargo build --release --bin m1-scale-run --config "patch.crates-io.wgpu.path='$(cygpath -m "$WORK/wgpu-probe")'"
cp "$CARGO_TARGET_DIR/release/m1-scale-run.exe" "$WORK/bin/probe.exe"

cd "$REPO"
python scripts/scale/m1_step_cost.py run "$STAGE" "$WORK/bin/plain.exe" "$WORK/bin/probe.exe" "$WORK/campaign" --revision aff674092043f2f08a6a7d019ea5555de09de615
python scripts/scale/m1_step_cost.py report "$WORK/campaign" "$WORK/step-cost.json"
python scripts/scale/test_m1_step_cost.py
```

`STAGE` is the folder of the frozen stage. The run takes a few minutes and needs an otherwise idle machine. It fails if the adapter has no timestamp queries. The second build changes `Cargo.lock` in the copied source only.

Raw events of this campaign are in `Target/issue-472/campaign-1` under `FLEXPART_DATA_ROOT`.
