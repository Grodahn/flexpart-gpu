//! Additive cohort accumulation contract tests (#170).
//!
//! The claim under test is the cohort-boundary invariant: for the same logical
//! particles and the same sampling decisions, the assembled additive field is
//! identical for a monolithic accumulation, two equal cohorts, several uneven
//! cohorts and any completion order. The tests use deliberately non-dyadic
//! per-sample contributions, so every sample is really rounded and the equality
//! cannot come from values that happen to be exact.
//!
//! They also prove the fail-closed boundary: approaching the declared bound
//! still works, exceeding it is reported rather than saturated or wrapped, and
//! a dataset whose stored values contradict its declared accumulator contract is
//! rejected.

use flexpart_gpu::output::{
    AccumulatedUnit, AccumulationEnvelope, AccumulationError, AccumulationKey, AccumulationRole,
    CohortAccumulator, DeviceAccumulatorLane, FixedPointFormat, ParticleContributionLimits,
    PopulationAccumulator, ProducedQuantity, ScientificOutputDataset,
    ACCUMULATION_CONTRACT_VERSION, FAULT_OVERFLOW, LEGACY_ACCUMULATION_CONTRACT_VERSION,
};
use serde_json::Value;

/// The analytic dataset under the current contract version.
const COHORT_FIXTURE: &str = include_str!("../fixtures/output/one-cell-cohort-fixed-point-v2.json");

/// The same case as #170 published it, under contract version 1.
const HISTORICAL_COHORT_FIXTURE: &str =
    include_str!("../fixtures/output/one-cell-cohort-fixed-point-v1.json");

/// Logical population of the analytic cases: eight particles, five samples.
const LOGICAL_PARTICLES: u32 = 8;
const SAMPLES_PER_WINDOW: u32 = 5;
const SAMPLING_INTERVAL_S: f64 = 900.0;
const WINDOW_S: f64 = 3600.0;
/// Each particle deposits at most once per path in each 900 s step.
const DEPOSITION_STEPS_PER_WINDOW: u64 = 4;
const INVENTORY_KG: f64 = 1.0;

/// The envelope the analytic cases declare.
fn envelope() -> AccumulationEnvelope {
    AccumulationEnvelope {
        species_inventory_kg: INVENTORY_KG,
        longest_window_s: WINDOW_S,
        logical_particle_count: u64::from(LOGICAL_PARTICLES),
        contributions_per_particle: ParticleContributionLimits {
            airborne_residence: Some(u64::from(SAMPLES_PER_WINDOW)),
            airborne_instant: Some(1),
            wet_deposition: Some(DEPOSITION_STEPS_PER_WINDOW),
            dry_deposition: Some(DEPOSITION_STEPS_PER_WINDOW),
        },
        relative_accuracy: 1e-9,
    }
}

fn residence_format() -> FixedPointFormat {
    envelope()
        .admit(AccumulatedUnit::KilogramSecond)
        .expect("the analytic envelope is feasible")
}

fn mass_format() -> FixedPointFormat {
    envelope()
        .admit(AccumulatedUnit::Kilogram)
        .expect("the analytic envelope is feasible")
}

fn residence_bound() -> u64 {
    envelope()
        .max_cell_quanta(&residence_format())
        .expect("the worst case fits a lane")
}

fn key(
    quantity: ProducedQuantity,
    mass_slot: u8,
    window_index: u32,
    cell_index: u32,
) -> AccumulationKey {
    AccumulationKey {
        quantity,
        mass_slot,
        window_index,
        cell_index,
    }
}

/// Per-sample residence contributions of one logical particle [kg s].
///
/// The mass share is non-dyadic on purpose, and the particle visits two cells
/// so that cohort partitions cannot be hidden by a single-cell field.
fn residence_samples(particle: u32) -> Vec<(AccumulationKey, f64)> {
    let share_kg = INVENTORY_KG / f64::from(LOGICAL_PARTICLES);
    let mass_kg = share_kg * (1.0 + f64::from(particle % 3) / 7.0);
    (0..SAMPLES_PER_WINDOW)
        .map(|sample| {
            let weight = if sample == 0 || sample == SAMPLES_PER_WINDOW - 1 {
                0.5
            } else {
                1.0
            };
            let cell_index = (particle + sample) % 2;
            (
                key(
                    ProducedQuantity::AirborneMassResidenceTime,
                    0,
                    0,
                    cell_index,
                ),
                mass_kg * weight * SAMPLING_INTERVAL_S,
            )
        })
        .collect()
}

