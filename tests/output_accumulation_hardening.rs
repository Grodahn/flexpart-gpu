//! Boundary regressions of the cohort accumulation contract (#484).
//!
//! Each case reproduces a failure of contract version 1: a rejected cohort that
//! was already partly merged, legitimate rounded contributions beyond the
//! declared bound, a scale without room for the rounding reserve, and an
//! accuracy requirement that was capped instead of refused. The two-word device
//! sequence is covered next to its model in `src/output/accumulation.rs`.
//!
//! All evidence is analytical. The large populations are envelopes: their
//! quantum totals are integer multiples and no particle is simulated.

use flexpart_gpu::output::{
    AccumulatedUnit, AccumulationEnvelope, AccumulationError, AccumulationKey, CohortAccumulator,
    FixedPointFormat, ParticleContributionLimits, PopulationAccumulator, ProducedQuantity,
    MAX_ADMITTED_CELL_QUANTA,
};

fn wet_key(cell_index: u32) -> AccumulationKey {
    AccumulationKey {
        quantity: ProducedQuantity::WetDepositionMass,
        mass_slot: 0,
        window_index: 0,
        cell_index,
    }
}

fn mass_format(bits: u32) -> FixedPointFormat {
    FixedPointFormat::new(AccumulatedUnit::Kilogram, bits).expect("a valid scale")
}

/// A cohort with one quantum count per wet-deposition cell.
fn cohort(index: u32, format: FixedPointFormat, cells: &[u64]) -> CohortAccumulator {
    let mut cohort = CohortAccumulator::new(index, format);
    for (cell, quanta) in (0..).zip(cells) {
        cohort
            .add_quanta(wet_key(cell), *quanta)
            .expect("one addition fits a lane");
    }
    cohort
}

/// Limits for a population in which every quantity receives the same count.
fn uniform_limits(count: u64) -> ParticleContributionLimits {
    ParticleContributionLimits {
        airborne_residence: Some(count),
        airborne_instant: Some(count),
        wet_deposition: Some(count),
        dry_deposition: Some(count),
    }
}

/// An envelope of single-contribution particles with a one-second window.
fn envelope(
    species_inventory_kg: f64,
    logical_particle_count: u64,
    relative_accuracy: f64,
) -> AccumulationEnvelope {
    AccumulationEnvelope {
        species_inventory_kg,
        longest_window_s: 1.0,
        logical_particle_count,
        contributions_per_particle: uniform_limits(1),
        relative_accuracy,
    }
}

/// Assert that merging `rejected` fails and leaves no trace, then that
/// `corrected`, the same cohort index, is still accepted.
fn assert_rejection_is_transactional(
    population: &mut PopulationAccumulator,
    rejected: &CohortAccumulator,
    corrected: &CohortAccumulator,
) -> AccumulationError {
    assert_eq!(rejected.cohort_index(), corrected.cohort_index());
    let before = population.clone();
    let error = population
        .merge(rejected)
        .expect_err("the cohort is defective");
    assert_eq!(*population, before, "a rejected cohort must leave no trace");
    population
        .merge(corrected)
        .expect("the corrected cohort is accepted under the same index");
    assert_eq!(
        population.merged_cohort_count(),
        before.merged_cohort_count() + 1
    );
    error
}

#[test]
fn test_faulted_late_lane_leaves_no_earlier_lane_merged() {
    let format = mass_format(20);
    let mut population = PopulationAccumulator::new(format, 1_000);
    population
        .merge(&cohort(0, format, &[10, 20, 30]))
        .expect("merged");
    let mut faulted = cohort(1, format, &[1, 2, u64::MAX]);
    faulted
        .add_quanta(wet_key(2), 1)
        .expect_err("the last lane overflows");
    let corrected = cohort(1, format, &[1, 2, 3]);
    let error = assert_rejection_is_transactional(&mut population, &faulted, &corrected);
    assert!(matches!(error, AccumulationError::FaultedLane { .. }));
    for (cell, expected) in [(0, 11), (1, 22), (2, 33)] {
        assert_eq!(population.total_quanta(&wet_key(cell)), expected);
    }
}

