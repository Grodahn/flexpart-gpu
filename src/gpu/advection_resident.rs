//! Production Petterssen orchestration over the prepared #190 vector and its #471 sampler.
//! No field interpolation, submission, wait or host query materialization occurs here.

use super::meteorology::resident::{QueryPass, ResidentSampleMetadata, ResidentStatus};
use super::meteorology::shared_wind::{
    transport_query_lanes, SharedWindKernels, SharedWindQualification, SharedWindStep,
};
use super::meteorology::{
    CanonicalGpuField, MeteorologyCompositionError, MeteorologyTimeSelection,
    SharedHeightTransportBoundary,
};
use super::retirement_records::RetirementRecords;
use super::{shared_height::PreparedBuffer, GpuContext, ParticleBuffers};
use crate::gpu::error_scopes::DeviceErrorScopes;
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
/// Passes of a forward step that count their finished workgroups on the device (#530).
///
/// The order is that of the counters in `pass_completion.wgsl`, which owns the counting rule.
/// The mass audit refuses a step in which one of them did not run completely.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum CountedPass {
    ParticleQuery,
    FirstSample,
    Predictor,
    SecondSample,
    Corrector,
    Guard,
    PartialSums,
    CombinedSums,
}

impl CountedPass {
    /// Number of the counters on the device.
    const COUNT: u64 = 8;

    /// Invocations to dispatch for this pass: `count`, unless a test injects a missing part.
    /// The number that the audit expects never comes from here.
    #[cfg_attr(not(test), allow(clippy::unused_self))]
    pub(crate) fn invocations(self, count: u32) -> u32 {
        #[cfg(test)]
        if let Some((_, missing)) = TEST_MISSING_WORK.get().filter(|fault| fault.0 == self) {
            TEST_MISSING_WORK.set(None);
            return match missing {
                MissingWork::Pass => 0,
                MissingWork::Workgroup => (count.div_ceil(64) - 1) * 64,
            };
        }
        count
    }
}

/// Part of a counted pass that a test leaves out.
#[cfg(test)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum MissingWork {
    Pass,
    Workgroup,
}

/// Lane-major regions of the step-private predictor state, `capacity` words each.
///
/// 0 raw predictor height, 1–4 placed predictor X/Y split cell and fraction,
/// 5 owning lane and step (`lane ^ record_tag`), 6–8 predictor grid Y, latitude operand and X scale,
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

    /// Uniform words 12-16 shared by both Petterssen stages: mode and constants.
    fn control_words(selection: Option<Self>) -> [u32; 5] {
        selection.map_or([X_MODE_FIXED, 0, 0, 0, 0], |geometry| {
            [
                X_MODE_STAGE_LOCAL_LATITUDE,
                geometry.dxconst.to_bits(),
                geometry.dy_deg.to_bits(),
                geometry.ylat0_deg.to_bits(),
                geometry.pi180.to_bits(),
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
    // (query value, stage): 0 X fraction, 1 Y fraction, 2 height of the shared U/V/W query.
    pub(crate) static TEST_QUERY_FAULT: std::cell::Cell<Option<(usize, usize)>> = const { std::cell::Cell::new(None) };

    // The next dispatch of this pass does not run, or runs with one workgroup less.
    pub(crate) static TEST_MISSING_WORK: std::cell::Cell<Option<(CountedPass, MissingWork)>> = const { std::cell::Cell::new(None) };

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
        particles: &ParticleBuffers,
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
            &[&particles.particle_buffer, predictor_state, &params],
            1,
            encoder,
        );
    }
}

/// Replace one value of query lane 0 by NaN: 0 X fraction, 1 Y fraction, 2 height.
#[cfg(test)]
fn encode_query_fault(
    ctx: &GpuContext,
    queries: &wgpu::Buffer,
    value: usize,
    encoder: &mut wgpu::CommandEncoder,
) {
    let nan = ctx
        .device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("validation invalid query value"),
            contents: bytemuck::bytes_of(&f32::NAN.to_bits()),
            usage: wgpu::BufferUsages::COPY_SRC,
        });
    // Lane words 2, 3 and 4 hold the fractions and the height.
    encoder.copy_buffer_to_buffer(&nan, 0, queries, (2 + value as u64) * 4, 4);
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