/// Build one cohort from a group of logical particles.
fn cohort_of(cohort_index: u32, particles: &[u32], format: FixedPointFormat) -> CohortAccumulator {
    let mut cohort = CohortAccumulator::new(cohort_index, format);
    for particle in particles {
        for (lane, value) in residence_samples(*particle) {
            cohort
                .add_sample(lane, value)
                .expect("an analytic contribution is representable");
        }
    }
    cohort
}

/// Assemble a partition of the population, merging in the given order.
fn assemble(partition: &[&[u32]], reversed: bool) -> PopulationAccumulator {
    let format = residence_format();
    let cohorts: Vec<CohortAccumulator> = partition
        .iter()
        .enumerate()
        .map(|(index, particles)| {
            cohort_of(
                u32::try_from(index).expect("few cohorts"),
                particles,
                format,
            )
        })
        .collect();
    let mut population = PopulationAccumulator::new(format, residence_bound());
    if reversed {
        for cohort in cohorts.iter().rev() {
            population.merge(cohort).expect("a cohort merges once");
        }
    } else {
        for cohort in &cohorts {
            population.merge(cohort).expect("a cohort merges once");
        }
    }
    population
}

fn totals(population: &PopulationAccumulator) -> Vec<(AccumulationKey, u128)> {
    population
        .totals()
        .map(|(lane, quanta)| (*lane, *quanta))
        .collect()
}

#[test]
fn test_cohort_partitions_and_orders_assemble_identical_quanta() {
    let monolithic = assemble(&[&[0, 1, 2, 3, 4, 5, 6, 7]], false);
    let two_equal = assemble(&[&[0, 1, 2, 3], &[4, 5, 6, 7]], false);
    let uneven = assemble(&[&[0], &[1, 2, 3, 4, 5], &[6, 7]], false);
    let reversed = assemble(&[&[0], &[1, 2, 3, 4, 5], &[6, 7]], true);
    let single_particle_cohorts =
        assemble(&[&[0], &[1], &[2], &[3], &[4], &[5], &[6], &[7]], false);

    let expected = totals(&monolithic);
    assert!(
        !expected.is_empty(),
        "the analytic population must touch at least one cell"
    );
    for (name, population) in [
        ("two equal cohorts", &two_equal),
        ("uneven cohorts", &uneven),
        ("reversed completion order", &reversed),
        ("one cohort per particle", &single_particle_cohorts),
    ] {
        assert_eq!(
            totals(population),
            expected,
            "{name} must assemble the same quanta as a monolithic accumulation"
        );
    }
    assert_eq!(monolithic.merged_cohort_count(), 1);
    assert_eq!(single_particle_cohorts.merged_cohort_count(), 8);

    // The assembled residence time reproduces the analytic integral inside the
    // predeclared bound: the quantization bound of the envelope plus the
    // binary64 summation bound `n * u * sum|x|` of the reference sum itself,
    // which is the larger of the two and belongs to the reference, not to the
    // accumulator.
    let analytic: f64 = (0..LOGICAL_PARTICLES)
        .flat_map(residence_samples)
        .map(|(_, value)| value)
        .sum();
    let assembled: f64 = expected
        .iter()
        .map(|(_, quanta)| monolithic.format().decode(*quanta))
        .sum();
    let terms = f64::from(LOGICAL_PARTICLES * SAMPLES_PER_WINDOW);
    let reference_summation_bound = terms * (f64::EPSILON / 2.0) * analytic.abs();
    let bound = envelope()
        .quantization_error_bound(monolithic.format())
        .expect("the analytic limits are declared")
        + reference_summation_bound;
    assert!(
        (assembled - analytic).abs() <= bound,
        "assembled {assembled} differs from the analytic integral {analytic} by more than {bound}"
    );
}

