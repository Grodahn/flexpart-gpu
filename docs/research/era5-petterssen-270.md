# ERA5/ETEX production Petterssen admission (#270)

**BLOCKED at shared-height target initialization.** The four offline #264
handoffs passed the #266 original-reader and #30 geometry checks. All four
fail the current #184 regional mother-grid admission predicate on the
original 65 × 41 grid. The predicate requires surface pressure strictly
above 100,000 Pa at `(x=0, y=0)`, the southwest grid point (8°W, 43°N).
The [stage report](era5-petterssen-270.json) records the verified inputs and
the blocked execution stages.

| Approved analysis (UTC) | Pressure at `(0,0)` (Pa) | First column above 100,000 Pa `(x,y)` | Pressure there (Pa) |
| --- | ---: | --- | ---: |
| 1994-10-23 21:00 | 95926.390625 | `(44,0)` | 100344.890625 |
| 1994-10-24 00:00 | 96023.2734375 | `(44,0)` | 100466.2734375 |
| 1994-10-24 03:00 | 95968.109375 | `(44,0)` | 100518.109375 |
| 1994-10-24 06:00 | 95959.8515625 | `(44,0)` | 100635.8515625 |

The audit hashes each #264 typed snapshot and motion file, then independently
decodes the #266 reader envelope and checks the original reader slots. The
pressure used here is parameter 134 from the same `fort.15` as prepared
interface W. The canonical array starts at the southwest corner because
the source latitude scan is reversed. All 2,665 pressure values per snapshot
agree exactly with the corresponding decoded values rounded to binary32.
The two earlier analyses lack the required original-reader evidence.

