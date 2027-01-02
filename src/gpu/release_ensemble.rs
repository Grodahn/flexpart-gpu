//! Ensemble of initial turbulent velocities from the production release stage, as evidence for #744.
//!
//! The rule of #650 judges 65,536 releases in each of 15 cells with declared PBL values. A case has neither
//! these profiles nor so many particles, so its own run cannot give this ensemble. The capture dispatches
//! the unchanged release stage on the declared values with the random state of a run, and then the fused
//! transport kernel for the first local step. It is no simulation and no driver calls it; `corpus-run` uses
//! it beside a run. Rule: `fixtures/corpus/release-records-744-v1/registration.json`.

use super::{MeteorologyCompositionError, ReleaseProfileBatch, ReleaseTurbulence};
use crate::gpu::{
    advection_resident::ResidentTransportStatus,
    buffers::wait_for_submission,
    download_buffer_typed, encode_langevin_fused_gpu,
    error_scopes::DeviceErrorScopes,
    langevin_fused::SHADER_TEMPLATE,
    pbl_sample::bound_grids,
    render_shader_with_workgroup_size,
    retirement_records::RetirementRecords,
    runtime_workgroup_size,
    turbulence_inputs::{lane_kernel_source, PrescribedPblSamples},
    GpuBufferError, GpuContext, GpuLangevinFusedError, LangevinFusedDispatchKernel,
    ParticleBuffers, PblBuffers, WorkgroupKernel,
};
use crate::particle_identity::{
    LogicalParticleId, LogicalParticleIdentityError, LogicalParticlePopulation,
};
use crate::particles::{Particle, ParticleInit};
use crate::pbl::PblState;
use crate::physics::{
    LangevinStep, LogicalPhiloxError, LogicalPhiloxLayout, ParticlePhiloxProcess, PhiloxCounter,
    PhiloxKey,
};
use thiserror::Error;
use wgpu::util::DeviceExt;

/// Change of the fused transport kernel that also stores its first numbers in the `vel` fields, which it
/// does not use (`device-registration-addendum-1.json` of #650): (old text, new text).
pub(crate) const OBSERVE_TRANSPORT_NUMBERS: (&str, &str) = (
    "particles[particle_id].cbt = particle.cbt;",
    "particles[particle_id].cbt = particle.cbt;
    particles[particle_id].vel_u = eta_uv.x;
    particles[particle_id].vel_v = eta_uv.y;
    particles[particle_id].vel_w = eta_w01.x;",
);
/// Time between the two analyses \[s\], which hold equal values.
const BRACKET_SECONDS: f32 = 8192.0;
/// Length of the observed first step \[s\]. Its random numbers do not depend on it.
const FIRST_STEP_SECONDS: f32 = 60.0;

/// Declared PBL values and release height of one cell.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ReleaseEnsembleCell {
    pub friction_velocity_m_s: f32,
    pub convective_velocity_scale_m_s: f32,
    pub obukhov_length_m: f32,
    pub mixing_height_m: f32,
    pub release_height_agl_m: f32,
}

/// Parameter blocks of both stages and the one-word gates of the prescribed samples \[bytes\], with room.
const CONTROL_BYTES: u64 = 4096;
/// Small PBL grids of a batch: seven fields, four nodes and two analyses \[bytes\].
const GRID_BYTES: u64 = 7 * 4 * 2 * 4;
/// A batch can wait for its release on the device while the next one is built.
const RESIDENT_BATCHES: u64 = 2;

/// Requested device and staging memory of a capture \[bytes\], counted as in `docs/cohort-planning.md`.
///
/// The capture is no part of the plan of a run. A caller that still holds a run has to admit both together.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ReleaseEnsembleMemory {
    /// Storage and control buffers of one batch.
    pub batch_storage_bytes: u64,
    /// Largest buffer.
    pub largest_buffer_bytes: u64,
    /// Everything that can exist together, with the staging memory of uploads and readbacks.
    pub peak_bytes: u64,
}