#[test]
fn test_quantizing_cohort_subtotals_breaks_the_invariant() {
    // The contract fixes the quantization point at the individual sample. This
    // test shows why: quantizing cohort subtotals instead makes the assembled
    // total depend on the partition, which is exactly what #170 forbids.
    let coarse = FixedPointFormat::new(AccumulatedUnit::Kilogram, 2).expect("a coarse scale");
    let contributions = [0.3, 0.3, 0.3, 0.3];
    let per_sample: u64 = contributions
        .iter()
        .map(|value| coarse.quantize(*value).expect("representable"))
        .sum();
    let one_subtotal = coarse
        .quantize(contributions.iter().sum::<f64>())
        .expect("representable");
    let two_subtotals: u64 = contributions
        .chunks(2)
        .map(|chunk| {
            coarse
                .quantize(chunk.iter().sum::<f64>())
                .expect("representable")
        })
        .sum();
    assert_eq!(
        per_sample, 4,
        "four samples of 0.3 kg at 0.25 kg per quantum"
    );
    assert_eq!(
        one_subtotal, 5,
        "one subtotal of 1.2 kg rounds up to five quanta"
    );
    assert_eq!(
        two_subtotals, 4,
        "two subtotals of 0.6 kg round down to two quanta each"
    );
    assert_ne!(
        one_subtotal, two_subtotals,
        "subtotal quantization is partition dependent, per-sample quantization is not"
    );
}

#[test]
fn test_species_lanes_stay_independent_across_cohorts() {
    let format = mass_format();
    let bound = envelope()
        .max_cell_quanta(&format)
        .expect("the worst case fits a lane");
    let mut population = PopulationAccumulator::new(format, bound);
    for (cohort_index, slot_values) in [[(0u8, 0.1), (1, 0.2)], [(0, 0.3), (1, 0.4)]]
        .into_iter()
        .enumerate()
    {
        let mut cohort =
            CohortAccumulator::new(u32::try_from(cohort_index).expect("two cohorts"), format);
        for (mass_slot, value) in slot_values {
            cohort
                .add_sample(
                    key(ProducedQuantity::DryDepositionMass, mass_slot, 0, 0),
                    value,
                )
                .expect("representable");
        }
        population.merge(&cohort).expect("merged");
    }
    let first = key(ProducedQuantity::DryDepositionMass, 0, 0, 0);
    let second = key(ProducedQuantity::DryDepositionMass, 1, 0, 0);
    assert!((population.physical(&first) - 0.4).abs() < 1e-15);
    assert!((population.physical(&second) - 0.6).abs() < 1e-15);
    assert_ne!(
        population.total_quanta(&first),
        population.total_quanta(&second),
        "species lanes must not alias"
    );
}

#[test]
fn test_wet_and_dry_deposition_remain_separately_attributable() {
    let format = mass_format();
    let mut cohort_a = CohortAccumulator::new(0, format);
    let mut cohort_b = CohortAccumulator::new(1, format);
    let wet = key(ProducedQuantity::WetDepositionMass, 0, 0, 0);
    let dry = key(ProducedQuantity::DryDepositionMass, 0, 0, 0);
    cohort_a.add_sample(wet, 0.2).expect("representable");
    cohort_a.add_sample(dry, 0.05).expect("representable");
    cohort_b.add_sample(wet, 0.3).expect("representable");
    cohort_b.add_sample(dry, 0.07).expect("representable");
    let mut population = PopulationAccumulator::new(format, u64::MAX);
    population.merge(&cohort_a).expect("merged");
    population.merge(&cohort_b).expect("merged");
    assert!((population.physical(&wet) - 0.5).abs() < 1e-15);
    assert!((population.physical(&dry) - 0.12).abs() < 1e-15);
    assert_eq!(
        ProducedQuantity::WetDepositionMass.removal_path(),
        Some(flexpart_gpu::output::RemovalPath::Wet)
    );
    assert_eq!(
        ProducedQuantity::DryDepositionMass.removal_path(),
        Some(flexpart_gpu::output::RemovalPath::Dry)
    );
}

