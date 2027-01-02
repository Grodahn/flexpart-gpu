//! Boundary-layer values, density pair and start wind of the turbulence step, for both drivers
//! (#113 P6, #625, #757).
//!
//! | Meteorology of the step | Grids that the sampler reads |
//! | --- | --- |
//! | canonical bracket with PBL grids | derived grids of both analyses, at the start time of the step |
//! | canonical winds with host surface fields, legacy bracket | the one grid that was derived at the step time |
//!
//! Sampler, gate and kernels are the same. The second route is a known difference from FLEXPART
//! 11.2, which derives at the analyses and takes the largest mixing height of both. It ends with the
//! host surface fields (#117).
//!
//! | Meteorology of the step | Density term of the drift |
//! | --- | --- |
//! | canonical | density and gradient of the bracket, sampled at each particle; no host value |
//! | legacy bracket | the host value `rho_grad_over_rho`; package E of #625 removes it |
//!
//! | Meteorology of the step | Direction of the horizontal turbulent displacement |
//! | --- | --- |
//! | canonical | along and across the wind of the bracket at the start of the step, as in the original |
//! | legacy bracket | the velocities are used as (x, y), a known difference until #117 removes the route |
//!
//! | Meteorology of the step | Turbulence of a particle that starts above the layer |
//! | --- | --- |
//! | canonical | the step of `above_layer_turbulence.wgsl`, with the tropopause of the bracket (#643) |
//! | legacy bracket | none, a known difference until #117 removes the route |

use super::error::TimeLoopError;
use super::forcing::ForwardStepForcing;
use super::meteorology::{CanonicalMeteorologyResources, CanonicalMeteorologyStepTimes};
use crate::coords::GridDomain;
use crate::gpu::advection_resident::ResidentTransportStatus;
use crate::gpu::meteorology::{
    pbl_surface::CanonicalPblSurface, shared_wind::start_wind::StartWindSource,
    MeteorologyCompositionError,
};
use crate::gpu::turbulence_inputs::{
    host_grid, AboveLayerStep, DensitySource, LaneFields, PblSource, TurbulenceSampling,
};
use crate::gpu::{GpuContext, ParticleBuffers, PblBuffers};
use crate::physics::{PhiloxCounter, PhiloxKey};

/// Meteorology of one step, as far as the turbulence needs it.
pub(super) struct TurbulenceMeteorology<'a> {
    pub(super) canonical: Option<&'a CanonicalMeteorologyResources<'a>>,
    pub(super) times: Option<CanonicalMeteorologyStepTimes>,
    /// Grids at the step time, read only if the bracket has no PBL grids of its own.
    pub(super) step_grids: &'a PblBuffers,
    /// Grid of a driver whose meteorology states none.
    pub(super) release_grid: &'a GridDomain,
}

/// Length, direction and random identity of one step, for the turbulence above the layer (#643).
#[derive(Clone, Copy)]
pub(super) struct TurbulenceStep {
    /// Positive in both directions of time \[s\].
    pub(super) dt_seconds: f32,
    pub(super) is_backward: bool,
    pub(super) philox_key: PhiloxKey,
    /// Counter of the run before its first step.
    pub(super) initial_philox_counter: PhiloxCounter,
    /// Number of the step in the run.
    pub(super) index: usize,
}

/// Admit the density term of a step with turbulence, before the step changes anything (#625).
///
/// Canonical weather has to bring the density pair, and then no host value may exist beside it.
/// # Errors
/// Rejects canonical weather without air density, fields of another device, and both sources at once.
pub(super) fn admit_density_term(
    context: &GpuContext,
    canonical: Option<&CanonicalMeteorologyResources<'_>>,
    forcing: &ForwardStepForcing,
) -> Result<(), TimeLoopError> {
    forcing.check_density_gradient()?;
    let Some(canonical) = canonical else {
        return Ok(());
    };
    if !canonical
        .density_fields()?
        .iter()
        .all(|field| field.belongs_to(context))
    {
        return Err(MeteorologyCompositionError::Incompatible(
            "air density of another device context",
        )
        .into());
    }
    if forcing.rho_grad_over_rho != 0.0 {
        return Err(MeteorologyCompositionError::Unsupported(
            "one density-gradient value beside the density pair of each particle",
        )
        .into());
    }
    Ok(())
}