/// Source of a Petterssen stage: completion counter, rule for the height, bindings, kernel.
macro_rules! stage_source {
    ($height:literal, $bindings:literal, $kernel:literal) => {
        concat!(
            include_str!("../shaders/pass_completion.wgsl"),
            include_str!(concat!("../shaders/", $height)),
            $bindings,
            include_str!(concat!("../shaders/", $kernel))
        )
    };
}

/// Predictor of a run without turbulence.
pub(crate) const PREDICTOR_SHADER: &str = stage_source!(
    "mean_wind_height.wgsl",
    "const PARAMS_BINDING: u32 = 8u;\n",
    "advection_predictor_query.wgsl"
);
/// Corrector of a run without turbulence.
pub(crate) const CORRECTOR_SHADER: &str = stage_source!(
    "mean_wind_height.wgsl",
    "const PARAMS_BINDING: u32 = 7u;\n",
    "advection_corrector.wgsl"
);

/// The two Petterssen stages for a run with turbulence and canonical wind (#643).
///
/// They differ from those of a deterministic run only in the height of a particle above the boundary
/// layer (`above_layer_height.wgsl`), for which they read one more buffer. The turbulence owns them,
/// so a deterministic run has neither the pipelines nor the binding.
pub(crate) struct AboveLayerStages {
    predictor: QueryPass,
    corrector: QueryPass,
}

impl AboveLayerStages {
    /// # Errors
    /// Returns every device error of the pipelines.
    pub(crate) fn new(ctx: &GpuContext) -> Result<Self, MeteorologyCompositionError> {
        with_device_errors(ctx, || Self {
            predictor: QueryPass::new(
                ctx,
                "Petterssen predictor query with turbulence above the layer",
                &stage_rule(stage_source!(
                    "above_layer_height.wgsl",
                    "const PBL_SAMPLES_BINDING: u32 = 8u;\nconst PARAMS_BINDING: u32 = 9u;\n",
                    "advection_predictor_query.wgsl"
                )),
                &[true, true, false, false, true, true, false, false, true],
            ),
            corrector: QueryPass::new(
                ctx,
                "Petterssen corrector with turbulence above the layer",
                &stage_rule(stage_source!(
                    "above_layer_height.wgsl",
                    "const PBL_SAMPLES_BINDING: u32 = 7u;\nconst PARAMS_BINDING: u32 = 8u;\n",
                    "advection_corrector.wgsl"
                )),
                &[false, true, false, true, true, false, false, true],
            ),
        })
    }
}

/// Stages and boundary-layer samples of a step with turbulence, which the transport borrows.
#[derive(Clone, Copy)]
pub(crate) struct AboveLayerTransport<'a> {
    pub(crate) stages: &'a AboveLayerStages,
    pub(crate) pbl_samples: &'a wgpu::Buffer,
    /// Diagnostic (#630): passes around the two stages for an interval with several local steps. Never
    /// present in a production build.
    #[cfg(any(test, feature = "timestep-diagnostic-630"))]
    pub(crate) local_steps: Option<super::timestep_local_steps::LocalStepTransport<'a>>,
}

#[cfg(any(test, feature = "timestep-diagnostic-630"))]
fn encode_local_steps(
    ctx: &GpuContext,
    stage: super::timestep_local_steps::LocalStage,
    above_layer: Option<AboveLayerTransport<'_>>,
    values: &wgpu::Buffer,
    encoder: &mut wgpu::CommandEncoder,
) -> Result<(), MeteorologyCompositionError> {
    let Some((above, local_steps)) =
        above_layer.and_then(|above| Some((above, above.local_steps?)))
    else {
        return Ok(());
    };
    local_steps.encode(ctx, stage, above.pbl_samples, values, encoder)
}

