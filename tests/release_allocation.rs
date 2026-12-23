//! Issue #169 analytical contract evidence: cohort-independent release mass partitioning.
//!
//! These tests exercise the pure allocation contract. They do not inject particles,
//! upload buffers or schedule cohorts; #27 and #163 own those production paths.

use std::collections::BTreeMap;
use std::path::PathBuf;

use flexpart_gpu::config::SpeciesConfig;
use flexpart_gpu::release::{
    aggregate_relative_bound, lane_relative_bound, AllocationError, AllocationPolicy,
    AllocationVerificationError, LogicalParticleInit, ReleaseAllocation, ReleaseAllocationReceipt,
    ReleaseGeometry, ReleaseHeight, ReleaseHeightRef, ReleaseHorizontalRef, ReleaseInventory,
    ReleaseProfile, ReleaseQuantity, ReleaseSource, ReleaseSpec, ReleaseSpecFields, ReleaseTime,
    VerifiedReleaseAllocation,
};
use flexpart_gpu::validation::mass_ledger::{
    LedgerObservation, LedgerPhase, LedgerStep, MassLedger, MassLedgerSchema, SpeciesRequest,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

const POLICY: AllocationPolicy = AllocationPolicy::ExplicitReleaseCountsEqualMassV1;
const SYNC_SECONDS: i64 = 600;

fn time(value: &str) -> ReleaseTime {
    ReleaseTime::parse_utc(value).expect("UTC time")
}

fn instant(at: &str) -> ReleaseProfile {
    ReleaseProfile::Instant { at: time(at) }
}

fn window(start: &str, end: &str) -> ReleaseProfile {
    ReleaseProfile::UniformWindow {
        start: time(start),
        end: time(end),
    }
}

fn species_table(names: &[&str]) -> Vec<SpeciesConfig> {
    let directory = tempfile::tempdir().expect("temporary species directory");
    names
        .iter()
        .enumerate()
        .map(|(index, name)| {
            let path = directory.path().join(format!("SPECIES_{index:03}"));
            std::fs::write(&path, format!("NAME={name}")).expect("species file");
            SpeciesConfig::from_file(&path).expect("species")
        })
        .collect()
}

fn species() -> Vec<SpeciesConfig> {
    species_table(&["A", "B"])
}

fn fields(
    id: &str,
    profile: ReleaseProfile,
    lanes: &[(&str, u8, f64)],
    count: u64,
) -> ReleaseSpecFields {
    ReleaseSpecFields {
        id: id.to_owned(),
        profile,
        horizontal_ref: ReleaseHorizontalRef::GeographicWgs84Degrees,
        geometry: ReleaseGeometry::from_bounds(10.0, 10.0, 50.0, 50.0),
        height: ReleaseHeight::from_bounds(ReleaseHeightRef::Agl, 100.0, 100.0),
        inventories: lanes
            .iter()
            .map(|&(species_id, mass_slot, kg)| ReleaseInventory {
                species_id: species_id.to_owned(),
                mass_slot,
                quantity: ReleaseQuantity::Mass { kg },
                conversion: None,
            })
            .collect(),
        particle_count: count,
        sampling_seed: None,
        source: ReleaseSource::ExplicitV1 {
            source_id: "issue-169-fixture".to_owned(),
        },
    }
}

fn release(
    id: &str,
    profile: ReleaseProfile,
    lanes: &[(&str, u8, f64)],
    count: u64,
) -> ReleaseSpec {
    ReleaseSpec::new(fields(id, profile, lanes, count)).expect("valid release")
}

/// One release, one species, instantaneous.
fn single() -> ReleaseSpec {
    release("single", instant("20240101010000"), &[("A", 0, 8.0)], 4)
}

/// Strongly unequal overlapping releases, two species and a remainder division.
fn population() -> Vec<ReleaseSpec> {
    vec![
        release(
            "large-window",
            window("20240101000000", "20240101020000"),
            &[("A", 0, 1.0e6), ("B", 1, 0.0)],
            1000,
        ),
        release(
            "small-window",
            window("20240101010000", "20240101013000"),
            &[("B", 1, 3.0e-6)],
            3,
        ),
        release(
            "two-species-instant",
            instant("20240101003000"),
            &[("B", 1, 1.234_567_890_123_456_7), ("A", 0, 2.0)],
            17,
        ),
    ]
}

fn allocate(releases: &[ReleaseSpec]) -> ReleaseAllocation {
    ReleaseAllocation::new(releases, &species(), POLICY).expect("allocation")
}

#[allow(clippy::cast_possible_truncation)]
fn quotient(kg: f64, count: u64) -> f32 {
    (kg / count as f64) as f32
}

fn assert_lane_bounds(allocation: &ReleaseAllocation) {
    for release in &allocation.releases {
        for lane in &release.lanes {
            assert!(lane.relative_residual <= lane_relative_bound(), "{lane:?}");
            assert_eq!(lane.particle_mass_bits, lane.particle_mass_kg.to_bits());
        }
    }
    for total in allocation
        .species
        .iter()
        .map(|species| species.inventory)
        .chain([allocation.total])
    {
        assert!(total.relative_residual <= total.relative_bound, "{total:?}");
        assert_eq!(total.relative_bound, aggregate_relative_bound(total.lanes));
    }
}

#[test]
fn test_release_allocation_single_release_single_species_is_exact() {
    let allocation = allocate(&[single()]);
    assert_eq!(allocation.total_logical_particles, 4);
    let lane = &allocation.releases[0].lanes[0];
    assert_eq!((lane.particle_mass_kg, lane.represented_kg), (2.0, 8.0));
    assert_eq!((lane.residual_kg, lane.relative_residual), (0.0, 0.0));
    for index in 0..4 {
        let particle = allocation.logical_particle(index).expect("member");
        assert_eq!(particle.mass_kg, [2.0, 0.0, 0.0, 0.0]);
        assert_eq!(particle.release_time, time("20240101010000"));
        assert_eq!(
            (particle.release_ordinal, particle.member_index),
            (0, index)
        );
    }
}

#[test]
fn test_release_allocation_unequal_overlapping_releases_preserve_each_inventory() {
    let releases = population();
    let allocation = allocate(&releases);
    assert_eq!(allocation, allocate(&releases), "deterministic");
    let counts = allocation
        .releases
        .iter()
        .map(|release| (release.first_logical_index, release.particle_count))
        .collect::<Vec<_>>();
    assert_eq!(counts, [(0, 1000), (1000, 3), (1003, 17)]);
    assert_eq!(allocation.total_logical_particles, 1020);

    let small = &allocation.releases[1];
    assert_eq!(small.lanes.len(), 1);
    assert_eq!(small.lanes[0].particle_mass_kg, quotient(3.0e-6, 3));
    assert!(small.lanes[0].particle_mass_kg.is_normal());
    let large = &allocation.releases[0].lanes[0];
    assert!(large.requested_kg / small.lanes[0].requested_kg > 1.0e11);
    assert_eq!(large.particle_mass_kg, 1000.0);
    assert_lane_bounds(&allocation);
}

#[test]
fn test_release_allocation_two_species_bind_lanes_by_identity() {
    let allocation = allocate(&population());
    let mixed = allocation
        .logical_particle(1010)
        .expect("two-species member");
    assert_eq!(mixed.release_ordinal, 2);
    assert_eq!(
        mixed.mass_kg,
        [
            quotient(2.0, 17),
            quotient(1.234_567_890_123_456_7, 17),
            0.0,
            0.0
        ]
    );
    let lanes = &allocation.releases[2].lanes;
    assert_eq!(
        lanes
            .iter()
            .map(|lane| (lane.species_id.as_str(), lane.mass_slot))
            .collect::<Vec<_>>(),
        [("A", 0), ("B", 1)]
    );
    let only_b = allocation.logical_particle(1001).expect("B-only member");
    assert_eq!(only_b.mass_kg, [0.0, quotient(3.0e-6, 3), 0.0, 0.0]);

    let species = allocation
        .species
        .iter()
        .map(|total| {
            (
                total.species_id.as_str(),
                total.mass_slot,
                total.inventory.lanes,
                total.inventory.requested_kg,
            )
        })
        .collect::<Vec<_>>();
    assert_eq!(
        species,
        [
            ("A", 0, 2, 1.0e6 + 2.0),
            ("B", 1, 3, 0.0 + 3.0e-6 + 1.234_567_890_123_456_7)
        ]
    );

    let mut reordered = population();
    reordered[2] = release(
        "two-species-instant",
        instant("20240101003000"),
        &[("A", 0, 2.0), ("B", 1, 1.234_567_890_123_456_7)],
        17,
    );
    assert_eq!(
        allocate(&reordered),
        allocation,
        "declaration order is irrelevant"
    );
}

#[test]
#[allow(clippy::cast_precision_loss)]
fn test_release_allocation_remainder_division_is_bounded_and_not_redistributed() {
    for count in [3, 7, 17, 1_000_003, (1 << 40) + 1] {
        let allocation = allocate(&[release(
            "remainder",
            instant("20240101010000"),
            &[("A", 0, 1.0)],
            count,
        )]);
        let lane = &allocation.releases[0].lanes[0];
        let mass = quotient(1.0, count);
        assert_eq!(lane.particle_mass_kg.to_bits(), mass.to_bits());
        assert_eq!(lane.represented_kg, count as f64 * f64::from(mass));
        assert_eq!(lane.residual_kg, lane.represented_kg - 1.0);
        assert!(
            lane.relative_residual <= lane_relative_bound(),
            "{count}: {lane:?}"
        );
        for index in [0, count / 2, count - 1] {
            let particle = allocation.logical_particle(index).expect("member");
            assert_eq!(particle.mass_kg[0].to_bits(), mass.to_bits(), "equal mass");
        }
    }
    let third = allocate(&[release(
        "third",
        instant("20240101010000"),
        &[("A", 0, 1.0)],
        3,
    )]);
    assert_ne!(
        third.releases[0].lanes[0].residual_kg, 0.0,
        "residual is recorded"
    );
}

#[test]
fn test_release_allocation_instant_and_window_release_times() {
    let allocation = allocate(&population());
    let times = |range: std::ops::Range<u64>| {
        range
            .map(|index| {
                allocation
                    .logical_particle(index)
                    .expect("member")
                    .release_time
            })
            .collect::<Vec<_>>()
    };
    assert_eq!(
        times(1000..1003),
        [
            time("20240101011000"),
            time("20240101012000"),
            time("20240101013000")
        ]
    );
    assert!(times(1003..1020)
        .into_iter()
        .all(|at| at == time("20240101003000")));
    let large = &allocation.releases[0];
    assert_eq!(large.first_release_time, time("20240101000008"));
    assert_eq!(large.last_release_time, time("20240101020000"));
    let window = times(0..1000);
    assert!(window.windows(2).all(|pair| pair[0] <= pair[1]));
}

fn materialize(
    allocation: &ReleaseAllocation,
    cohorts: &[Vec<u64>],
) -> BTreeMap<u64, LogicalParticleInit> {
    allocation
        .verify_cohort_cover(cohorts)
        .expect("exact cover");
    let mut particles = BTreeMap::new();
    for cohort in cohorts {
        for &index in cohort {
            let particle = allocation.logical_particle(index).expect("member");
            assert!(particles.insert(index, particle).is_none());
        }
    }
    particles
}

fn contiguous(sizes: &[u64]) -> Vec<Vec<u64>> {
    let mut start = 0;
    sizes
        .iter()
        .map(|size| {
            let cohort = (start..start + size).collect();
            start += size;
            cohort
        })
        .collect()
}

fn partitions(total: u64) -> Vec<(&'static str, Vec<Vec<u64>>)> {
    let remainder = contiguous(&[256, 256, 256, total - 768]);
    let mut reversed = remainder.clone();
    reversed.reverse();
    let mut permuted = (0..3)
        .map(|lane| {
            (0..total)
                .filter(|index| index % 3 == lane)
                .rev()
                .collect::<Vec<_>>()
        })
        .collect::<Vec<_>>();
    permuted.rotate_left(2);
    vec![
        ("single", contiguous(&[total])),
        ("two-equal", contiguous(&[total / 2, total / 2])),
        ("uneven", contiguous(&[1, 7, 500, 2, total - 510])),
        ("remainder", remainder),
        ("reversed-order", reversed),
        ("interleaved-permuted", permuted),
    ]
}

fn report_path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("target/ci-gate/release-allocation")
}

