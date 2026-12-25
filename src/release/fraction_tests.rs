//! Release corners whose cell fraction rounds to 1.0 (#565). Host admission only.
//!
//! The device route and the sampling that follows are tested in
//! `src/gpu/meteorology/release_fraction_tests.rs`.
use super::*;
use crate::config::ReleaseConfig;

/// Far less than 2^-25 of a cell, and well above the spacing of f64 at these coordinates.
const BELOW_EDGE_DEG: f64 = 1.0e-11;

fn regional_grid() -> GridDomain {
    GridDomain {
        xlon0: 6.0,
        ylat0: 50.0,
        dx: 0.25,
        dy: 0.25,
        nx: 8,
        ny: 4,
    }
}

/// A grid whose cells cover 360 degrees. Release admission has no periodic seam.
fn global_grid() -> GridDomain {
    GridDomain {
        xlon0: -180.0,
        ylat0: -90.0,
        dx: 1.0,
        dy: 1.0,
        nx: 360,
        ny: 181,
    }
}

fn release([lon_min, lon_max]: [f64; 2], [lat_min, lat_max]: [f64; 2]) -> ReleaseSpec {
    let species: SpeciesConfig =
        serde_json::from_value(serde_json::json!({"name": "A", "raw": {"pdensity": "-1"}}))
            .unwrap();
    let input = format!(
        "ID=q565,START=20240101000000,END=20240101000000,LON_MIN={lon_min:?},LON_MAX={lon_max:?},\
         LAT_MIN={lat_min:?},LAT_MAX={lat_max:?},Z1=100,Z2=100,VERTICAL_REF=agl,PARTICLES=2,\
         MASS_SPECIES='12'"
    );
    let parsed = ReleaseConfig::parse_many(&input, std::path::Path::new("q565/RELEASES")).unwrap();
    ReleaseConfig::normalize_forward_mass(&parsed, &[species])
        .unwrap()
        .remove(0)
}

fn lower_corner(release: &ReleaseSpec, grid: &GridDomain) -> Option<(i32, u32, i32, u32)> {
    let lower = SourceGeometry::new(release, grid).ok()?.lower;
    Some((
        lower.cell_x,
        lower.frac_x.to_bits(),
        lower.cell_y,
        lower.frac_y.to_bits(),
    ))
}

#[test]
fn test_release_corner_below_a_cell_edge_is_admitted_on_the_edge() {
    let grid = regional_grid();
    let (lon, lat) = (6.75, 50.25);
    let (west, south) = (lon - BELOW_EDGE_DEG, lat - BELOW_EDGE_DEG);
    for (corner_lon, corner_lat) in [(west, lat), (lon, south), (west, south)] {
        let point = release([corner_lon; 2], [corner_lat; 2]);
        assert_eq!(lower_corner(&point, &grid), Some((3, 0, 1, 0)));
        let area = release([corner_lon, 7.0], [corner_lat, 50.4]);
        assert_eq!(lower_corner(&area, &grid), Some((3, 0, 1, 0)));
    }
}

#[test]
fn test_release_admission_keeps_the_physical_domain() {
    let regional = regional_grid();
    let below = |edge: f64| edge - BELOW_EDGE_DEG;
    // Outside by less than the resolution of the fraction is still outside.
    for outside in [
        release([below(6.0); 2], [50.25; 2]),
        release([6.75; 2], [below(50.0); 2]),
        release([below(6.0), 7.0], [50.25; 2]),
        release([7.75; 2], [50.25; 2]),
        release([6.75; 2], [50.75; 2]),
    ] {
        assert_eq!(lower_corner(&outside, &regional), None);
    }
    // Inside, but the only binary32 place is the exclusive east or north edge.
    for edge in [
        release([below(7.75); 2], [50.25; 2]),
        release([6.75; 2], [below(50.75); 2]),
        release([6.75, below(7.75)], [50.25; 2]),
    ] {
        assert_eq!(lower_corner(&edge, &regional), None);
    }
    // The grid origin itself is inside.
    let origin = release([6.0; 2], [50.0; 2]);
    assert_eq!(lower_corner(&origin, &regional), Some((0, 0, 0, 0)));

    // No wrap over the seam of a global grid, and no admission of its last column.
    let global = global_grid();
    let seam = release([below(179.0); 2], [10.0; 2]);
    assert_eq!(lower_corner(&seam, &global), None);
    let last_column = release([179.5; 2], [10.0; 2]);
    assert_eq!(lower_corner(&last_column, &global), None);
    let west_of_origin = release([below(-179.0); 2], [below(11.0); 2]);
    assert_eq!(lower_corner(&west_of_origin, &global), Some((1, 0, 101, 0)));
}