#[test]
fn test_output_windows_stay_separate_under_cohort_partitioning() {
    let format = residence_format();
    let mut population = PopulationAccumulator::new(format, residence_bound());
    let mut cohort = CohortAccumulator::new(0, format);
    for window_index in 0..3u32 {
        cohort
            .add_sample(
                key(
                    ProducedQuantity::AirborneMassResidenceTime,
                    0,
                    window_index,
                    0,
                ),
                f64::from(window_index + 1) * 100.0,
            )
            .expect("representable");
    }
    population.merge(&cohort).expect("merged");
    for window_index in 0..3u32 {
        let lane = key(
            ProducedQuantity::AirborneMassResidenceTime,
            0,
            window_index,
            0,
        );
        let expected = f64::from(window_index + 1) * 100.0;
        assert!(
            (population.physical(&lane) - expected).abs() < 1e-9,
            "window {window_index} must keep its own total"
        );
    }
}

#[test]
fn test_small_contributions_are_resolved_down_to_half_a_quantum() {
    let format = residence_format();
    let quantum = format.quantum();
    assert_eq!(format.quantize(quantum).expect("representable"), 1);
    assert_eq!(format.quantize(quantum * 0.5).expect("representable"), 1);
    // Below half a quantum a contribution rounds to zero. That is the silent
    // error the resolution bound of the envelope keeps negligible, and it is
    // the reason the contract selects the finest scale its range allows.
    assert_eq!(format.quantize(quantum * 0.4).expect("representable"), 0);
    let mut cohort = CohortAccumulator::new(0, format);
    let lane = key(ProducedQuantity::AirborneMassResidenceTime, 0, 0, 0);
    for _ in 0..1_000 {
        cohort.add_sample(lane, quantum).expect("representable");
    }
    let mut population = PopulationAccumulator::new(format, residence_bound());
    population.merge(&cohort).expect("merged");
    assert_eq!(population.total_quanta(&lane), 1_000);
    assert!(
        quantum * 1_000.0
            <= envelope().relative_accuracy * envelope().worst_case_cell_value(format.unit()),
        "a thousand quanta must stay inside the declared accuracy"
    );
}

#[test]
fn test_one_cell_may_hold_the_whole_inventory_up_to_the_declared_bound() {
    let format = residence_format();
    let bound = residence_bound();
    let mut population = PopulationAccumulator::new(format, bound);
    let lane = key(ProducedQuantity::AirborneMassResidenceTime, 0, 0, 0);
    let mut cohort = CohortAccumulator::new(0, format);
    // The whole released inventory resides in one cell for the whole window.
    cohort
        .add_sample(lane, INVENTORY_KG * WINDOW_S)
        .expect("the worst case is representable");
    population.merge(&cohort).expect("merged");
    let physical = population.total_quanta(&lane);
    assert!((population.physical(&lane) - INVENTORY_KG * WINDOW_S).abs() == 0.0);

    // Up to half a quantum of rounding for each of the 40 contributions is
    // legitimate on top of the physical content, and nothing beyond it.
    let reserve = u64::from(LOGICAL_PARTICLES * SAMPLES_PER_WINDOW / 2);
    assert_eq!(physical + u128::from(reserve), u128::from(bound));
    let mut rounding = CohortAccumulator::new(2, format);
    rounding.add_quanta(lane, reserve).expect("representable");
    population.merge(&rounding).expect("the reserve is usable");
    assert_eq!(population.total_quanta(&lane), u128::from(bound));

    let mut beyond = CohortAccumulator::new(1, format);
    beyond
        .add_sample(lane, format.quantum())
        .expect("representable");
    assert!(matches!(
        population.merge(&beyond),
        Err(AccumulationError::EnvelopeExceeded { .. })
    ));
}

