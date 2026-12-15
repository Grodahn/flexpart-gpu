//! Production Petterssen orchestration over canonical #171 scalar U/V/W samplers.
//! No field interpolation, submission, wait or host query materialization occurs here.

use super::meteorology::resident::{
    QueryPass, ResidentQueryBatch, ResidentQueryKernels, ResidentSampleMetadata, ResidentStatus,
};
use super::meteorology::{
    CanonicalGpuField, MeteorologyCompositionError, MeteorologyCompositionKernels,
    MeteorologyTimeSelection, SharedHeightTransportBoundary,
};
use super::{GpuContext, ParticleBuffers};
use crate::meteorology::HorizontalGrid;
use crate::physics::VelocityToGridScale;
use crate::simulation::ForwardXDisplacementScaling;
use wgpu::util::DeviceExt;

/// FLEXPART 11.1 binary32 `pi` (`par_mod.f90:61`), used by `update_xy` and `dxconst`.
///
/// The original literal `3.14159265` rounds to the same binary32 value as `f32::consts::PI`;
/// it is kept verbatim so the ported constant remains auditable against the source.
#[allow(clippy::approx_constant, clippy::excessive_precision)]
const FLEXPART_PI_F32: f32 = 3.141_592_65;
/// FLEXPART 11.1 binary32 Earth radius [m] (`par_mod.f90:61`).
const FLEXPART_EARTH_RADIUS_M_F32: f32 = 6.371e6;
/// Largest admitted |latitude operand| [rad]: the binary32 value just below pi/2.
///
/// The WGSL kernels repeat it as the literal `1.5707963`; at or beyond it `cos` is not
/// safely positive.
pub(crate) const MAX_LATITUDE_OPERAND_RAD: f32 =
    f32::from_bits(std::f32::consts::FRAC_PI_2.to_bits() - 1);
/// Lane-major regions of the step-private predictor state, `capacity` words each.
///
/// 0 raw predictor height, 1–4 placed predictor X/Y split cell and fraction,
/// 5 owning lane, 6–8 predictor grid Y, latitude operand and X scale,
/// 9–11 corrector grid Y, latitude operand and X scale (#286 stage operands).
pub(crate) const PREDICTOR_STATE_REGIONS: u64 = 12;
/// Uniform word selecting the existing fixed run-owned X scale.
const X_MODE_FIXED: u32 = 0;
/// Uniform word selecting the #286 stage-local regional latitude X scale.
const X_MODE_STAGE_LOCAL_LATITUDE: u32 = 1;

/// Binary32 operands of FLEXPART 11.1 `update_xy` for a regional lon/lat grid (#286).
///
/// `cosfact = dxconst / cos((real(ylat) * dy + ylat0) * pi180)` (`advance_mod.f90:792`)
/// with `dxconst = 180. / (dx * r_earth * pi)` (`windfields_mod.f90:630`). The values are
/// rounded to binary32 in the original operation order from the canonical schema-v1 grid,
/// whose origin is always a cell centre.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct RegionalXGeometry {
    /// Grid X intervals per metre of eastward displacement on the equator.
    pub(crate) dxconst: f32,
    /// Canonical latitude increment per grid Y interval [degrees].
    pub(crate) dy_deg: f32,
    /// Canonical latitude of the Y=0 cell centre [degrees].
    pub(crate) ylat0_deg: f32,
    /// Binary32 degrees-to-radians factor `pi180 = pi / 180.` (`par_mod.f90:62`).
    pub(crate) pi180: f32,
}

