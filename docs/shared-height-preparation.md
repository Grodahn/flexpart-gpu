# Shared-height U/V preparation (#184)

This stage proves scoped U/V meteorology preparation only. It does not adopt
prepared fields in #76/#171 queries, modify interpolation, prepare W, or prove
production advection parity. The existing nonuniform-stencil rejection remains.
Scientific authority is the direct pinned #118 oracle described in
[the research decision](research/shared-height-118.md).

`gpu::shared_height::SharedHeightSource::upload` validates an immutable #29
Snapshot against its opaque #30 runtime view, then explicitly uploads physical
bottom-to-top lanes. Each lane contains AGL height, U, V and local pressure.
Artificial ground is exactly zero with required U10/V10 values. The source
records snapshot, geometry, coordinate, time, grid, input and device identities.
The snapshot identity comes from an `IdentifiedSnapshot`, or a plain `Snapshot` is
hashed for the check against the runtime view (#486).
There is no new hypsometric calculation, CPU remapping or intermediate readback.

`SharedHeightPreparer::initialize` selects the first column with surface
pressure strictly above 100,000 Pa in the pinned x-fastest scan and copies
the existing #30 AGL heights plus ground into a run-lifetime device target.
The [#272 direct ERA5 comparison](research/m1-rebaseline-11.2-325.md)
extends the #118 first-cell proof to the original 65 × 41 grid. This route
requires a regional, nonpolar mother grid at first load. The initial source,
selection rule and target resource identity are available before execution.
The original #118 first-cell metadata retains its expected target bytes and
hash. For later columns the selected index and height bytes are resident;
the validation checkpoint records their observed values and target SHA-256.

`prepare` encodes the pinned endpoint and strict interior remapping into two
immutable f32 scalar field resources in x-fastest `[target-level,y,x]` order.
The returned owner retains both source and target through `Arc`; clones share
resources rather than overwrite them. Retain the prepared owner through the
final submitted consumer. The target additionally retains its initial source.
The native upload itself is needed only until U, V and W are prepared. See the
[release after completion](shared-height-w-preparation.md#release-of-the-native-uploads).
Separate prepared owners hold both meteorological bracket members; an adjacent
bracket may reuse a member only after `require_reuse` confirms its exact source,
geometry, fields, time, target owner and device. Changed sources require a new
preparation against the retained run target. Native/target counts must match.

All encoding uses a caller-owned encoder. Initialization and preparation do
not submit, poll, wait or map. The composition owner remains responsible for
submission, scoped device errors and the final status checkpoint. Buffer sizes,
binding limits, dispatch counts and u32 indexing are checked before allocation.
Pipeline construction captures validation, internal and out-of-memory errors.

Target status starts with the existing u32 status code. The second word
contains the selected flat column on success. Preparation status is one u32
per column. Zero is unexecuted, one is pending, two is valid, three is an
invalid prerequisite or geometry, and four is a nonfinite result. A grid
with no qualifying column returns target status three and no selected column. Every consumer must require target
status two and all columns it consumes to be two. A failed source is not accepted
even when some output words were written. Status remains device-resident; the
test consumer demonstrates this handoff in one encoder and one submission.
Readbacks occur only at the explicit final validation boundary.

Unsupported: W in every form, restarts, nesting, global/polar routes, pressure
selection fallback, face staggering, changing
grid/vertical-coordinate definitions, unequal native/target counts, malformed or
nonfinite inputs, resource/device mismatches, and device limit violations.
Transport top-boundary physics, ingestion, ASL conversion and production
consumer adoption remain with their owning issues.

Verification uses `cargo test --test shared_height_gpu -- --test-threads=1`.
The required device tests never skip absent adapters. Set
`FLEXPART_GPU_SHARED_HEIGHT_ORACLE` to a freshly regenerated #118 `report.json`
to bind comparison to that executable and raw output. All 64 U/V values (two
times, both x/y rows, four levels) use #80's finite combined tolerance. The
generic execution-evidence comparison additionally applies its stricter OR
policy; it does not replace the combined row check. Reports, exact serialized
inputs, differences, source/target identities and adapter/shader/oracle hashes
are written to `target/ci-gate/shared-height-gpu/` or the explicitly selected
`FLEXPART_GPU_SHARED_HEIGHT_EVIDENCE` directory. The checker rejects missing
rows, execution, provenance, changed hashes or finite tolerance failures.
The audit also compares every canonical U/V, surface and geometry-driving field,
hybrid coefficient and source time with the direct driver's decoded inputs.
Self-consistent candidate hashes cannot replace input equivalence. Adapter
classification, complete comparison counts/metrics, physical metadata and the
exact serialized target-identity preimage are checked before accepting evidence.