impl ReleaseEnsembleMemory {
    /// Memory for batches of `releases_per_cell` particles.
    #[must_use]
    pub const fn of(releases_per_cell: u32) -> Self {
        let count = releases_per_cell as u64;
        let particles = count * std::mem::size_of::<Particle>() as u64;
        // u*, w*, 1/L and h; the density pair; the status, which has one more word.
        let lanes = count * 16 + count * 8 + (count + 1) * 4;
        let status = ResidentTransportStatus::words(count) * 4;
        let uploaded = 2 * particles + lanes + GRID_BYTES + CONTROL_BYTES;
        let batch_storage_bytes = uploaded + status + count * 4;
        let readback = 2 * particles + status;
        Self {
            batch_storage_bytes,
            largest_buffer_bytes: particles,
            peak_bytes: RESIDENT_BATCHES * (batch_storage_bytes + uploaded + readback),
        }
    }
}

/// Random state of a run, as the release stage and the transport of this run use it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ReleaseRandomState {
    pub key: PhiloxKey,
    pub base_counter: PhiloxCounter,
    /// Part of the address of a transport number.
    pub vertical_substeps: u32,
}

/// What the device computed for one released particle.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ReleaseDraw {
    /// Initial state of the particle: along and across the wind \[m/s\], and `w/sigma_w`.
    pub turbulent_velocity: [f32; 3],
    /// First u, v and w number that the transport kernel consumed for it.
    pub first_step_numbers: [f32; 3],
}

