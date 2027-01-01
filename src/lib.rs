#![warn(clippy::all, clippy::pedantic)]
#![allow(clippy::module_name_repetitions)]

#[cfg(test)]
extern crate self as flexpart_gpu;

pub mod build_identity;
pub mod config;
pub mod content_digest;
pub mod coords;
pub mod gpu;
pub mod io;
pub mod meteorology;
pub mod output;
/// Logical particle identities and immutable release-order addressing.
#[path = "particles/identity.rs"]
pub mod particle_identity;
pub mod particles;
pub mod pbl;
pub mod physics;
pub mod reference;
pub mod release;
/// Verified canonical release admission and production initialization.
#[path = "release/injection.rs"]
pub mod release_injection;
pub mod simulation;
pub mod validation;
pub mod wind;

/// Physical constants used throughout the model.
/// Values match FLEXPART Fortran `par_mod.f90`.
pub mod constants {
    /// Pi
    pub const PI: f32 = std::f32::consts::PI;
    /// Earth radius [m]
    pub const R_EARTH: f32 = 6.371e6;
    /// Individual gas constant for dry air [J/(kg·K)]
    pub const R_AIR: f32 = 287.05;
    /// Gravitational acceleration [m/s²]
    pub const GA: f32 = 9.81;
    /// Specific heat for dry air at constant pressure [J/(kg·K)]
    pub const CPA: f32 = 1004.6;
    /// Pi / 180
    pub const PI180: f32 = PI / 180.0;
    /// Von Kármán constant
    pub const VON_KARMAN: f32 = 0.4;
    /// Reference height for dry deposition [m]
    pub const HREF: f32 = 15.0;
    /// Minimum allowed PBL height [m]
    pub const HMIX_MIN: f32 = 100.0;
    /// Maximum allowed PBL height [m]
    pub const HMIX_MAX: f32 = 4500.0;
}
