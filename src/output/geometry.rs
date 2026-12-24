//! Output-grid cell geometry of produced scientific fields (#40).
//!
//! Ported from FLEXPART 11.2 `outgrid_mod.f90:180-232` (`outgrid_init`) at the
//! pinned revision `d511c8cf8877a7fd1e57c48308706d0930687a62`: the horizontal
//! area of a regular latitude/longitude output cell and the volume of each
//! vertical output layer. The reference derives the area of a latitude band
//! from the sine difference of the cell edges (Netz, *Formeln der Mathematik*,
//! 5th edition 1983, p. 90) and multiplies by the layer thickness to obtain the
//! cell volume.
//!
//! These functions exist so that a consumer of a produced output dataset can
//! reconstruct cell area and volume from the stored metadata alone, which is a
//! #40 proof obligation. They are pure host-side geometry and perform no
//! gridding; #41 owns the production accumulation path.

/// Earth radius used by the pinned reference, `par_mod.f90:61` [m].
pub const FLEXPART_EARTH_RADIUS_M: f64 = 6.371e6;

/// Horizontal area of one output cell at a given latitude band [m^2].
///
/// `lat_south_deg` and `lat_north_deg` are the cell's southern and northern
/// edges and `dlon_deg` its longitudinal extent. The pinned reference treats a
/// band that contains the equator separately, because the sine difference
/// degenerates there (`outgrid_mod.f90:186-205`).
///
/// The reference evaluates the same expression in binary32; this contract
/// evaluates it in binary64 (see `docs/scientific-changelog.md`).
#[must_use]
pub fn cell_area_m2(
    lat_south_deg: f64,
    lat_north_deg: f64,
    dlon_deg: f64,
    earth_radius_m: f64,
) -> f64 {
    // `sqrt(1 - cos^2(lat))` of the reference is `|sin(lat)|`.
    let meridional_extent_m = if lat_south_deg < 0.0 && lat_north_deg > 0.0 {
        (lat_north_deg - lat_south_deg).to_radians() * earth_radius_m
    } else {
        let sine_north = lat_north_deg.to_radians().sin().abs();
        let sine_south = lat_south_deg.to_radians().sin().abs();
        (sine_north - sine_south).abs() * earth_radius_m
    };
    2.0 * std::f64::consts::PI * earth_radius_m * meridional_extent_m * dlon_deg / 360.0
}

/// Volume of one output cell [m^3] from its horizontal area and layer bounds.
///
/// `outgrid_mod.f90:219,228`: the lowest layer spans the surface to
/// `outheight(1)`, every further layer spans `outheight(kz-1)` to
/// `outheight(kz)`. Both bounds are above-ground-level heights in meters.
#[must_use]
pub fn cell_volume_m3(area_m2: f64, lower_bound_m: f64, upper_bound_m: f64) -> f64 {
    area_m2 * (upper_bound_m - lower_bound_m)
}

/// Center height of an output layer [m], FLEXPART `outheighthalf`.
///
/// `readoptions_mod.f90:1678-1681` defines the half levels as the midpoint of
/// the layer bounds, with the lowest layer centered at `outheight(1)/2`.
#[must_use]
pub fn layer_center_m(lower_bound_m: f64, upper_bound_m: f64) -> f64 {
    f64::midpoint(lower_bound_m, upper_bound_m)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A full latitude band of the sphere must sum to the sphere's surface.
    #[test]
    fn test_geometry_latitude_bands_sum_to_sphere_surface() {
        let radius = FLEXPART_EARTH_RADIUS_M;
        let mut total = 0.0;
        let rows = 180;
        let columns = 360;
        for row in 0..rows {
            let south = -90.0 + f64::from(row);
            let area = cell_area_m2(south, south + 1.0, 1.0, radius);
            total += area * f64::from(columns);
        }
        let sphere = 4.0 * std::f64::consts::PI * radius * radius;
        assert!(
            ((total - sphere) / sphere).abs() < 1e-9,
            "summed band area {total} must match sphere surface {sphere}"
        );
    }

    /// The equator special case must agree with the limit of the sine rule.
    #[test]
    fn test_geometry_equator_band_matches_sine_rule_limit() {
        let radius = FLEXPART_EARTH_RADIUS_M;
        let spanning = cell_area_m2(-0.5, 0.5, 1.0, radius);
        let northern = cell_area_m2(0.0, 0.5, 1.0, radius);
        let southern = cell_area_m2(-0.5, 0.0, 1.0, radius);
        assert!(
            ((spanning - (northern + southern)) / spanning).abs() < 1e-3,
            "equator band {spanning} must stay close to its two half bands"
        );
    }

    /// Volume and layer center follow the declared layer bounds.
    #[test]
    fn test_geometry_layer_volume_and_center_use_declared_bounds() {
        let area = 1.0e6;
        assert!((cell_volume_m3(area, 0.0, 100.0) - 1.0e8).abs() < 1e-6);
        assert!((cell_volume_m3(area, 100.0, 500.0) - 4.0e8).abs() < 1e-6);
        assert!((layer_center_m(0.0, 100.0) - 50.0).abs() < 1e-12);
        assert!((layer_center_m(100.0, 500.0) - 300.0).abs() < 1e-12);
    }
}
