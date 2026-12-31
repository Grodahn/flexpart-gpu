# Common turbulent release state for the timestep comparison (#635)

Prerequisite of the controlled comparison in [#630](turbulence-timestep-630.md). FLEXPART 11.2
`d511c8cf8877a7fd1e57c48308706d0930687a62`, `eta=no`,
[resolute-eccodes-2.34.1](../reference-environment.md), CTL 5, CBLFLAG 0.

**Result.** Nine released particles have one declared start state: three #500 profiles, each at 0.2, 0.5
and 0.8 of the mixing height. The original and the device return the same start records, bit for bit, for
two #630 schedules. The state that `Particle::new` gives today is rejected for all nine.

Evidence level: isolated original routine, and candidate particle buffers with the production turbulence
kernel on a software adapter. No ensemble, no parity verdict, no production initialization
([#650](https://github.com/Grodahn/flexpart-gpu/issues/650)).

## What the original does

`timemanager_mod.f90:471-478` calls `init_particle` at the release time and before the first `advance`.
For a height in the PBL, `initialise_mod.f90`:

1. sets `icbt = 1` (705) and draws a table index with `ran3` (707);
2. takes the largest mixing height of the surrounding grid points and both analyses, and interpolates
   u*, w* and L (734-753);
3. calls `hanna` at the release height (769);
4. stores `u = eta1*sigu`, `v = eta2*sigv` and, with CTL >= 0.1 and CBL off, `w/sigw = eta3` (779-781);
5. proposes the first step from `tlw`, h/(2|w|) and the slope of `sigw`, at most 600 s, times 1/CTL (799-814).

Nothing in 1 to 4 reads the synchronization interval, IFINE or a step length. CTL enters only the choice
of the branch and the proposal in 5. The proposal is therefore reported beside the state and is not part of it.

`u` and `v` are along and across the mean wind. `windalign` (`turbulence_mod.f90:612-663`) turns them into
grid directions at the end of the interval.

## The handoff

[`handoff.json`](../../fixtures/turbulence/release-state-635-v1/handoff.json), schema
`flexpart-gpu.common-release-state.v1`:

| Part | Content |
| --- | --- |
| Start state | Logical ID, release time [s], height above ground [m], u and v [m/s], w/sigw, sigw [m/s], reflection sign |
| Beside it | Physical w [m/s] and the first step proposal of the original [s] |
| Context | Profile (u*, w*, L, h) of each particle, units, horizontal frame, origin, injection points |
| `canonical` | One text record per particle with the binary32 bits |

- **Origin.** The state is the result of the original `init_particle` with a prescribed Gaussian table:
  the noise that #500 already prescribes, repeated over `rannumb`. It is not written by hand.
- **Injection, original:** `rannumb` before `init_particle`. The state exists when that routine returns.
- **Injection, candidate:** `turb_u`, `turb_v`, `turb_w` and `cbt` in the particle buffer, before the first
  turbulence dispatch.
- **Admission.** `release_state.py admit <file>` requires the exact units, the original `sigw` of the
  profile and height, and w = (w/sigw) sigw. It rejects a missing or different profile, a nonfinite
  value and exchanged physical and normalized velocities. Equal w/sigw counts as equal w only after the profile check.

A consumer must use the declared profiles and a mean wind to +x. The candidate adds `turb_u` and `turb_v`
directly to the x and y wind. Only for this wind direction do both engines mean the same velocity (see Limits).

## Evidence

The rules were committed before the first run:
[`registration.json`](../../fixtures/turbulence/release-state-635-v1/registration.json).

**Original.** A [driver](../../scripts/turbulence/release_state_oracle.f90) calls the unmodified
`init_particle` and then `advance` for each particle, in the order of the time manager. Two independent
links gave equal executables and equal traces ([receipt](../../fixtures/turbulence/release-state-635-v1/oracle.json),
[trace](../../fixtures/turbulence/release-state-635-v1/output.txt)). The trace holds the table indices
and values, the Hanna values, the state and the first proposal.

| Check | Result |
| --- | --- |
| Two schedules: 300 s with 4 substeps (`Baseline`), 30 s with 2 (`M60`), used as LSYNCTIME and IFINE | Equal indices, profiles, states and proposals; different states after `advance` |
| Hanna values against the #500 original | Equal bits |
| Formulas of step 4, replayed in binary32 | Equal bits |
| Default table of the original start, as a separate trace | Same indices, other values |
| w/sigw of the default trace against the first nine particles of the three full [#630 model runs](turbulence-timestep-630.md#original-observations) | Equal in all three |

The last row shows that the driver reproduces the start of a real model run, including the `ran3` sequence.

**Candidate.** The [device test](../../tests/turbulence_release_state_635.rs) writes the state into
`Particle::new` particles, reads it back, and then runs the production kernel on the same buffer for 300 s
with each schedule ([readback](../../fixtures/turbulence/release-state-635-v1/device-software-wgsl.json),
Microsoft Basic Render Driver, D3D12, `software_wgsl`).

| Check | Result |
| --- | --- |
| Start records of both schedules against the declared state | Equal bits, 9 of 9 |
| `sigu`, `sigv`, `sigw` of the device against the original | Within the registered #500 profile rule (1e-4); largest difference 1.1e-5 relative |
| Physical w against the original | Within the registered #500 velocity rule; largest difference 4.5e-6 m/s |
| State after 300 s | Changed in all lanes and different between the schedules |
| `Particle::new` without the injection | Rejected, 9 of 9 |

## Limits and handoff

- **Table index.** `ran3` is also drawn once per particle and synchronization interval in `advance` (160).
  The index does not depend on local steps or substeps. For a particle that is released later it does depend on the
  number of earlier intervals, so arms with different LSYNCTIME get other default numbers. #630 keeps
  300 s for all arms. The prescribed state avoids the question.
- **Horizontal frame.** The isolated kernels here have no counterpart of `windalign`, so the mean wind to +x stays a condition of this
  comparison. In the drivers with canonical weather `turb_u` and `turb_v` are along and across the wind, as in the original
  ([#757](turbulence-wind-frame-757.md#implementation)).
- **Table range.** `gasdev1` limits the original numbers to -3 and 3 (`random_mod.f90`). Particle 8 of the default trace
  has w/sigw = 3 exactly. The candidate generator has no such limit. This matters for the distribution in #650.
- **Reflection sign.** `Particle::new` starts with 1 like the original since
  [#640](https://github.com/Grodahn/flexpart-gpu/issues/640). The zero state is rejected for its velocities, not for its sign.
- Not covered: release above the PBL, CTL < 0.1, the convective closure, nested or polar grids, backward runs.
- For #630 the remaining prerequisites are the input equivalence of the PBL cases (#151) and an entry for separate local and
  outer steps. This state applies to the nine declared inputs, not to the corpus releases.

## Reproduce

```sh
python scripts/turbulence/release_state.py check          # stored evidence, no GPU
python scripts/turbulence/test_release_state.py
python scripts/gate_oracle.py --help                      # group release-state: fresh original
FLEXPART_GPU_SOFTWARE=1 cargo test --test turbulence_release_state_635 -- --nocapture
```

The device test writes `target/ci-gate/release-state-635/device.json`. It runs locally. The offline suite in
CI checks the stored readback, and the technical gate repeats the original.