/// Record samplers and gate. This must precede the transport, which moves the particles.
///
/// The first step allocates the lanes. A deterministic run never calls this and owns none.
/// # Errors
/// Missing or foreign meteorology, a grid that the sampler does not support, and device errors.
pub(super) fn encode_turbulence_sampling(
    context: &GpuContext,
    sampling: &mut Option<TurbulenceSampling>,
    particles: &ParticleBuffers,
    met: &TurbulenceMeteorology<'_>,
    step: TurbulenceStep,
    run: &ResidentTransportStatus,
    encoder: &mut wgpu::CommandEncoder,
) -> Result<(), TimeLoopError> {
    let surface = met
        .canonical
        .and_then(CanonicalMeteorologyResources::pbl_surface);
    let source = match surface {
        Some(surface) => {
            let times = met.times.ok_or(MeteorologyCompositionError::Missing(
                "step time of the canonical PBL surface",
            ))?;
            PblSource::Analyses(
                CanonicalPblSurface::analyses(Some(surface))?,
                surface.step_time(times.current)?,
            )
        }
        None => PblSource::StepTime(met.step_grids),
    };
    let fields = match met.canonical {
        Some(canonical) => {
            let time = met
                .times
                .ok_or(MeteorologyCompositionError::Missing(
                    "step time of the canonical air density and wind",
                ))?
                .current;
            LaneFields {
                density: Some(DensitySource {
                    fields: canonical.density_fields()?,
                    time,
                }),
                wind: Some(StartWindSource {
                    fields: canonical.fields(),
                    qualification: canonical.wind_qualification()?,
                    time,
                }),
                above_layer: Some(AboveLayerStep {
                    tropopause: canonical.tropopause(step.is_backward),
                    dt_seconds: step.dt_seconds,
                    philox_key: step.philox_key,
                    philox_counter: step.initial_philox_counter,
                    step: u32::try_from(step.index).map_err(|_| {
                        MeteorologyCompositionError::Unsupported(
                            "a step beyond the random numbers above the boundary layer",
                        )
                    })?,
                }),
            }
        }
        None => LaneFields::default(),
    };
    #[cfg(test)]
    if let Some((grid, value)) = TEST_STEP_GRID_VALUE.take() {
        overwrite_step_grid(context, met.step_grids, grid, value, encoder);
    }
    let sampling = match sampling {
        Some(sampling) => sampling,
        None => {
            let grid = met.canonical.map_or_else(
                || host_grid(met.release_grid),
                |canonical| canonical.bracket().horizontal_grid().clone(),
            );
            sampling.insert(TurbulenceSampling::new(
                context,
                &grid,
                particles.capacity(),
                [fields.density.is_some(), fields.wind.is_some()],
            )?)
        }
    };
    Ok(sampling.encode(context, particles, &source, fields, run, encoder)?)
}

/// Stop before a result if the device refused a step of a path without its own device audit.
///
/// `sampling` is absent without turbulence. The caller has waited for the last submitted step.
/// # Errors
/// [`TimeLoopError::RefusedPblSample`] from the first refused step to the end of the run.
pub(super) fn require_accepted_samples(
    context: &GpuContext,
    sampling: Option<&TurbulenceSampling>,
) -> Result<(), TimeLoopError> {
    match sampling {
        Some(sampling) if sampling.has_refused_step(context)? => {
            Err(TimeLoopError::RefusedPblSample)
        }
        _ => Ok(()),
    }
}

// One value in every node of u*, w*, 1/L or mixing height (0 to 3) of the next step, instead of the
// values of its diagnosis. A mixing height of zero is what a diagnosis that did not run leaves.
#[cfg(test)]
thread_local! {
    pub(crate) static TEST_STEP_GRID_VALUE: std::cell::Cell<Option<(usize, f32)>> =
        const { std::cell::Cell::new(None) };
}

#[cfg(test)]
fn overwrite_step_grid(
    context: &GpuContext,
    grids: &PblBuffers,
    grid: usize,
    value: f32,
    encoder: &mut wgpu::CommandEncoder,
) {
    use wgpu::util::DeviceExt;
    let target = [&grids.ustar, &grids.wstar, &grids.oli, &grids.hmix][grid];
    let words = vec![value; usize::try_from(target.size() / 4).unwrap()];
    let source = context
        .device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("test step grid"),
            contents: bytemuck::cast_slice(&words),
            usage: wgpu::BufferUsages::COPY_SRC,
        });
    encoder.copy_buffer_to_buffer(&source, 0, target, 0, target.size());
}

#[cfg(test)]
#[path = "turbulence_tests.rs"]
mod tests;
