//! Model top of the vertical turbulence (#644).
//!
//! The advection applies the frozen rule of #180/#198 to its own displacement. This pass applies the
//! same rule to the displacement of the turbulence, which follows the advection in both drivers. The
//! FLEXPART origin and the differences are in `src/shaders/turbulence_model_top.wgsl`.

use super::advection_resident::ResidentAdvectionStep;
use super::meteorology::resident::QueryPass;
use super::{GpuContext, ParticleBuffers};

/// Pipeline of the pass. Only a driver that runs turbulence owns one.
pub(crate) struct TurbulenceTopKernel {
    pass: QueryPass,
}

impl TurbulenceTopKernel {
    /// Build the pipeline once for each driver.
    pub(crate) fn new(ctx: &GpuContext) -> Self {
        Self {
            pass: QueryPass::new(
                ctx,
                "turbulence model top",
                include_str!("../shaders/turbulence_model_top.wgsl"),
                &[false, false, false, true, true],
            ),
        }
    }

    /// The pass alone, to run it on declared heights.
    #[cfg(test)]
    pub(crate) fn test_pass(&self) -> &QueryPass {
        &self.pass
    }

    /// Encode the check after all turbulent substeps of `step`, before the later physics.
    ///
    /// `particles` is the population that `step` moved. Heights, margin, stop route and records are
    /// the buffers of that step, so no second constant exists.
    pub(crate) fn encode(
        &self,
        ctx: &GpuContext,
        particles: &ParticleBuffers,
        step: &ResidentAdvectionStep,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        let [heights, target_status, params] = step.top_boundary();
        let active = u32::try_from(particles.particle_count())
            .expect("the transport step already admitted this population");
        self.pass.encode(
            ctx,
            &[
                &particles.particle_buffer,
                &step.status,
                &step.retirement_records,
                heights,
                target_status,
                params,
            ],
            active,
            encoder,
        );
    }
}