#[test]
fn test_late_envelope_excess_leaves_no_earlier_lane_merged() {
    let format = mass_format(20);
    let mut population = PopulationAccumulator::new(format, 100);
    population
        .merge(&cohort(0, format, &[10, 90]))
        .expect("merged");
    // The first lane fits, the second passes the bound by one quantum, and the
    // third is new to the population.
    let excessive = cohort(7, format, &[5, 11, 1]);
    let corrected = cohort(7, format, &[5, 10, 1]);
    let error = assert_rejection_is_transactional(&mut population, &excessive, &corrected);
    assert_eq!(
        error,
        AccumulationError::EnvelopeExceeded {
            quanta: 101,
            max: 100
        }
    );
    assert_eq!(population.total_quanta(&wet_key(1)), 100);
}

#[test]
fn test_duplicate_and_foreign_format_cohorts_leave_no_trace() {
    let format = mass_format(20);
    let mut population = PopulationAccumulator::new(format, 1_000);
    let first = cohort(0, format, &[10]);
    population.merge(&first).expect("merged");
    let before = population.clone();
    assert_eq!(
        population.merge(&first),
        Err(AccumulationError::DuplicateCohort { cohort_index: 0 })
    );
    assert_eq!(population, before, "a duplicate must not be counted");
    let foreign = cohort(1, mass_format(21), &[10]);
    let corrected = cohort(1, format, &[5]);
    let error = assert_rejection_is_transactional(&mut population, &foreign, &corrected);
    assert!(matches!(error, AccumulationError::FormatMismatch { .. }));
}

#[test]
fn test_retried_cohorts_assemble_the_same_totals_in_every_order() {
    let format = mass_format(20);
    let cohorts = [
        cohort(0, format, &[1, 0, 7]),
        cohort(1, format, &[2, 5]),
        cohort(2, format, &[4, 9, 11, 13]),
    ];
    let excessive = cohort(1, format, &[2, 1_000]);
    let mut assembled = Vec::new();
    for order in [
        [0, 1, 2],
        [0, 2, 1],
        [1, 0, 2],
        [1, 2, 0],
        [2, 0, 1],
        [2, 1, 0],
    ] {
        let mut population = PopulationAccumulator::new(format, 100);
        for index in order {
            population
                .merge(&excessive)
                .expect_err("the defective cohort is refused at every point");
            population.merge(&cohorts[index]).expect("merged");
        }
        assembled.push(population);
    }
    assert!(assembled.windows(2).all(|pair| pair[0] == pair[1]));
}

#[test]
fn test_legitimate_rounded_contributions_fit_the_conservative_bound() {
    // Four contributions of together 1 kg at half a kilogram per quantum: three
    // of them round up, so the sum is three quanta while the rounded physical
    // bound is two. Contract version 1 refused this cell.
    let format = mass_format(1);
    let four = envelope(1.0, 4, 0.9);
    let bound = four.max_cell_quanta(&format).expect("fits");
    assert_eq!(format.quantize(1.0).expect("representable"), 2);
    assert_eq!(bound, 4, "floor(1 kg * 2 + 4 / 2)");

    let mut sampled = CohortAccumulator::new(0, format);
    for value in [0.3, 0.3, 0.3, 0.1] {
        sampled
            .add_sample(wet_key(0), value)
            .expect("representable");
    }
    let mut population = PopulationAccumulator::new(format, bound);
    population
        .merge(&sampled)
        .expect("a legitimate cell is accepted");
    assert_eq!(population.total_quanta(&wet_key(0)), 3);

    // The bound is attained: 0.25 kg is half a quantum and rounds up.
    let worst: u64 = [0.25; 4]
        .iter()
        .map(|value| format.quantize(*value).expect("representable"))
        .sum();
    assert_eq!(worst, bound, "no smaller bound would be conservative");

    let mut full = PopulationAccumulator::new(format, bound);
    full.merge(&cohort(0, format, &[bound]))
        .expect("the bound itself is admitted");
    assert!(matches!(
        full.merge(&cohort(1, format, &[1])),
        Err(AccumulationError::EnvelopeExceeded { .. })
    ));
}

