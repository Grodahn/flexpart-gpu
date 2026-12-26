//! The parts of an admitted schedule release exactly what the complete schedule releases (#577).
use super::*;
use crate::config::ReleaseConfig;

const PARTICLES: usize = 7 + 11 + 5 + 9;
const KEY: PhiloxKey = [0xDECA_FBAD, 0x1234_5678];

fn stamp(second: u32) -> String {
    format!("202401010000{second:02}")
}

/// Overlapping sources: a point, a box over some time, an instant between two steps and a seeded
/// box, with two species.
fn schedule() -> ForwardReleaseSchedule {
    let species: Vec<SpeciesConfig> = ["A", "B"]
        .iter()
        .map(|name| {
            serde_json::from_value(serde_json::json!({"name": name, "raw": {"pdensity": "-1"}}))
                .unwrap()
        })
        .collect();
    let line = |id: usize, [start, end]: [u32; 2], east: f64, top: u32, count: usize| {
        format!(
            "ID=s{id},START={},END={},LON_MIN=6.7,LON_MAX={east},LAT_MIN=50.2,LAT_MAX=50.2,Z1=50,\
             Z2={top},VERTICAL_REF=agl,PARTICLES={count},MASS_SPECIES='{}.1,0.7'",
            stamp(start),
            stamp(end),
            id + 1
        )
    };
    let input = [
        line(0, [0, 0], 6.7, 50, 7),
        line(1, [0, 9], 7.3, 150, 11),
        line(2, [3, 3], 6.7, 50, 5),
        line(3, [1, 8], 7.1, 90, 9),
    ]
    .join("\n");
    let parsed = ReleaseConfig::parse_many(&input, std::path::Path::new("s577/RELEASES")).unwrap();
    let mut releases = ReleaseConfig::normalize_forward_mass(&parsed, &species).unwrap();
    assert_eq!(releases.len(), 4);
    let mut seeded = serde_json::to_value(&releases[3]).unwrap();
    seeded["release"]["sampling_seed"] = 77.into();
    releases[3] = serde_json::from_value(seeded).unwrap();
    let grid = GridDomain {
        xlon0: 6.0,
        ylat0: 50.0,
        dx: 0.25,
        dy: 0.25,
        nx: 8,
        ny: 4,
    };
    ForwardReleaseSchedule::admit(&releases, &species, grid, ReleaseAllocationInput::Fresh).unwrap()
}

/// Step time, particle bytes and sampling bytes of every member, ordered by logical index.
type Released = Vec<(u32, u32, Vec<u8>, Vec<u8>)>;

/// Release all members of a schedule with steps of 2 s, so that some instants lie between steps.
fn run(schedule: &ForwardReleaseSchedule) -> Released {
    let mut canonical = schedule.canonical.clone().unwrap();
    let mut released = Vec::new();
    for second in (0..=10).step_by(2) {
        let Some((next, batch)) = canonical.prepare(&stamp(second), PARTICLES, KEY).unwrap() else {
            continue;
        };
        for (particle, sample) in batch.particles.iter().zip(&batch.samples) {
            released.push((
                particle.logical_identity().unwrap().index(),
                second,
                bytemuck::bytes_of(particle).to_vec(),
                bytemuck::bytes_of(sample).to_vec(),
            ));
        }
        canonical = next;
    }
    released.sort_unstable();
    released
}

#[test]
fn test_release_cohorts_of_any_cut_equal_the_complete_schedule() {
    let complete = schedule();
    let expected = run(&complete);
    assert_eq!(expected.len(), PARTICLES);
    let indices: Vec<_> = expected.iter().map(|member| member.0 as usize).collect();
    assert_eq!(indices, (0..PARTICLES).collect::<Vec<_>>());
    for capacity in 1..=PARTICLES {
        let mut observed = Vec::new();
        for start in (0..PARTICLES).step_by(capacity) {
            let end = (start + capacity).min(PARTICLES);
            let part = complete.cohort(&(start as u64..end as u64)).unwrap();
            assert_eq!(part.pending_members(), Some((end - start) as u64));
            assert!(!part.supports_legacy_diagnostics());
            assert!(Arc::ptr_eq(
                &part.shared_admission().unwrap(),
                &complete.shared_admission().unwrap()
            ));
            observed.extend(run(&part));
        }
        assert!(observed == expected, "cohorts of {capacity}");
    }
}

#[test]
fn test_release_cohort_outside_the_population_is_refused() {
    let complete = schedule();
    let total = PARTICLES as u64;
    for range in [0..0, 5..5, 0..total + 1, total..total + 1] {
        assert!(matches!(
            complete.cohort(&range),
            Err(ReleaseInjectionError::CohortRange { .. })
        ));
    }
}
