# Vertical particle coordinate: precision and cost (#405)

**Decision: retain the absolute binary32 height for now.** Its rounding error is real and
grows with time and height, but it violates no registered requirement, and a replacement changes
the particle ABI and needs new evidence for the bound M1 sources. Device time is not the reason:
a second height word costs 49 % of this isolated update in a free word of today's record, and
nothing measurable next to the height.

If a requirement appears that binary32 cannot meet, migrate to **B, a metre index and a
binary32 offset**. It removes the accumulation error even if all consumers keep their binary32
height. The new hot/cold layout of #162 is the natural time: it should reserve one word for B
next to the height.

This is isolated kernel evidence on synthetic sequences and retained original operands. It is
no trajectory acceptance (#292), no M1 claim and no end-to-end performance claim. Production
code, the particle ABI and all tolerances are unchanged.

| Format | Words | Largest error, 48 h | Largest error, 10,000 steps | Time of the update, today's record | Verdict |
| --- | ---: | ---: | ---: | ---: | --- |
| A: absolute binary32 (production) | 1 | 150 mm | 4.9 m | 1.00 | **retain** |
| B: i32 metre + binary32 offset | 2 | 1.5 µm | 76 µm | 1.49; 0.96 with adjacent words | **first choice for a migration** |
| C: i32 index of 1/128 m + offset | 2 | 0.002 µm | 0.03 µm | 1.49 | no benefit over B that a consumer can use |
| C: i32 centimetre + offset | 2 | 31 µm | 0.33 mm | 1.49 | reject: inexact scale, device-dependent bits |
| D: compensated pair, as written | 2 | 150 mm | 4.9 m | 1.52 | reject: the compiler removes it |
| D: compensated pair with barrier | 2 | < 0.001 µm | 0.002 µm | 1.51 | reject: depends on a compiler barrier |
| F: i32 fixed point, 2^-14 m | 1 | 3.0 mm | 156 mm | 1.01 | not now: worse than A below 512 m |

Errors are against binary64 sums (E) of the same binary32 displacements, over all 40
accumulation cases. 48 h are 192 steps of 900 s with one addition per step. Times are relative to
A. The second word lies in `time_split`, 68 bytes behind the height; adjacent words were measured
for B only.

Evidence: [record](vertical-coordinate-precision-405/record.json) with cases, input and shader
hashes, adapters and the hashes of the raw reports. Probe:
[`vertical-coordinate-probe.rs`](https://github.com/Grodahn/flexpart-gpu/blob/02200486b686d1e9fb4626da06a57b7687b0c32b/src/bin/vertical-coordinate-probe.rs).

## 1. Accumulation

Ten displacement patterns start at 10, 1000, 8500.75 and 20000 m. Largest error [m] over the
five patterns with ordinary displacements (constant and random displacements at the scale of the
M1 vertical wind, steady 1.7 m, random up to 5 m, random up to 150 m), 192 steps:

| Start | A | B | C 1/128 m | C cm | D with barrier | F |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 m | 5.7e-4 | 1.0e-6 | 1.9e-9 | 3.1e-5 | 0 | 3.0e-3 |
| 1000 m | 8.5e-3 | 1.0e-6 | 1.9e-9 | 2.5e-5 | 0 | 3.0e-3 |
| 8500.75 m | 3.7e-2 | 1.5e-6 | 1.9e-9 | 2.5e-5 | 2e-11 | 3.0e-3 |
| 20000 m | 1.5e-1 | 1.0e-6 | 1.9e-9 | 2.5e-5 | 2e-10 | 3.0e-3 |

- **Constant displacements are the bad case, not small ones.** Each addition then rounds in the
  same direction, so the error grows linearly. With the median M1 wind (1.5e-5 m/s) A is 15 mm
  off after 48 h at 8.5 km, on a path of 2.6 m. Random displacements up to 5 m give 5 mm.
- **Lost increments:** A drops a displacement below half its spacing completely. At 8.5 km this
  is 0.49 mm, or 5.4e-7 m/s for a 900 s step. The constant quarter-spacing cases lose every
  step. Random displacements at the M1 scale lose at most 3 %.
- **Carry and borrow:** B and C 1/128 m stay canonical for all signs, multi-band shifts and
  ties. A borrow below 2^-25 of a band rounds to the offset 1.0, the same case as #538. The
  prototypes move it to the next band. Without this rule a vertical split would repeat #538.
- **Error bounds** per addition: A half a spacing of the height (0.49 mm at 8.5 km, 0.98 mm at
  20 km), B 0.09 µm, C 1/128 m 0.7 nm, F 31 µm. Every measured error of A, B, C 1/128 m, F and
  D with barrier is below the sum of its bounds. The centimetre bands have no such constant
  bound, because 0.01 is not a binary32 value.
- **Control:** displacements that every binary format can represent give no error in A, B,
  C 1/128 m, D and F.

**D needs a warning.** WGSL allows an implementation to reassociate floating-point operations.
On the MX150 (Vulkan and DX12) and on the DX12 software adapter the unguarded pair gives exactly
the errors of A. With an XOR barrier that the compiler cannot see through, it equals the host
emulation bit for bit. No language rule guarantees that for other compilers.
A, B, C 1/128 m and F equal the host emulation on all three device paths.

## 2. What the original evidence says

The probe adds the retained binary32 stage displacements of FLEXPART 11.2. The binary64 sums
reproduce all 144 original heights exactly.

| Original operands | A | B | F |
| --- | ---: | ---: | ---: |
| `M1-TRAJ-280-V2`, 16 equal particles, 4 steps near 10 m | 1.8 µm | 0.002 µm | 42 µm |
| `PHYS-PREC-204-V2` Scenario 8, 1 step near 8.5 km | 0.78 mm | 0 | 0.05 mm |

All candidates select the original layer in every M1 step, including the real crossing of the
interface at 10.047 m. All pass the Z part of the unchanged #204 rule for equal winds. So this
evidence does not separate the formats: it covers one hour near the ground and one single step.

## 3. Storage is not use

A more precise state helps only where a consumer can see it.

- **Projection.** FLEXPART itself converts the height to binary32 before it samples the wind
  (`advance_mod.f90:362-372,512-520`, traced in [#204](transport-precision-204.md)). An
  unchanged sampler with B has the same rounding of up to half a spacing. This error does not
  accumulate.
- **Effect on transport.** For an explicit wind shear of 0.01 1/s the height error moves a
  particle horizontally. Over 48 h the largest value is 130 m for A, 13 m with the M1 median wind,
  2.6 m for F, and 0.08 m for B **with an unchanged binary32 sampler**. For scale: a grid cell of
  0.25 degrees is 28 km.
- **Level weights.** The largest error of the vertical weight over all accumulation cases falls
  from 1.2e-2 (A) to 2.9e-6 (B, projected). Local differences `z - level` on the split words
  improve B only to 2.4e-6. A native sampler takes the same time but gives almost no
  benefit, and it would move away from the original.
- **Discrete decisions.** 24 cases cross layer interfaces, the mixing height and the model top
  in 64 equal steps, 1536 decisions in total. Wrong against binary64:

  | | A | B | C 1/128 m | F |
  | --- | ---: | ---: | ---: | ---: |
  | comparison on the stored words | 270 | 2 | 5 | 201 |
  | comparison on the binary32 projection | 270 | 46 | 43 | 213 |

  All errors of A come from steps below one spacing. With steps of 10 spacings and more A
  decides like binary64. B with projection is wrong only in the steps next to the threshold.
  Exact neighbours of all thresholds are decided correctly, except one by F, whose grid cannot
  represent the interface at 10.047 m. Ground: the kernels clamp with an exact zero in every format.
- **Predicates should use the stored words** after a migration, at least for the model top and
  the reflection at the mixing height. This costs one integer comparison more.

## 4. Cost on the device

One dispatch updates 1,000,000 resident 96-byte records: predictor, upper placement, corrector,
upper placement, ground. NVIDIA GeForce MX150, Vulkan, driver 582.42. 32 updates per sample
without readback, 4 s of warm-up, 12 interleaved samples, median of three processes. Time is
from submission to completion; an empty submission takes about 0.1 ms, or 0.004 ms per update. The
adapter was used exclusively.

| Format | Update [ms] (relative to A) | Updates/s | Update and projected sample [ms] | Update and native sample [ms] |
| --- | ---: | ---: | ---: | ---: |
| A | 2.75 (1.00) | 364 million | 3.27 (1.00) | – |
| B | 4.11 (1.49) | 244 million | 4.67 (1.43) | 4.65 (1.42) |
| B, adjacent words | 2.65 (0.96) | 377 million | 3.17 (0.97) | 3.14 (0.96) |
| B, branched carry | 4.10 (1.49) | 244 million | – | – |
| B, heights at band edges | 4.11 (1.49) | 244 million | – | – |
| B, branched, heights at band edges | 4.10 (1.49) | 244 million | – | – |
| C 1/128 m | 4.10 (1.49) | 244 million | 4.68 (1.43) | – |
| C cm | 4.11 (1.49) | 244 million | 4.67 (1.43) | – |
| D | 4.17 (1.52) | 240 million | 4.73 (1.45) | – |
| D with barrier | 4.17 (1.51) | 240 million | 4.70 (1.44) | – |
| F | 2.77 (1.01) | 361 million | 3.26 (1.00) | 3.25 (0.99) |

The samples of one row spread by at most 1.2 %. An earlier complete campaign without the adjacent
row gave the same times within 1 %.

- **The place of the second word costs, not the arithmetic and not the word itself.** With the
  second word in `time_split` all two-word formats need the same time within 2 %, although their
  operation counts differ. With the same arithmetic and the second word in the first 32 bytes of
  the record, B is not slower than A.
- **Likely reason, not proven here:** the kernel already touches the first and second 32 bytes
  (height and flags, wind). `time_split` adds an access to the third 32 bytes. The 4 % advantage
  over A is reproducible but unexplained; do not count on it.
- **No branch divergence.** A conditional carry and a carry by `floor` and `select` take the same
  time, also when all heights lie at a band edge and the lanes take different sides.
- **What the adjacent row does not show:** it exchanges the second word with `cell_y`, which this
  kernel does not read. Production reads `cell_y`, so this exchange is no layout proposal. A real
  layout must move a cold word, for example a mass, out of the first 32 bytes.
- **In relation to production:** moving 1,000,000 particles takes 19.9 ms per step on the same
  adapter ([V2 benchmark](../benchmarks/integrated-transport-v2.md)). The distant word costs
  1.36 ms in this kernel, the adjacent word nothing. Production has several kernels with other
  access patterns, so neither number is an estimate of a step.

Operations of one addition in WGSL source, before optimization:

| | A | B, C 1/128 m | C cm | D | D with barrier | F |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| binary32 add, subtract, multiply | 1 | 4 | 7 | 10 | 10 | 1 |
| round, floor, compare, select, convert | 0 | 7 | 6 | 0 | 0 | 2 |
| integer add or XOR | 0 | 3 | 3 | 0 | 5 | 1 |

## 5. Range and packing

- **A 16-bit metre index is too small.** The highest level of the M1 case is at 76551 m. `u16`
  ends at 65535 m and `i16` at 32767 m. An early fixed-point prototype with 2^-15 m wrapped there.
- Core WGSL has no 16-bit integers. A packed index saves nothing while the offset needs its own
  32-bit word. The only useful packed form is F, which holds index and fraction in one word.
- F has ±131 km and 61 µm everywhere. A is finer below 512 m, equal up to 1024 m, coarser above.
  Particles near the ground and in the boundary layer would lose precision, so F is no
  general replacement. Its advantage is the free gain above the boundary layer.
- B holds ±2^31 m. A conversion from binary32 is defined for displacements below 2^31 m; the
  existing finite checks and the upper placement run before a larger value could be stored.
  C 1/128 m projects without double rounding up to 131 km.

## 6. Particle layout and #162

`pad0` holds the logical identity since #168 and is not available. Audit of the other words at
this revision:

| Word | Use | Free for a height? |
| --- | --- | --- |
| `time_split` (byte 76) | Always zero. No shader and no production host code reads or writes it. | yes |
| `timestep` (byte 68) | Always zero. Same result. | yes |
| `class` | Set at release, read by no kernel | only with a decision on particle classes |
| `vel_u`, `vel_v`, `vel_w` | Written by the corrector, read by no kernel; tests and reports read them | only with a change of the evidence |
| `time_mem`, `release_point` | Read by release admission on the host | no |

- **A 96-byte solution exists.** B can take `time_split` without a new stride, so memory does not
  grow. At its present place this word is the slow case of section 4. A reordered record of
  96 bytes avoids that, but moves other fields too. Both give up the reserved field of FLEXPART's particle splitting, which is not implemented.
- A 100-byte record is legal in WGSL (all members have 4-byte alignment) but costs 4 MB per
  million particles in every copy of the population and breaks the tested multiple of 16.
- **Hot part for #162:** advection and fused turbulence read or write position (3), cell (2),
  flags, turbulent velocity (3), `cbt` and identity: 11 words or 44 bytes. B makes it 12 words or
  48 bytes (+9 %, 4 MB per million particles, 40 MB for 10 million). 48 bytes is a multiple of 16,
  so a hot record of 44 bytes would probably be padded to this size anyway.
- **Recommendation for #162:** benchmark the hot record with 48 bytes, reserve the twelfth word
  next to the height, and do not fill it with other state.

Consumers of a migration: writers are release and injection, the predictor and corrector,
`langevin_fused.wgsl`, `langevin.wgsl` and `convective_mixing.wgsl`. The
query kernels, Hanna, CBL, dry deposition and gridding can read a projection. Compaction and the
release copy move whole records. Host readback, output, sorting and reports need one decoder.
Predictor, corrector, query kernels and `particles/mod.rs` are bound to the M1 registration.

## 7. Why retain, and when to migrate

- **No requirement fails.** #204 and #375 retain binary32 for their envelope, and #292 has no
  registered trajectory limit. This study cannot create one.
- **The benefit is certain but small.** With M1-scale winds the error after 48 h is millimetres to
  centimetres in height and metres in the horizontal.
- **The migration cost is certain, the device cost is avoidable.** A migration changes the ABI and
  all writers of the height at once and needs new evidence for the bound M1 sources. In today's
  record it also takes the slow place. With a new layout the device cost can disappear.
- **Long runs change the balance.** For constant displacements the error grows linearly: 21 days
  are 10.5 times 48 h, so 15 mm become about 0.15 m at 8.5 km, and the worst case at 20 km about
  1.6 m. Turbulence adds more additions per step, up to four substeps.

Migrate to B when one of these is true:

1. a registered contract (#292 or a successor) requires a height error below the bound of A for
   its duration and height, or
2. #162 introduces a new hot record anyway. Then the second word can lie next to the height, where
   this study measured no cost, and the sources need new evidence in any case. The integrated
   benchmark of #162 must confirm the cost.

### Follow-up issues, only after one of these triggers

1. **Contract:** canonical form, carry with the #538 rule, range, encoding, projection and
   comparison of B as one WGSL file and its Rust counterpart, with the cases of this record.
2. **Layout:** the place of the second word, decided together with #162 and its benchmark.
3. **Transport writers:** predictor, corrector, turbulence, reflection and release in one step,
   because mixed formats are not possible. Includes the maintainer decision on the M1 binding.
4. **Readers and output:** projection for all other kernels, decoder for host and reports.

Independent of a migration: any vertical split must prove the #538 edge case first.

## Limits

- One hardware adapter. The bits also agree on the DX12 software adapter, but its speed says
  nothing about hardware.
- The displacements are given. Production computes `z + w * dt` in one expression, which a
  device may contract. The benchmark checks this form against the host to within 2 mm, not to the bit.
- The cost kernel has no wind field, status or horizontal update. It isolates the height and
  exaggerates its relative share.

## Reproduction

Audit the original record offline from the current checkout. The auditor reads the recorded WGSL
blobs from Git and needs commit `02200486b686d1e9fb4626da06a57b7687b0c32b` locally.
For a shallow checkout, fetch that commit with
`git fetch --depth=1 origin 02200486b686d1e9fb4626da06a57b7687b0c32b` before auditing.

```bash
python scripts/benchmarks/vertical_coordinate.py audit
python scripts/benchmarks/test_vertical_coordinate.py
```

The original probe, host checks, campaign driver and record writer are available in a detached
worktree at the measurement revision. Run the historical commands from that worktree:

```bash
git worktree add --detach ../vertical-coordinate-405 02200486b686d1e9fb4626da06a57b7687b0c32b
cd ../vertical-coordinate-405
cargo build --release --bin vertical-coordinate-probe
python scripts/benchmarks/vertical_coordinate.py run --probe target/release/vertical-coordinate-probe \
  --output "$FLEXPART_DATA_ROOT/Target/issue-405/<new-directory>" --lock <shared-lock-directory>
python scripts/benchmarks/vertical_coordinate.py record --raw "$FLEXPART_DATA_ROOT/Target/issue-405/<new-directory>"
cargo test --bin vertical-coordinate-probe
```

`numerics` alone runs in seconds on any adapter (`FLEXPART_GPU_SOFTWARE=1` selects a software
adapter). `run` needs `nvidia-smi` and stops if another compute process uses the adapter.