#[test]
fn test_scale_admission_reserves_room_for_the_rounding() {
    // At 2^63 quanta per kilogram the physical content alone fills a lane up to
    // the last value binary64 can name. One contribution cannot exceed it, two
    // can, so the scale has to give way.
    let inventory = 2.0 - f64::EPSILON;
    for (contributions, bits) in [(1, 63), (2, 62), (1_000_000, 62)] {
        let tight = envelope(inventory, contributions, 1e-3);
        let format = tight.admit(AccumulatedUnit::Kilogram).expect("feasible");
        assert_eq!(
            format.scale_exponent_bits(),
            bits,
            "{contributions} contributions"
        );
        assert!(tight.max_cell_quanta(&format).expect("fits") <= MAX_ADMITTED_CELL_QUANTA);
    }
    let crowded = envelope(inventory, 2, 1e-3);
    assert!(matches!(
        crowded.max_cell_quanta(&mass_format(63)),
        Err(AccumulationError::RangeExceeded { .. })
    ));
    assert!(matches!(
        crowded.admit_format(&mass_format(63)),
        Err(AccumulationError::FormatOutsideEnvelope {
            bits: 63,
            maximum: 62,
            ..
        })
    ));

    // The reserve alone decides here: E / 2 is exactly the lane limit minus the
    // physical quantum count, then one contribution pair more.
    let reserve = MAX_ADMITTED_CELL_QUANTA - 1;
    let filled = AccumulationEnvelope {
        contributions_per_particle: uniform_limits(2),
        ..envelope(1.0, reserve, 0.9)
    };
    assert_eq!(
        filled.max_cell_quanta(&mass_format(0)).expect("fits"),
        MAX_ADMITTED_CELL_QUANTA
    );
    let overfilled = AccumulationEnvelope {
        logical_particle_count: reserve + 1,
        ..filled
    };
    assert!(overfilled.max_cell_quanta(&mass_format(0)).is_err());
    assert!(matches!(
        overfilled.maximum_scale_exponent_bits(AccumulatedUnit::Kilogram),
        Err(AccumulationError::DegenerateEnvelope { .. })
    ));
}

#[test]
#[allow(clippy::float_cmp)] // Exact round trips at the lane limit are the claim.
fn test_largest_admitted_total_survives_the_dataset_round_trip() {
    let format = mass_format(63);
    let decoded = format.decode(u128::from(MAX_ADMITTED_CELL_QUANTA));
    assert_eq!(decoded, format.max_representable());
    assert_eq!(format.quantize(decoded), Ok(MAX_ADMITTED_CELL_QUANTA));
    // A full lane rounds up to the modulus and could not be stored again, which
    // is why admission stops 2047 quanta below it.
    let full = format.decode(u128::from(u64::MAX));
    assert!(matches!(
        format.quantize(full),
        Err(AccumulationError::RangeExceeded { .. })
    ));
    // Binary64 cannot name every integer total; the quantum count is normative.
    let odd = (1u64 << 53) + 1;
    assert_eq!(
        format.decode(u128::from(odd)),
        format.decode(u128::from(odd - 1))
    );
}

#[test]
fn test_bound_is_exact_where_binary64_would_round_it() {
    // B * S = (1 + 2^-52)^2 * 2^62 has bits below the binary64 resolution of
    // 1024 quanta at that magnitude, and the reserve is far below it too.
    let factor = 1.0 + f64::EPSILON;
    let fine = AccumulationEnvelope {
        longest_window_s: factor,
        ..envelope(factor, 3, 1e-3)
    };
    let format = FixedPointFormat::new(AccumulatedUnit::KilogramSecond, 62).expect("valid");
    // 2^62 + 2^11 + 2^-42, plus 3 / 2, rounded down.
    assert_eq!(
        fine.max_cell_quanta(&format).expect("fits"),
        (1 << 62) + (1 << 11) + 1
    );
}

