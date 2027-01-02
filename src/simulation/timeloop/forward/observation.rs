//! Opt-in readback of the inputs that the canonical forward turbulence step used (#520, #151).
//!
//! Every value comes from the buffers that the kernels of the step bind. The observer writes only the
//! lanes of its own ([`ForwardInputObserver`]) and submits after the ledger has accepted the step.

use super::input_observer::{ForwardFieldSample, ForwardInputObserver};
use super::ForwardTimeLoopDriver;
use crate::gpu::download_buffer_typed;
use crate::gpu::meteorology::{
    resident::{ResidentQueryLane, ResidentStatus},
    shared_density_sample::prepared_pair,
    MeteorologyCompositionError,
};
use crate::gpu::shared_height::SharedHeightTargetIdentity;
use crate::meteorology::HorizontalGrid;
use crate::simulation::{
    CanonicalMeteorologyIdentity, CanonicalMeteorologyResources, ForwardStepForcing,
    ForwardStepReport, ForwardTimeLoopMode, TimeLoopError,
};
use serde::Serialize;

/// Status of a prepared column with all its values.
const COLUMN_COMPLETE: u32 = 2;

/// Position and surface meteorology consumed for one valid particle lane at step start.
/// The signed cells and fractions use the canonical horizontal grid of the observation.
#[derive(Debug, Serialize)]
pub struct ForwardLaneObservation {
    /// Particle slot at sampling, before transport and any end-of-step compaction.
    pub slot: usize,
    /// Zero-based grid cells on the two horizontal axes.
    pub cells_xy: [i32; 2],
    /// Fractional displacement within the two horizontal cells.
    pub fractions_xy: [f32; 2],
    /// Query height in metres above ground.
    pub height_agl_m: f32,
    /// Friction velocity in metres per second.
    pub ustar_m_s: f32,
    /// Convective velocity scale in metres per second.
    pub wstar_m_s: f32,
    /// Inverse Obukhov length in inverse metres.
    pub inverse_obukhov_length_m_inv: f32,
    /// Mixing height in metres above ground.
    pub mixing_height_m: f32,
}

/// Observation of one accepted canonical transport step.
#[derive(Debug, Serialize)]
pub struct ForwardInputObservation {
    /// Zero-based outer step at which the production samplers ran.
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
    pub lanes: Vec<ForwardLaneObservation>,
    /// Wind and density pair at the heights of the observer, above the first particle slot. They come from
    /// a pass of the observer, which had the density pair of the step in every particle lane and W of the
    /// step in every lane that started it in the boundary layer.
    pub samples: Vec<ForwardFieldSample>,
}

/// Smallest and largest value of one quantity on each level, over all cells and both analyses.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct FieldRange {
    /// Cells of one level, counted in both analyses.
    pub cells: usize,
    /// Smallest value of each level. Negative zero is below positive zero.
    pub min: Vec<f32>,
    /// Largest value of each level.
    pub max: Vec<f32>,
}

/// Prepared weather of a bracket, read back from the buffers that every step on it binds.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ForwardWeatherObservation {
    /// Valid time of both analyses in epoch seconds.
    pub analysis_epoch_seconds: [i64; 2],
    /// Common heights in metres above ground.
    pub model_heights_agl_m: Vec<f32>,
    /// u\* \[m/s\], 1/L \[1/m\], w\* \[m/s\] and mixing height \[m\] of the derived PBL grids.
    pub surface: [FieldRange; 4],
    /// U, V, W \[m/s\], air density \[kg/m3\] and its gradient \[kg/m4\] on the common heights.
    pub levels: [FieldRange; 5],
}

impl FieldRange {
    fn of(analyses: [&[f32]; 2], levels: usize) -> Result<Self, MeteorologyCompositionError> {
        let columns = analyses[0].len() / levels.max(1);
        if columns == 0
            || analyses
                .iter()
                .any(|values| values.len() != columns * levels)
        {
            return Err(MeteorologyCompositionError::Incompatible(
                "shape of an observed field",
            ));
        }
        if !analyses.iter().all(|a| a.iter().all(|v| v.is_finite())) {
            return Err(MeteorologyCompositionError::Incompatible(
                "an observed field is not finite",
            ));
        }
        let level = |level: usize| {
            let cells = analyses.map(|values| &values[level * columns..][..columns]);
            cells.into_iter().flatten().copied()
        };
        let extreme = |pick: fn(f32, f32) -> f32| {
            let of_level = |k| level(k).reduce(pick).expect("a level has cells");
            (0..levels).map(of_level).collect()
        };
        Ok(Self {
            cells: 2 * columns,
            min: extreme(|a, b| if b.total_cmp(&a).is_lt() { b } else { a }),
            max: extreme(|a, b| if b.total_cmp(&a).is_gt() { b } else { a }),
        })
    }
}

