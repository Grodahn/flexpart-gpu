//! Column pressure reconstruction and binary32 evaluation-order regressions.

use super::super::test_support::hybrid_snapshot;
use super::*;

#[test]
fn hybrid_pressure_uses_local_surface_pressure_and_declared_ordering() {
    let increasing = reconstruct_hybrid_pressure(&hybrid_snapshot(VerticalOrdering::Increasing))
        .expect("increasing pressure coordinate must reconstruct");
    assert_eq!(
        increasing.interface_pressure_pa,
        vec![50_000.0, 45_000.0, 75_000.0, 67_500.0, 100_000.0, 90_000.0]
    );
    assert_eq!(
        increasing.level_pressure_pa,
        vec![62_500.0, 56_250.0, 87_500.0, 78_750.0]
    );

    let decreasing = reconstruct_hybrid_pressure(&hybrid_snapshot(VerticalOrdering::Decreasing))
        .expect("decreasing pressure coordinate must reconstruct");
    assert_eq!(
        decreasing.interface_pressure_pa,
        vec![100_000.0, 90_000.0, 75_000.0, 67_500.0, 50_000.0, 45_000.0]
    );
}

#[test]
fn hybrid_surface_interface_must_match_actual_local_surface_pressure() {
    let mut snapshot = hybrid_snapshot(VerticalOrdering::Increasing);
    let a = snapshot
        .vertical_coordinate
        .hybrid_a_interface_pa
        .as_mut()
        .expect("hybrid A");
    let b = snapshot
        .vertical_coordinate
        .hybrid_b_interface
        .as_mut()
        .expect("hybrid B");

    // This still matches the schema's 100 kPa reference interface:
    // 10 kPa + 0.9 * 100 kPa = 100 kPa. At the second column's actual
    // 90 kPa surface pressure it becomes 91 kPa and must fail closed
    // rather than pairing 91 kPa with the 0 m AGL W surface.
    a[2] = 10_000.0;
    b[2] = 0.9;

    let error = reconstruct_hybrid_pressure(&snapshot)
        .expect_err("surface hybrid interface must track each column's local ps");
    assert!(matches!(
        error,
        VerticalTransformError::SurfaceInterfacePressureMismatch {
            x: 1,
            y: 0,
            interface_pressure_pa,
            surface_pressure_pa,
        } if (interface_pressure_pa - 91_000.0).abs() < 0.1
            && (surface_pressure_pa - 90_000.0).abs() < 0.1
    ));
}

#[test]
fn test_hybrid_pressure_coefficient_first_matches_binary32_words() {
    // At 100344.890625 Pa the legacy first center is 0x474b_bd22 and
    // a fused multiply-add gives 0x474b_bd21. The oracle order gives
    // 0x474b_bd20, distinguishing both alternatives.
    let mut a = vec![
        f32::from_bits(0x45a1_2a10),
        f32::from_bits(0x45b4_9019),
        0.0,
    ];
    let mut b = vec![
        f32::from_bits(0x3ea0_8bb9),
        f32::from_bits(0x3f1d_f4a8),
        1.0,
    ];
    let mut expected_interfaces = [
        [0x470f_0e01, 0x4702_6232],
        [0x4784_3621, 0x476f_7d4f],
        [0x47c3_fc72, 0x47af_c800],
    ];
    let mut expected_levels = [[0x474b_bd20, 0x4738_efc0], [0x47a4_194a, 0x4793_c354]];
    let surface_pressures = [f32::from_bits(0x47c3_fc72), 90_000.0];

    for ordering in [VerticalOrdering::Increasing, VerticalOrdering::Decreasing] {
        let mut snapshot = hybrid_snapshot(ordering);
        let coordinate = &mut snapshot.vertical_coordinate;
        let reference_interfaces: Vec<_> =
            a.iter().zip(&b).map(|(&a, &b)| a + b * 100_000.0).collect();
        coordinate.level_values = reference_interfaces
            .windows(2)
            .map(|p| 0.5 * (p[0] + p[1]))
            .collect();
        coordinate.interface_values = Some(reference_interfaces);
        coordinate.hybrid_a_interface_pa = Some(a.clone());
        coordinate.hybrid_b_interface = Some(b.clone());
        snapshot.fields[0].values = surface_pressures.to_vec();

        let pressure = reconstruct_hybrid_pressure(&snapshot).expect("physical pressure profile");
        assert!(pressure.interface_pressure_pa.iter().all(|&p| p > 0.0));
        assert!(pressure.level_pressure_pa.iter().all(|&p| p > 0.0));
        for (x, ps) in surface_pressures.into_iter().enumerate() {
            let surface = if ordering == VerticalOrdering::Increasing {
                2
            } else {
                0
            };
            assert_eq!(
                pressure.interface_pressure_pa[surface * 2 + x].to_bits(),
                ps.to_bits()
            );
            let upper = pressure.level_pressure_pa[x];
            let lower = pressure.level_pressure_pa[2 + x];
            assert_eq!(upper < lower, ordering == VerticalOrdering::Increasing);
        }
        let words =
            |pressures: Vec<f32>| pressures.into_iter().map(f32::to_bits).collect::<Vec<_>>();
        assert_eq!(
            words(pressure.interface_pressure_pa),
            expected_interfaces
                .into_iter()
                .flatten()
                .collect::<Vec<_>>()
        );
        assert_eq!(
            words(pressure.level_pressure_pa),
            expected_levels.into_iter().flatten().collect::<Vec<_>>()
        );

        a.reverse();
        b.reverse();
        expected_interfaces.reverse();
        expected_levels.reverse();
    }
}