#[test]
fn test_explicit_overflow_is_reported_without_saturation_or_wraparound() {
    let format = FixedPointFormat::new(AccumulatedUnit::Kilogram, 63).expect("a fine scale");
    let mut lane = DeviceAccumulatorLane::new();
    lane.add_quanta(u64::MAX).expect("fills the lane");
    let overflow = lane.add_quanta(1);
    assert!(matches!(
        overflow,
        Err(AccumulationError::LaneOverflow { quanta: 1 })
    ));
    assert_eq!(lane.fault(), FAULT_OVERFLOW);
    assert!(lane.is_faulted());
    assert_ne!(
        lane.raw_quanta(),
        u64::MAX,
        "the device words wrap; only the fault word makes the cell unusable"
    );

    let mut cohort = CohortAccumulator::new(0, format);
    let cell = key(ProducedQuantity::WetDepositionMass, 0, 0, 0);
    cohort
        .add_quanta(cell, u64::MAX)
        .expect("fills the cohort lane");
    assert!(matches!(
        cohort.add_quanta(cell, 1),
        Err(AccumulationError::LaneOverflow { .. })
    ));
    let mut population = PopulationAccumulator::new(format, u64::MAX);
    assert!(
        matches!(
            population.merge(&cohort),
            Err(AccumulationError::FaultedLane { .. })
        ),
        "a faulted cohort must never contribute to a published field"
    );

    // A single contribution beyond the representable range is refused before it
    // reaches a lane, and the refusal is recorded for readback.
    let mut refusing = CohortAccumulator::new(1, format);
    assert!(matches!(
        refusing.add_sample(cell, 1e9),
        Err(AccumulationError::RangeExceeded { .. })
    ));
    assert!(refusing.fault_mask() != 0);
}

#[test]
fn test_float_accumulation_order_sensitivity_motivates_the_integer_lane() {
    // Cross-cohort accumulation is integer by contract. This measurement is the
    // reason: the same contributions summed in binary32, in a different order,
    // already disagree, while the integer lane is exact in every order.
    let contributions: Vec<f32> = (0..4_096)
        .map(|index| 1.0e-4 + (index as f32) * 1.0e-9)
        .collect();
    let forward: f32 = contributions.iter().sum();
    let backward: f32 = contributions.iter().rev().sum();
    let exact: f64 = contributions.iter().map(|value| f64::from(*value)).sum();
    let spread = f64::from(forward) - f64::from(backward);
    assert!(
        spread.abs() > 0.0,
        "binary32 summation of {} contributions must be order dependent",
        contributions.len()
    );
    assert!(
        (f64::from(forward) - exact).abs() / exact > 1e-8,
        "binary32 summation must lose more than the integer lane"
    );

    let format = residence_format();
    let mut forward_lane = DeviceAccumulatorLane::new();
    let mut backward_lane = DeviceAccumulatorLane::new();
    for value in &contributions {
        forward_lane
            .add_quanta(format.quantize(f64::from(*value)).expect("representable"))
            .expect("fits");
    }
    for value in contributions.iter().rev() {
        backward_lane
            .add_quanta(format.quantize(f64::from(*value)).expect("representable"))
            .expect("fits");
    }
    assert_eq!(
        forward_lane.quanta().expect("unfaulted"),
        backward_lane.quanta().expect("unfaulted"),
        "the integer lane is order independent"
    );
}