impl ForwardTimeLoopDriver {
    /// Run the normal canonical timestep and observe the inputs of its accepted transport.
    ///
    /// The final ledger-only boundary returns no observation. Results are provisional until
    /// the complete run is accepted by [`Self::finalize`].
    /// # Errors
    /// Rejects non-standard mode and an observer of another population before stepping. Propagates step,
    /// ledger and readback errors. A pass of the observer that differs from the step in a particle lane is
    /// an error, too. An observation error occurs after the step and must end the observation run.
    pub async fn run_timestep_observing_inputs(
        &mut self,
        met: &CanonicalMeteorologyResources<'_>,
        forcing: &ForwardStepForcing,
        observer: &ForwardInputObserver,
    ) -> Result<(ForwardStepReport, Option<ForwardInputObservation>), TimeLoopError> {
        if self.mode != ForwardTimeLoopMode::Standard {
            return Err(MeteorologyCompositionError::Unsupported(
                "input observation requires a canonical standard run",
            )
            .into());
        }
        if observer.particle_slots() as usize != self.particle_buffers.capacity() {
            return Err(MeteorologyCompositionError::Incompatible(
                "input observer of another population",
            )
            .into());
        }

        let report = self.run_timestep(met, forcing).await?;
        let observation = self.observe_accepted_step(met, &report, observer).await;
        // This is the first wait of the step, so a stalled device is noticed here.
        let observation = self.device_failure.record(observation)?;
        Ok((report, observation))
    }

    /// Observe the latest step again. `met` and `report` have to be those of this step.
    pub(crate) async fn observe_accepted_step(
        &self,
        met: &CanonicalMeteorologyResources<'_>,
        report: &ForwardStepReport,
        observer: &ForwardInputObserver,
    ) -> Result<Option<ForwardInputObservation>, TimeLoopError> {
        self.require_forward_ledger_success().await?;
        let step = self
            .latest_submitted_ledger_step
            .ok_or(TimeLoopError::MassLedgerUnavailable)?;
        if self.is_terminal_ledger_step(step)? {
            return Ok(None);
        }
        self.download_input_observation(met, report, observer)
            .await
            .map(Some)
    }

    async fn download_input_observation(
        &self,
        met: &CanonicalMeteorologyResources<'_>,
        report: &ForwardStepReport,
        observer: &ForwardInputObserver,
    ) -> Result<ForwardInputObservation, TimeLoopError> {
        let missing = MeteorologyCompositionError::Missing;
        let sampling = self
            .turbulence_sampling
            .as_ref()
            .ok_or(missing("PBL samples"))?;
        let [samples, status, _, _, pairs, winds] =
            sampling.inputs(&self.transport_status)?.bindings();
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

        // The sign of the mixing height marks a particle that started the step above the layer (#642).
        let starts_above: Vec<bool> = values.iter().map(|values| values[3] < 0.0).collect();

        let mut lanes = Vec::new();
        for (slot, ((position, reason), values)) in positions
            .into_iter()
            .zip(&words[1..])
            .zip(values)
            .enumerate()
        {
            if (position.active != 0) != (*reason == 2) {
                return Err(MeteorologyCompositionError::Incompatible(
                    "PBL observation lane activity differs from sampler status",
                )
                .into());
            }
            if *reason == 2 {
                let [ustar_m_s, wstar_m_s, inverse_obukhov_length_m_inv, mixing_height_m] = values;
                lanes.push(ForwardLaneObservation {
                    slot,
                    cells_xy: [position.cell_x, position.cell_y],
                    fractions_xy: [position.fraction_x, position.fraction_y],
                    height_agl_m: position.height_agl_m,
                    ustar_m_s,
                    wstar_m_s,
                    inverse_obukhov_length_m_inv,
                    mixing_height_m: mixing_height_m.abs(),
                });
            }
        }

        let step_time = report.simulation_time_seconds;
        let time = met
            .bracket()
            .resolve_step_times(step_time, self.config.timestep_seconds)?
            .current;
        let mut lanes_sampled = observer.sample(ctx, met, time, &queries).await?;
        let samples = lanes_sampled.split_off(count);
        // The step replaces U and V of the start wind, above the layer W as well, but never the density pair.
        let pairs =
            download_buffer_typed::<[f32; 2]>(ctx, pairs, count, "observed density pairs").await?;
        let winds =
            download_buffer_typed::<f32>(ctx, winds, 3 * count, "observed start winds").await?;
        let kept_w: Vec<_> = winds[2 * count..]
            .iter()
            .zip(starts_above)
            .map(|(w, is_replaced)| (!is_replaced).then_some(*w))
            .collect();
        require_words_of_the_step(&lanes_sampled, &pairs, &kept_w)?;

        let target = self
            .canonical_run_target
            .get()
            .ok_or(missing("canonical wind target"))?
            .target();
        Ok(ForwardInputObservation {
            step_index: report.step_index,
            sample_epoch_seconds: report.simulation_time_seconds,
            meteorology: met.bracket().identity().clone(),
            grid: met.bracket().horizontal_grid().clone(),
            wind_vertical_target: target.identity().clone(),
            wind_model_heights_agl_m: target.read_heights(ctx).await?,
            lanes,
            samples: samples.into_iter().flatten().collect(),
        })
    }

