//! Coordinate system utilities: lat/lon ↔ grid indices, great-circle distance.
//!
//! Ported from `coordtrafo.f90` and grid parameters in `com_mod.f90`.
//!
//! Key design: particle positions on the GPU use [`RelativePosition`] (integer
//! cell index + f32 fractional offset) to avoid the precision loss that would
//! occur when storing absolute lat/lon as f32.

use crate::constants::{PI180, R_EARTH};
use bytemuck::{Pod, Zeroable};

// ---------------------------------------------------------------------------
// Coordinate types
// ---------------------------------------------------------------------------

/// Geographic coordinates in degrees (latitude, longitude).
///
/// Uses f64 for full double-precision on the CPU side.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct GeoCoord {
    /// Latitude \[degrees\], positive north, range \[−90, 90\].
    pub lat: f64,
    /// Longitude \[degrees\], positive east.
    pub lon: f64,
}

/// Grid-relative coordinates as fractional indices.
///
/// Corresponds to the transformed coordinates in `coordtrafo.f90`:
/// ```text
///   x = (lon − xlon0) / dx
///   y = (lat − ylat0) / dy
/// ```
///
/// Uses f64 for CPU-side precision.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct GridCoord {
    /// Fractional grid index along the x (longitude) axis.
    pub x: f64,
    /// Fractional grid index along the y (latitude) axis.
    pub y: f64,
}

/// GPU-friendly particle position: integer cell index + f32 fractional offset.
///
/// Avoids the precision loss inherent in storing absolute lat/lon as f32.
/// The full grid position is reconstructed as `cell_x + frac_x` (likewise y).
///
/// Corresponds to the WGSL struct used in compute shaders.
#[repr(C)]
#[derive(Clone, Copy, Debug, Pod, Zeroable)]
pub struct RelativePosition {
    /// Integer grid cell index along x (longitude axis).
    pub cell_x: i32,
    /// Integer grid cell index along y (latitude axis).
    pub cell_y: i32,
    /// Fractional offset within the cell along x, ∈ \[0, 1).
    pub frac_x: f32,
    /// Fractional offset within the cell along y, ∈ \[0, 1).
    pub frac_y: f32,
}

// ---------------------------------------------------------------------------
// Grid domain
// ---------------------------------------------------------------------------

/// Meteorological grid domain definition.
///
/// Mirrors the grid parameters from `com_mod.f90` (lines 294–320):
/// `xlon0`, `ylat0`, `dx`, `dy`, `nx`, `ny`.
#[derive(Clone, Debug)]
pub struct GridDomain {
    /// Longitude of the lower-left grid corner \[degrees\].
    pub xlon0: f64,
    /// Latitude of the lower-left grid corner \[degrees\].
    pub ylat0: f64,
    /// Grid spacing in the longitude direction \[degrees\].
    pub dx: f64,
    /// Grid spacing in the latitude direction \[degrees\].
    pub dy: f64,
    /// Number of grid points along x (longitude).
    pub nx: usize,
    /// Number of grid points along y (latitude).
    pub ny: usize,
}

impl GridDomain {
    /// Check whether a [`GridCoord`] lies inside the domain
    /// \[0, nx−1) × \[0, ny−1).
    #[must_use]
    #[allow(clippy::cast_precision_loss)] // grid dims are always small
    pub fn contains(&self, gc: &GridCoord) -> bool {
        gc.x >= 0.0 && gc.x < (self.nx - 1) as f64 && gc.y >= 0.0 && gc.y < (self.ny - 1) as f64
    }
}

// ---------------------------------------------------------------------------
// Coordinate conversions (ported from coordtrafo.f90)
// ---------------------------------------------------------------------------

/// Convert geographic coordinates to grid-relative indices.
///
/// Implements the transform from `coordtrafo.f90`:
/// ```text
///   x = (lon − xlon0) / dx
///   y = (lat − ylat0) / dy
/// ```
#[must_use]
pub fn geo_to_grid(geo: GeoCoord, grid: &GridDomain) -> GridCoord {
    GridCoord {
        x: (geo.lon - grid.xlon0) / grid.dx,
        y: (geo.lat - grid.ylat0) / grid.dy,
    }
}