impl RegionalXGeometry {
    /// Admit only validated, non-periodic regional grids strictly inside the poles.
    ///
    /// # Errors
    /// Returns `Incompatible` for periodic, non-finite, non-positive or polar geometry.
    pub(crate) fn from_grid(grid: &HorizontalGrid) -> Result<Self, MeteorologyCompositionError> {
        let invalid = MeteorologyCompositionError::Incompatible;
        if grid.is_periodic_x() {
            return Err(invalid(
                "stage-local X scaling requires a non-periodic regional grid",
            ));
        }
        if grid.nx < 2
            || grid.ny < 2
            || !grid.dx_deg.is_finite()
            || !grid.dy_deg.is_finite()
            || !grid.ylat0_deg.is_finite()
            || grid.dx_deg <= 0.0
            || grid.dy_deg <= 0.0
        {
            return Err(invalid(
                "stage-local X scaling requires finite positive lon/lat grid spacing",
            ));
        }
        #[allow(clippy::cast_precision_loss)]
        let north = grid.ylat0_deg + (grid.ny - 1) as f64 * grid.dy_deg;
        if grid.ylat0_deg <= -90.0 || north >= 90.0 {
            return Err(invalid(
                "stage-local X scaling requires a latitude extent strictly inside the poles",
            ));
        }
        // Fortran holds dx, dy and ylat0 as binary32 (`windfields_mod.f90:626-629`).
        #[allow(clippy::cast_possible_truncation, clippy::similar_names)]
        let (longitude_step_deg, latitude_step_deg, origin_latitude_deg) = (
            grid.dx_deg as f32,
            grid.dy_deg as f32,
            grid.ylat0_deg as f32,
        );
        let geometry = Self {
            dxconst: 180.0 / (longitude_step_deg * FLEXPART_EARTH_RADIUS_M_F32 * FLEXPART_PI_F32),
            dy_deg: latitude_step_deg,
            ylat0_deg: origin_latitude_deg,
            pi180: FLEXPART_PI_F32 / 180.0,
        };
        #[allow(clippy::cast_precision_loss)]
        let last_row = (grid.ny - 1) as f32;
        let admitted = geometry.dxconst.is_finite()
            && geometry.dxconst > 0.0
            && latitude_step_deg > 0.0
            && [0.0, last_row].into_iter().all(|grid_y| {
                let operand = geometry.latitude_operand(grid_y);
                operand.is_finite() && operand.abs() < MAX_LATITUDE_OPERAND_RAD
            });
        if !admitted {
            return Err(invalid(
                "stage-local X scaling binary32 latitude operands must stay inside the poles",
            ));
        }
        Ok(geometry)
    }

    /// Resolve the run-owned selection for one step; `None` keeps the fixed run scale.
    fn select(
        x_scaling: ForwardXDisplacementScaling,
        grid: &HorizontalGrid,
        signed_dt: f32,
        forward_exits: bool,
    ) -> Result<Option<Self>, MeteorologyCompositionError> {
        match x_scaling {
            ForwardXDisplacementScaling::FixedRunScale => Ok(None),
            ForwardXDisplacementScaling::StageLocalLatitude if forward_exits && signed_dt > 0.0 => {
                Self::from_grid(grid).map(Some)
            }
            ForwardXDisplacementScaling::StageLocalLatitude => {
                Err(MeteorologyCompositionError::Incompatible(
                    "stage-local X scaling is admitted for forward advection only",
                ))
            }
        }
    }

    /// Uniform words 12-19 shared by both Petterssen stages: mode, constants and padding.
    fn control_words(selection: Option<Self>) -> [u32; 8] {
        selection.map_or([X_MODE_FIXED, 0, 0, 0, 0, 0, 0, 0], |geometry| {
            [
                X_MODE_STAGE_LOCAL_LATITUDE,
                geometry.dxconst.to_bits(),
                geometry.dy_deg.to_bits(),
                geometry.ylat0_deg.to_bits(),
                geometry.pi180.to_bits(),
                0,
                0,
                0,
            ]
        })
    }

    /// Host mirror of the binary32 `(real(ylat) * dy + ylat0) * pi180` operand.
    ///
    /// Used for admission and validation readback only; the device computes its own operand.
    #[must_use]
    pub(crate) fn latitude_operand(self, grid_y: f32) -> f32 {
        (grid_y * self.dy_deg + self.ylat0_deg) * self.pi180
    }
}

#[cfg(test)]
thread_local! {
    // One-lane replay controls fix the two wind vectors at the advection handoff.
    #[cfg(feature = "era5-petterssen-replay")]
    pub(crate) static TEST_FIXED_WINDS: std::cell::Cell<Option<[f32; 6]>> = const { std::cell::Cell::new(None) };

    // Validation-only producer corruption proves one failed lane blocks valid peers.
    pub(crate) static TEST_QUERY_FAULT: std::cell::Cell<Option<(usize, usize)>> = const { std::cell::Cell::new(None) };

    // Validation-only corruption of the resident predictor handoff before the corrector.
    pub(crate) static TEST_PREDICTOR_STATE_FAULT: std::cell::Cell<Option<PredictorStateFault>> = const { std::cell::Cell::new(None) };
}