    /// Read the prepared weather of `met` back from the buffers that every step on it binds.
    ///
    /// # Errors
    /// Weather without the prepared wind vector, the density pair or the PBL grids, a column without a
    /// complete status, a value that is not finite, and device errors.
    pub async fn observe_weather(
        &self,
        met: &CanonicalMeteorologyResources<'_>,
    ) -> Result<ForwardWeatherObservation, TimeLoopError> {
        let missing = MeteorologyCompositionError::Missing;
        let ctx = &*self.gpu_context;
        let winds = met.fields()[0].prepared_advection_sources();
        let pairs = prepared_pair(met.density_fields()?).ok_or(missing("density pair"))?;
        let grids = met.pbl_surface().ok_or(missing("PBL grids"))?.prepared();
        let ([w0, w1], [d0, d1]) = (&winds[..], &pairs[..]) else {
            return Err(missing("two prepared analyses").into());
        };
        let heights = w0.source().uv().target().read_heights(ctx).await?;
        let (mut levels, mut surface) = (Vec::new(), Vec::new());
        for ((w, density), pbl) in [(w0, d0), (w1, d1)].into_iter().zip(grids) {
            let uv = w.source().uv();
            for status in [
                uv.read_status(ctx).await?,
                w.read_status(ctx).await?,
                density.read_status(ctx).await?,
            ] {
                if status.iter().any(|word| *word != COLUMN_COMPLETE) {
                    return Err(missing("complete columns of the observed weather").into());
                }
            }
            let selection = pbl.read_selection(ctx).await?;
            if selection.iter().any(|cell| cell.status != COLUMN_COMPLETE) {
                return Err(missing("complete PBL grids of the observed weather").into());
            }
            let [u, v] = uv.read_winds(ctx).await?;
            let [rho, gradient] = density.read_fields(ctx).await?;
            levels.push([u, v, w.read_wind(ctx).await?, rho, gradient]);
            let state = pbl.read_grids(ctx).await?;
            surface.push(
                [state.ustar, state.oli, state.wstar, state.hmix]
                    .map(|grid| grid.iter().copied().collect::<Vec<f32>>()),
            );
        }
        let level = |k: usize| FieldRange::of([&levels[0][k], &levels[1][k]], heights.len());
        let plane = |k: usize| FieldRange::of([&surface[0][k], &surface[1][k]], 1);
        let times = met.bracket().identity().source_times;
        Ok(ForwardWeatherObservation {
            analysis_epoch_seconds: times.map(|time| time.epoch_seconds),
            surface: [plane(0)?, plane(1)?, plane(2)?, plane(3)?],
            levels: [level(0)?, level(1)?, level(2)?, level(3)?, level(4)?],
            model_heights_agl_m: heights,
        })
    }
}

/// The pass of the observer has the words of the step in every active particle lane. `w` is absent in a
/// lane whose sampled wind the step has replaced.
fn require_words_of_the_step(
    observed: &[Option<ForwardFieldSample>],
    pairs: &[[f32; 2]],
    w: &[Option<f32>],
) -> Result<(), MeteorologyCompositionError> {
    let is_equal = observed
        .iter()
        .zip(pairs)
        .zip(w)
        .all(|((sample, pair), w)| {
            sample.is_none_or(|sample| {
                let density = [sample.air_density_kg_m3, sample.density_gradient_kg_m4];
                density.map(f32::to_bits) == pair.map(f32::to_bits)
                    && w.is_none_or(|w| sample.wind_m_s[2].to_bits() == w.to_bits())
            })
        });
    if is_equal && observed.len() == pairs.len() && pairs.len() == w.len() {
        Ok(())
    } else {
        Err(MeteorologyCompositionError::Incompatible(
            "the input observer sampled other values than the step",
        ))
    }
}