/// Why an ensemble has no result.
#[derive(Debug, Error)]
pub enum ReleaseEnsembleError {
    #[error(transparent)]
    Stage(#[from] MeteorologyCompositionError),
    #[error(transparent)]
    Buffer(#[from] GpuBufferError),
    #[error(transparent)]
    Transport(#[from] GpuLangevinFusedError),
    #[error(transparent)]
    Addressing(#[from] LogicalPhiloxError),
    #[error(transparent)]
    Identity(#[from] LogicalParticleIdentityError),
    #[error("device error during the release ensemble: {0}")]
    Device(String),
    #[error("release ensemble, cell {cell}: {reason}")]
    Cell { cell: usize, reason: &'static str },
    #[error("release ensemble: {0}")]
    Request(&'static str),
}

/// Production objects that all cells share.
struct Capture<'run> {
    ctx: &'run GpuContext,
    release: ReleaseTurbulence,
    /// The unchanged kernel, and the one that also stores its first numbers.
    transport: [LangevinFusedDispatchKernel; 2],
    population: LogicalParticlePopulation,
    random: ReleaseRandomState,
}

/// Release `releases_per_cell` particles in each cell and hand the draws of each cell to `receive`.
///
/// The logical IDs start at 0 and go on through the cells.
///
/// # Errors
/// Rejects an empty request and more particles than a population admits. Ends at the first release that the
/// stage refuses, at a device error, and if the observed transport kernel leaves another state than the
/// unchanged one.
pub fn capture_release_ensemble(
    ctx: &GpuContext,
    random: ReleaseRandomState,
    cells: &[ReleaseEnsembleCell],
    releases_per_cell: u32,
    mut receive: impl FnMut(usize, &[ReleaseDraw]),
) -> Result<(), ReleaseEnsembleError> {
    if cells.is_empty() || releases_per_cell == 0 {
        return Err(ReleaseEnsembleError::Request("no release is requested"));
    }
    let scopes = DeviceErrorScopes::open(&ctx.device);
    let result = (|| {
        let capture = Capture {
            ctx,
            release: ReleaseTurbulence::new(ctx)?,
            transport: [
                LangevinFusedDispatchKernel::new(ctx),
                observing_transport_kernel(ctx)?,
            ],
            population: LogicalParticlePopulation::new(
                cells.len() as u64 * u64::from(releases_per_cell),
            )?,
            random,
        };
        for (index, cell) in cells.iter().enumerate() {
            let first = index as u64 * u64::from(releases_per_cell);
            receive(
                index,
                &capture.cell(index, *cell, first, releases_per_cell)?,
            );
        }
        Ok(())
    })();
    match scopes.close().first() {
        Some(error) => Err(ReleaseEnsembleError::Device(error.to_string())),
        None => result,
    }
}

/// The production kernel with [`OBSERVE_TRANSPORT_NUMBERS`] as its only change.
fn observing_transport_kernel(
    ctx: &GpuContext,
) -> Result<LangevinFusedDispatchKernel, ReleaseEnsembleError> {
    let source = lane_kernel_source(SHADER_TEMPLATE);
    let (from, to) = OBSERVE_TRANSPORT_NUMBERS;
    if source.matches(from).count() != 1 {
        return Err(ReleaseEnsembleError::Request(
            "the transport kernel has no unique place for the observation",
        ));
    }
    let workgroup_size = runtime_workgroup_size(ctx, WorkgroupKernel::Langevin);
    let source = render_shader_with_workgroup_size(&source.replace(from, to), workgroup_size);
    let shader = ctx.load_shader("observed langevin_fused_shader", &source);
    let mut kernel = LangevinFusedDispatchKernel::new(ctx);
    kernel.pipeline = ctx.create_compute_pipeline(
        "observed langevin_fused_pipeline",
        &shader,
        "main",
        &[&kernel.bind_group_layout],
    );
    Ok(kernel)
}

impl Capture<'_> {
    fn cell(
        &self,
        index: usize,
        cell: ReleaseEnsembleCell,
        first_id: u64,
        count: u32,
    ) -> Result<Vec<ReleaseDraw>, ReleaseEnsembleError> {
        let refuse = |reason| ReleaseEnsembleError::Cell {
            cell: index,
            reason,
        };
        let batch = (first_id..first_id + u64::from(count))
            .map(|id| {
                let id = LogicalParticleId::new(id)?;
                Ok(Particle::new_with_logical_id(&released_particle(cell), id))
            })
            .collect::<Result<Vec<_>, LogicalParticleIdentityError>>()?;
        let [unchanged, observed] = &self.transport;
        let (released, after) = self.release_and_step(cell, &batch, unchanged, refuse)?;
        let (again, seen) = self.release_and_step(cell, &batch, observed, refuse)?;
        let state = |p: &Particle| {
            (
                p.logical_identity(),
                [p.turb_u, p.turb_v, p.turb_w, p.pos_z].map(f32::to_bits),
                p.cbt,
            )
        };
        let is_equal = |a: &[Particle], b: &[Particle]| a.iter().map(state).eq(b.iter().map(state));
        if !is_equal(&released, &again) || !is_equal(&after, &seen) {
            return Err(refuse("the observation changes the state of a particle"));
        }
        let ids = |particles: &[Particle]| -> Vec<_> {
            particles.iter().map(Particle::logical_identity).collect()
        };
        if ids(batch.as_slice()) != ids(&released) {
            return Err(refuse("the release stage returned other particles"));
        }
        Ok(released
            .iter()
            .zip(&seen)
            .map(|(p, seen)| ReleaseDraw {
                turbulent_velocity: [p.turb_u, p.turb_v, p.turb_w],
                first_step_numbers: [seen.vel_u, seen.vel_v, seen.vel_w],
            })
            .collect())
    }

    /// The batch after the production release stage, and after one dispatch of the transport `kernel`.
    fn release_and_step(
        &self,
        cell: ReleaseEnsembleCell,
        batch: &[Particle],
        kernel: &LangevinFusedDispatchKernel,
        refuse: impl Fn(&'static str) -> ReleaseEnsembleError,
    ) -> Result<(Vec<Particle>, Vec<Particle>), ReleaseEnsembleError> {
        let (ctx, random) = (self.ctx, self.random);
        let count = u32::try_from(batch.len()).map_err(|_| refuse("too many releases"))?;
        let particles = ParticleBuffers::from_logical_particles(ctx, batch, self.population)?;
        let payload = ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("release ensemble payload"),
                contents: bytemuck::cast_slice(batch),
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
            });
        let records = RetirementRecords::new(ctx, batch.len());
        let status = ResidentTransportStatus::new(ctx, batch.len())?;
        let grids = uniform_grids(ctx, cell)?;
        let stage = ReleaseTurbulence {
            pipeline: self.release.pipeline.clone(),
            batch: Some(ReleaseProfileBatch::new(
                std::array::from_fn(|i| bound_grids(&grids[i / 4])[i % 4].clone()),
                [2, 2],
                (0, [0.0, BRACKET_SECONDS, 1.0 / BRACKET_SECONDS]),
                [count, 0, count],
                self.population,
                (random.key, random.base_counter),
            )?),
        };
        let lanes = PrescribedPblSamples::new(ctx, &vec![lane(cell); batch.len()]);
        let allocated = [&particles.particle_buffer, &payload, records.buffer()]
            .into_iter()
            .chain([status.buffer()])
            .chain(lanes.inputs().bindings())
            .chain(grids.iter().flat_map(bound_grids))
            .map(wgpu::Buffer::size)
            .sum::<u64>();
        if allocated > ReleaseEnsembleMemory::of(count).batch_storage_bytes {
            return Err(refuse("the batch needs more memory than planned"));
        }
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        stage.encode(ctx, &payload, &particles, &status, &records, &mut encoder);
        wait_for_submission(ctx, ctx.submit(encoder.finish())?)?;
        let words =
            usize::try_from(status.buffer().size() / 4).map_err(|_| refuse("status words"))?;
        let status: Vec<u32> = pollster::block_on(download_buffer_typed(
            ctx,
            status.buffer(),
            words,
            "release ensemble status",
        ))?;
        if status.iter().any(|word| *word != 0) {
            return Err(refuse("the release stage refused a release"));
        }
        let released = pollster::block_on(download_buffer_typed(
            ctx,
            &payload,
            batch.len(),
            "release ensemble payload",
        ))?;

        let step = LangevinStep {
            dt_seconds: FIRST_STEP_SECONDS,
            rho_grad_over_rho: 0.0,
            n_substeps: random.vertical_substeps,
        };
        let process = ParticlePhiloxProcess::Turbulence {
            vertical_substeps: step.n_substeps,
        };
        let counter = LogicalPhiloxLayout::new(self.population, process)?
            .step_counter(random.base_counter, 0);
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        encode_langevin_fused_gpu(
            ctx,
            &particles,
            &lanes.inputs(),
            step,
            random.key,
            counter,
            kernel,
            &mut encoder,
        )?;
        wait_for_submission(ctx, ctx.submit(encoder.finish())?)?;
        let after = pollster::block_on(particles.download_particles(ctx))?;
        Ok((released, after))
    }
}

fn released_particle(cell: ReleaseEnsembleCell) -> ParticleInit {
    ParticleInit {
        cell_x: 0,
        cell_y: 0,
        pos_x: 0.25,
        pos_y: 0.5,
        pos_z: cell.release_height_agl_m,
        time: 0,
        mass: [1.0, 0.0, 0.0, 0.0],
        release_point: 0,
        class: 0,
    }
}

/// u\*, w\*, 1/L and mixing height, as the PBL grids hold them.
fn lane(cell: ReleaseEnsembleCell) -> [f32; 4] {
    [
        cell.friction_velocity_m_s,
        cell.convective_velocity_scale_m_s,
        1.0 / cell.obukhov_length_m,
        cell.mixing_height_m,
    ]
}

/// Both analyses with the values of the cell in every node.
fn uniform_grids(
    ctx: &GpuContext,
    cell: ReleaseEnsembleCell,
) -> Result<[PblBuffers; 2], GpuBufferError> {
    let mut state = PblState::new(2, 2);
    let fields = [
        &mut state.ustar,
        &mut state.wstar,
        &mut state.oli,
        &mut state.hmix,
    ];
    for (field, value) in fields.into_iter().zip(lane(cell)) {
        field.fill(value);
    }
    let grids = || PblBuffers::from_state(ctx, &state);
    Ok([grids()?, grids()?])
}
