# Native mass closure of six FLEXPART 11.2 originals (#564)

Original executions of 2026-12-25 with revision `d511c8cf8877a7fd1e57c48308706d0930687a62` in
`resolute-eccodes-2.34.1`, made with `scripts/run-corpus.sh oracle CASE`. The stochastic cases use
the seedable instrument with identity 1. The [evaluation contract](../../../../docs/evaluation.md#native-particle-masses-of-the-original-564)
explains the rules.

| Case | Particles | Released | Relative residual at 3600 s | `INV-MASS-CLOSURE` | Still `BLOCKED` in the #54 gate |
| --- | ---: | ---: | ---: | --- | --- |
| ADV-ANA-001-FP112 | 1024 | 1024 kg | 0 | `PASS` | `INV-ANALYTIC-UNIFORM-ADVECTION` (`NO_VERSIONED_THRESHOLD`) |
| WIND-UNI-002-FP112 | 1000 | 1 kg | 4.75e-8 | `PASS` | none |
| WIND-SHEAR-003-FP112 | 1000 | 1 kg | 4.75e-8 | `PASS` | none |
| PBL-STABLE-004-FP112 | 1000 | 1 kg | 4.75e-8 | `PASS` | none |
| PBL-NEUTRAL-005-FP112 | 500 | 1 kg | 4.75e-8 | `PASS` | none |
| PBL-UNSTABLE-006-FP112 | 1000 | 1 kg | 4.75e-8 | `PASS` | none |

The limit is the unchanged `MASS_BUDGET_CLOSE` (1e-5). The residual is the binary32 rounding of the
native particle mass. No particle was terminated. The originals write particles at the end only
(`IPOUT=2`).

- **Only the output changes:** each case also ran with `MASS=.false.`, using the runner of revision
  `bdef77e1`. Both runs have equal `grid_conc_*` bytes at 1800 s and 3600 s. All native particle
  variables have equal values, among them the particle ids, `lon`, `lat`, `z` and their time averages
  at 3600 s. Consumed inputs differ in `PARTOPTIONS` and in the hashes of repository tools.
- **1024 kg reference:** `forward-mass-v2-corrected.json` is the transcript of the retained
  [`forward-mass-v2`](../forward-mass-v2/report.json) output: 1024 kg at 1800 s and at 3600 s.

Each case directory holds the transcript and both run manifests. The other native files stay in the
shared data root; the run manifests hold their hashes.

This shows that the original keeps its mass in these runs. It shows no parity with the candidate,
and nothing about deposition or decay.

## Repeat

Offline: `python scripts/corpus/native_mass_closure.py verify`.

With Docker, make one run per case, and the control runs with a checkout of `bdef77e1`:

```bash
scripts/run-corpus.sh oracle ADV-ANA-001-FP112
scripts/run-corpus.sh oracle WIND-UNI-002-FP112 --seedable-mode identity 1   # same for the other four
python scripts/corpus/native_mass_closure.py record --on RUN... --off CONTROL_RUN... --output NEW_DIRECTORY
```

`RUN` is the directory that the runner prints as `Oracle execution evidence`.