/// Convert grid-relative indices back to geographic coordinates.
///
/// Inverse of [`geo_to_grid`]:
/// ```text
///   lon = x · dx + xlon0
///   lat = y · dy + ylat0
/// ```
#[must_use]
pub fn grid_to_geo(grid_coord: GridCoord, grid: &GridDomain) -> GeoCoord {
    GeoCoord {
        lon: grid_coord.x.mul_add(grid.dx, grid.xlon0),
        lat: grid_coord.y.mul_add(grid.dy, grid.ylat0),
    }
}

/// Great-circle distance between two geographic points \[m\].
///
/// Uses the Haversine formula with `R_EARTH` from `par_mod.f90`.
#[must_use]
pub fn distance_meters(a: GeoCoord, b: GeoCoord) -> f32 {
    let pi180 = f64::from(PI180);
    let lat1 = a.lat * pi180;
    let lat2 = b.lat * pi180;
    let dlat = (b.lat - a.lat) * pi180;
    let dlon = (b.lon - a.lon) * pi180;

    let h = (dlat / 2.0).sin().powi(2) + lat1.cos() * lat2.cos() * (dlon / 2.0).sin().powi(2);
    let c = 2.0 * h.sqrt().atan2((1.0 - h).sqrt());

    #[allow(clippy::cast_possible_truncation)] // intentional f64→f32 for API
    {
        (f64::from(R_EARTH) * c) as f32
    }
}

/// Meters per degree of longitude at a given latitude.
///
/// At the equator ≈ 111 195 m/°; shrinks as cos(lat) toward the poles.
/// Uses `R_EARTH` and `PI180` from `par_mod.f90`.
#[must_use]
pub fn dx_meters_at_latitude(lat_deg: f32) -> f32 {
    R_EARTH * (lat_deg * PI180).cos() * PI180
}

// ---------------------------------------------------------------------------
// RelativePosition ↔ GridCoord
// ---------------------------------------------------------------------------

impl GridCoord {
    /// Split into a GPU-friendly [`RelativePosition`]: integer cell index +
    /// f32 fractional offset in \[0, 1).
    ///
    /// This is no domain check. A place just outside a domain can round to its edge, so callers
    /// test [`GridDomain::contains`] on the f64 coordinate first.
    #[must_use]
    pub fn to_relative(&self) -> RelativePosition {
        let (cell_x, frac_x) = split_cell(self.x);
        let (cell_y, frac_y) = split_cell(self.y);
        RelativePosition {
            cell_x,
            cell_y,
            frac_x,
            frac_y,
        }
    }
}

/// Cell and fraction of one coordinate.
///
/// A coordinate at most 2^-25 below a cell edge has a remainder that binary32 rounds to 1.0. The
/// nearest place is the edge itself: fraction 0 of the cell that starts there (#565). The transport
/// kernels do the same (#538).
#[allow(clippy::cast_possible_truncation)] // intentional f64→i32/f32 narrowing
fn split_cell(coordinate: f64) -> (i32, f32) {
    let floor = coordinate.floor();
    let fraction = (coordinate - floor) as f32;
    if fraction >= 1.0 {
        // Only reached up to 2^28, where f64 still resolves such a remainder, so i32 holds the cell.
        ((floor + 1.0) as i32, 0.0)
    } else {
        (floor as i32, fraction)
    }
}

impl RelativePosition {
    /// Reconstruct a full-precision [`GridCoord`] from integer cell +
    /// fractional offset.
    #[must_use]
    pub fn to_grid_coord(self) -> GridCoord {
        GridCoord {
            x: f64::from(self.cell_x) + f64::from(self.frac_x),
            y: f64::from(self.cell_y) + f64::from(self.frac_y),
        }
    }
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use approx::assert_relative_eq;

    /// 1° global grid starting at (−180°E, −90°N).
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

    // -- geo ↔ grid ---------------------------------------------------------

    #[test]
    fn geo_to_grid_at_origin() {
        let grid = global_grid();
        let gc = geo_to_grid(
            GeoCoord {
                lat: -90.0,
                lon: -180.0,
            },
            &grid,
        );
        assert_relative_eq!(gc.x, 0.0, epsilon = 1e-12);
        assert_relative_eq!(gc.y, 0.0, epsilon = 1e-12);
    }

