# Timing of the RRINT=1 precipitation members in FLEXPART 11.2 (#212)

**Decision: `MISALIGNED`.** With `numpf=3`, FLEXPART 11.2 does not use the three
RRINT=1 members of flex_extract 7.1.2 at the times they describe.

Evidence level: execution of the original producer and consumer. The consumer
needs `numpf=3`, which the release does not have. It is an **instrumented
original** with one changed parameter line. No GPU execution, no candidate
comparison, no admission and no parity claim.

- [Decision artifact](../../fixtures/accumulation/rrint1-timing-11.2-v1.json)
- [Evidence and receipt](../../fixtures/accumulation/rrint1-timing-11.2-v1/receipt.json)

## Two time tables

`T` is the time of the file and of its AVAILABLE entry. `D` is `DTIME`.

| Member | Physical time (producer) | Used forward | Offset | Used backward | Offset |
| --- | --- | --- | --- | --- | --- |
| `stepRange` 0 | `T - D` | `T` | `+D` | `T` | `+D` |
| `stepRange` 1 | `T - 2D/3` | `T + D/3` | `+D` | `T - D/3` | `+D/3` |
| `stepRange` 2 | `T - D/3` | `T + 2D/3` | `+D` | `T - 2D/3` | `-D/3` |

- **Forward**, the rain history is complete but one interval late. Example with
  `D` = 3 h: rain that fell only in (06,09] UTC is used in (09,12).
- **Backward**, the rain is used in its own interval, but in reversed order.
  The interval amounts are then wrong too.
- Members 1 and 2 of the last file are never used, in backward runs those of
  the first file.

## Cause

1. The accumulations of `(T-D, T]` have the date of their end, `T`
   (`EcFlexpart.py:deacc_fluxes`).
2. `IA3` (`disaggregation.py:159`) returns three values per interval, beginning
   at the **start** of the interval.
3. `_prep_new_rrint` (`EcFlexpart.py:1343-1457`) writes these three values to
   the file of the **end** date, with `stepRange` 0, 1 and 2.
4. The reader stores them unchanged as members of `T`
   (`windfields_mod.f90:2152-2173`, `4213-4300`). `getfields` rotates the
   memory without a time change (`getfields_mod.f90:159-203`).
5. `interpol_rain` (`interpol_mod.f90:1307-1345`, `1554-1555`) puts the members
   at `memtime`, `+dt/3` and `+2dt/3`. In a backward run `dt` is negative.
6. No caller corrects this: `timemanager` (`:244`), `wetdepo` (`:124`) and
   `get_wetscav` (`:327`) pass `itime` unchanged.

## Method

| Step | Execution |
| --- | --- |
| Producer | Unmodified `prepare_flexpart.py` from the qualified image, on #359 retrieval files with a designed rain history |
| Reader and sampling | Original `readavailable`, `getfields` and `interpol_rain`, called by a driver |
| Complete model | All calls of `interpol_rain` observed by the linker option `--wrap`, forward and backward |
| Control | RRINT=0 with unmodified `numpf=1` objects of the qualified build |

- Cases: class OD with 3 h in GRIB1, class EA with 1 h in GRIB1 and GRIB2. The
  GRIB2 files give the same members and the same consumer output as GRIB1.
- The 36 nodes have different histories: rain in one interval only, constant,
  zero, ramp, step, block, alternating and irregular rain. CP has the mirrored
  node order, so a mixed-up field is visible.
- Queries: every third of an interval and 1 s before and after each file time.
- The **physical time** is not taken from the labels. It follows from the raw
  accumulations: only the correct shift gives back the amount of every interval.
- The **use time** is the query time at which `interpol_rain` returns exactly
  this member.

## Results

| Check | OD, 3 h | EA, 1 h |
| --- | --- | --- |
| Prepared members, amount error at shift `D` | 2.4e-7 mm | 3.2e-7 mm |
| Prepared members, smallest error at any other shift | 1.7 mm | 1.6 mm |
| Forward, amount error at shift `D` | 2.8e-7 mm | 4.4e-7 mm |
| Forward, smallest error at any other shift | 1.6 mm | 1.1 mm |
| Backward, smallest error at any shift | 0.81 mm | 0.65 mm |
| Forward lag of single rain intervals | 10800 s | 3600 s |
| Backward lag of single rain intervals | 0 s | 0 s |
| Members used, each exactly once | 22 of 24 | 70 of 72 |

The tested shifts are -1 to +2 intervals in steps of `D/3`. The numerical bound
comes from GRIB packing and real32 rounding; there is no time tolerance.

- The control has a lag of 0 s in both directions.
- The complete model gives the curve of the driver at its own time: 298 forward
  and 319 backward calls, largest difference 1.6e-7 mm/h.
- The reversed order backward does not appear with single symmetric rain
  intervals. It appears in the member times and in the interval amounts.
- Constant rain cannot decide the question; the test suite checks this.

## Instrumented original

- Only `src/par_mod.f90:192` changes, from `numpf=1` to `numpf=3`. The change is
  made in a copy inside the container; the pinned source is mounted read-only.
- The receipt records the diff, the unchanged compiler flags and the hash of
  every build product.
- The unmodified 11.2 build does not read the files: `ERROR STOP additional
  precipitation fields: set numpf=3 in par_mod.f90`.

## Consequences

- Consumers reject RRINT=1 / `numpf=3` input. No input class is admitted.
- New AVAILABLE times are no solution. All other fields of the file are valid at
  `T` and would be shifted instead. The backward order would stay wrong.
- RRINT=0 with `numpf=1` is unchanged; #202, #207 and #119 stay in force.
- No implementation issue follows, because no supported path uses `numpf=3`.
  A later one needs its own admission decision.

## Limits

Not covered: `PUREFC=1`, `BASETIME`, ensemble members, nested grids, `eta=yes`,
a file spacing other than `DTIME`, and other producers or ecCodes pairs. Rain and
temperature are controlled values. The stable temperature profile is necessary
because eight model levels are too few for the original boundary-layer
diagnosis.

## Reproduce

```bash
python scripts/precipitation/rrint1_timing.py verify   # offline
python scripts/precipitation/rrint1_timing.py run --build-status <status> \
  --flex-extract <flex_extract checkout> --output <new directory>
```

`<status>` is the `--status-output` file of `scripts/oracle_ci_images.py fortran`. Two
complete runs gave identical evidence bytes.
