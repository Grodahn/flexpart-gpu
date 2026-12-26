# Workers of the vertical geometry (#588)

The host geometry of one analysis now runs on up to four threads. The model time of a complete stage B run falls by 0.46 s (6 %), and every bit stays the same.

| Workers | Geometry [s] | Weather preparation [s] | Model time [s] | Complete process [s] |
| --- | ---: | ---: | ---: | ---: |
| Revision without workers | 1.28 | 5.44 | 7.91 | 8.67 |
| 1 | 1.33 | 5.47 | 7.96 | 8.71 |
| 2 | 1.15 | 5.34 | 7.80 | 8.55 |
| **4, the default** | 0.81 | 4.99 | 7.46 | 8.18 |
| 6 | 0.71 | 4.88 | 7.35 | 8.09 |

Stage B of #466: 24 h, 1,000,000 particles, the ledger of every step, no particle output. Median of three processes for each row. "Geometry" is
the complete call for nine analyses, with the identity of the motion and two validations of the snapshot.

- **The gain is larger than the noise.** The model time is 7.90 to 7.99 s without parallel work and 7.40 to 7.49 s with four workers.
- **Two references:** four workers save 0.46 s against the old revision and 0.50 s against one worker of the new one. The common code costs one worker 0.06 s more than the old loops.
- **Transport is unchanged:** 2.42 to 2.43 s in all rows.

## Decision

- **Default:** `GeometryWorkers::recommended()` in the weather stream: four, but at most half of the logical processors.
- **Why not six:** it saves only 0.11 s more and needs every physical core of this machine. One of its three runs also took 7.81 s.
  Later hashing or loading at the same time (#587, #573) needs room.
- **All other callers stay serial.** `reconstruct_vertical_geometry` and `reconstruct_vertical_geometry_with_motion` use one worker.
- **Budget:** `WeatherStream::with_geometry_workers` takes 1 to 16. The runner has `--geometry-workers N` and records the allowed and the used number.

## How it works

The [workers](../../src/meteorology/vertical/workers.rs) divide the rows of the grid into bands.

- **Four passes** as before: pressure, model heights, W heights, motion. A pass starts after all columns of the one before are valid.
- **Threads:** each pass starts at most N - 1 threads with `std::thread::scope` and joins them. The calling thread takes the first band.
  There is no pool, no new dependency and no thread that outlives the call.
- **Arithmetic:** each column runs the same code in the same order. No conversion, logarithm or precision changed.
- **Errors:** the error of the first failed band counts, after all threads have ended. It is the error that one worker reports. A panic
  is passed on in the same order. A thread that cannot be started is an error. In all these cases no geometry is returned.

## Exactness

| Check | Result |
| --- | --- |
| Pressure, heights, motion, identities of the nine real analyses, 1, 2, 3, 4 and 6 workers | equal bits |
| The same on eight small and odd grids in both level orders, up to 16 workers | equal bits |
| Bad columns, bad motion values and wrong shapes, up to 16 workers | same error |
| Ledger of every step, old revision and all numbers of workers | equal |
| Prepared U, V and W of nine analyses, old revision, 1 and 4 workers | equal hashes |
| 48 particle files of 1,000,000 particles, old revision, 1 and 4 workers | equal, final file `77cd286b…` as in [V3](integrated-transport-v3.md) |

This proves that the change keeps the results. It is no new comparison with FLEXPART.

## Break-even

Nine real analyses in one process, median of five repetitions each. Seconds for 1, 2, 4 and 6 workers:

| | 1 | 2 | 4 | 6 |
| --- | ---: | ---: | ---: | ---: |
| 121 x 81 x 137, nine analyses | 1.359 | 1.162 | 0.827 | 0.707 |

Parts of the first analysis with all 137 levels, median of 40 repetitions, in milliseconds:

| Columns | Grid points | 1 | 2 | 3 | 4 | 6 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 4 x 4 | 2,192 | 0.22 | 0.72 | 1.07 | 1.39 | 1.38 |
| 12 x 12 | 19,728 | 2.00 | 2.37 | 2.27 | 2.55 | 3.05 |
| 16 x 16 | 35,072 | 3.63 | 3.84 | 3.27 | 3.53 | 3.83 |
| 24 x 24 | 78,912 | 7.55 | 7.55 | 6.22 | 6.14 | 6.19 |
| 40 x 40 | 219,200 | 21.16 | 20.42 | 16.41 | 15.27 | 14.14 |

Threads pay from about 35,000 to 80,000 points. Each worker therefore needs 20,000 points, and smaller grids use fewer workers than allowed.
The limit was 16,384 in the measured revision. Stage B uses all four workers with both values.

## Processor and memory

| | 1 worker | 4 workers |
| --- | ---: | ---: |
| Processor time of the process [s] | 6.25 | 6.91 |
| Mean busy processors over the process | 0.72 | 0.85 |
| Peak working set [MiB] | 823 | 823 |
| Peak commit [MiB] | 1,347 | 1,348 |
| Allocations of one geometry | 49,094 | 49,219 |
| Requested by one geometry [MB] | 64.93 | 64.98 |
| Peak of one geometry [MB] | 37.86 | 37.86 |

## Less than #570 suggested

[#570](../research/meteorology-preparation-cost-570.md) measured 0.83 to 0.24 s for four threads, a saving of 0.60 s. The production path saves 0.53 s in
the geometry, and two workers save only 0.18 s.

- The experiment had no motion, and its bands also divided the validation. Here the identity of the motion (0.25 s) and two validations (0.11 s) stay serial.
- This does not explain the whole gap. The experiment started its threads once, production starts them for each of four passes. Whether that is
  the cause was **not** measured. A single start for all passes is the next thing to try if the geometry matters again.

## Limits

- One machine, one weather day, one grid size in the complete runs. The number of workers for other processors is a rule, not a measurement.
- The geometry stays on the host. This optimizes existing preparation, adds no scientific CPU fallback, changes nothing in the
  [GPU contract](../GPU_CONTRACT.md) and does not close #117.

## Reproduction

Intel i7-9850H, GeForce MX150, Windows 11, mains power, `gpu-measurement.lock` held, no compiler running. No run was discarded except the declared warm-up.
[Receipt](../../fixtures/scale/geometry-workers-588-v1/receipt.json), [campaign](../../scripts/scale/geometry_workers.py) and
[isolated measurement](../../src/bin/m1-scale-run/geometry_workers.rs). Raw data are in `Target/issue-588` under `FLEXPART_DATA_ROOT`.

```bash
FLEXPART_GPU_588_PREPARED=<prepared> FLEXPART_GPU_588_OUTPUT=<isolated.json> <release test program> --ignored --exact geometry_workers::measure_geometry_workers
python scripts/scale/geometry_workers.py run <old runner> <new runner> <prepared> <timed>
python scripts/scale/geometry_workers.py exact <old runner> <new runner> <prepared> <exact>
python scripts/scale/geometry_workers.py report <timed> <exact> <isolated.json> <new receipt> --before-revision <commit> --after-revision <commit> --machine <text>
```