#[test]
#[allow(clippy::cast_precision_loss)]
fn test_release_allocation_cohort_partitions_preserve_logical_particles() {
    let allocation = allocate(&population());
    let total = allocation.total_logical_particles;
    let monolithic = materialize(&allocation, &[(0..total).collect()]);
    let bits = |particle: &LogicalParticleInit| {
        (
            particle.release_ordinal,
            particle.member_index,
            particle.release_time,
            particle.mass_kg.map(f32::to_bits),
        )
    };
    let mut evidence = Vec::new();
    for (name, cohorts) in partitions(total) {
        let particles = materialize(&allocation, &cohorts);
        assert_eq!(particles.len(), monolithic.len(), "{name}");
        for (index, particle) in &particles {
            assert_eq!(bits(particle), bits(&monolithic[index]), "{name}: {index}");
        }
        let mut counts = vec![0; allocation.releases.len()];
        let mut lane_sums = BTreeMap::new();
        for cohort in &cohorts {
            let cohort_counts = allocation.cohort_member_counts(cohort).expect("counts");
            for (release, count) in allocation.releases.iter().zip(&cohort_counts) {
                for lane in &release.lanes {
                    *lane_sums
                        .entry((release.release_ordinal, lane.mass_slot))
                        .or_insert(0.0) += *count as f64 * f64::from(lane.particle_mass_kg);
                }
            }
            counts
                .iter_mut()
                .zip(cohort_counts)
                .for_each(|(sum, count)| *sum += count);
        }
        for release in &allocation.releases {
            assert_eq!(
                counts[release.release_ordinal as usize],
                release.particle_count
            );
            for lane in &release.lanes {
                assert_eq!(
                    lane_sums[&(release.release_ordinal, lane.mass_slot)],
                    lane.represented_kg,
                    "{name}: additive cohort inventory"
                );
            }
        }
        evidence.push(json!({
            "partition": name,
            "cohort_sizes": cohorts.iter().map(Vec::len).collect::<Vec<_>>(),
            "logical_particles_compared": particles.len(),
            "identical_to_single_cohort": true,
        }));
    }

    let halves = contiguous(&[total / 2, total / 2]);
    let first = allocation.cohort_member_counts(&halves[0]).expect("counts");
    assert_eq!(
        first,
        [510, 0, 0],
        "a cohort carries only its members' mass"
    );
    let first_cohort_kg = 510.0 * f64::from(allocation.releases[0].lanes[0].particle_mass_kg);
    assert!(first_cohort_kg < 0.52 * allocation.releases[0].lanes[0].requested_kg);

    std::fs::create_dir_all(report_path()).expect("evidence directory");
    std::fs::write(
        report_path().join("partitions.json"),
        serde_json::to_vec_pretty(&json!({
            "issue": 169,
            "evidence_level": "analytical contract; no particle injection or device execution",
            "total_logical_particles": total,
            "partitions": evidence,
        }))
        .expect("serialize"),
    )
    .expect("write partition evidence");
}

