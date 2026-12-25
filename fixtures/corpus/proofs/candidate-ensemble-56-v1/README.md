# Real candidate ensemble executions (#56)

Executions of 2026-12-25 with candidate revision `f9b27f71f37c6b7ff5c5d863cf77efeb62014cc2`, made
with `scripts/corpus/candidate_ensemble.py`. The adapter was `llvmpipe` (Vulkan, CPU), so this is
**software WGSL evidence and no hardware evidence**. The
[contract](../../../../docs/candidate-ensembles.md) explains the fields.

| Directory | Case and selection | Members | Result |
| --- | --- | --- | --- |
| `declared/` | WIND-UNI-002-FP112, declared | ten Philox identities | complete; all 45 pairs differ |
| `repeated/` | the same request again | ten Philox identities | complete; every member bit-identical, with the same execution identity |
| `leading-subset/` | WIND-UNI-002-FP112, `--leading 2` | the first two identities | complete, and named as a subset of ten |
| `deterministic/` | ADV-ANA-001-FP112, declared | one run without identity | complete; isolated advection kernel |
| `failed/` | WIND-UNI-002-FP112, `--adapter hardware` | one run | incomplete; the machine has no hardware adapter |

`declared/`, `repeated/`, `leading-subset/` and `deterministic/` hold the index and the #53 run
manifest of every member, `characterization.json` holds the member comparison and the result of
#54 and #55, and `repeated/` holds the exact comparison with `declared/`.

`raw/seed_000.json` is the raw output of member `seed_000` of `declared/`. The other raw outputs
are not retained; the run manifests hold their hashes.

This shows execution identity and repeatability of the diagnostic path. It does not show
statistical independence, production full physics or parity with FLEXPART.
