# Paired early benchmark workload `early-11.2-paired-v1`

> **Successor:** the [integrated transport benchmark](integrated-transport-v1.md) measures this workload at both sizes
> after #471 to #476. The text and results below describe the campaign before these changes.

Status: **100,000 particles measured, 1,000,000 blocked**. At 100,000 particles the GPU program is
slower than the original on this machine. The
verdict of the [earlier diagnostic series](early-11.2-diagnostics-v1.md) stays
`NON_COMPARABLE`. Issue #199 owns this series and #309 owns the GPU scaling analysis.

The [manifest](../../fixtures/benchmarks/early-11.2-paired-v1.json) is an additive
successor. It pins the hashes of both earlier workload definitions, which stay unchanged.

## Result, 2026-12-24

GeForce MX150 (2 GB, Vulkan, driver 582.42) and Core i7-9850H (6 cores), three measured runs per
arm after one excluded warm-up. Seconds of `model_wall_seconds` at 100,000 particles:

| Program | Median | Min to max | Original / GPU |
|---|---|---|---|
| GPU | 2.45 | 2.33 to 2.60 | |
| Original, 1 thread | 1.09 | 0.95 to 1.41 | 0.44 |
| Original, 6 threads | 0.53 | 0.52 to 0.60 | 0.22 |

The admission is `INPUT_EQUIVALENT` in all 21 fields. Prepared U differs by at most 9.5e-7 m/s,
about 1 % of the #80 limit. The final position, height and mass of all particles are identical
in both programs, and byte-identical between 1 and 6 threads. This is one synthetic
advection-only workload on one laptop. It is no parity claim and says nothing about larger sizes.
The [receipts](../../fixtures/benchmarks/early-11.2-paired-v1/receipts-100k/aggregate.json) hold every run and
the #53 manifests. About 2.1 to 2.4 s of the GPU window are the integration steps.

The runs started soon after a restart, and the single-thread original spread by 48 %. An earlier
campaign of the same executables gave medians of 2.18, 0.88 and 0.47 s at 100,000 particles. It was
aborted at 1,000,000 particles and is not part of the receipts.

### Blocked size: 1,000,000 particles

The GPU program does not finish the warm-up. Windows logs an NVIDIA driver reset (`nvlddmkm` event
153), and the program then waits forever. Both attempts with this workload failed.
So did the old workload with today's program and with the unchanged executable of the #468
campaign, which had finished four runs that morning. It failed again after a restart with no other
GPU process. 500,000 and 800,000 particles also failed in one attempt each, before that restart and
shortly after other resets.

The cause is not proven. In the morning runs one step of the old workload already took 1.3 to 6.9 s
of device time at 1,000,000 particles. Windows resets a GPU that does not respond for about 2 s by
default, so the size was marginal before. #309 owns this analysis. The runner now ends a GPU run
after 600 s.

## Common workload

| Property | Value for both programs |
|---|---|
| Grid | regional 72 x 32, 0.25 degrees, origin 6 E / 47 N |
| Vertical | 12 hybrid levels, remapped by each program to 13 heights above ground |
| Weather | the same two regional GRIB1 analyses, 2024-01-01 00 and 03 UTC |
| Release | 10 E / 50 N, 100 m above ground, 1 kg per particle, at 00:00 UTC |
| Time | 00:00 to 01:00 UTC, 12 steps of 300 s |
| Physics | resolved wind with the Petterssen correction; no turbulence, convection, deposition or decay |
| Output | one final particle state: position, height and mass |
| Sizes | 100,000 and 1,000,000 particles (the larger one is blocked, see above) |

The original reads the GRIB files. The GPU column holds the values decoded from the same
bytes ([decode](../../fixtures/benchmarks/early-11.2-paired-v1/weather.json)).

The deck uses `CTL=-5`, `IFINE=1` and `LSYNCTIME=300`. FLEXPART 11.2 applies the Petterssen
correction only when its step equals `LSYNCTIME`. The earlier deck used `CTL=5` and skipped it.
`IOUT=0` switches the gridded output off. `IPOUT=2` writes the particles once at the end.

## Warm-up

One complete run per arm is excluded. The GPU warm-up uses its own driver on the same
device and is dropped before the measured driver is created. The original starts a new
process every time. Every measured run therefore starts at the release. The GPU
program fails if the warm-up and the measured run end in different particle bytes.

## Measured window

`model_wall_seconds` is the only compared quantity.

- GPU: from the first input byte to the last particle byte written. This includes driver
  and pipeline creation, shared-height preparation, 12 steps, the final ledger check and
  one particle download. Device creation and process start are reported separately.
- Original: wall time of the unmodified executable, including its start. Its files are on the
  container's own file system during that time. Copying and decoding are outside.

The GPU steps wait for the device as the production driver does, but there is no profiling and no
particle download per step. The file formats differ: the original writes compressed
NetCDF, the GPU program writes its raw particle records.

## Admission (#52) and provenance (#53)

`admit` runs both programs with 1,000 particles. The report starts from the static #52 audit.
The seven runtime fields then need exact agreement of weather, time bracket, grid and all
target heights. The prepared U/V/W are results of each program's own height remap. Every
node of both members must meet the registered #80 velocity policy
(`abs(a-b) <= 1e-6 + 1e-5*max(abs(a),abs(b))` in m/s, read from the
[shared-height report](../../fixtures/interpolation/shared-height-v2/report.json)). Every node
must also meet it against the declared constant wind.
`run` refuses to start without `INPUT_EQUIVALENT` for the same executable and manifest.

### Rejected attempts and the changed criterion

Two attempts on 2026-12-24 (GeForce MX150, Vulkan) ended with `INPUT_MISMATCH`. Weather, time
bracket, grid, all target heights and V/W agreed exactly. Only the prepared U differed, by
rounding of `(u*dz2 + u*dz1)/(dz1 + dz2)`:

| Input U (m/s) | Original | GPU | Largest final longitude difference |
|---|---|---|---|
| 10 (registered) | 9.999999 to 10 | 10 to 10.000001 | 0 degrees |
| 8 (trial, reverted) | 8 | 7.9999995 to 8 | 1.6e-7 degrees |

Latitude, height and mass of all 1,000 particles were identical in both attempts. The trial
shows that no choice of wind removes the difference in general, because WGSL does not guarantee a
correctly rounded division. The exact criterion therefore tests device arithmetic
as well as input equivalence. After these results the maintainer replaced it, for the prepared
winds only, by the existing #80 policy. No new tolerance was introduced, and all other
comparisons stay exact.

Final position differences and mass sums are reported without a pass limit. They are no
parity claim. Each original profile gets its own #53 manifest, verified against the files.

## Multithreaded original

`--threads N` adds the same executable with N OpenMP threads. This is a performance profile, not
a reference. A ratio is reported only if its final particle values are byte-identical
to the single-thread run. The single-thread reference contract does not change.

## Commands

Run them on an otherwise idle machine with Docker, from a clean committed checkout.
`$status` is the build status file of the original and `$checkout` its pristine source.

~~~powershell
cargo build --release --locked --bin bench-canonical
$common = '--output', 'target/issue-199-paired/v1', '--build-status', $status, '--checkout', $checkout
python scripts/benchmarks/early_paired.py prepare @common
python scripts/benchmarks/early_paired.py admit @common --candidate target/release/bench-canonical.exe
python scripts/benchmarks/early_paired.py run @common --candidate target/release/bench-canonical.exe --repetitions 3 --threads 6 --particles 100000
~~~