fn ledger_from_allocation(
    allocation: &ReleaseAllocation,
    slots: usize,
) -> (MassLedger, Vec<usize>) {
    let start = time("20240101000000").unix_seconds();
    let end_seconds = 7200_u64;
    let boundaries = usize::try_from(end_seconds).expect("end") / 600 + 1;
    let mut transfers = vec![vec![0.0_f64; slots]; boundaries];
    let mut pieces = vec![0_usize; slots];
    for release in &allocation.releases {
        let mut per_boundary = vec![0_u64; boundaries];
        for member in 0..release.particle_count {
            let particle = allocation
                .logical_particle(release.first_logical_index + member)
                .expect("member");
            let offset = particle.release_time.unix_seconds() - start;
            let boundary =
                usize::try_from((offset + SYNC_SECONDS - 1) / SYNC_SECONDS).expect("boundary");
            per_boundary[boundary] += 1;
        }
        for (boundary, count) in per_boundary.into_iter().enumerate() {
            for lane in release.lanes.iter().filter(|_| count > 0) {
                #[allow(clippy::cast_precision_loss)]
                let piece = count as f64 * f64::from(lane.particle_mass_kg);
                transfers[boundary][usize::from(lane.mass_slot)] += piece;
                pieces[usize::from(lane.mass_slot)] += 1;
            }
        }
    }
    let mut airborne = vec![0.0_f64; slots];
    let steps = transfers
        .into_iter()
        .enumerate()
        .map(|(boundary, transfer)| {
            let terminal = boundary + 1 == boundaries;
            LedgerStep {
                time_seconds: u64::try_from(boundary).expect("boundary") * 600,
                species: transfer
                    .into_iter()
                    .zip(&mut airborne)
                    .map(|(amount, air)| {
                        let before = *air;
                        *air += amount;
                        let observation = |phase, transfer_kg, airborne_kg| LedgerObservation {
                            phase,
                            transfer_kg,
                            airborne_kg,
                        };
                        let mut row = vec![
                            observation(LedgerPhase::Wet, 0.0, before),
                            observation(LedgerPhase::Release, amount, *air),
                            observation(LedgerPhase::Sample, 0.0, *air),
                        ];
                        if !terminal {
                            row.extend(
                                [
                                    LedgerPhase::HorizontalExit,
                                    LedgerPhase::Dry,
                                    LedgerPhase::MaximumAgeExit,
                                    LedgerPhase::MinimumMassExit,
                                    LedgerPhase::MinimumMassAndMaximumAgeExit,
                                ]
                                .map(|phase| observation(phase, 0.0, *air)),
                            );
                        }
                        row.push(observation(LedgerPhase::Close, 0.0, *air));
                        row
                    })
                    .collect(),
            }
        })
        .collect();
    let ledger = MassLedger {
        schema: MassLedgerSchema::ForwardStableV1,
        species: allocation
            .species
            .iter()
            .map(|total| SpeciesRequest {
                id: total.species_id.clone(),
                requested_kg: total.inventory.requested_kg,
            })
            .collect(),
        sync_interval_seconds: 600,
        end_seconds,
        steps,
    };
    (ledger, pieces)
}