    #[test]
    fn geo_to_grid_paris() {
        let grid = global_grid();
        let paris = GeoCoord {
            lat: 48.8566,
            lon: 2.3522,
        };
        let gc = geo_to_grid(paris, &grid);
        assert_relative_eq!(gc.x, 182.3522, epsilon = 1e-10);
        assert_relative_eq!(gc.y, 138.8566, epsilon = 1e-10);
    }

    #[test]
    fn roundtrip_geo_grid_geo() {
        let grid = global_grid();
        let original = GeoCoord {
            lat: 48.8566,
            lon: 2.3522,
        };
        let recovered = grid_to_geo(geo_to_grid(original, &grid), &grid);
        assert_relative_eq!(recovered.lat, original.lat, epsilon = 1e-12);
        assert_relative_eq!(recovered.lon, original.lon, epsilon = 1e-12);
    }

    #[test]
    fn roundtrip_multiple_cities() {
        let grid = global_grid();
        let cities = [
            GeoCoord { lat: 0.0, lon: 0.0 },
            GeoCoord {
                lat: -33.8688,
                lon: 151.2093,
            }, // Sydney
            GeoCoord {
                lat: 35.6762,
                lon: 139.6503,
            }, // Tokyo
            GeoCoord {
                lat: -22.9068,
                lon: -43.1729,
            }, // Rio de Janeiro
            GeoCoord {
                lat: 64.1466,
                lon: -21.9426,
            }, // Reykjavik
        ];
        for &geo in &cities {
            let recovered = grid_to_geo(geo_to_grid(geo, &grid), &grid);
            assert_relative_eq!(recovered.lat, geo.lat, epsilon = 1e-12);
            assert_relative_eq!(recovered.lon, geo.lon, epsilon = 1e-12);
        }
    }

    #[test]
    fn roundtrip_fractional_grid() {
        let grid = GridDomain {
            xlon0: -10.0,
            ylat0: 35.0,
            dx: 0.25,
            dy: 0.25,
            nx: 200,
            ny: 160,
        };
        let geo = GeoCoord {
            lat: 48.123,
            lon: 2.456,
        };
        let recovered = grid_to_geo(geo_to_grid(geo, &grid), &grid);
        assert_relative_eq!(recovered.lat, geo.lat, epsilon = 1e-12);
        assert_relative_eq!(recovered.lon, geo.lon, epsilon = 1e-12);
    }

    // -- distance_meters ----------------------------------------------------

    #[test]
    fn distance_equator_one_degree_lon() {
        let a = GeoCoord { lat: 0.0, lon: 0.0 };
        let b = GeoCoord { lat: 0.0, lon: 1.0 };
        let d = distance_meters(a, b);
        // 1° at equator ≈ 111 195 m (with R_EARTH = 6.371e6)
        assert!(
            (d - 111_195.0).abs() < 100.0,
            "equatorial 1° lon: expected ~111 195 m, got {d}"
        );
    }

    #[test]
    fn distance_equator_one_degree_lat() {
        let a = GeoCoord { lat: 0.0, lon: 0.0 };
        let b = GeoCoord { lat: 1.0, lon: 0.0 };
        let d = distance_meters(a, b);
        assert!(
            (d - 111_195.0).abs() < 100.0,
            "equatorial 1° lat: expected ~111 195 m, got {d}"
        );
    }

    #[test]
    fn distance_same_point_is_zero() {
        let a = GeoCoord {
            lat: 48.0,
            lon: 2.0,
        };
        let d = distance_meters(a, a);
        assert!(d.abs() < 1e-3, "same point should be ~0 m, got {d}");
    }

    #[test]
    fn distance_symmetric() {
        let a = GeoCoord {
            lat: 48.8566,
            lon: 2.3522,
        };
        let b = GeoCoord {
            lat: 40.7128,
            lon: -74.0060,
        };
        let d_ab = distance_meters(a, b);
        let d_ba = distance_meters(b, a);
        assert!(
            (d_ab - d_ba).abs() < 1.0,
            "distance should be symmetric: {d_ab} vs {d_ba}"
        );
    }

    #[test]
    fn distance_paris_new_york() {
        let paris = GeoCoord {
            lat: 48.8566,
            lon: 2.3522,
        };
        let nyc = GeoCoord {
            lat: 40.7128,
            lon: -74.0060,
        };
        let d = distance_meters(paris, nyc);
        // Known great-circle distance ≈ 5 837 km
        assert!(
            (d - 5_837_000.0).abs() < 50_000.0,
            "Paris–NYC: expected ~5 837 km, got {} km",
            d / 1000.0
        );
    }