#[test]
fn test_resolution_boundary_is_exact() {
    // E / 2 * 2^-bits <= eps * B with eps * B = 2^-10 kg: E = 2^21 contributions
    // need exactly 2^30 quanta per kilogram, one more needs 2^31.
    let exact = envelope(1.0, 1 << 21, f64::powi(2.0, -10));
    let unit = AccumulatedUnit::Kilogram;
    assert_eq!(exact.minimum_scale_exponent_bits(unit), Ok(30));
    let above = AccumulationEnvelope {
        logical_particle_count: (1 << 21) + 1,
        ..exact
    };
    assert_eq!(above.minimum_scale_exponent_bits(unit), Ok(31));
    exact.admit_format(&mass_format(30)).expect("just inside");
    assert!(matches!(
        exact.admit_format(&mass_format(29)),
        Err(AccumulationError::FormatOutsideEnvelope { .. })
    ));
    assert!(matches!(
        above.admit_format(&mass_format(30)),
        Err(AccumulationError::FormatOutsideEnvelope { .. })
    ));
    // Above 2^53 binary64 merges neighbouring counts; the comparison must not.
    let wide = envelope(1.0, (1 << 60) + 1, f64::powi(2.0, -1));
    assert_eq!(wide.minimum_scale_exponent_bits(unit), Ok(61));
}

#[test]
fn test_accuracy_beyond_the_finest_scale_is_refused_not_capped() {
    // Contract version 1 capped the requirement at 63 bits, found it equal to
    // the finest scale and admitted a quantum 70 times too coarse.
    let small = envelope(1e-3, 1_300_000_000, 1e-9);
    assert_eq!(
        small.admit(AccumulatedUnit::Kilogram),
        Err(AccumulationError::InfeasibleEnvelope {
            minimum: 70,
            maximum: 63
        })
    );
    let error = small
        .quantization_error_bound(&mass_format(63))
        .expect("declared");
    assert!(error > 70.0 * 1e-9 * 1e-3, "{error}");
    assert!(small.admit_format(&mass_format(63)).is_err());

    // The search also ends for the smallest budget binary64 can express.
    let smallest = f64::from_bits(1);
    let extreme = AccumulationEnvelope {
        longest_window_s: smallest,
        ..envelope(smallest, u64::MAX, smallest)
    };
    assert!(matches!(
        extreme.admit(AccumulatedUnit::KilogramSecond),
        Err(AccumulationError::InfeasibleEnvelope { maximum: 63, .. })
    ));
}

#[test]
fn test_invalid_envelopes_are_refused_by_every_entry_point() {
    let valid = envelope(1.0, 1, 1e-3);
    let mut invalid = Vec::new();
    for value in [0.0, -1.0, f64::NAN, f64::INFINITY] {
        invalid.push(AccumulationEnvelope {
            species_inventory_kg: value,
            ..valid
        });
        invalid.push(AccumulationEnvelope {
            longest_window_s: value,
            ..valid
        });
    }
    invalid.push(AccumulationEnvelope {
        logical_particle_count: 0,
        ..valid
    });
    invalid.push(AccumulationEnvelope {
        contributions_per_particle: uniform_limits(0),
        ..valid
    });
    // The product overflows binary64; the exact bound is merely out of range.
    invalid.push(AccumulationEnvelope {
        longest_window_s: f64::MAX,
        ..envelope(f64::MAX, 1, 1e-3)
    });
    for unit in [AccumulatedUnit::Kilogram, AccumulatedUnit::KilogramSecond] {
        let format = FixedPointFormat::new(unit, 0).expect("valid");
        for envelope in &invalid {
            assert!(envelope.admit(unit).is_err(), "{envelope:?}");
            assert!(envelope.admit_format(&format).is_err(), "{envelope:?}");
            assert!(envelope.max_cell_quanta(&format).is_err(), "{envelope:?}");
            assert!(PopulationAccumulator::from_envelope(envelope, unit).is_err());
        }
        for relative_accuracy in [0.0, -1e-9, 1.0, f64::NAN, f64::INFINITY] {
            let envelope = AccumulationEnvelope {
                relative_accuracy,
                ..valid
            };
            assert!(matches!(
                envelope.admit(unit),
                Err(AccumulationError::DegenerateEnvelope { .. })
            ));
        }
    }
}

