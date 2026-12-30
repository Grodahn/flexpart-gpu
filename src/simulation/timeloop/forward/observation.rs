//! Opt-in readback of inputs used by the canonical forward turbulence step.

use super::ForwardTimeLoopDriver;
use crate::gpu::download_buffer_typed;
use crate::gpu::meteorology::{
    resident::{ResidentQueryLane, ResidentStatus},
    MeteorologyCompositionError,
};
use crate::gpu::shared_height::SharedHeightTargetIdentity;
use crate::meteorology::HorizontalGrid;
use crate::simulation::{
    CanonicalMeteorologyIdentity, CanonicalMeteorologyResources, ForwardStepForcing,
    ForwardStepReport, ForwardTimeLoopMode, TimeLoopError,
};
use serde::Serialize;

/// Position and surface meteorology consumed for one valid particle lane at step start.
/// The signed cells and fractions use the canonical horizontal grid of the observation.
#[derive(Debug, Serialize)]
pub struct ForwardPblLaneObservation {
    /// Particle slot at sampling, before transport and any end-of-step compaction.
    pub slot: usize,
    /// Zero-based grid cells on the two horizontal axes.
    pub cells_xy: [i32; 2],
    /// Fractional displacement within the two horizontal cells.
    pub fractions_xy: [f32; 2],
    /// Query height in metres above ground.
    pub height_agl_m: f32,
    /// Eastward, northward and geometric vertical wind [m/s] of the first Petterssen stage.
    pub start_wind_m_s: [f32; 3],
    /// Friction velocity in metres per second.
    pub ustar_m_s: f32,
    /// Convective velocity scale in metres per second.
    pub wstar_m_s: f32,
    /// Inverse Obukhov length in inverse metres.
    pub inverse_obukhov_length_m_inv: f32,
    /// Mixing height in metres above ground.
    pub mixing_height_m: f32,
}

/// Partial diagnostic observation from one accepted canonical transport step.
/// Raw inputs for later reduction into a complete resolved-inputs-v1 artifact.
#[derive(Debug, Serialize)]
pub struct ForwardPblObservation {
    /// Zero-based outer step at which the production PBL sampler ran.
    pub step_index: usize,
    /// Sampling time in epoch seconds.
    pub sample_epoch_seconds: i64,
    /// Field, source, analysis-time and transformation identities of the bracket.
    pub meteorology: CanonicalMeteorologyIdentity,
    /// Canonical cell-center grid in degrees.
    pub grid: HorizontalGrid,
    /// Provenance of the common vertical target of the wind fields.
    pub wind_vertical_target: SharedHeightTargetIdentity,
    /// Actual device target heights for wind sampling, in metres above ground.
    pub wind_model_heights_agl_m: Vec<f32>,
    /// Valid lanes of the production PBL sampler, in slot order.
    pub lanes: Vec<ForwardPblLaneObservation>,
}

impl ForwardTimeLoopDriver {
    /// Run the normal canonical timestep and observe the PBL inputs of its accepted transport.
    ///
    /// The observer only reads existing device buffers after the ledger accepts the step.
    /// The final ledger-only boundary returns no observation. Results are provisional until
    /// the complete run is accepted by [`Self::finalize`].
    /// # Errors
    /// Rejects non-standard mode before stepping. Propagates step, ledger and readback
    /// errors. A readback error occurs after the step and must end the observation run.
    pub async fn run_timestep_observing_pbl(
        &mut self,
        met: &CanonicalMeteorologyResources<'_>,
        forcing: &ForwardStepForcing,
    ) -> Result<(ForwardStepReport, Option<ForwardPblObservation>), TimeLoopError> {
        if self.mode != ForwardTimeLoopMode::Standard {
            return Err(MeteorologyCompositionError::Unsupported(
                "PBL observation requires a canonical standard run",
            )
            .into());
        }

        let report = self.run_timestep(met, forcing).await?;
        self.require_forward_ledger_success().await?;
        let step = self
            .latest_submitted_ledger_step
            .ok_or(TimeLoopError::MassLedgerUnavailable)?;
        if self.is_terminal_ledger_step(step)? {
            return Ok((report, None));
        }

        let observation = self.download_pbl_observation(met, &report).await?;
        Ok((report, Some(observation)))
    }

    async fn download_pbl_observation(
        &self,
        met: &CanonicalMeteorologyResources<'_>,
        report: &ForwardStepReport,
    ) -> Result<ForwardPblObservation, TimeLoopError> {
        let missing = MeteorologyCompositionError::Missing;
        let sampling = self
            .turbulence_sampling
            .as_ref()
            .ok_or(missing("PBL samples"))?;
        let [samples, status, ..] = sampling.inputs(&self.transport_status)?.bindings();
        let queries = sampling.observation_query_buffer(&self.gpu_context)?;
        let ctx = &self.gpu_context;
        let count = self.particle_buffers.capacity();
        let words =
            download_buffer_typed::<u32>(ctx, status, count + 1, "observed PBL status").await?;
        ResidentStatus {
            fatal: words[0] != 0,
            lanes: words[1..].to_vec(),
        }
        .require_success()?;
        let positions = download_buffer_typed::<ResidentQueryLane>(
            ctx,
            &queries,
            count,
            "observed PBL queries",
        )
        .await?;
        let values =
            download_buffer_typed::<[f32; 4]>(ctx, samples, count, "observed PBL values").await?;

        let wind = self
            .transport_scratch
            .as_ref()
            .ok_or(missing("resident transport samples"))?
            .download_start_wind(ctx)
            .await?;
        // Each component has a fatal word followed by capacity lane reasons. The ledger
        // has already verified that the wind sampler completed for this step.
        let wind_status = download_buffer_typed::<u32>(
            ctx,
            self.transport_status.buffer(),
            3 * (count + 1),
            "start wind status",
        )
        .await?;

        let mut lanes = Vec::new();
        for (slot, ((position, reason), values)) in positions
            .into_iter()
            .zip(&words[1..])
            .zip(values)
            .enumerate()
        {
            let wind_reasons = std::array::from_fn::<_, 3, _>(|component| {
                wind_status[component * (count + 1) + 1 + slot]
            });
            if (position.active != 0) != (*reason == 2) || wind_reasons != [*reason; 3] {
                return Err(MeteorologyCompositionError::Incompatible(
                    "PBL and start wind observation lane statuses differ",
                )
                .into());
            }
            if *reason == 2 {
                let [ustar_m_s, wstar_m_s, inverse_obukhov_length_m_inv, mixing_height_m] = values;
                lanes.push(ForwardPblLaneObservation {
                    slot,
                    cells_xy: [position.cell_x, position.cell_y],
                    fractions_xy: [position.fraction_x, position.fraction_y],
                    height_agl_m: position.height_agl_m,
                    start_wind_m_s: std::array::from_fn(|component| wind[component * count + slot]),
                    ustar_m_s,
                    wstar_m_s,
                    inverse_obukhov_length_m_inv,
                    mixing_height_m,
                });
            }
        }

        let target = self
            .canonical_run_target
            .get()
            .ok_or(missing("canonical wind target"))?
            .target();
        Ok(ForwardPblObservation {
            step_index: report.step_index,
            sample_epoch_seconds: report.simulation_time_seconds,
            meteorology: met.bracket().identity().clone(),
            grid: met.bracket().horizontal_grid().clone(),
            wind_vertical_target: target.identity().clone(),
            wind_model_heights_agl_m: target.read_heights(ctx).await?,
            lanes,
        })
    }
}