#[test]
fn test_release_allocation_reconciles_with_mass_ledger_entry_point() {
    let allocation = allocate(&population());
    let (ledger, pieces) = ledger_from_allocation(&allocation, 2);
    let balances = ledger.audit().expect("injection-only ledger closes");
    let last = balances.last().expect("terminal balance");
    let mut rows = Vec::new();
    for (total, (inventory, pieces)) in allocation
        .species
        .iter()
        .zip(last.species.iter().zip(pieces))
    {
        let requested = total.inventory.requested_kg;
        let relative = (inventory.injected_kg - requested).abs() / requested;
        assert!(
            relative <= aggregate_relative_bound(pieces),
            "{total:?} {inventory:?}"
        );
        assert_eq!(inventory.airborne_kg, inventory.injected_kg);
        rows.push(json!({
            "species_id": total.species_id,
            "requested_kg": requested,
            "allocation_represented_kg": total.inventory.represented_kg,
            "ledger_injected_kg": inventory.injected_kg,
            "relative_residual": relative,
            "relative_bound": aggregate_relative_bound(pieces),
        }));
    }
    std::fs::create_dir_all(report_path()).expect("evidence directory");
    std::fs::write(
        report_path().join("ledger.json"),
        serde_json::to_vec_pretty(&json!({
            "issue": 169,
            "evidence_level": "analytical #38 record audit; device ledger reconciliation is pending #27",
            "sync_interval_seconds": 600,
            "species": rows,
        }))
        .expect("serialize"),
    )
    .expect("write ledger evidence");
}