#[test]
fn test_deposition_contributions_must_be_declared_and_are_not_samples() {
    // The averaging window of 900 s holds two half-weighted endpoint samples,
    // while a deposition interval of 3 h at a 300 s step holds 36 events.
    let airborne = ParticleContributionLimits::airborne_quadrature(900, 900, 1).expect("valid");
    assert_eq!(airborne.airborne_residence, Some(2));
    let undeclared = AccumulationEnvelope {
        contributions_per_particle: airborne,
        ..envelope(1.0, 1_000, 1e-9)
    };
    undeclared
        .admit(AccumulatedUnit::KilogramSecond)
        .expect("the residence lane needs no deposition limit");
    assert_eq!(
        undeclared.admit(AccumulatedUnit::Kilogram),
        Err(AccumulationError::UndeclaredContributions {
            quantity: ProducedQuantity::WetDepositionMass
        })
    );

    let declared = AccumulationEnvelope {
        contributions_per_particle: ParticleContributionLimits {
            wet_deposition: Some(36),
            dry_deposition: Some(0),
            ..airborne
        },
        ..undeclared
    };
    assert_eq!(
        declared.quantization_events(AccumulatedUnit::Kilogram),
        Ok(36_000),
        "the kg lanes share the bound of their most frequent quantity"
    );
    assert_eq!(
        declared.quantization_events(AccumulatedUnit::KilogramSecond),
        Ok(2_000)
    );

    // A sample that is split into several additions to one lane rounds each time.
    let split = ParticleContributionLimits::airborne_quadrature(3_600, 900, 4).expect("valid");
    assert_eq!(split.airborne_residence, Some(20));
    assert_eq!(split.airborne_instant, Some(4));
    for (averaging, sampling, parts) in [(0, 900, 1), (900, 0, 1), (900, 900, 0), (1_000, 900, 1)] {
        assert!(
            ParticleContributionLimits::airborne_quadrature(averaging, sampling, parts).is_err()
        );
    }
}

#[test]
fn test_binary32_shares_need_an_inventory_bound_that_includes_their_excess() {
    // The rounding reserve covers quantization only. Ten million equal binary32
    // shares of 1 kg sum to slightly more than 1 kg, which at 2^62 quanta per
    // kilogram is far beyond half a quantum per contribution.
    const PARTICLES: u64 = 10_000_000;
    #[allow(clippy::cast_possible_truncation)]
    let share = f64::from((1.0 / PARTICLES as f64) as f32);
    let nominal = envelope(1.0, PARTICLES, 1e-9);
    // Every binary32 rounding adds at most 2^-24 relative.
    let inclusive = envelope(1.0 + f64::powi(2.0, -24), PARTICLES, 1e-9);
    for (envelope, accepted) in [(nominal, false), (inclusive, true)] {
        let mut population =
            PopulationAccumulator::from_envelope(&envelope, AccumulatedUnit::Kilogram)
                .expect("feasible");
        let quanta = population.format().quantize(share).expect("representable") * PARTICLES;
        let full = cohort(0, *population.format(), &[quanta]);
        assert_eq!(population.merge(&full).is_ok(), accepted, "{envelope:?}");
    }
}

/// Quanta of one lane for `particles` equal particles, each with `full` samples
/// of weight one and `half` samples of weight one half.
fn equal_particle_quanta(
    format: &FixedPointFormat,
    particles: u64,
    contribution: f64,
    full: u64,
    half: u64,
) -> u64 {
    let quantize = |value| format.quantize(value).expect("representable");
    particles * (full * quantize(contribution) + half * quantize(0.5 * contribution))
}