#[test]
fn test_cohort_fixture_declares_the_admitted_accumulator_contract() {
    let dataset: ScientificOutputDataset =
        serde_json::from_str(COHORT_FIXTURE).expect("the cohort fixture satisfies the contract");
    let flexpart_gpu::output::ValueRepresentation::DeviceFixedPointQ64V1(contract) =
        &dataset.representation
    else {
        panic!("the cohort fixture stores decoded fixed-point totals");
    };
    contract.validate().expect("a supported contract");
    assert_eq!(contract.contract_version, ACCUMULATION_CONTRACT_VERSION);
    assert_eq!(contract.merged_cohort_count, 3);

    let residence_lane = contract
        .lane(AccumulatedUnit::KilogramSecond)
        .expect("the dataset stores a residence-time field");
    let mass_lane = contract
        .lane(AccumulatedUnit::Kilogram)
        .expect("the dataset stores airborne and deposited mass");
    assert_eq!(
        residence_lane.format().expect("supported"),
        residence_format(),
        "the declared residence scale must be the one the envelope admits"
    );
    assert_eq!(
        mass_lane.format().expect("supported"),
        mass_format(),
        "the declared mass scale must be the one the envelope admits"
    );
    assert_eq!(residence_lane.max_cell_quanta, residence_bound());
    assert_eq!(
        mass_lane.max_cell_quanta,
        envelope()
            .max_cell_quanta(&mass_format())
            .expect("the worst case fits a lane")
    );

    for variable in &dataset.variables {
        if variable.quantity.accumulation_role() != AccumulationRole::AdditiveQuanta {
            continue;
        }
        let lane = contract
            .lane(variable.quantity.accumulated_unit())
            .expect("every additive field has a declared lane");
        let format = lane.format().expect("supported");
        for value in &variable.values {
            assert!(
                format.is_exact_multiple(*value),
                "field {} value {value} must be a quantum multiple",
                variable.name
            );
        }
    }
}

#[test]
fn test_historical_cohort_fixture_stays_readable_with_its_own_identity() {
    // Contract version 2 changes the declared per-cell bound only. The dataset
    // of #170 keeps its version, its bounds without a rounding reserve and
    // every stored value.
    let historical: Value = serde_json::from_str(HISTORICAL_COHORT_FIXTURE).expect("JSON");
    let current: Value = serde_json::from_str(COHORT_FIXTURE).expect("JSON");
    serde_json::from_value::<ScientificOutputDataset>(historical.clone())
        .expect("a version 1 dataset stays readable");
    let contract = |document: &Value| {
        document["dataset"]["representation"]["device_fixed_point_q64_v1"].clone()
    };
    assert_eq!(
        contract(&historical)["contract_version"],
        serde_json::json!(LEGACY_ACCUMULATION_CONTRACT_VERSION)
    );
    for (lane, reserve) in [(0, 20), (1, 16)] {
        let (old, new) = (
            &contract(&historical)["lanes"][lane],
            &contract(&current)["lanes"][lane],
        );
        assert_eq!(old["unit"], new["unit"]);
        assert_eq!(old["scale_exponent_bits"], new["scale_exponent_bits"]);
        assert_eq!(
            old["max_cell_quanta"].as_u64().expect("an integer") + reserve,
            new["max_cell_quanta"].as_u64().expect("an integer")
        );
    }
    assert_eq!(
        historical["dataset"]["variables"],
        current["dataset"]["variables"]
    );
}

#[test]
fn test_stored_values_that_contradict_the_accumulator_contract_fail_closed() {
    let document: Value = serde_json::from_str(COHORT_FIXTURE).expect("fixture is JSON");

    // Quantum exactness is a necessary condition, not a complete one: far above
    // the quantum every binary64 neighbour of a value is itself a multiple. It
    // bites where it matters, below one unit of the lane, and it is what proves
    // that a stored additive field really is a decoded quantum total.
    let mut perturbed = document.clone();
    let quantum = residence_format().quantum();
    assert!(quantum < 1.0, "the residence quantum is far below one kg s");
    perturbed["dataset"]["variables"][0]["values"][0] = serde_json::json!(0.1);
    let message = serde_json::from_value::<ScientificOutputDataset>(perturbed)
        .expect_err("0.1 kg s is not a multiple of the declared quantum")
        .to_string();
    assert!(
        message.contains("not a multiple of the declared quantum"),
        "unexpected rejection: {message}"
    );

    let mut without_lane = document.clone();
    without_lane["dataset"]["representation"]["device_fixed_point_q64_v1"]["lanes"] = serde_json::json!([{
        "unit": "kilogram_second",
        "scale_exponent_bits": 52,
        "max_cell_quanta": residence_bound(),
    }]);
    let message = serde_json::from_value::<ScientificOutputDataset>(without_lane)
        .expect_err("a stored mass field needs a declared mass lane")
        .to_string();
    assert!(
        message.contains("which the contract does not declare"),
        "unexpected rejection: {message}"
    );

    let mut narrow = document.clone();
    narrow["dataset"]["representation"]["device_fixed_point_q64_v1"]["width_bits"] =
        serde_json::json!(32);
    let message = serde_json::from_value::<ScientificOutputDataset>(narrow)
        .expect_err("a 32-bit lane is not the contract layout")
        .to_string();
    assert!(
        message.contains("is not the contract layout"),
        "unexpected rejection: {message}"
    );

    let mut beyond = document.clone();
    beyond["dataset"]["representation"]["device_fixed_point_q64_v1"]["lanes"][0]
        ["max_cell_quanta"] = serde_json::json!(1);
    let message = serde_json::from_value::<ScientificOutputDataset>(beyond)
        .expect_err("a stored value beyond the declared bound must be rejected")
        .to_string();
    assert!(
        message.contains("exceeds the declared per-cell bound"),
        "unexpected rejection: {message}"
    );
}