/// Validation-only predictor-state corruptions applied between the predictor and corrector.
#[cfg(test)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum PredictorStateFault {
    /// Replace every active lane's placed predictor Y by its starting particle Y.
    SubstituteStartLatitude = 1,
    /// Exchange only the placed predictor Y of lane 0 and the last active lane, keeping owners.
    SwapLatitudes = 2,
    /// Exchange the complete predictor state of lane 0 and the last active lane, with owners.
    SwapLanes = 3,
    /// Replace lane 0's placed predictor Y fraction with NaN.
    NonFiniteLatitude = 4,
    /// Replace lane 0's placed predictor X fraction with positive infinity.
    NonFiniteX = 5,
}

#[cfg(test)]
impl PredictorStateFault {
    /// Validation-only dispatch between the predictor and corrector of one encoder.
    fn encode(
        self,
        ctx: &GpuContext,
        original: &ParticleBuffers,
        predictor_state: &wgpu::Buffer,
        capacity: u32,
        active: u32,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        let pass = QueryPass::new(
            ctx,
            "validation predictor state fault",
            PREDICTOR_STATE_FAULT_WGSL,
            &[true, false],
        );
        let params =
            super::meteorology::resident::uniform(ctx, &[self as u32, capacity, active, 0]);
        pass.encode(
            ctx,
            &[&original.particle_buffer, predictor_state, &params],
            1,
            encoder,
        );
    }
}

#[cfg(test)]
const PREDICTOR_STATE_FAULT_WGSL: &str = "
@group(0) @binding(0) var<storage, read> particles: array<u32>;
@group(0) @binding(1) var<storage, read_write> state: array<u32>;
@group(0) @binding(2) var<uniform> fault: vec4<u32>;
fn swap(region: u32) {
    let c = fault.y;
    let other = fault.z - 1u;
    let first = state[region * c];
    state[region * c] = state[region * c + other];
    state[region * c + other] = first;
}
@compute @workgroup_size(1)
fn main() {
    let c = fault.y;
    switch fault.x {
        case 1u: { for (var lane = 0u; lane < fault.z; lane++) {
            state[3u * c + lane] = particles[lane * 24u + 4u];
            state[4u * c + lane] = particles[lane * 24u + 1u]; } }
        case 2u: { swap(3u); swap(4u); }
        case 3u: { for (var region = 0u; region < 12u; region++) { swap(region); } }
        case 4u: { state[4u * c] = 0x7fc00000u; }
        case 5u: { state[2u * c] = 0x7f800000u; }
        default: {}
    }
}";

/// Consumer stages reuse the existing resident layout/pipeline helper.
pub(crate) struct ResidentAdvectionKernels {
    predictor: QueryPass,
    corrector: QueryPass,
    guard: QueryPass,
    commit: QueryPass,
}
impl ResidentAdvectionKernels {
    /// Build the consumer pipelines once per driver, surfacing scoped device errors.
    pub(crate) fn new(ctx: &GpuContext) -> Result<Self, MeteorologyCompositionError> {
        ctx.device.push_error_scope(wgpu::ErrorFilter::Internal);
        ctx.device.push_error_scope(wgpu::ErrorFilter::OutOfMemory);
        ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
        let kernels = Self {
            predictor: QueryPass::new(
                ctx,
                "Petterssen predictor query",
                include_str!("../shaders/advection_predictor_query.wgsl"),
                &[true, true, true, false, true, true, false, false],
            ),
            corrector: QueryPass::new(
                ctx,
                "Petterssen private corrector",
                include_str!("../shaders/advection_corrector.wgsl"),
                &[true, true, false, false, true, true, false, false],
            ),
            guard: QueryPass::new(
                ctx,
                "Petterssen downstream eligibility",
                include_str!("../shaders/advection_step_guard.wgsl"),
                &[false, true, true],
            ),
            commit: QueryPass::new(
                ctx,
                "Petterssen timestep commit",
                include_str!("../shaders/advection_step_commit.wgsl"),
                &[true, true, false],
            ),
        };
        let errors: Vec<_> = (0..3)
            .filter_map(|_| pollster::block_on(ctx.device.pop_error_scope()))
            .collect();
        if !errors.is_empty() {
            return Err(MeteorologyCompositionError::ResidentDevice(format!(
                "{errors:?}"
            )));
        }
        Ok(kernels)
    }
}