/// Buffers of a stage in the order of its bindings.
fn stage_buffers<'a>(
    mut storage: Vec<&'a wgpu::Buffer>,
    above_layer: Option<AboveLayerTransport<'a>>,
    params: &'a wgpu::Buffer,
) -> Vec<&'a wgpu::Buffer> {
    storage.extend(above_layer.map(|above| above.pbl_samples));
    storage.push(params);
    storage
}

// Text of `above_layer_height.wgsl` that the next stages replace, for a run with a wrong rule:
// (old, new). Two stages are built, so the test clears it.
#[cfg(test)]
thread_local! {
    pub(crate) static TEST_HEIGHT_RULE: std::cell::Cell<Option<(&'static str, &'static str)>> =
        const { std::cell::Cell::new(None) };
}

fn stage_rule(source: &'static str) -> std::borrow::Cow<'static, str> {
    #[cfg(test)]
    if let Some((from, to)) = TEST_HEIGHT_RULE.get() {
        assert_eq!(source.matches(from).count(), 1, "{from}");
        return source.replace(from, to).into();
    }
    source.into()
}

/// Wind sampler and its Petterssen consumers, all on the resident layout/pipeline helper.
pub(crate) struct ResidentAdvectionKernels {
    /// `None` on an adapter that cannot bind the vector; canonical transport then rejects,
    /// while drivers that never use canonical meteorology still open.
    sampling: Option<SharedWindKernels>,
    predictor: QueryPass,
    corrector: QueryPass,
    guard: QueryPass,
    commit: QueryPass,
}
impl ResidentAdvectionKernels {
    /// Build all transport pipelines once per driver, surfacing scoped device errors.
    pub(crate) fn new(ctx: &GpuContext) -> Result<Self, MeteorologyCompositionError> {
        with_device_errors(ctx, || Self {
            sampling: SharedWindKernels::supported(ctx).then(|| SharedWindKernels::new(ctx)),
            predictor: QueryPass::new(
                ctx,
                "Petterssen predictor query",
                PREDICTOR_SHADER,
                &[true, true, false, false, true, true, false, false],
            ),
            corrector: QueryPass::new(
                ctx,
                "Petterssen corrector",
                CORRECTOR_SHADER,
                &[false, true, false, true, true, false, false],
            ),
            guard: QueryPass::new(
                ctx,
                "Petterssen downstream eligibility",
                concat!(
                    include_str!("../shaders/pass_completion.wgsl"),
                    include_str!("../shaders/advection_step_guard.wgsl")
                ),
                &[false, false, true],
            ),
            commit: QueryPass::new(
                ctx,
                "Petterssen timestep commit",
                include_str!("../shaders/advection_step_commit.wgsl"),
                &[true, true, false],
            ),
        })
    }

    /// Let the wind sampler visit the slots in the order of their grid cells (#618).
    ///
    /// The kernels then own the order of `capacity` slots on `grid`. No result depends on it.
    /// # Errors
    /// Rejects an adapter without the bindings of the sampler, sizes beyond the device limits and
    /// every device error.
    pub(crate) fn order_by_cell(
        self,
        ctx: &GpuContext,
        capacity: usize,
        grid: [usize; 2],
    ) -> Result<Self, MeteorologyCompositionError> {
        let size = |n: usize| {
            u32::try_from(n)
                .map_err(|_| MeteorologyCompositionError::Incompatible("cell index order size"))
        };
        let (capacity, grid) = (size(capacity)?, [size(grid[0])?, size(grid[1])?]);
        let sampling = self
            .sampling
            .ok_or(MeteorologyCompositionError::Unsupported(
                "the cell index order needs the canonical transport sampler",
            ))?;
        let sampling = with_device_errors(ctx, || sampling.order_by_cell(ctx, capacity, grid))??;
        Ok(Self {
            sampling: Some(sampling),
            ..self
        })
    }
}

#[cfg(test)]
impl ResidentAdvectionKernels {
    pub(crate) fn test_sampling(&self) -> &SharedWindKernels {
        self.sampling.as_ref().expect("canonical transport sampler")
    }

    /// The two passes that store positions, to run them on declared displacements (#538).
    pub(crate) fn test_position_passes(&self) -> [&QueryPass; 2] {
        [&self.predictor, &self.corrector]
    }
}

/// Create device objects and return every device error of their creation.
fn with_device_errors<T>(
    ctx: &GpuContext,
    create: impl FnOnce() -> T,
) -> Result<T, MeteorologyCompositionError> {
    let scopes = DeviceErrorScopes::open(&ctx.device);
    let created = create();
    let errors = scopes.close();
    if errors.is_empty() {
        Ok(created)
    } else {
        Err(MeteorologyCompositionError::ResidentDevice(format!(
            "{errors:?}"
        )))
    }
}

/// Size of a resident storage buffer [bytes], within the limits of the device.
fn storage_bytes(ctx: &GpuContext, words: u64) -> Result<u64, MeteorologyCompositionError> {
    let invalid = MeteorologyCompositionError::Incompatible;
    let bytes = words
        .checked_mul(4)
        .ok_or_else(|| invalid("advection size overflow"))?;
    let limits = ctx.device.limits();
    let largest = limits
        .max_buffer_size
        .min(limits.max_storage_buffer_binding_size);
    if bytes == 0 || bytes > largest {
        return Err(invalid("advection resources exceed device limits"));
    }
    Ok(bytes)
}

/// Fatal transport status of one simulation run (#510).
///
/// Six regions of `capacity + 1` words, `stage * 3 + component`: a shared fatal word, then the
/// reason of each lane. Then the arithmetic failure of the corrector and one completion counter
/// for each [`CountedPass`].
///
/// A driver creates it once, before the first step, and keeps it until the run ends. The device
/// zeroes it once. The kernels only ever raise the seven fatal words, so a failed step refuses
/// itself and every later step of the run, whatever meteorology or step resources those use.
/// The buffer has no `COPY_DST` usage: the device rejects a clear, a copy and a host write.
///
/// The fatal words report failures only. A clean word does not show that a pass ran, and a lane
/// reason can be left over from an earlier step. The counters give that evidence. See "Failure
/// status and proof of execution" in `docs/GPU_CONTRACT.md`.
pub(crate) struct ResidentTransportStatus {
    words: wgpu::Buffer,
    /// The regions depend on it, so another capacity would read other words as fatal words.
    capacity: usize,
    owner_context: std::sync::Arc<()>,
}
impl ResidentTransportStatus {
    /// Allocate the status of a new run with `capacity` particle slots.
    /// # Errors
    /// Rejects sizes beyond the device limits and returns every device error.
    pub(crate) fn new(
        ctx: &GpuContext,
        capacity: usize,
    ) -> Result<Self, MeteorologyCompositionError> {
        let size = storage_bytes(ctx, Self::words(capacity as u64))?;
        let words = with_device_errors(ctx, || {
            ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("Petterssen run status"),
                size,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
                mapped_at_creation: false,
            })
        })?;
        Ok(Self {
            words,
            capacity,
            owner_context: std::sync::Arc::clone(&ctx.identity),
        })
    }

    /// Words of the status of `capacity` particle slots.
    pub(crate) const fn words(capacity: u64) -> u64 {
        6 * (capacity + 1) + 1 + CountedPass::COUNT
    }

    /// The device words, for the audit that decides on the step.
    pub(crate) fn buffer(&self) -> &wgpu::Buffer {
        &self.words
    }

    fn belongs_to(&self, ctx: &GpuContext, particles: &ParticleBuffers) -> bool {
        std::sync::Arc::ptr_eq(&self.owner_context, &ctx.identity)
            && self.capacity == particles.capacity()
    }
}