    // -- dx_meters_at_latitude ----------------------------------------------

    #[test]
    fn dx_meters_equator() {
        let dx = dx_meters_at_latitude(0.0);
        assert!(
            (dx - 111_195.0).abs() < 100.0,
            "equatorial dx: expected ~111 195 m/°, got {dx}"
        );
    }

    #[test]
    fn dx_meters_60n_half_of_equator() {
        let dx_eq = dx_meters_at_latitude(0.0);
        let dx_60 = dx_meters_at_latitude(60.0);
        // cos(60°) = 0.5 exactly
        let ratio = dx_60 / dx_eq;
        assert!(
            (ratio - 0.5).abs() < 0.01,
            "dx ratio 60°N / equator: expected ~0.5, got {ratio}"
        );
    }

    #[test]
    fn dx_meters_pole_near_zero() {
        let dx = dx_meters_at_latitude(90.0);
        assert!(dx.abs() < 1.0, "dx at pole should be ~0, got {dx}");
    }

    #[test]
    fn dx_meters_45n() {
        let dx_eq = dx_meters_at_latitude(0.0);
        let dx_45 = dx_meters_at_latitude(45.0);
        // cos(45°) ≈ 0.7071
        let ratio = dx_45 / dx_eq;
        assert!(
            (ratio - std::f32::consts::FRAC_1_SQRT_2).abs() < 0.01,
            "dx ratio 45°N / equator: expected ~0.707, got {ratio}"
        );
    }

    // -- RelativePosition ---------------------------------------------------

    #[test]
    fn relative_position_size() {
        assert_eq!(std::mem::size_of::<RelativePosition>(), 16);
    }

    #[test]
    fn relative_position_roundtrip() {
        let gc = GridCoord {
            x: 182.3522,
            y: 138.8566,
        };
        let rel = gc.to_relative();
        assert_eq!(rel.cell_x, 182);
        assert_eq!(rel.cell_y, 138);
        assert!((rel.frac_x - 0.3522).abs() < 1e-4);
        assert!((rel.frac_y - 0.8566).abs() < 1e-4);

        let recovered = rel.to_grid_coord();
        // f32 fractional part limits round-trip precision to ~1e-4
        assert!((recovered.x - gc.x).abs() < 1e-3);
        assert!((recovered.y - gc.y).abs() < 1e-3);
    }

    #[test]
    fn relative_position_negative_coords() {
        let gc = GridCoord { x: -0.5, y: -0.3 };
        let rel = gc.to_relative();
        assert_eq!(rel.cell_x, -1);
        assert_eq!(rel.cell_y, -1);

        let recovered = rel.to_grid_coord();
        assert!((recovered.x - gc.x).abs() < 1e-3);
        assert!((recovered.y - gc.y).abs() < 1e-3);
    }

    #[test]
    fn relative_position_exact_integer() {
        let gc = GridCoord { x: 100.0, y: 50.0 };
        let rel = gc.to_relative();
        assert_eq!(rel.cell_x, 100);
        assert_eq!(rel.cell_y, 50);
        assert_eq!(rel.frac_x, 0.0);
        assert_eq!(rel.frac_y, 0.0);
    }

    #[test]
    fn relative_position_bytemuck_roundtrip() {
        let rel = RelativePosition {
            cell_x: 42,
            cell_y: 99,
            frac_x: 0.75,
            frac_y: 0.25,
        };
        let bytes: &[u8] = bytemuck::bytes_of(&rel);
        let recovered: &RelativePosition = bytemuck::from_bytes(bytes);
        assert_eq!(recovered.cell_x, 42);
        assert_eq!(recovered.cell_y, 99);
        assert_eq!(recovered.frac_x, 0.75);
        assert_eq!(recovered.frac_y, 0.25);
    }

    // -- canonical fraction (#565) ------------------------------------------

    /// The largest distance below a cell edge whose fraction rounds to 1.0. It is an exact tie.
    const TIE: f64 = 1.0 / (1_u32 << 25) as f64;

    /// The split before #565, which could store a fraction of 1.0.
    fn former_split(coordinate: f64) -> (i32, f32) {
        let floor = coordinate.floor();
        (floor as i32, (coordinate - floor) as f32)
    }