fn error(releases: &[ReleaseSpec], species: &[SpeciesConfig]) -> AllocationError {
    ReleaseAllocation::new(releases, species, POLICY).expect_err("rejected allocation")
}

#[test]
fn test_release_allocation_rejects_invalid_configurations_before_release() {
    let species = species();
    let at = instant("20240101010000");
    let invalid_spec = |fields| {
        ReleaseSpec::new(fields)
            .expect_err("rejected release")
            .to_string()
    };

    assert!(invalid_spec(fields("zero", at, &[("A", 0, 1.0)], 0)).contains("particle count"));
    for kg in [f64::NAN, f64::INFINITY, -1.0] {
        assert!(
            invalid_spec(fields("mass", at, &[("A", 0, kg)], 1)).contains("finite and nonnegative")
        );
    }
    assert!(invalid_spec(fields("none", at, &[("A", 0, 0.0)], 1)).contains("positive"));
    for profile in [
        window("20240101010000", "20240101010000"),
        window("20240101020000", "20240101010000"),
    ] {
        assert!(
            invalid_spec(fields("window", profile, &[("A", 0, 1.0)], 2)).contains("start < end")
        );
    }

    let underflow = release("tiny", at, &[("A", 0, 1.0e-30)], 1_000_000_000);
    assert!(matches!(
        error(&[underflow], &species),
        AllocationError::UnrepresentableParticleMass {
            particle_count: 1_000_000_000,
            ..
        }
    ));
    let resolvable = release("tiny", at, &[("A", 0, 1.0e-30)], 10);
    assert!(ReleaseAllocation::new(&[resolvable], &species, POLICY).is_ok());
    let overflow = release("huge", at, &[("A", 0, 1.0e39)], 1);
    assert!(matches!(
        error(&[overflow], &species),
        AllocationError::UnrepresentableParticleMass { .. }
    ));

    let valid = single();
    let late_invalid = release("late", at, &[("B", 1, 1.0e-300)], 4);
    assert!(
        matches!(
            error(&[valid.clone(), late_invalid], &species),
            AllocationError::UnrepresentableParticleMass { .. }
        ),
        "no allocation for the valid prefix"
    );

    let unknown = release("unknown", at, &[("C", 0, 1.0)], 1);
    assert!(matches!(
        error(&[unknown], &species),
        AllocationError::Binding(_)
    ));
    let wrong_slot = release("wrong-slot", at, &[("A", 1, 1.0)], 1);
    assert!(matches!(
        error(&[wrong_slot], &species),
        AllocationError::Binding(_)
    ));
    assert!(matches!(
        error(&[release("b", at, &[("B", 1, 1.0)], 1)], &species[..1]),
        AllocationError::Binding(_)
    ));
    assert!(matches!(
        error(&[valid.clone(), valid.clone()], &species),
        AllocationError::Binding(_)
    ));
    assert!(matches!(error(&[], &species), AllocationError::Binding(_)));
    let mut activity = fields("activity", at, &[("A", 0, 1.0)], 1);
    activity.inventories[0].quantity = ReleaseQuantity::Activity {
        bq: 1.0,
        reference_time: time("20240101010000"),
    };
    let activity = ReleaseSpec::new(activity).expect("canonical activity");
    assert!(matches!(
        error(&[activity], &species),
        AllocationError::Activity { .. }
    ));

    let half = (1_u64 << 52) + 1;
    let oversized = [
        release("first-half", at, &[("A", 0, 1.0)], half),
        release("second-half", at, &[("B", 1, 1.0)], half),
    ];
    assert!(matches!(
        error(&oversized, &species),
        AllocationError::PopulationRange
    ));

    let allocation = allocate(&[valid]);
    assert!(matches!(
        allocation.logical_particle(4),
        Err(AllocationError::LogicalIndexOutOfRange { index: 4, total: 4 })
    ));
    assert!(matches!(
        allocation.verify_cohort_cover(&[vec![0, 1], vec![3]]),
        Err(AllocationError::MissingLogicalIndex { index: 2 })
    ));
    assert!(matches!(
        allocation.verify_cohort_cover(&[vec![0, 1, 2], vec![2, 3]]),
        Err(AllocationError::DuplicateLogicalIndex { index: 2 })
    ));
    assert!(matches!(
        allocation.verify_cohort_cover(&[vec![0, 1, 2, 3, 4]]),
        Err(AllocationError::LogicalIndexOutOfRange { index: 4, total: 4 })
    ));
    assert!(matches!(
        allocation.verify_cohort_cover(&[vec![0, 1, 2]]),
        Err(AllocationError::MissingLogicalIndex { index: 3 })
    ));
}