#[test]
fn test_scalable_transport_populations_are_admissible_at_the_declared_accuracy() {
    // The #163 milestone targets Europe-wide runs of 14 to 21 days with very
    // large logical populations. The per-cell bound does not grow with the
    // population: it is the released inventory held in one cell for one window.
    // The population enters only through the number of quantization events, so
    // the question is whether range and resolution can be met at the same time.
    let three_hour_window_s = 10_800.0;
    // 3 h / 900 s, both endpoints included, and one deposition contribution per
    // path in each 900 s step of a 3 h output interval. The step is a parameter
    // of this envelope, not a statement about the production time step.
    let contributions_per_particle = ParticleContributionLimits {
        wet_deposition: Some(12),
        dry_deposition: Some(12),
        ..ParticleContributionLimits::airborne_quadrature(10_800, 900, 1)
            .expect("a whole number of samples")
    };
    assert_eq!(contributions_per_particle.airborne_residence, Some(13));
    for logical_particle_count in [10_000_000u64, 50_000_000, 100_000_000] {
        let stress = AccumulationEnvelope {
            species_inventory_kg: 1.0,
            longest_window_s: three_hour_window_s,
            logical_particle_count,
            contributions_per_particle,
            relative_accuracy: 1e-9,
        };
        for unit in [AccumulatedUnit::Kilogram, AccumulatedUnit::KilogramSecond] {
            let format = stress.admit(unit).unwrap_or_else(|error| {
                panic!("{logical_particle_count} particles, {unit:?}: {error}")
            });
            stress
                .admit_format(&format)
                .expect("the admitted format serves its own envelope");
            let worst_case = stress.worst_case_cell_value(unit);
            assert!(
                format.max_representable() >= worst_case,
                "{logical_particle_count} particles, {unit:?}: the worst case must be representable"
            );
            assert!(
                stress
                    .quantization_error_bound(&format)
                    .expect("every limit is declared")
                    <= stress.relative_accuracy * worst_case,
                "{logical_particle_count} particles, {unit:?}: the quantum must meet the accuracy claim"
            );
            let bound = stress
                .max_cell_quanta(&format)
                .expect("the worst case fits a lane");
            assert!(bound > 0 && u128::from(bound) <= u128::from(u64::MAX));
        }
    }

    // A population that is large enough to exhaust the joint requirement is
    // rejected rather than served with a quantum that loses mass silently.
    let infeasible = AccumulationEnvelope {
        species_inventory_kg: 1.0,
        longest_window_s: three_hour_window_s,
        logical_particle_count: u64::from(u32::MAX) * 1_000_000,
        contributions_per_particle,
        relative_accuracy: 1e-15,
    };
    assert!(matches!(
        infeasible.admit(AccumulatedUnit::KilogramSecond),
        Err(AccumulationError::InfeasibleEnvelope { .. })
    ));
}
