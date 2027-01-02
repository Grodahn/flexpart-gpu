# Logical particle identity and Philox addressing (#168)

The candidate stochastic identity is still supplied by the #51 case manifest.
`CandidatePhiloxIdentity` derives the seed-indexed key and base counter according
to its declared derivation (`wrapping_add_key0_v1` or `reuse_base_identity_v1`).
The oracle stochastic identities have their own namespace.

## Resident identity

The complete ordered release population defines a zero-based contiguous logical
index. Release ordinal and member index determine that index by the prefix sum
of the preceding release counts. This agrees with #169's `LogicalParticleInit`.
The resident particle word is index + 1, with zero reserved for unassigned
diagnostic or empty slots. The 96-byte particle layout and all other fields
retain their offsets. GPU movement and compaction copy the complete particle;
physical slot numbers still address storage and associated per-slot fields.

`LogicalParticlePopulation` admits 1 through 2^31 logical members. This is the
runtime addressing bound; #169's allocation policy and its larger host-only
numerical bounds are independent. `ParticleBuffers::from_logical_particles`
validates active identities and retains the complete population, independently
of resident capacity. Canonical forward and receptor initialization use this
explicit mode. Existing isolated diagnostic buffers retain physical-slot RNG
addressing when constructed without logical population metadata.

## Version `logical_population_v1`

Previously the Langevin, fused Hanna/Langevin and mega particle-step shaders
used their physical invocation index to offset a Philox counter, and dispatch
size determined the next base counter. Their production random calculations
now use the stored logical index. Standalone Philox sampling remains a direct
counter diagnostic. The CPU Langevin implementation remains a slot-ordered
migration diagnostic.

For fixed run population N, fixed vertical substeps (1–4), and integration step
s, turbulence reserves B = 1 block per particle for 1–2 substeps or B = 2 for
3–4 substeps. The exact counter is the #51 base plus
`s * N * B + logical_index * B + block`, with 128-bit carry. Draw lanes remain
as in the existing kernels. For a full unreordered population this preserves
the previous key, counter and draw mapping, including the next step base. The
complete population stride is used even for a sparse dispatch or cohort.
Every cohort of the same step receives the same step base; only one complete
population advance is committed per step. Cohort scheduling belongs to #163.

The supported step indices are 0 through 2^32 - 1. N * B is at most 2^32,
so turbulence offsets occupy at most [0, 2^64). The initial release sampling
process is separately reserved at offset 2^64 with one block per logical
member, step zero. The turbulent start velocity of a release (#650) is the third
process: offset 2 * 2^64, one block per logical member, step zero. The turbulence above the boundary layer
(#643) is the fourth: offset 3 * 2^64 + s * N + logical_index, one block for each member and step, drawn
only by particles that start the step above the layer. At most (2^32 - 1) * 2^31 + 2^31 - 1 < 2^63, so it
ends before 4 * 2^64. Offset 4 * 2^64 belongs to the
[diagnostic local steps](research/timestep-local-steps-630.md) of #630, which no production build has (owner
`src/gpu/timestep_local_steps.rs`, removal #685). Distinct supported particle, step, block and process
coordinates therefore map injectively into the Philox counter for a fixed
candidate identity, even when adding the base wraps modulo 2^128.

## Evidence

`cargo test --lib test_logical_particle_rng_survives_device_repack_and_cohorts -- --nocapture`
uses the pinned WIND-UNI-002 seed identity with both the separated and fused
Langevin routes on a real WebGPU adapter. It compares
exact particle state bits for full logical order, legacy slot order, permuted
order, GPU-repacked active particles, and three artificial cohorts, with one
and two Philox blocks per member. It prints machine-readable records of the
candidate identity, addressing version, adapter, logical IDs, counters, GPU
uniform bits and particle state bits. The address boundary test covers maximum
supported ranges and process separation. Stochastic corpus output declares the
address version; deterministic output retains its existing schema.


The migration check runs the same nine synthetic candidate cases at seed zero
from the pre-change main revision and this implementation. The particle output,
scientific metrics and inventory fields must compare exactly, after excluding
the candidate revision and the new stochastic address-version field.