/// Large intermediate values of the transport, reused by every step of one owner (#548).
///
/// No value passes from one step to the next. Each buffer is written completely, for all
/// `capacity` lanes, before a pass reads it, so it needs no clear between two steps:
///
/// | Buffer | Written by | Then read by |
/// | --- | --- | --- |
/// | `queries` | particle query producer, then predictor | wind sample of the same stage |
/// | `values` | wind sample, three regions per stage | predictor, corrector |
/// | `predictor_state` | predictor, all regions | corrector |
///
/// Steps may follow each other without a host wait: the queue runs them in order, and `wgpu`
/// orders the passes on a shared buffer. If a pass does not run, the values of an earlier step
/// remain. The completion counters of [`ResidentTransportStatus`] then refuse a forward run. The
/// backward driver does not check them, so it must use new resources in every step.
///
/// The small control buffers stay new in each step. They are immutable, so no step can change the
/// parameters of another one that is still queued or shares its encoder.
pub(crate) struct ResidentTransportScratch {
    queries: wgpu::Buffer,
    values: wgpu::Buffer,
    predictor_state: wgpu::Buffer,
    capacity: usize,
    owner_context: std::sync::Arc<()>,
}
impl ResidentTransportScratch {
    /// Allocate the intermediate values for `capacity` particle slots.
    /// # Errors
    /// Rejects sizes beyond the device limits and returns every device error.
    pub(crate) fn new(
        ctx: &GpuContext,
        capacity: usize,
    ) -> Result<Self, MeteorologyCompositionError> {
        let slots = u32::try_from(capacity).map_err(|_| {
            MeteorologyCompositionError::Incompatible("advection capacity overflow")
        })?;
        let [value_bytes, state_bytes] = [
            storage_bytes(ctx, 6 * u64::from(slots))?,
            storage_bytes(ctx, PREDICTOR_STATE_REGIONS * u64::from(slots))?,
        ];
        let (queries, values, predictor_state) = with_device_errors(ctx, || {
            (
                transport_query_lanes(ctx, slots),
                transport_storage(ctx, value_bytes, "Petterssen six sampled components"),
                transport_storage(ctx, state_bytes, "Petterssen resident predictor state"),
            )
        })?;
        Ok(Self {
            queries: queries?,
            values,
            predictor_state,
            capacity,
            owner_context: std::sync::Arc::clone(&ctx.identity),
        })
    }