#[test]
fn test_large_populations_assemble_independently_of_the_cohort_cut() {
    // One 3 h window sampled every 900 s, twelve deposition steps, two species
    // and two windows. Species 1 carries a tenth of the inventory of species 0.
    const WINDOW_S: f64 = 10_800.0;
    let limits = ParticleContributionLimits {
        wet_deposition: Some(12),
        dry_deposition: Some(12),
        ..ParticleContributionLimits::airborne_quadrature(10_800, 900, 1).expect("valid")
    };
    for particles in [10_000_000u64, 50_000_000, 100_000_000] {
        let envelope = AccumulationEnvelope {
            species_inventory_kg: 1.0,
            longest_window_s: WINDOW_S,
            logical_particle_count: particles,
            contributions_per_particle: limits,
            relative_accuracy: 1e-9,
        };
        #[allow(clippy::cast_precision_loss)]
        let share = 1.0 / particles as f64;
        for unit in [AccumulatedUnit::KilogramSecond, AccumulatedUnit::Kilogram] {
            let format = envelope.admit(unit).expect("feasible");
            // Quantity, physical total and full or half contributions per
            // particle; the two deposition paths remove different fractions.
            let lanes: &[(ProducedQuantity, f64, f64, u64, u64)] = match unit {
                AccumulatedUnit::KilogramSecond => &[(
                    ProducedQuantity::AirborneMassResidenceTime,
                    WINDOW_S,
                    900.0,
                    11,
                    2,
                )],
                AccumulatedUnit::Kilogram => &[
                    (ProducedQuantity::WetDepositionMass, 0.6, 0.05, 12, 0),
                    (ProducedQuantity::DryDepositionMass, 0.12, 0.01, 12, 0),
                ],
            };
            let part = |index: u32, count: u64| {
                let mut cohort = CohortAccumulator::new(index, format);
                for (quantity, _, amount, full, half) in lanes {
                    for (mass_slot, scale) in [(0, 1.0), (1, 0.1)] {
                        for (window_index, windows) in [(0, 1.0), (1, 0.5)] {
                            let key = AccumulationKey {
                                quantity: *quantity,
                                mass_slot,
                                window_index,
                                cell_index: 0,
                            };
                            let contribution = share * amount * scale * windows;
                            let quanta =
                                equal_particle_quanta(&format, count, contribution, *full, *half);
                            cohort.add_quanta(key, quanta).expect("fits");
                        }
                    }
                }
                cohort
            };
            let assemble = |sizes: &[u64], reversed: bool| {
                assert_eq!(sizes.iter().sum::<u64>(), particles);
                let mut cohorts: Vec<_> = (0..)
                    .zip(sizes)
                    .map(|(index, count)| part(index, *count))
                    .collect();
                if reversed {
                    cohorts.reverse();
                }
                let mut population =
                    PopulationAccumulator::from_envelope(&envelope, unit).expect("feasible");
                for cohort in &cohorts {
                    population.merge(cohort).expect("inside the envelope");
                }
                population
            };
            let monolithic = assemble(&[particles], false);
            let uneven = [1, particles / 10, particles / 3, 0];
            let uneven = [
                uneven[0],
                uneven[1],
                uneven[2],
                particles - uneven.iter().sum::<u64>(),
            ];
            for (sizes, reversed) in [
                (&[particles / 2, particles / 2][..], false),
                (&uneven[..], false),
                (&uneven[..], true),
            ] {
                assert!(
                    assemble(sizes, reversed).totals().eq(monolithic.totals()),
                    "{particles} particles, {unit:?}, {sizes:?}, reversed {reversed}"
                );
            }

            let error_bound = envelope
                .quantization_error_bound(&format)
                .expect("declared");
            assert!(error_bound <= 1e-9 * envelope.worst_case_cell_value(unit));
            for (quantity, total, ..) in lanes {
                for (mass_slot, scale) in [(0, 1.0), (1, 0.1)] {
                    for (window_index, windows) in [(0, 1.0), (1, 0.5)] {
                        let assembled = monolithic.physical(&AccumulationKey {
                            quantity: *quantity,
                            mass_slot,
                            window_index,
                            cell_index: 0,
                        });
                        let expected = total * scale * windows;
                        // Each binary64 share, product and decode rounds a few
                        // units in the last place on top of the quantization.
                        let bound = error_bound + 8.0 * f64::EPSILON * expected;
                        assert!(
                            (assembled - expected).abs() <= bound,
                            "{quantity:?}: {assembled} against {expected}"
                        );
                    }
                }
            }
        }
    }
}

#[test]
fn test_weakly_occupied_cells_have_a_larger_relative_error() {
    // The declared accuracy refers to the worst-case cell content. The absolute
    // bound holds in every cell, the relative one does not.
    let envelope = envelope(1.0, 1_000, 1e-6);
    let format = mass_format(30);
    envelope.admit_format(&format).expect("inside the envelope");
    let absolute = envelope
        .quantization_error_bound(&format)
        .expect("declared");
    assert!(absolute <= 1e-6);

    let content = 0.6 * format.quantum();
    let assembled = format.decode(u128::from(format.quantize(content).expect("representable")));
    let error = (assembled - content).abs();
    assert!(error <= absolute, "the absolute bound holds");
    assert!(error / content > 0.6, "the relative error is of order one");
}