    /// Split `coordinate` on each axis, while the other axis holds an ordinary value.
    fn split_on_both_axes(coordinate: f64) -> [(i32, f32); 2] {
        let x = GridCoord {
            x: coordinate,
            y: 2.25,
        }
        .to_relative();
        let y = GridCoord {
            x: 2.25,
            y: coordinate,
        }
        .to_relative();
        assert_eq!((x.cell_y, x.frac_y), (2, 0.25));
        assert_eq!((y.cell_x, y.frac_x), (2, 0.25));
        [(x.cell_x, x.frac_x), (y.cell_y, y.frac_y)]
    }

    #[test]
    fn test_to_relative_fraction_rounding_to_one_starts_the_next_cell() {
        for edge in [-3_i32, -1, 0, 1, 7, 1440] {
            let at = f64::from(edge);
            let tie = at - TIE;
            for coordinate in [tie, tie.next_up(), at - TIE / 2.0, at.next_down()] {
                assert_eq!(former_split(coordinate), (edge - 1, 1.0));
                for (cell, fraction) in split_on_both_axes(coordinate) {
                    assert_eq!((cell, fraction.to_bits()), (edge, 0), "{coordinate:e}");
                }
            }
            // The neighbour of the tie on the other side keeps the largest fraction below 1.0.
            // At edge 0 it is the neighbour of the remainder, which f64 resolves less finely.
            for split in split_on_both_axes(tie.next_down().min(tie - f64::EPSILON)) {
                assert_eq!(split, (edge - 1, 1.0_f32.next_down()));
            }
        }
        // Both axes at once.
        let corner = GridCoord {
            x: 3.0 - TIE,
            y: 2.0_f64.next_down(),
        }
        .to_relative();
        assert_eq!((corner.cell_x, corner.cell_y), (3, 2));
        assert_eq!((corner.frac_x.to_bits(), corner.frac_y.to_bits()), (0, 0));
    }

    #[test]
    fn test_to_relative_canonical_positions_keep_their_bits() {
        let offsets = [
            0.0,
            f64::from(f32::MIN_POSITIVE),
            TIE,
            0.1,
            0.25,
            0.5,
            0.75,
            0.999_999,
            1.0 - 2.0 * TIE,
            1.0 - 1.5 * TIE,
        ];
        for cell in [-200, -1, 0, 1, 99, 1439] {
            for offset in offsets {
                let coordinate = f64::from(cell) + offset;
                let former = former_split(coordinate);
                assert!(former.1 < 1.0, "{coordinate} is no ordinary position");
                for (cell, fraction) in split_on_both_axes(coordinate) {
                    assert_eq!((cell, fraction.to_bits()), (former.0, former.1.to_bits()));
                }
            }
        }
    }

    #[test]
    fn test_to_relative_carry_cannot_overflow_the_cell() {
        // Above 2^28 the spacing of f64 is at least 2^-24, so no remainder rounds to 1.0.
        let last_carry = f64::from(1 << 28);
        for split in split_on_both_axes(last_carry.next_down()) {
            assert_eq!(split, (1 << 28, 0.0));
        }
        for edge in [f64::from(1 << 29), f64::from(i32::MAX), 2_147_483_648.0] {
            let (cell, fraction) = former_split(edge.next_down());
            assert!(fraction < 1.0);
            assert_eq!(split_on_both_axes(edge.next_down()), [(cell, fraction); 2]);
        }
        // Outside i32 the cell saturates as before. Domain admission refuses such values.
        for (coordinate, cell) in [(1.0e12, i32::MAX), (-1.0e12, i32::MIN)] {
            assert_eq!(split_on_both_axes(coordinate), [(cell, 0.0); 2]);
        }
    }

    // -- GridDomain::contains -----------------------------------------------

    #[test]
    fn grid_domain_contains() {
        let grid = global_grid();
        assert!(grid.contains(&GridCoord { x: 100.0, y: 90.0 }));
        assert!(grid.contains(&GridCoord { x: 0.0, y: 0.0 }));
        assert!(!grid.contains(&GridCoord { x: 360.0, y: 90.0 }));
        assert!(!grid.contains(&GridCoord { x: -1.0, y: 90.0 }));
        assert!(!grid.contains(&GridCoord { x: 100.0, y: 181.0 }));
    }
}