/// Device-owned timestep values/status, retained through the deferred host checkpoint.
/// The six independent status regions cannot clear each other's fatal word.
#[derive(Clone)]
pub(crate) struct ResidentAdvectionStep {
    // Deferred checkpoints retain the complete run target and all source uploads.
    _prepared_sources: Vec<std::sync::Arc<super::shared_height_w::PreparedSharedHeightW>>,
    pub(crate) status: wgpu::Buffer,
    pub(crate) stop_words: wgpu::Buffer,
    pub(crate) values: wgpu::Buffer,
    #[cfg(test)]
    pub(crate) queries: wgpu::Buffer,
    #[cfg(test)]
    pub(crate) corrected_particles: wgpu::Buffer,
    #[cfg(test)]
    pub(crate) settling_provenance_sha256: String,
    #[cfg(test)]
    pub(crate) settling_provenance_json: String,
    boundary: SharedHeightTransportBoundary,
    /// Step-private predictor state; see [`PREDICTOR_STATE_REGIONS`] for its layout.
    pub(crate) predictor_state: wgpu::Buffer,
    params: wgpu::Buffer,
    capacity: u32,
    pub(crate) metadata: Vec<ResidentSampleMetadata>,
}
impl ResidentAdvectionStep {
    /// Allocate and validate explicit timestep resources before recording any scientific stages.
    #[allow(clippy::too_many_arguments)]
    fn prepare(
        ctx: &GpuContext,
        original: &ParticleBuffers,
        staged: &ParticleBuffers,
        settling: &crate::simulation::timeloop::settling::TransportSettlingRoute,
        fields: &[CanonicalGpuField<'_>; 3],
        grid: &HorizontalGrid,
        signed_dt: f32,
        forward_exits: bool,
        scale: VelocityToGridScale,
        x_scaling: ForwardXDisplacementScaling,
    ) -> Result<Self, MeteorologyCompositionError> {
        let stop_route = settling.stop_route(ctx, signed_dt)?;
        let invalid = |reason| MeteorologyCompositionError::Incompatible(reason);
        if !original.belongs_to(ctx)
            || !staged.belongs_to(ctx)
            || original.capacity() != staged.capacity()
            || original.particle_count() != staged.particle_count()
        {
            return Err(invalid(
                "advection particle owners/capacity/prefix mismatch",
            ));
        }
        if !signed_dt.is_finite()
            || !scale.x_grid_per_meter.is_finite()
            || !scale.y_grid_per_meter.is_finite()
            || scale.z_grid_per_meter.to_bits() != 1.0_f32.to_bits()
        {
            return Err(invalid(
                "canonical advection requires finite scales and AGL metres with z scale one",
            ));
        }
        let regional = RegionalXGeometry::select(x_scaling, grid, signed_dt, forward_exits)?;
        let capacity = u32::try_from(original.capacity())
            .map_err(|_| invalid("advection capacity overflow"))?;
        let active = u32::try_from(original.particle_count())
            .map_err(|_| invalid("advection prefix overflow"))?;
        let boundary = SharedHeightTransportBoundary::new(ctx, fields, grid)?;
        let allocation = |words: u64, label| -> Result<wgpu::Buffer, MeteorologyCompositionError> {
            let bytes = words
                .checked_mul(4)
                .ok_or_else(|| invalid("advection size overflow"))?;
            if bytes == 0
                || bytes
                    > ctx.device.limits().max_buffer_size.min(u64::from(
                        ctx.device.limits().max_storage_buffer_binding_size,
                    ))
            {
                return Err(invalid("advection resources exceed device limits"));
            }
            Ok(ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some(label),
                size: bytes,
                usage: wgpu::BufferUsages::STORAGE
                    | wgpu::BufferUsages::COPY_SRC
                    | wgpu::BufferUsages::COPY_DST,
                mapped_at_creation: false,
            }))
        };
        let words = [
            capacity,
            active,
            u32::try_from(grid.nx).map_err(|_| invalid("grid x overflow"))?,
            u32::try_from(grid.ny).map_err(|_| invalid("grid y overflow"))?,
            signed_dt.to_bits(),
            scale.x_grid_per_meter.to_bits(),
            scale.y_grid_per_meter.to_bits(),
            boundary.levels,
            boundary.top_margin_m.to_bits(),
            u32::from(stop_route),
            u32::from(forward_exits),
            u32::from(grid.is_periodic_x()),
        ];
        let words = [&words[..], &RegionalXGeometry::control_words(regional)].concat();
        let result = Self {
            predictor_state: allocation(
                PREDICTOR_STATE_REGIONS * u64::from(capacity),
                "Petterssen resident predictor state",
            )?,
            #[cfg(test)]
            settling_provenance_sha256: settling.provenance_sha256.clone(),
            #[cfg(test)]
            settling_provenance_json: settling.provenance_json.clone(),
            boundary,
            _prepared_sources: fields[0].prepared_advection_sources(),
            #[cfg(test)]
            queries: allocation(16 * u64::from(capacity), "Petterssen final query evidence")?,
            #[cfg(test)]
            corrected_particles: allocation(
                24 * u64::from(capacity),
                "Petterssen pre-physics evidence",
            )?,
            stop_words: allocation(
                u64::from(capacity),
                "Petterssen step-private scientific stops",
            )?,
            status: allocation(
                6 * (u64::from(capacity) + 1) + 1,
                "Petterssen six-stage status",
            )?,
            values: allocation(6 * u64::from(capacity), "Petterssen six sampled components")?,
            params: ctx
                .device
                .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("Petterssen control parameters"),
                    contents: bytemuck::cast_slice(&words),
                    usage: wgpu::BufferUsages::UNIFORM,
                }),
            capacity,
            metadata: Vec::with_capacity(6),
        };
        Ok(result)
    }

    /// Encode both canonical Petterssen stages into private state without submitting.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn encode(
        ctx: &GpuContext,
        original: &ParticleBuffers,
        staged: &ParticleBuffers,
        settling: &crate::simulation::timeloop::settling::TransportSettlingRoute,
        fields: &[CanonicalGpuField<'_>; 3],
        grid: &HorizontalGrid,
        times: [MeteorologyTimeSelection; 2],
        signed_dt: f32,
        forward_exits: bool,
        scale: VelocityToGridScale,
        x_scaling: ForwardXDisplacementScaling,
        kernels: &ResidentAdvectionKernels,
        sampling: &MeteorologyCompositionKernels<'_>,
        resident: &ResidentQueryKernels<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<Self, MeteorologyCompositionError> {
        let mut result = Self::prepare(
            ctx,
            original,
            staged,
            settling,
            fields,
            grid,
            signed_dt,
            forward_exits,
            scale,
            x_scaling,
        )?;
        #[cfg(test)]
        let query_fault = TEST_QUERY_FAULT.with(std::cell::Cell::take);
        #[cfg(test)]
        let predictor_state_fault = TEST_PREDICTOR_STATE_FAULT.with(std::cell::Cell::take);
        let capacity = result.capacity;
        let active = u32::try_from(original.particle_count())
            .map_err(|_| MeteorologyCompositionError::Incompatible("advection prefix overflow"))?;
        #[cfg(all(test, feature = "era5-petterssen-replay"))]
        let fixed_winds = TEST_FIXED_WINDS.with(std::cell::Cell::take).map(|winds| {
            assert_eq!((capacity, active), (1, 1));
            assert!(winds.iter().all(|wind| wind.is_finite()));
            ctx.device
                .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("Frozen Petterssen replay winds"),
                    contents: bytemuck::cast_slice(&winds),
                    usage: wgpu::BufferUsages::COPY_SRC,
                })
        });
        // Transaction state is an explicit D2D snapshot. Scientific particles remain unchanged until commit.
        encoder.copy_buffer_to_buffer(
            &original.particle_buffer,
            0,
            &staged.particle_buffer,
            0,
            original.particle_buffer.size(),
        );
        encoder.clear_buffer(&result.status, 0, None);
        encoder.clear_buffer(&result.stop_words, 0, None);
        for (time_stage, time) in times.into_iter().enumerate() {
            for (component, field) in fields.iter().enumerate() {
                let index = time_stage * 3 + component;
                let mut batch = ResidentQueryBatch::new(ctx, grid, capacity, active)?;
                if time_stage == 0 {
                    batch.encode_particles(ctx, original, resident, encoder)?;
                } else {
                    let target = batch.encode_reset(ctx, resident, encoder)?;
                    kernels.predictor.encode(
                        ctx,
                        &[
                            &original.particle_buffer,
                            &result.values,
                            &result.status,
                            target.lanes,
                            result.boundary.target.heights(),
                            result.boundary.target.status(),
                            &result.predictor_state,
                            &result.stop_words,
                            &result.params,
                        ],
                        capacity,
                        encoder,
                    );
                }
                #[cfg(test)]
                if query_fault == Some((component, time_stage)) {
                    let fault = QueryPass::new(ctx, "validation invalid query lane",
                        "@group(0) @binding(0) var<storage,read_write> words:array<u32>; @group(0) @binding(1) var<uniform> unused:vec4<u32>; @compute @workgroup_size(1) fn main(){words[2]=0x7fc00000u;}", &[false]);
                    fault.encode(
                        ctx,
                        &[batch.write_target().lanes, &result.params],
                        1,
                        encoder,
                    );
                }
                #[cfg(test)]
                if component == 0 {
                    encoder.copy_buffer_to_buffer(
                        batch.write_target().lanes,
                        0,
                        &result.queries,
                        time_stage as u64 * u64::from(capacity) * 32,
                        u64::from(capacity) * 32,
                    );
                }
                let mut plan = field.prepare_resident(ctx, &mut batch, time)?;
                let sample = plan.encode(ctx, sampling, resident, encoder)?;
                result.metadata.push(sample.metadata.clone());
                let (wind_buffer, wind_offset) = (sample.values, 0);
                #[cfg(all(test, feature = "era5-petterssen-replay"))]
                let (wind_buffer, wind_offset) = fixed_winds
                    .as_ref()
                    .map_or((wind_buffer, wind_offset), |buffer| {
                        (buffer, index as u64 * 4)
                    });
                encoder.copy_buffer_to_buffer(
                    wind_buffer,
                    wind_offset,
                    &result.values,
                    index as u64 * u64::from(capacity) * 4,
                    u64::from(capacity) * 4,
                );
                encoder.copy_buffer_to_buffer(
                    sample.status,
                    0,
                    &result.status,
                    index as u64 * (u64::from(capacity) + 1) * 4,
                    (u64::from(capacity) + 1) * 4,
                );
            }
        }
        #[cfg(test)]
        if let Some(fault) = predictor_state_fault {
            fault.encode(
                ctx,
                original,
                &result.predictor_state,
                capacity,
                active,
                encoder,
            );
        }
        // The corrector consumes the same-lane placed predictor directly from device memory.
        kernels.corrector.encode(
            ctx,
            &[
                &original.particle_buffer,
                &result.values,
                &result.status,
                &staged.particle_buffer,
                result.boundary.target.heights(),
                result.boundary.target.status(),
                &result.predictor_state,
                &result.stop_words,
                &result.params,
            ],
            capacity,
            encoder,
        );
        #[cfg(test)]
        encoder.copy_buffer_to_buffer(
            &staged.particle_buffer,
            0,
            &result.corrected_particles,
            0,
            staged.particle_buffer.size(),
        );
        // A separate dispatch observes failures from every workgroup before downstream physics.
        kernels.guard.encode(
            ctx,
            &[
                &staged.particle_buffer,
                &result.status,
                &result.stop_words,
                &result.params,
            ],
            capacity,
            encoder,
        );
        Ok(result)
    }

    /// Publish private downstream results only after whole-step device eligibility.
    pub(crate) fn encode_commit(
        &self,
        ctx: &GpuContext,
        staged: &ParticleBuffers,
        original: &ParticleBuffers,
        kernels: &ResidentAdvectionKernels,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        kernels.commit.encode(
            ctx,
            &[
                &staged.particle_buffer,
                &self.status,
                &original.particle_buffer,
                &self.params,
            ],
            self.capacity,
            encoder,
        );
    }

    /// Final control-plane observation only; no query or value leaves the device between stages.
    pub(crate) async fn require_success(
        &self,
        ctx: &GpuContext,
    ) -> Result<(), MeteorologyCompositionError> {
        let words = super::download_buffer_typed::<u32>(
            ctx,
            &self.status,
            6 * (self.capacity as usize + 1) + 1,
            "Petterssen final status",
        )
        .await
        .map_err(|_| {
            MeteorologyCompositionError::Incompatible("Petterssen status readback failed")
        })?;
        for region in words[..words.len() - 1].chunks_exact(self.capacity as usize + 1) {
            ResidentStatus {
                fatal: region[0] != 0,
                lanes: region[1..].to_vec(),
            }
            .require_success()?;
        }
        if words.last() != Some(&0) {
            return Err(MeteorologyCompositionError::Incompatible(
                "Petterssen corrected arithmetic failed",
            ));
        }
        Ok(())
    }
}
