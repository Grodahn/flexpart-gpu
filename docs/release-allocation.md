# Release allocation v1 (#169)

Issue #169 owns the mapping from validated release inventories and the
complete logical particle population to the initial mass and nominal release
instant of each logical particle. The contract is the
[allocation module](../src/release/allocation.rs). Its only inputs are the
ordered [`ReleaseSpec`](release-spec.md) list, the bound #10 species table and
a versioned policy. Resident capacity, cohort size, buffer position and
execution order are not inputs.

This is a pure host-side contract with no particle creation, `ParticleStore`
population, GPU upload, cohort scheduling or output accumulation. #27 owns
injection and #163 owns cohort execution. The evidence level is
analytical/unit-level. No production consumer uses the contract yet.

## Invariants

For any partition of the logical population into cohorts, in any order:

| Invariant | Definition | Origin |
| --- | --- | --- |
| Release inventory | For each release and species, `N m` equals the requested kg within the [lane bound](#numerical-representation). The residual is recorded and never moved to a cohort or sink. | FLEXPART: `xmass(i,k)` is the release-total mass (`readoptions_mod.f90:2446-2448`). |
| Species inventory | The sum over releases of each lane stays within the aggregate bound. | Follows from the release invariant. |
| Initial particle mass | Every member of a release carries the same binary32 mass in each lane. Lanes that the release does not list carry zero. | FLEXPART: `mass(ipart,k)=xmass(i,k)/real(npart(i))` for all `nspec` species (`initialise_mod.f90:249-251`). |
| Logical count | The population is the sum of the per-release counts. Each release has at least one member. | FLEXPART: `npart(numpoint)=parts`. Zero is fatal (`readoptions_mod.f90:2449,2460-2467`). |
| Release membership and time | Each logical index has one fixed release and nominal instant. | Candidate decision. FLEXPART has no logical index. See [time](#release-instants). |
| Execution independence | `logical_particle(i)` depends only on `i` and the allocation. A cohort's inventory is its member count per release times the lane mass. No cohort is normalized to the release total. | Candidate decision. FLEXPART has no cohort concept. |

FLEXPART allocates every release's particles in one process and has no
execution cohorts. Cohort independence is therefore an internal candidate
requirement. It does not create any FLEXPART semantics.

## Policy `explicit_release_counts_equal_mass_v1`

- **Counts:** Each release receives exactly `ReleaseSpec::particle_count`.
  This follows the FLEXPART `PARTS` field. The population is the checked sum and
  can be at most `2^53`.
- **Logical index:** Releases occupy contiguous ranges in canonical release
  order. Member `k` of release `r` has index `first(r) + k`. The release
  ordinal equals the existing `release_point`.
- **Species:** One shared population exists per release, as in FLEXPART. Each
  member carries every lane of its release. Separate per-species populations
  are expressed as separate releases with one positive lane each.
- **Mass:** `m = (M as f64 / N as f64) as f32` uses IEEE round-to-nearest-even
  once. Every member has the identical value. There is no remainder
  redistribution.
- **Release instants:** For an instant release, every member is eligible at
  its instant. For a uniform window `[s, e]` of `D` seconds, member `k` is
  eligible at `s + ceil((k + 1) D / N)` whole seconds.

### Release instants

The window rule uses exact `u128` arithmetic. The number of members eligible by
`s + t` is `floor(N t / D)` for every whole second `t` in `[0, D]`, and all `N`
members are released by `e`. This is the cumulative count that the existing M1
scheduler emits at a tick. Execution releases a member at the first sync
boundary at or after its instant, so the assignment does not depend on the
tick grid.

FLEXPART differs. It scales `npart * lsynctime / D` per sync step, halves the
fraction at the window endpoints, scales it by the species-average emission
factor and carries the binary32 remainder in `xmasssave`
(`initialise_mod.f90:191-209`). The number of released particles can therefore
differ from `npart`, and the released inventory with it. The candidate always
releases exactly `N` members. #28 owns parity of the temporal distribution.

### Minimum resolution and rejection

The allocation rejects the whole release list before returning anything. No
prefix of valid releases is accepted. The rejection cases are:

- `particle_count = 0`, nonfinite, negative or all-zero inventories, or an
  invalid window (`start >= end`). `ReleaseSpec::new` rejects these, and the
  allocator checks them again for deserialized evidence.
- A positive lane whose `m` is not a normal binary32 value. This covers
  underflow, subnormal values and overflow. WGSL may flush subnormal operands
  to zero, which would silently drop inventory. The error reports the
  quotient and the count, so the configuration can be corrected. The allocator
  never lowers the count automatically, because that would change the logical
  population.
- Species not bound to the run table, a wrong lane, a duplicate release ID or
  an empty release list (`validate_release_bindings`). Activity inventories
  are rejected because v1 defines no activity-to-mass conversion.
- More than `2^53` logical particles in total, or more releases than the
  `i32` release-point layout allows.

Because each member carries all lanes, a positive lane can never receive zero
particles. An explicitly configured small count is honored. An unrepresentable
lane mass rejects the configuration.

## Numerical representation

| Quantity | Representation |
| --- | --- |
| Requested inventory | `f64` kg from `ReleaseSpec`. |
| Lane quotient | One correctly rounded `f64` division. `N <= 2^53` converts exactly. |
| Particle mass | Binary32 normal value, the existing `Particle::mass` lane. The particle ABI is unchanged. The evidence stores the bits. |
| Represented inventory | `N * f64(m)`, evaluated in `f64`. |

**Lane bound:** `|N m - M| / M <= 2^-24 + 2^-51`. The quotient contributes at
most 2^-53, the binary32 rounding at most 2^-24, the product at most 2^-53,
and the residual subtraction is exact (Sterbenz). The bound follows from the
representation and does not depend on `N`. It does not use an observed residual.

**Aggregate bound:** For `K` lanes summed sequentially in `f64`, the bound is
`2^-24 + 2 (K + 1) 2^-52`. This covers the lane bound plus `gamma(K-1)` for
both sums of nonnegative terms.

The allocator checks both bounds and fails closed. These bounds are
representation limits of this contract. They are not scientific tolerances
for injection, transport or ledger closure. The #38 ledger keeps its own
`1e-4` closure ceiling, and #27 keeps its `1e-6` CPU and `1e-5` GPU injected
inventory acceptance. Both are far wider than `2^-24`, so the allocation
cannot consume their budget meaningfully.

FLEXPART computes `xmass/real(npart)` in binary32 from binary32-rounded
inputs. For `npart > 2^24`, `real(npart)` is no longer exact. The candidate
value is the correctly rounded binary32 quotient and can differ from the
pinned value by about one binary32 ulp. The
[scientific changelog](scientific-changelog.md) records this deviation.

On the device, summing `N` equal binary32 masses naively in `f32` loses
precision as `N` grows. Reductions belong to #38 ([exact device sums](mass-ledger.md#exact-mass-sums))
and #170 (output accumulation). The allocation reports the exact expected
value through `represented_kg`.

## Alternatives considered

| Alternative | Decision |
| --- | --- |
| Explicit per-release counts (chosen) | Matches FLEXPART `PARTS` and the mandatory `ReleaseSpec::particle_count`. It is deterministic, needs no tie rule and never drops a release. |
| Proportional `floor(N_total w_r)` | Rejected. It loses up to one particle per release and can give zero particles to small inventories. |
| Largest remainder (Hamilton) with a configured `N_total` and a minimum of one particle per release | Not admitted in v1. ReleaseSpec v1 has no population-level total, and its per-release count is mandatory, so the two counts would conflict. The weight is also undefined for mixed species and for activity. A future policy needs a schema decision on where `N_total` lives and how releases are weighted, with ties broken by release ordinal. It would be a new `AllocationPolicy` variant, not a change to v1. |
| FLEXPART fractional carry or stochastic rounding over time | Rejected for the allocation contract, because the released total would depend on the sync step. #28 owns temporal parity. |
| Remainder redistribution (ulp-adjusted or weighted members) | Rejected. FLEXPART has no weighted members, the gain is below `2^-24`, and members would differ in mass by position. |
| Per-cohort normalization | Forbidden by #169. A cohort would duplicate or lose source mass. |

## Evidence

`ReleaseAllocation` serializes the following document:

```text
{"schema":"flexpart-gpu.release-allocation","schema_version":1,"allocation":{...}}
```

The allocation contains the following fields:

- `policy`, `total_logical_particles` and `lane_relative_bound`.
- `releases[]`: `release_id`, `release_ordinal`, `first_logical_index`,
  `particle_count`, canonical `profile`, `first_release_time` and
  `last_release_time`. Each release also has `lanes[]`, with `species_id`,
  `mass_slot`, `requested_kg`, `particle_mass_kg`, `particle_mass_bits`,
  `represented_kg`, `residual_kg` and `relative_residual`.
- `species[]` per lane and `total` over all lanes: `lanes`, `requested_kg`,
  `represented_kg`, `residual_kg`, `relative_residual` and `relative_bound`.

The per-lane mass, the count and the time rule describe every logical particle
losslessly. Deserialization rejects an unknown schema, version, field or
policy. It then recomputes the allocation from the requested inputs and rejects
any difference, so a change to a derived mass, count, time or residual without
consistent recomputation cannot be accepted. Species identities and mass slots
must form a bijection across releases, with identical spelling for a repeated
slot and case-insensitive species uniqueness as in `validate_release_bindings`.

### Verified consumption (#308)

A v1 allocation document can be internally valid even when it was computed
from another source. `VerifiedReleaseAllocation::verify` is the handoff for
consuming a persisted allocation. It takes the exact artifact bytes, the
independently authoritative ordered `ReleaseSpec` slice, complete `SpeciesConfig`
slice in slot order, expected policy, intended #53 run ID and normalized
allocation artifact key, and a `ReleaseAllocationReceipt`.

The caller obtains the receipt from the
[#53 verified run manifest](run-provenance.md), using its intended execution's
input and output artifact maps. The three recorded hashes are lowercase SHA-256
of the following exact bytes:

| Receipt field | Artifact bytes |
| --- | --- |
| `release_specs_sha256` | `serde_json::to_vec(releases)` including each v1 ReleaseSpec envelope, in canonical order. |
| `species_table_sha256` | `serde_json::to_vec(species)` including all configured species fields, in slot order. |
| `allocation_sha256` | Persisted allocation document, including its exact whitespace and encoding. |

The producer must register those exact compact JSON input artifacts with #53.
They include geometry, seeds, source provenance and unused species, which may
be absent from the allocation itself. Their hashes are ordinary #53 artifact
hashes over bytes, independent of the manifest's canonical JSON execution-ID
encoding. Use #53's normalized case-scoped key and `run_id` unchanged.

The caller must establish receipt trust using #53 `verify_run_manifest` and
`verify_artifact_set` for the intended execution and exact input/output artifact
set. The receipt is an in-memory projection of those identities. This local
Rust boundary neither parses a run manifest nor issues #53 attribution states.
#108 supplies the bridge from a verified workflow manifest to the Rust receipt.
For example, invoke the following host-side tool using the independently
selected producer identities, exact case-scoped keys and exact artifact paths:

```text
python scripts/provenance/release_allocation_receipt.py --manifest PRODUCERS.json --run-id RUN_SHA --execution-id EXEC_SHA --case-id CASE --role candidate --search-root ROOT --release-specs CASE/release-specs.json ROOT/CASE/release-specs.json --species-table CASE/species-table.json ROOT/CASE/species-table.json --allocation CASE/allocation.json ROOT/CASE/allocation.json
```

The successful JSON response contains `binding` and `receipt`; deserialize the
latter as `ReleaseAllocationReceipt` and pass it to the existing Rust verifier.
A failed process publishes no trusted receipt. This is the #27 handoff; the
allocation schema is unchanged. The receipt must originate from the verified
producer binding. [Shared verification contract](run-provenance.md#verified-execution-selection-108).


Verification rejects a stale run or wrong artifact key, a changed byte hash,
invalid authoritative bindings, either changed input hash, invalid allocation
evidence, and any difference from a fresh `ReleaseAllocation::new` over the
ordered authoritative inputs and policy. Success yields an immutable
`VerifiedReleaseAllocation` with access to the checked allocation and receipt.
No wire-format change is needed: allocation schema version 1 and its numerical
policy remain unchanged. The focused host tests exercise fully recomputed
substitutions, stale identities, changed bytes, and exact valid allocation and
cohort preservation. No injection execution is required for this check.

## Acceptance mapping

| #169 criterion | Surface | Check | Result |
| --- | --- | --- | --- |
| One versioned contract consumed by #27 | `AllocationPolicy`, `ReleaseAllocation::new` | Schema and version round trip with rejection of edited evidence | Contract exists. **#27 consumption is pending integration proof.** |
| Uses the total logical population | `build`, `logical_particle` | Partition test | Capacity and cohort size are not inputs. |
| Two overlapping, strongly unequal releases | `population()` fixture, inventory ratio above 1e11 | `..._unequal_overlapping_releases_preserve_each_inventory` | Counts `[1000, 3, 17]`. Each lane is within its bound. |
| Two species without slot-position ambiguity | Lanes keyed by species ID and slot | `..._two_species_bind_lanes_by_identity` | Declaration order does not matter. A B-only release fills only lane 1. |
| Small nonzero inventories | Minimum-resolution rule | `..._rejects_invalid_configurations_before_release` | Normal binary32 mass is required. Otherwise the whole list is rejected. |
| Rounding and remainder rules | `allocate_lane`, `member_release_time` | `..._remainder_division_...`, `test_allocation_window_rule_matches_cumulative_floor_count` | Equal-mass members, recorded residual and exact `floor(N t / D)` eligibility. |
| One versus many cohorts | `logical_particle`, `verify_cohort_cover`, `cohort_member_counts` | `..._cohort_partitions_preserve_logical_particles` | Identical mass bits, release and time across single, two-equal, uneven, remainder, reversed and permuted partitions. Additive cohort inventories equal `represented_kg` exactly. |
| #38 ledger entry point | `MassLedger::audit` | `..._reconciles_with_mass_ledger_entry_point` | An injection-only record audit closes. Injected mass is within the aggregate bound of the request. **Device ledger reconciliation during real injection is pending #27.** |
| Machine-readable evidence | `ReleaseAllocation` serialization | `..._evidence_roundtrip_and_tamper_rejection` | `target/ci-gate/release-allocation/{allocation,partitions,ledger}.json` |
| Unsupported combinations fail before injection | `ReleaseAllocation::new` | Rejection test | The function returns no partial allocation. **Rejection before buffer publication in the injection path is pending #27.** |

`test_allocation_existing_scheduler_conforms_without_change` is a diagnostic.
It shows that the unchanged M1 `ReleaseManager` already emits the same
binary32 masses and the first tick at or after each nominal instant. It is not
#27 adoption, and M1 behavior and evidence are unchanged.

## Handoffs

- **#27** constructs the complete allocation before creating any particle.
  When consuming persisted evidence, it must first obtain a
  `VerifiedReleaseAllocation` using the #308 interface above. It takes the
  count, mass bits and nominal
  instant of each member from `logical_particle`, and does not recompute them.
  It emits the allocation evidence alongside its injection summary. It must
  release member `k` at the first sync boundary at or after its instant and
  must reject the run before buffer publication on any allocation error. On a
  device path it copies the lane bits rather than dividing again.
  See the [production release injection contract](release-injection.md).
- **#168** maps `(release_ordinal, member_index)`, or the derived contiguous
  logical index, to its logical particle identity and Philox address. The
  allocation index never depends on storage position. #168 owns the versioned
  identity and RNG range. The `2^53` population ceiling is an upper limit that
  #168 can tighten.
- **#163** partitions logical indices, for example with contiguous ranges, and
  checks each plan with `verify_cohort_cover`. That check sorts an explicit
  index list, so its cost is O(N) memory. This suits validation. For range
  plans, the [cohort scheduler](cohort-scheduler.md) (#577) checks the cover on
  the ranges. It materializes members with
  `logical_particle`. A cohort's expected ledger injection is
  `cohort_member_counts` times the lane masses.
- **#38 and #170** keep their reduction and accumulation tolerances. The
  allocation supplies the exact expected injected inventory per release and
  species.

## Reproduce

```text
cargo test --lib release::allocation
cargo test --test release_allocation
```

The tests write `target/ci-gate/release-allocation/allocation.json`,
`partitions.json` and `ledger.json`.