    fn belongs_to(&self, ctx: &GpuContext, particles: &ParticleBuffers) -> bool {
        std::sync::Arc::ptr_eq(&self.owner_context, &ctx.identity)
            && self.capacity == particles.capacity()
    }

    /// The buffers, to compare their identity or to fill them with invalid values.
    #[cfg(test)]
    pub(crate) fn test_buffers(&self) -> [&wgpu::Buffer; 3] {
        [&self.queries, &self.values, &self.predictor_state]
    }
}

fn transport_storage(ctx: &GpuContext, size: u64, label: &str) -> wgpu::Buffer {
    ctx.device.create_buffer(&wgpu::BufferDescriptor {
        label: Some(label),
        size,
        usage: wgpu::BufferUsages::STORAGE
            | wgpu::BufferUsages::COPY_SRC
            | wgpu::BufferUsages::COPY_DST,
        mapped_at_creation: false,
    })
}

/// Device-owned timestep values, retained through the deferred host checkpoint.
#[derive(Clone)]
pub(crate) struct ResidentAdvectionStep {
    // Deferred checkpoints retain the complete run target and all source uploads.
    _prepared_sources: Vec<std::sync::Arc<super::shared_height_w::PreparedSharedHeightW>>,
    /// The words of the [`ResidentTransportStatus`] of the run.
    pub(crate) status: wgpu::Buffer,
    /// The words of the [`RetirementRecords`] of the run.
    pub(crate) retirement_records: wgpu::Buffer,
    /// Step part of the records of this step.
    #[cfg(test)]
    record_tag: u32,
    /// Values of the latest step that used the scratch, not necessarily of this one.
    #[cfg(test)]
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
    /// See [`PREDICTOR_STATE_REGIONS`] for the layout, and `values` for the lifetime.
    #[cfg(test)]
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
        particles: &ParticleBuffers,
        status: &ResidentTransportStatus,
        records: &RetirementRecords,
        scratch: &ResidentTransportScratch,
        step: usize,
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
        if !particles.belongs_to(ctx) {
            return Err(invalid("advection particles of another device"));
        }
        if !status.belongs_to(ctx, particles) || !records.belongs_to(ctx, particles) {
            return Err(invalid("advection status of another run"));
        }
        if !scratch.belongs_to(ctx, particles) {
            return Err(invalid("advection scratch of another capacity or device"));
        }
        let record_tag = RetirementRecords::tag(step)
            .ok_or_else(|| invalid("advection step beyond the retirement records"))?;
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
        let capacity = u32::try_from(particles.capacity())
            .map_err(|_| invalid("advection capacity overflow"))?;
        let active = u32::try_from(particles.particle_count())
            .map_err(|_| invalid("advection prefix overflow"))?;
        let boundary = SharedHeightTransportBoundary::new(ctx, fields, grid)?;
        #[cfg(test)]
        let evidence = |words: u64, label| -> Result<wgpu::Buffer, MeteorologyCompositionError> {
            Ok(transport_storage(ctx, storage_bytes(ctx, words)?, label))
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
        let words = [
            &words[..],
            &RegionalXGeometry::control_words(regional),
            &[record_tag, 0, 0],
        ]
        .concat();
        let result = Self {
            #[cfg(test)]
            predictor_state: scratch.predictor_state.clone(),
            #[cfg(test)]
            settling_provenance_sha256: settling.provenance_sha256.clone(),
            #[cfg(test)]
            settling_provenance_json: settling.provenance_json.clone(),
            boundary,
            _prepared_sources: fields[0].prepared_advection_sources(),
            #[cfg(test)]
            queries: evidence(16 * u64::from(capacity), "Petterssen final query evidence")?,
            #[cfg(test)]
            corrected_particles: evidence(
                24 * u64::from(capacity),
                "Petterssen pre-physics evidence",
            )?,
            retirement_records: records.buffer().clone(),
            #[cfg(test)]
            record_tag,
            status: status.words.clone(),
            #[cfg(test)]
            values: scratch.values.clone(),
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

    /// Encode both canonical Petterssen stages on the one particle population, without submitting.
    ///
    /// The particles change in place, so a failed step cannot be undone. The device then ends all
    /// trajectories, and the run status refuses every later step of the run (#511). A caller that
    /// needs the state before a failed step must keep its own copy, as the backward driver does.
    ///
    /// `above_layer` is present exactly in a step with turbulence. Its samples must be those of this
    /// step, recorded before in the same encoder.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn encode(
        ctx: &GpuContext,
        particles: &ParticleBuffers,
        status: &ResidentTransportStatus,
        records: &RetirementRecords,
        scratch: &ResidentTransportScratch,
        step: usize,
        settling: &crate::simulation::timeloop::settling::TransportSettlingRoute,
        fields: &[CanonicalGpuField<'_>; 3],
        qualification: &SharedWindQualification,
        grid: &HorizontalGrid,
        times: [MeteorologyTimeSelection; 2],
        signed_dt: f32,
        forward_exits: bool,
        scale: VelocityToGridScale,
        x_scaling: ForwardXDisplacementScaling,
        kernels: &ResidentAdvectionKernels,
        above_layer: Option<AboveLayerTransport<'_>>,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<Self, MeteorologyCompositionError> {
        let [predictor, corrector] = above_layer.map_or(
            [&kernels.predictor, &kernels.corrector],
            |AboveLayerTransport { stages, .. }| [&stages.predictor, &stages.corrector],
        );
        let sampler = kernels
            .sampling
            .as_ref()
            .ok_or(MeteorologyCompositionError::Unsupported(
                "canonical transport needs 11 storage buffers per shader stage",
            ))?;
        let mut result = Self::prepare(
            ctx,
            particles,
            status,
            records,
            scratch,
            step,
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
        let active = u32::try_from(particles.particle_count())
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
        let target = result.boundary.target.clone();
        let [heights, target_status] = target.resident().map(PreparedBuffer::read_only);
        let ResidentTransportScratch {
            queries,
            values,
            predictor_state,
            ..
        } = scratch;
        let sampling = SharedWindStep::new([capacity, active], queries, &result.status, values);
        sampler.encode_qualification(ctx, qualification, encoder);
        for (stage, time) in (0_u32..).zip(times) {
            if stage == 0 {
                sampler.encode_particle_queries(ctx, particles, &sampling, encoder);
            } else {
                #[cfg(any(test, feature = "timestep-diagnostic-630"))]
                encode_local_steps(
                    ctx,
                    super::timestep_local_steps::LocalStage::Predict,
                    above_layer,
                    values,
                    encoder,
                )?;
                let storage = vec![
                    &particles.particle_buffer,
                    values,
                    &result.status,
                    queries,
                    heights,
                    target_status,
                    predictor_state,
                    &result.retirement_records,
                ];
                predictor.encode(
                    ctx,
                    &stage_buffers(storage, above_layer, &result.params),
                    CountedPass::Predictor.invocations(capacity),
                    encoder,
                );
            }
            #[cfg(test)]
            if let Some((value, _)) = query_fault.filter(|fault| fault.1 == stage as usize) {
                encode_query_fault(ctx, queries, value, encoder);
            }
            #[cfg(test)]
            encoder.copy_buffer_to_buffer(
                queries,
                0,
                &result.queries,
                u64::from(stage) * queries.size(),
                queries.size(),
            );
            let metadata = sampler.encode_sample(
                ctx,
                fields,
                qualification,
                time,
                stage,
                &sampling,
                encoder,
            )?;
            result.metadata.extend(metadata);
            #[cfg(all(test, feature = "era5-petterssen-replay"))]
            if let Some(winds) = &fixed_winds {
                let offset = u64::from(stage) * 12;
                encoder.copy_buffer_to_buffer(winds, offset, values, offset, 12);
            }
        }
        #[cfg(test)]
        if let Some(fault) = predictor_state_fault {
            fault.encode(ctx, particles, predictor_state, capacity, active, encoder);
        }
        #[cfg(any(test, feature = "timestep-diagnostic-630"))]
        encode_local_steps(
            ctx,
            super::timestep_local_steps::LocalStage::Correct,
            above_layer,
            values,
            encoder,
        )?;
        // The corrector consumes the same-lane placed predictor directly from device memory.
        let storage = vec![
            &particles.particle_buffer,
            values,
            &result.status,
            heights,
            target_status,
            predictor_state,
            &result.retirement_records,
        ];
        corrector.encode(
            ctx,
            &stage_buffers(storage, above_layer, &result.params),
            CountedPass::Corrector.invocations(capacity),
            encoder,
        );
        #[cfg(test)]
        encoder.copy_buffer_to_buffer(
            &particles.particle_buffer,
            0,
            &result.corrected_particles,
            0,
            particles.particle_buffer.size(),
        );
        // A separate dispatch observes failures from every workgroup before downstream physics.
        kernels.guard.encode(
            ctx,
            &[
                &particles.particle_buffer,
                &result.status,
                &result.retirement_records,
                &result.params,
            ],
            CountedPass::Guard.invocations(capacity),
            encoder,
        );
        Ok(result)
    }

    /// The stop bits that this step wrote, from the downloaded retirement records.
    #[cfg(test)]
    pub(crate) fn stops_of_step(&self, records: &[u32]) -> Vec<u32> {
        let reason = RetirementRecords::REASON;
        records
            .iter()
            .map(|word| {
                if word & !reason == self.record_tag {
                    word & reason
                } else {
                    0
                }
            })
            .collect()
    }

    /// Heights of the run \[m AGL\], their status and the control words of this step.
    ///
    /// The turbulence applies the same model top to its displacement (#644) and binds the same
    /// buffers, so margin, stop route and record tag exist once.
    pub(crate) fn top_boundary(&self) -> [&wgpu::Buffer; 3] {
        let [heights, status] = self
            .boundary
            .target
            .resident()
            .map(PreparedBuffer::read_only);
        [heights, status, &self.params]
    }

    /// Publish the private copy of a backward step only after whole-step device eligibility.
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
        .await?;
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
