# M2, scalable deterministic transport: verdict for the maintainer

**Recommendation: ready for formal acceptance, but only with the performance exception stated.** The scaling work is complete. One registered performance gate stays failed. The existing exception covers only the launch of #614, so the maintainer must decide whether it also covers M2.

No issue lists the criteria of M2 in one place. This verdict uses the plan of phase D and the gates of phase F in [#154](https://github.com/Grodahn/flexpart-gpu/issues/154).

## Deterministic scaling: complete

| Package | State |
| --- | --- |
| #611 dataset, #612 runner | complete |
| #613, 48 h, 50 million particles | [complete](europe-48h-50m-613.md), two processes, sustained load (90 % active) |
| #614, 21 days, 50 million particles | [accepted](europe-21d-50m-614-result.md), one process, all 2,017 boundaries closed, **load not sustained** (21.6 % active) |
| #573, #662, #663, #618 | adopted, each in its registered scope |
| #615, 100 million particles | optional, not run, no condition |

## Performance: open

| Item | State | Owner |
| --- | --- | --- |
| Phase F, time of the stage B point (+11.08 %) and of three batches (+7.69 %), limit 5 % | **FAIL**, [measurement](m2-phase-f-integration-v1.md) unchanged | #810 |
| Weather stops the transport for 54 % of the 21 days | not solved | #167 |
| Cost of the transport, cost of empty slots | not solved | #818, #161 |
| Sustained load over many days | not shown | #666 |

#154 stays open for this work.

## Not part of M2

Turbulence and PBL (M3, #807), deposition, concentration output, the full-physics workload #116, cohorts with full physics (#163), and other graphics cards. M2 is no parity claim beyond the five registered cases of [M1](../research/m1-acceptance-263.md).

## Before the acceptance

1. Merge the pull request with this evidence. Then close #614.
2. Decide whether M2 is accepted with the failed time gate, with #810 open.