fn rejected(mut document: Value, edit: impl FnOnce(&mut Value)) -> String {
    edit(&mut document);
    serde_json::from_value::<ReleaseAllocation>(document)
        .expect_err("tampered evidence")
        .to_string()
}

#[test]
fn test_release_allocation_evidence_roundtrip_and_tamper_rejection() {
    let allocation = allocate(&population());
    let document = serde_json::to_value(&allocation).expect("serialize");
    assert_eq!(document["schema"], "flexpart-gpu.release-allocation");
    assert_eq!(document["schema_version"], 1);
    assert_eq!(
        document["allocation"]["policy"],
        "explicit_release_counts_equal_mass_v1"
    );
    let roundtrip: ReleaseAllocation =
        serde_json::from_value(document.clone()).expect("verified evidence");
    assert_eq!(roundtrip, allocation);

    assert!(
        rejected(document.clone(), |value| value["schema_version"] = json!(2))
            .contains("schema version")
    );
    assert!(rejected(document.clone(), |value| {
        value["allocation"]["releases"][1]["lanes"][0]["particle_mass_bits"] = json!(1);
    })
    .contains("recomputation"));
    assert!(rejected(document.clone(), |value| {
        value["allocation"]["releases"][1]["particle_count"] = json!(4);
    })
    .contains("recomputation"));
    assert!(rejected(document.clone(), |value| {
        value["allocation"]["releases"][1]["lanes"][0]["requested_kg"] = json!(-1.0);
    })
    .contains("finite and nonnegative"));
    assert!(rejected(document.clone(), |value| {
        value["allocation"]["releases"][1]["profile"]["end"] =
            value["allocation"]["releases"][1]["profile"]["start"].clone();
    })
    .contains("time profile"));
    assert!(rejected(document.clone(), |value| {
        value["allocation"]["releases"][2]["lanes"][0]["species_id"] = json!("B");
    })
    .contains("inconsistent"));
    assert!(rejected(document.clone(), |value| {
        value["allocation"]["policy"] = json!("largest_remainder_v1");
    })
    .contains("unknown variant"));

    std::fs::create_dir_all(report_path()).expect("evidence directory");
    std::fs::write(
        report_path().join("allocation.json"),
        serde_json::to_vec_pretty(&allocation).expect("serialize"),
    )
    .expect("write allocation evidence");
}

#[test]
fn test_release_allocation_deserialization_rejects_species_in_multiple_slots() {
    let allocation = allocate(&population());
    let mut document = serde_json::to_value(allocation).expect("serialize");
    for release in document["allocation"]["releases"]
        .as_array_mut()
        .expect("releases")
    {
        for lane in release["lanes"].as_array_mut().expect("lanes") {
            if lane["mass_slot"] == 1 {
                lane["species_id"] = json!("A");
            }
        }
    }
    document["allocation"]["species"][1]["species_id"] = json!("A");
    let error = serde_json::from_value::<ReleaseAllocation>(document)
        .expect_err("same species cannot occupy two slots");
    assert!(error.to_string().contains("identity"));
}

#[test]
fn test_release_allocation_rejects_empty_duplicate_and_inconsistent_identities() {
    let at = instant("20240101010000");
    let releases = [single(), release("second", at, &[("A", 1, 1.0)], 1)];
    assert!(matches!(
        error(&releases, &species()),
        AllocationError::Binding(_)
    ));
    let releases = [single(), release("second", at, &[("B", 0, 1.0)], 1)];
    assert!(matches!(
        error(&releases, &species()),
        AllocationError::Binding(_)
    ));
    let mut invalid_species = species();
    invalid_species[1].name = "a".into();
    assert!(matches!(
        error(&[single()], &invalid_species),
        AllocationError::Binding(_)
    ));
    invalid_species[1].name.clear();
    assert!(matches!(
        error(&[single()], &invalid_species),
        AllocationError::Binding(_)
    ));

    let document = serde_json::to_value(allocate(&population())).expect("serialize");
    let invalid = |edit: fn(&mut Value)| {
        assert!(rejected(document.clone(), edit).contains("identity"));
    };
    invalid(|value| value["allocation"]["releases"][0]["release_id"] = json!(""));
    invalid(|value| value["allocation"]["releases"][1]["release_id"] = json!("large-window"));
    invalid(|value| value["allocation"]["releases"][0]["lanes"][0]["species_id"] = json!(""));
    invalid(|value| value["allocation"]["releases"][0]["lanes"][1]["mass_slot"] = json!(0));
    invalid(|value| value["allocation"]["releases"][1]["lanes"][0]["species_id"] = json!("C"));
}