FLEXPART 11.1 at `c70586c2b7f5258850705325881c61f557ea9bd8`,
`verttransform_mod.f90:296–353`, selects the first column with `ps > 100000`
in ascending y, then x order and derives the run-owned AGL levels at that
column. The first qualifying column is 3°E, 43°N for every approved member.
The [#118 source trace and direct experiment](shared-height-118.md) and
[#184 production contract](../shared-height-preparation.md) only establish
device adoption for an initial selection at `(0,0)`.

## Canonical path and dependencies

1. The [#237/#253 native profile](../../src/io/era5_etex/native.rs) validates
   the original model input. The [#264 replay](era5-eta-w-handoff-264.md)
   binds its typed #29 snapshot and interface motion to the prepared
   `fort.15` and original ancillary data. Its pressure comes from `fort.15`
   parameter 134. Its offline snapshot contains geometry-driving fields.
   The production handoff also needs model U/V and ancillary U10/V10 from
   the approved source lineage on the same grid and times.
2. `reconstruct_vertical_geometry_with_motion` in the [#30 facade](../../src/meteorology/vertical.rs)
   derives the runtime geometry and upward-positive interface W.
   `SharedHeightSource::upload` and `SharedHeightPreparer::initialize` in the
   [#184 owner](../../src/gpu/shared_height.rs) feed the run-owned height
   target. Its host preflight currently rejects the real pressure at `(0,0)`.
   The [existing WGSL initializer](../../src/shaders/shared_height_uv.wgsl)
   is scoped to the same selection.
3. On an admitted source, the same target feeds `SharedHeightPreparer::prepare`
   and `SharedHeightWPreparer::prepare` in the [#188 W owner](../../src/gpu/shared_height_w.rs).
   `CanonicalMeteorologyBracket::from_shared_height_vector` and
   `resolve_step_times` in the [#173 bracket](../../src/simulation/timeloop/meteorology.rs)
   carry the prepared vector and select the current and predicted times.
4. The [forward preparation entry](../../src/simulation/timeloop/forward/meteorology.rs)
   `ForwardTimeLoopDriver::prepare_canonical_meteorology` prepares the owner
   for the [ordinary forward `run_timestep`](../../src/simulation/timeloop/forward/timestep.rs).
   Its [operator encoder](../../src/simulation/timeloop/forward/operators.rs)
   invokes `ResidentAdvectionStep::encode` in the [Petterssen consumer](../../src/gpu/advection_resident.rs),
   with [#76 composition](../../src/gpu/meteorology.rs) and
   [#171 resident queries](../../src/gpu/meteorology/resident.rs).

The first prerequisite is an oracle-backed extension of #184's existing GPU
initializer for a first qualifying column after `(0,0)`. A focused proof
should call the pinned `verttransform_init` on this exact grid and pressure
representation, then compare the selected column and all target AGL levels
against device output. A test with competing qualifying columns must
distinguish y-then-x first match from a maximum-pressure selection. The target
must keep its source identity and remain the same for subsequent met members.
The no-qualifying-column branch has a separate proof obligation.

The [ordinary forward operator chain](../../src/simulation/timeloop/forward/operators.rs)
also always encodes Hanna/Langevin once advection is reached. The
[meteorology preparation](../../src/simulation/timeloop/forward/meteorology.rs)
prepares PBL inputs even if `FLEXPART_GPU_PBL_CPU` selects host diagnostics.
The deterministic run requires an explicit advection-only mode in the same
driver, which skips PBL/turbulence preparation and dispatch, rejects active
unsupported processes and preserves the default driver behavior. Verify that
mode separately before using it as #270 acceptance evidence.

## Replay

Follow the [#266](era5-reader-envelope-266.md#replay) and
[#264](era5-eta-w-handoff-264.md#replay) recipes with the four approved times
and a shared `FLEXPART_DATA_ROOT`. From the repository root, set `PYTHONPATH`
to `scripts/etex`, `ETEX_READER_REPLAY` to the #266 reader output directory,
`ETEX_RAIN_REPLAY` to its prepared rain directory, `ETEX_VERTICAL_REPLAY`
to its `vertical` output directory, and `ETEX_W_HANDOFF` to the #264 handoff
directory. Run the following Python with the same ecCodes and NumPy
dependencies as the #266 checker. Standard output is a JSON stage report.
Exit code 2 denotes the reproduced block. Input or comparison errors raise
an exception before a blocked report can be emitted.

```python
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess

import numpy as np
from check_reader_envelope import compare, decode_inputs, digest, require

receipts = Path("fixtures/etex")
handoff_file = receipts / "eta-w-handoff-v1/handoff-manifest.json"
reader_manifest = receipts / "reader-envelope-v1/run-manifest.json"
reader_file = receipts / "reader-envelope-v1/comparison.json"
handoff = json.loads(handoff_file.read_bytes())
reader = json.loads(reader_file.read_bytes())
require(digest(reader_manifest) == handoff["original_reader_manifest_sha256"], "Reader manifest mismatch")
require(reader["state"] == "PASS" and reader["cases"].keys() == handoff["cases"].keys(), "Reader scope mismatch")
require(handoff["pressure_representation"] == "same_fort15_parameter_134_pa", "Unexpected pressure representation")
cases = {}
for case, receipt in handoff["cases"].items():
    native = Path(os.environ["ETEX_VERTICAL_REPLAY"]) / f"run-{case[6:8]}-{case[8:10]}"
    envelope = Path(os.environ["ETEX_READER_REPLAY"]) / case
    prepared = Path(os.environ["ETEX_W_HANDOFF"]) / case
    rain = Path(os.environ["ETEX_RAIN_REPLAY"]) / f"flux{case}"
    fort, surface, slots = native / "fort.15", envelope / "surface.grib", envelope / "complete.float32"
    snapshot, motion = prepared / "snapshot.json", prepared / "motion.json"
    for path, key in [(snapshot, "snapshot"), (motion, "motion"), (fort, "fort15"), (slots, "reader_slots")]:
        require(digest(path) == receipt[f"{key}_sha256"], f"Handoff hash mismatch: {path}")
    for path in (fort, surface, slots, rain):
        require(digest(path) == reader["cases"][case]["sha256"][path.name], f"Reader hash mismatch: {path}")
    fields, pv = decode_inputs(fort, rain, surface, datetime.strptime(case, "%Y%m%d%H"))
    compare(fields, pv, slots)
    pressure = fields[134, 1].reshape(41, 65)[::-1].ravel().astype("f4")
    source = next(f for f in json.loads(snapshot.read_bytes())["fields"] if f["id"] == "surface_pressure")
    require(source["shape"] == [65, 41] and np.array_equal(pressure, np.asarray(source["values"], dtype="f4")),
            f"Canonical pressure mismatch: {case}")
    qualifying = np.flatnonzero(pressure > 100_000)
    require(pressure[0] <= 100_000 and qualifying.size > 0, f"Unexpected admission result: {case}")
    index = int(qualifying[0])
    cases[case] = {"southwest_ps_pa": float(pressure[0]), "first_eligible_xy": [index % 65, index // 65],
                   "first_eligible_ps_pa": float(pressure[index])}

print(json.dumps({
    "schema_version": 1,
    "issue": 270,
    "state": "BLOCKED",
    "candidate_revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
    "handoff_manifest_sha256": digest(handoff_file),
    "reader_comparison_sha256": digest(reader_file),
    "oracle_revision": "c70586c2b7f5258850705325881c61f557ea9bd8",
    "stages": {
        "approved_source_and_30_handoff_receipts": "PASS",
        "independent_reader_and_surface_pressure_check": "PASS",
        "shared_height_target_admission": "BLOCKED",
        "canonical_time_bracket_samples": "BLOCKED",
        "forward_petterssen_device_execution": "BLOCKED",
    },
    "dependency": "Oracle-backed #184 regional target selection beyond (0,0)",
    "initializer_pressure_threshold_pa_exclusive": 100000,
    "cases": cases,
}, indent=2))
raise SystemExit(2)
```

The existing #184 device-backed guard regression exercises the pressure
predicate with controlled inputs at 100,000 Pa and below it:

```text
cargo test --test shared_height_gpu test_shared_height_negative_inputs_and_ownership -- --exact --nocapture --test-threads=1
```

The pressure audit and guard regression establish the block before an ERA5
run can produce a shared target, a sampled bracket or a particle-state result.
