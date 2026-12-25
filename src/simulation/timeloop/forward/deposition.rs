//! Resources of the enabled dry and wet deposition operators of one forward run.
//!
//! The driver owns each operator as an `Option`. A disabled operator is `None` for the whole run:
//! it has no device buffer, no pipeline and no host scratch. An enabled operator owns everything
//! for the full particle capacity from construction to the end of the run, also in steps whose
//! forcing is zero. Zero forcing only skips the dispatch and never changes the ownership (#546).

use crate::gpu::{
    DryDepositionDispatchKernel, DryDepositionIoBuffers, GpuContext, WetDepositionDispatchKernel,
    WetDepositionIoBuffers,
};
use crate::particles::MAX_SPECIES;
use crate::simulation::timeloop::error::TimeLoopError;
use crate::simulation::timeloop::forcing::{
    cast_species_lanes, materialize_species_forcing_into, ForwardStepForcing,
};

/// Dry deposition velocities [m/s], probabilities [-] and their kernel.
pub(super) struct DryDeposition {
    pub(super) io: DryDepositionIoBuffers,
    pub(super) kernel: DryDepositionDispatchKernel,
    /// Interleaved per-species velocities (`slot * MAX_SPECIES + lane`).
    velocity_scratch: Vec<f32>,
    /// Last uploaded lanes, if all species were uniform.
    velocity_uniform_cached: Option<[f32; MAX_SPECIES]>,
}

impl DryDeposition {
    pub(super) fn new(ctx: &GpuContext, capacity: usize) -> Result<Self, TimeLoopError> {
        let zeros = vec![[0.0_f32; MAX_SPECIES]; capacity];
        Ok(Self {
            io: DryDepositionIoBuffers::from_species_velocities(ctx, &zeros)?,
            kernel: DryDepositionDispatchKernel::new(ctx),
            velocity_scratch: Vec::with_capacity(capacity),
            velocity_uniform_cached: None,
        })
    }

    /// Upload the velocities of this step for every slot. Unchanged uniform values are kept.
    pub(super) fn upload(
        &mut self,
        ctx: &GpuContext,
        forcing: &ForwardStepForcing,
    ) -> Result<(), TimeLoopError> {
        let slot_count = self.io.particle_count();
        let velocity = materialize_species_forcing_into(
            &forcing.dry_deposition_velocity_m_s,
            slot_count,
            "dry_deposition_velocity_m_s",
            &mut self.velocity_scratch,
            &mut self.velocity_uniform_cached,
        )?;
        if let Some(velocity) = velocity {
            let lanes = cast_species_lanes(velocity, slot_count)?;
            self.io.upload_deposition_velocity(ctx, lanes)?;
        }
        Ok(())
    }
}

/// Wet scavenging coefficients [1/s], precipitating fractions [-], probabilities [-] and their
/// kernel.
pub(super) struct WetDeposition {
    pub(super) io: WetDepositionIoBuffers,
    pub(super) kernel: WetDepositionDispatchKernel,
    /// Interleaved per-species coefficients (`slot * MAX_SPECIES + lane`).
    scavenging_scratch: Vec<f32>,
    fraction_scratch: Vec<f32>,
    /// Last uploaded lanes, if all species were uniform.
    scavenging_uniform_cached: Option<[f32; MAX_SPECIES]>,
    /// Last uploaded fraction, if it was uniform.
    fraction_uniform_cached: Option<f32>,
}

impl WetDeposition {
    pub(super) fn new(ctx: &GpuContext, capacity: usize) -> Result<Self, TimeLoopError> {
        let zero_coefficients = vec![[0.0_f32; MAX_SPECIES]; capacity];
        let zero_fractions = vec![0.0_f32; capacity];
        Ok(Self {
            io: WetDepositionIoBuffers::from_inputs(ctx, &zero_coefficients, &zero_fractions)?,
            kernel: WetDepositionDispatchKernel::new(ctx),
            scavenging_scratch: Vec::with_capacity(capacity),
            fraction_scratch: Vec::with_capacity(capacity),
            scavenging_uniform_cached: None,
            fraction_uniform_cached: None,
        })
    }

    /// Upload the coefficients and fractions of this step for every slot, after both are
    /// validated. Unchanged uniform values are kept.
    pub(super) fn upload(
        &mut self,
        ctx: &GpuContext,
        forcing: &ForwardStepForcing,
    ) -> Result<(), TimeLoopError> {
        let slot_count = self.io.particle_count();
        let scavenging = materialize_species_forcing_into(
            &forcing.wet_scavenging_coefficient_s_inv,
            slot_count,
            "wet_scavenging_coefficient_s_inv",
            &mut self.scavenging_scratch,
            &mut self.scavenging_uniform_cached,
        )?;
        let fraction = forcing.wet_precipitating_fraction.materialize_into(
            slot_count,
            "wet_precipitating_fraction",
            &mut self.fraction_scratch,
            &mut self.fraction_uniform_cached,
        )?;
        if let Some(scavenging) = scavenging {
            let lanes = cast_species_lanes(scavenging, slot_count)?;
            self.io.upload_scavenging_coefficient(ctx, lanes)?;
        }
        if let Some(fraction) = fraction {
            self.io.upload_precipitating_fraction(ctx, fraction)?;
        }
        Ok(())
    }
}