const ARTIFACT_KEY: &str = "release-case/allocation.json";
const RUN_ID: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

fn sha256(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn receipt(
    bytes: &[u8],
    releases: &[ReleaseSpec],
    species: &[SpeciesConfig],
) -> ReleaseAllocationReceipt {
    ReleaseAllocationReceipt {
        run_id: RUN_ID.into(),
        artifact_key: ARTIFACT_KEY.into(),
        allocation_sha256: sha256(bytes),
        release_specs_sha256: sha256(&serde_json::to_vec(releases).expect("release inputs")),
        species_table_sha256: sha256(&serde_json::to_vec(species).expect("species inputs")),
    }
}

fn verify(
    bytes: &[u8],
    releases: &[ReleaseSpec],
    species: &[SpeciesConfig],
    receipt: &ReleaseAllocationReceipt,
) -> Result<VerifiedReleaseAllocation, AllocationVerificationError> {
    VerifiedReleaseAllocation::verify(
        bytes,
        releases,
        species,
        POLICY,
        RUN_ID,
        ARTIFACT_KEY,
        receipt,
    )
}

#[test]
fn test_release_allocation_verified_consumption_preserves_allocation() {
    let releases = population();
    let species = species();
    let allocation = allocate(&releases);
    let bytes = serde_json::to_vec_pretty(&allocation).expect("serialize");
    let receipt = receipt(&bytes, &releases, &species);
    let verified = verify(&bytes, &releases, &species, &receipt).expect("verified allocation");
    assert_eq!(verified.receipt(), &receipt);
    assert_eq!(verified.allocation(), &allocation);
    assert_eq!(
        serde_json::to_vec(verified.allocation()).expect("serialize"),
        serde_json::to_vec(&allocation).expect("serialize")
    );
    for (_, cohorts) in partitions(allocation.total_logical_particles) {
        assert_eq!(
            materialize(verified.allocation(), &cohorts),
            materialize(&allocation, &cohorts)
        );
    }
}

#[test]
fn test_release_allocation_verified_consumption_rejects_recomputed_substitutions() {
    let releases = population();
    let species = species();
    let original = serde_json::to_vec(&allocate(&releases)).expect("serialize");
    let original_receipt = receipt(&original, &releases, &species);
    let replacement = |count, kg, profile| {
        let mut substituted = releases.clone();
        substituted[1] = release("small-window", profile, &[("B", 1, kg)], count);
        substituted
    };
    let profile = releases[1].profile;
    let mut reordered = releases.clone();
    reordered.swap(0, 1);
    for substituted in [
        replacement(4, 3.0e-6, profile),
        replacement(3, 5.0e-6, profile),
        replacement(3, 3.0e-6, instant("20240101012000")),
        reordered,
    ] {
        let allocation = allocate(&substituted);
        let bytes = serde_json::to_vec(&allocation).expect("serialize");
        assert_eq!(
            serde_json::from_slice::<ReleaseAllocation>(&bytes).expect("internally valid"),
            allocation
        );
        // Even a receipt carrying the substituted output digest cannot make it
        // agree with the intended inputs.
        let mut substituted_receipt = original_receipt.clone();
        substituted_receipt.allocation_sha256 = sha256(&bytes);
        assert!(matches!(
            verify(&bytes, &releases, &species, &substituted_receipt),
            Err(AllocationVerificationError::AllocationMismatch)
        ));
        // A manifest that also records the substituted inputs is stale for this run.
        substituted_receipt.release_specs_sha256 =
            sha256(&serde_json::to_vec(&substituted).expect("substituted inputs"));
        assert!(matches!(
            verify(&bytes, &releases, &species, &substituted_receipt),
            Err(AllocationVerificationError::ReleaseSpecsMismatch)
        ));
    }
}

#[test]
fn test_release_allocation_verified_consumption_rejects_changed_source_and_artifact_identity() {
    let releases = vec![single()];
    let species = species();
    let bytes = serde_json::to_vec(&allocate(&releases)).expect("serialize");
    let receipt = receipt(&bytes, &releases, &species);

    // Species B is unused by this release. Its configuration is still authoritative.
    let mut wrong_species = species.clone();
    wrong_species[1].decay_constant = Some(0.001);
    assert_eq!(
        ReleaseAllocation::new(&releases, &wrong_species, POLICY).expect("valid"),
        allocate(&releases)
    );
    assert!(matches!(
        verify(&bytes, &releases, &wrong_species, &receipt),
        Err(AllocationVerificationError::SpeciesTableMismatch)
    ));
    let mut wrong_species = species.clone();
    wrong_species[1].name = "C".into();
    assert!(matches!(
        verify(&bytes, &releases, &wrong_species, &receipt),
        Err(AllocationVerificationError::SpeciesTableMismatch)
    ));

    // Geometry and source provenance do not affect the allocation fields.
    let mut changed_source = fields("single", releases[0].profile, &[("A", 0, 8.0)], 4);
    changed_source.geometry = ReleaseGeometry::from_bounds(11.0, 11.0, 50.0, 50.0);
    let changed_source = [ReleaseSpec::new(changed_source).expect("valid source")];
    assert_eq!(allocate(&changed_source), allocate(&releases));
    assert!(matches!(
        verify(&bytes, &changed_source, &species, &receipt),
        Err(AllocationVerificationError::ReleaseSpecsMismatch)
    ));

    let mut stale = receipt.clone();
    stale.run_id = "a".repeat(64);
    assert!(matches!(
        verify(&bytes, &releases, &species, &stale),
        Err(AllocationVerificationError::RunMismatch)
    ));
    let mut wrong = receipt.clone();
    wrong.artifact_key = "other-case/allocation.json".into();
    assert!(matches!(
        verify(&bytes, &releases, &species, &wrong),
        Err(AllocationVerificationError::ArtifactMismatch)
    ));
    let mut wrong = receipt.clone();
    wrong.allocation_sha256 = "a".repeat(64);
    assert!(matches!(
        verify(&bytes, &releases, &species, &wrong),
        Err(AllocationVerificationError::ArtifactHashMismatch)
    ));
    let mut changed_bytes = bytes.clone();
    changed_bytes.push(b' ');
    assert!(serde_json::from_slice::<ReleaseAllocation>(&changed_bytes).is_ok());
    assert!(matches!(
        verify(&changed_bytes, &releases, &species, &receipt),
        Err(AllocationVerificationError::ArtifactHashMismatch)
    ));
}

#[test]
fn test_release_allocation_108_manifest_receipt_interoperability() {
    let releases = population();
    let species = species();
    let allocation = allocate(&releases);
    let bytes = serde_json::to_vec_pretty(&allocation).expect("allocation document");
    let evidence_root = report_path().join("provenance-108");
    std::fs::create_dir_all(&evidence_root).expect("receipt evidence root");
    let fixture = tempfile::tempdir_in(&evidence_root).expect("isolated receipt fixture");
    let evidence = fixture.path();
    let case = evidence.join("DEMO-001");
    std::fs::create_dir_all(&case).expect("receipt fixture directory");
    std::fs::write(
        case.join("release-specs.json"),
        serde_json::to_vec(&releases).expect("release inputs"),
    )
    .expect("release artifact");
    std::fs::write(
        case.join("species-table.json"),
        serde_json::to_vec(&species).expect("species inputs"),
    )
    .expect("species artifact");
    std::fs::write(case.join("allocation.json"), &bytes).expect("allocation artifact");
    let script = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("scripts/provenance/allocation_receipt_fixture.py");
    let default_python = if cfg!(windows) { "python" } else { "python3" };
    let python = std::env::var_os("PYTHON").unwrap_or_else(|| default_python.into());
    let output = std::process::Command::new(python)
        .arg(script)
        .arg(evidence)
        .output()
        .expect("execute #53 receipt bridge");
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let checked: Value = serde_json::from_slice(&output.stdout).expect("checked binding");
    let receipt: ReleaseAllocationReceipt =
        serde_json::from_value(checked["receipt"].clone()).expect("Rust #308 receipt");
    let run_id = checked["expected_run_id"]
        .as_str()
        .expect("selected producer run");
    let artifact_key = checked["expected_artifact_key"]
        .as_str()
        .expect("selected allocation key");
    let verified = VerifiedReleaseAllocation::verify(
        &bytes,
        &releases,
        &species,
        POLICY,
        run_id,
        artifact_key,
        &receipt,
    )
    .expect("verify persisted allocation from #53 binding");
    assert_eq!(verified.allocation(), &allocation);
    assert_eq!(verified.receipt(), &receipt);
    let mut changed = bytes.clone();
    changed.push(b' ');
    assert!(matches!(
        VerifiedReleaseAllocation::verify(
            &changed,
            &releases,
            &species,
            POLICY,
            run_id,
            artifact_key,
            &receipt
        ),
        Err(AllocationVerificationError::ArtifactHashMismatch)
    ));
    let _retained = fixture.keep();
}
