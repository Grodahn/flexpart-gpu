//! Memory resources of one forward run, with their size, owner and lifetime.
//!
//! This is the only place that lists them for planning. Sizes come from the owners of the
//! buffers where these expose them. `tests/cohort_plan_gpu.rs` compares the list with the memory
//! that the production driver really allocates. `docs/cohort-planning.md` explains the entries.

use super::{CohortPlanError, MeteorologyOwnership, MeteorologyResidency};
use crate::gpu::advection_resident::{ResidentTransportStatus, PREDICTOR_STATE_REGIONS};
use crate::gpu::meteorology::resident::ResidentQueryLane;
use crate::gpu::meteorology::shared_density_sample::DENSITY_SAMPLE_BYTES;
use crate::gpu::meteorology::shared_wind::cell_index_order::CellIndexOrderBytes;
use crate::gpu::pbl_sample::PBL_SAMPLE_BYTES;
use crate::gpu::release::ReleaseSampling;
use crate::gpu::release_turbulence::RELEASE_TURBULENCE_UNIFORM_BYTES;
use crate::gpu::turbulence_inputs::GATE_UNIFORM_BYTES;
use crate::particles::Particle;
use crate::simulation::timeloop::forward::LedgerBufferBytes;
use crate::simulation::timeloop::sampling_order::TransportSamplingOrder;
use serde::Serialize;
use std::mem::size_of;

/// Bytes of one device word or binary32 value.
const WORD: u64 = size_of::<u32>() as u64;
const PARTICLE_BYTES: u64 = size_of::<Particle>() as u64;
const SAMPLING_BYTES: u64 = size_of::<ReleaseSampling>() as u64;
/// Slot index in a host list.
const HOST_INDEX_BYTES: u64 = size_of::<usize>() as u64;
/// U, V and W.
const WIND_COMPONENTS: u64 = 3;
/// The components of both Petterssen stages.
const SAMPLED_WINDS: u64 = 2 * WIND_COMPONENTS;
/// Surface input of the PBL diagnosis [bytes per column], `SurfaceCellInputGpu`.
const SURFACE_INPUT_BYTES: u64 = 12 * WORD;
/// Fields of one `PblBuffers`. The driver owns two sets, also without a PBL operator.
const PBL_FIELDS: u64 = 7;
const PBL_SETS: u64 = 2;
/// Upload lanes per column and level: `[height, U, V, surface pressure]`.
const NATIVE_UV_WORDS: u64 = 4;
/// Upload lanes per column and level: `[height, W]` on the interfaces.
const NATIVE_W_WORDS: u64 = 2;
/// Upload lanes per column and level: `[temperature, humidity]`, and per level `[A, B]`.
const NATIVE_DENSITY_WORDS: u64 = 2;
/// Grids of one analysis and the selection of the PBL derivation.
const DERIVED_PBL_PLANES: u64 = PBL_FIELDS + 1;
/// Height and status of the tropopause of one analysis.
const TROPOPAUSE_PLANES: u64 = 2;
/// Upload lanes per column: stress east and north, heat flux, solar radiation.
const NATIVE_SURFACE_WORDS: u64 = 4;
/// Allowance for the uniform buffers of one step, one release and the reduction tree [bytes].
/// A warm step creates 2,016 bytes (`docs/benchmarks/transport-scratch-548-v1.md`).
const STEP_CONTROL_ALLOWANCE: u64 = 8_192;
/// Allowance for target status, qualification word, placeholders and uniforms of the wind
/// preparation [bytes].
const PREPARATION_CONTROL_ALLOWANCE: u64 = 4_096;
/// Allowance for permit, verdict and the eight uniform buffers of a turbulence step [bytes].
/// The step needs 396 bytes, with uploads, and the uniform of its gate with upload (#643), before
/// release initialization. A release uses another uniform and its upload, both covered by the same
/// turbulence-only allowance. One more word stands in for a missing tropopause.
const TURBULENCE_CONTROL_ALLOWANCE: u64 = 1_024;
const _: () = assert!(
    396 + WORD + 2 * (GATE_UNIFORM_BYTES + RELEASE_TURBULENCE_UNIFORM_BYTES)
        <= TURBULENCE_CONTROL_ALLOWANCE
);

/// Who holds a resource, which decides how often a resident batch needs it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ResourceOwner {
    /// Exists once for all resident cohorts.
    Shared,
    /// Exists once in every resident cohort, because each driver allocates its own.
    Cohort,
}

/// When a resource exists.
///
/// `Release` and `ParticleReadback` exclude each other inside one cohort: a readback first waits for
/// the submitted steps, which frees the upload memory. `Preparation` can coincide with both unless
/// the request excludes it (`MeteorologyResidency::preparation_between_steps`).
/// `docs/cohort-resource-lifetimes.md` traces every label.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ResourceLifetime {
    /// Until the driver or the bracket is dropped.
    Run,
    /// From the construction of the driver until the device has completed the next submission. That
    /// is the first weather preparation or, if a cache serves the first bracket, the first step.
    Construction,
    /// While one analysis is loaded and prepared.
    Preparation,
    /// From the encoding of a release step until the host has waited for it.
    Release,
    /// During an explicit particle output.
    ParticleReadback,
}

/// Which memory and which per-buffer caps a resource uses.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ResourcePlace {
    /// Device buffer that kernels bind completely as storage.
    DeviceStorage,
    /// Sum of small device buffers, far below every cap.
    DeviceControl,
    /// Transfer buffer visible to the host. `wgpu` does not report its heap, so it counts against
    /// both the device and the host budget.
    Staging,
    /// Host memory only.
    Host,
}

impl ResourcePlace {
    pub(super) fn counts_in(self, space: Space) -> bool {
        match space {
            Space::Gpu => self != Self::Host,
            Space::Host => matches!(self, Self::Staging | Self::Host),
        }
    }
}

/// Memory with a budget of its own.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Space {
    Gpu,
    Host,
}

/// Bytes of one buffer as a function of the cohort capacity. Every law is monotone.
#[derive(Debug, Clone, Copy)]
pub(super) enum Size {
    Fixed(u64),
    PerParticle { bytes: u64, header: u64 },
    MassPartialSums,
}

#[derive(Debug, Clone, Copy)]
pub(super) struct Resource {
    pub(super) name: &'static str,
    pub(super) owner: ResourceOwner,
    pub(super) lifetime: ResourceLifetime,
    pub(super) place: ResourcePlace,
    /// Number of equal buffers.
    pub(super) buffers: u64,
    pub(super) size: Size,
}

impl Resource {
    fn overflow(&self) -> CohortPlanError {
        CohortPlanError::SizeOverflow(self.name)
    }

    /// Bytes of one buffer, the value that the per-buffer caps apply to.
    pub(super) fn buffer_bytes(&self, capacity: u64) -> Result<u64, CohortPlanError> {
        match self.size {
            Size::Fixed(bytes) => Some(bytes),
            Size::PerParticle { bytes, header } => bytes
                .checked_mul(capacity)
                .and_then(|b| b.checked_add(header)),
            Size::MassPartialSums => u32::try_from(capacity)
                .ok()
                .map(|capacity| LedgerBufferBytes::of(capacity).partial_sums),
        }
        .ok_or_else(|| self.overflow())
    }

    /// Bytes of all equal buffers.
    pub(super) fn total_bytes(&self, capacity: u64) -> Result<u64, CohortPlanError> {
        self.buffer_bytes(capacity)?
            .checked_mul(self.buffers)
            .ok_or_else(|| self.overflow())
    }

    pub(super) fn grows_with_capacity(&self) -> bool {
        !matches!(self.size, Size::Fixed(_))
    }
}

/// Product of sizes that a caller controls.
fn product(name: &'static str, factors: &[u64]) -> Result<u64, CohortPlanError> {
    factors
        .iter()
        .try_fold(1_u64, |product, factor| product.checked_mul(*factor))
        .ok_or(CohortPlanError::SizeOverflow(name))
}

/// Every resource of a deterministic run whose meteorology has the residency `met`.
pub(super) fn resources(
    met: &MeteorologyResidency,
    order: TransportSamplingOrder,
) -> Result<Vec<Resource>, CohortPlanError> {
    let mut all = population_resources();
    if order == TransportSamplingOrder::CellIndex {
        all.extend(cell_index_resources(met.columns()?)?);
    }
    all.extend(transfer_resources());
    all.extend(surface_resources(met.columns()?)?);
    all.extend(meteorology_resources(met)?);
    Ok(all)
}

/// One buffer of every cohort.
fn cohort_resource(
    name: &'static str,
    lifetime: ResourceLifetime,
    place: ResourcePlace,
    size: Size,
) -> Resource {
    Resource {
        name,
        owner: ResourceOwner::Cohort,
        lifetime,
        place,
        buffers: 1,
        size,
    }
}

const fn per_particle(bytes: u64) -> Size {
    Size::PerParticle { bytes, header: 0 }
}

/// Device state that every cohort keeps for the whole run.
fn population_resources() -> Vec<Resource> {
    let status_header = ResidentTransportStatus::words(0) * WORD;
    let status = Size::PerParticle {
        bytes: ResidentTransportStatus::words(1) * WORD - status_header,
        header: status_header,
    };
    [
        ("particles", per_particle(PARTICLE_BYTES)),
        ("transport_status", status),
        ("retirement_records", per_particle(WORD)),
        ("mass_partial_sums", Size::MassPartialSums),
        (
            "transport_queries",
            per_particle(size_of::<ResidentQueryLane>() as u64),
        ),
        ("transport_winds", per_particle(SAMPLED_WINDS * WORD)),
        (
            "transport_predictor_state",
            per_particle(PREDICTOR_STATE_REGIONS * WORD),
        ),
        // The driver keeps the payload of the latest step for `download_last_release`. The batches
        // of two consecutive steps are disjoint, so together they never exceed the cohort.
        ("release_templates", per_particle(PARTICLE_BYTES)),
    ]
    .map(|(name, size)| {
        cohort_resource(
            name,
            ResourceLifetime::Run,
            ResourcePlace::DeviceStorage,
            size,
        )
    })
    .into()
}

/// What a run with turbulence has in addition: boundary-layer values, density pair and start wind at
/// the particles, `TurbulenceSampling` (#113 P6, #625, #757).
///
/// The first step with turbulence allocates them and the driver keeps them, so the run needs them
/// from its start. The fused kernel owns no other buffer, and the model top of #644 has none.
pub(super) fn turbulence_resources() -> [Resource; 7] {
    use ResourcePlace::{DeviceControl, DeviceStorage};

    let query = size_of::<ResidentQueryLane>() as u64;
    // One shared fatal word, then the reason of each lane.
    let status = Size::PerParticle {
        bytes: WORD,
        header: WORD,
    };
    // The same for each wind component, then the count of the finished workgroups.
    let wind_status = Size::PerParticle {
        bytes: WIND_COMPONENTS * WORD,
        header: (WIND_COMPONENTS + 1) * WORD,
    };
    let control = Size::Fixed(TURBULENCE_CONTROL_ALLOWANCE);
    [
        ("turbulence_queries", DeviceStorage, per_particle(query)),
        ("turbulence_lane_status", DeviceStorage, status),
        (
            "turbulence_pbl_samples",
            DeviceStorage,
            per_particle(PBL_SAMPLE_BYTES),
        ),
        (
            "turbulence_density_samples",
            DeviceStorage,
            per_particle(DENSITY_SAMPLE_BYTES),
        ),
        (
            "turbulence_start_winds",
            DeviceStorage,
            per_particle(WIND_COMPONENTS * WORD),
        ),
        ("turbulence_start_wind_status", DeviceStorage, wind_status),
        ("turbulence_control", DeviceControl, control),
    ]
    .map(|(name, place, size)| cohort_resource(name, ResourceLifetime::Run, place, size))
}

/// What a run with an input observer has in addition (#520). `ForwardInputObserver` owns the lanes.
///
/// It has one lane for each particle slot and each fixed height. It reads its lanes and the prepared
/// weather back one buffer after the other, so one staging buffer of each kind exists at a time.
pub(super) fn observer_resources(
    met: &MeteorologyResidency,
    heights: u32,
) -> Result<[Resource; 8], CohortPlanError> {
    use ResourcePlace::{DeviceControl, DeviceStorage, Staging};

    let query = size_of::<ResidentQueryLane>() as u64;
    let wind = WIND_COMPONENTS * WORD;
    // `header` words as in the lanes of the turbulence.
    let lanes = |bytes: u64, header: u64| Size::PerParticle {
        bytes,
        header: u64::from(heights) * bytes + header * WORD,
    };
    let field = [met.columns()?, u64::from(met.levels), WORD];
    let field = Size::Fixed(product("observer_field_readback", &field)?);
    Ok([
        ("observer_queries", DeviceStorage, lanes(query, 0)),
        ("observer_lane_status", DeviceStorage, lanes(WORD, 1)),
        (
            "observer_density_samples",
            DeviceStorage,
            lanes(DENSITY_SAMPLE_BYTES, 0),
        ),
        ("observer_winds", DeviceStorage, lanes(wind, 0)),
        (
            "observer_wind_status",
            DeviceStorage,
            lanes(wind, WIND_COMPONENTS + 1),
        ),
        (
            "observer_control",
            DeviceControl,
            Size::Fixed(TURBULENCE_CONTROL_ALLOWANCE),
        ),
        ("observer_lane_readback", Staging, lanes(query, 0)),
        ("observer_field_readback", Staging, field),
    ]
    .map(|(name, place, size)| cohort_resource(name, ResourceLifetime::Run, place, size)))
}

/// Slot numbers of the cell index order. Only a plan with this order contains them.
pub(super) const CELL_INDEX_SLOT_ORDER: &str = "cell_index_slot_order";

/// The cell index order, which each driver owns from its construction to its end (#618).
fn cell_index_resources(columns: u64) -> Result<[Resource; 3], CohortPlanError> {
    use ResourcePlace::{DeviceControl, DeviceStorage};

    let overflow = CohortPlanError::SizeOverflow(CELL_INDEX_SLOT_ORDER);
    let of = |capacity| CellIndexOrderBytes::of(capacity, columns);
    let (empty, one) = of(0).zip(of(1)).ok_or(overflow)?;
    let slot_order = Size::PerParticle {
        bytes: one.slot_order - empty.slot_order,
        header: empty.slot_order,
    };
    Ok([
        (CELL_INDEX_SLOT_ORDER, DeviceStorage, slot_order),
        (
            "cell_index_cursors",
            DeviceStorage,
            Size::Fixed(empty.cursors),
        ),
        (
            "cell_index_control",
            DeviceControl,
            Size::Fixed(empty.control),
        ),
    ]
    .map(|(name, place, size)| cohort_resource(name, ResourceLifetime::Run, place, size)))
}

/// Release input, particle output and the host copies of the population.
fn transfer_resources() -> Vec<Resource> {
    use ResourceLifetime::{Construction, ParticleReadback, Release, Run};
    use ResourcePlace::{DeviceStorage, Host, Staging};

    [
        ("release_sampling", Release, DeviceStorage, SAMPLING_BYTES),
        // `create_buffer_init` fills a staging buffer of equal size. It lives until the device has
        // completed the next submission.
        ("particles_upload", Construction, Staging, PARTICLE_BYTES),
        ("release_templates_upload", Release, Staging, PARTICLE_BYTES),
        ("release_sampling_upload", Release, Staging, SAMPLING_BYTES),
        (
            "particle_readback",
            ParticleReadback,
            Staging,
            PARTICLE_BYTES,
        ),
        // Host copy of every slot and its stack of free slots (`ParticleStore`).
        (
            "host_particle_store",
            Run,
            Host,
            PARTICLE_BYTES + HOST_INDEX_BYTES,
        ),
        // Prepared batch, its sampling geometry and the released slots of the step report.
        (
            "host_release_batch",
            Release,
            Host,
            PARTICLE_BYTES + SAMPLING_BYTES + HOST_INDEX_BYTES,
        ),
        // `download_buffer_typed` holds the raw bytes and the typed copy together.
        (
            "host_particle_readback",
            ParticleReadback,
            Host,
            2 * PARTICLE_BYTES,
        ),
    ]
    .map(|(name, lifetime, place, bytes)| {
        cohort_resource(name, lifetime, place, per_particle(bytes))
    })
    .into()
}

/// Buffers of a driver that do not grow with its population.
fn surface_resources(columns: u64) -> Result<Vec<Resource>, CohortPlanError> {
    use ResourceLifetime::{Construction, Run};
    use ResourcePlace::{DeviceControl, DeviceStorage, Staging};

    let ledger = LedgerBufferBytes::of(0);
    // The inventory, its staging copy for an observation and the stand-in for an absent release.
    let control = 2 * ledger.state + ledger.absent_input + STEP_CONTROL_ALLOWANCE;
    let surface = product("pbl_surface_input", &[columns, SURFACE_INPUT_BYTES])?;
    let field = Size::Fixed(product("pbl_fields", &[columns, WORD])?);
    let pbl = |name, lifetime, place| Resource {
        buffers: PBL_FIELDS * PBL_SETS,
        ..cohort_resource(name, lifetime, place, field)
    };
    Ok(vec![
        cohort_resource(
            "pbl_surface_input",
            Run,
            DeviceStorage,
            Size::Fixed(surface),
        ),
        pbl("pbl_fields", Run, DeviceStorage),
        pbl("pbl_fields_upload", Construction, Staging),
        cohort_resource(
            "ledger_and_step_control",
            Run,
            DeviceControl,
            Size::Fixed(control),
        ),
    ])
}

/// Volumes and column statuses of one analysis: U, V and W with two, density and gradient with one.
fn prepared_buffers(met: &MeteorologyResidency) -> [u64; 2] {
    let density = u64::from(met.air_density);
    [3 + 2 * density, 2 + density]
}

/// Device bytes of one prepared analysis: all fields on all heights and their column statuses.
pub(super) fn prepared_analysis_bytes(met: &MeteorologyResidency) -> Result<u64, CohortPlanError> {
    let [fields, statuses] = prepared_buffers(met);
    let pbl = DERIVED_PBL_PLANES * u64::from(met.pbl_surface);
    let tropopause = TROPOPAUSE_PLANES * u64::from(met.tropopause);
    let words = fields * u64::from(met.levels) + statuses + pbl + tropopause;
    product("prepared_analysis", &[met.columns()?, words, WORD])
}

fn meteorology_owner(met: &MeteorologyResidency) -> ResourceOwner {
    match met.ownership {
        MeteorologyOwnership::SharedBracket => ResourceOwner::Shared,
        MeteorologyOwnership::ReplicatedPerCohort => ResourceOwner::Cohort,
    }
}

fn meteorology_resources(met: &MeteorologyResidency) -> Result<Vec<Resource>, CohortPlanError> {
    use ResourceLifetime::{Preparation, Run};
    use ResourcePlace::{DeviceControl, DeviceStorage, Host, Staging};

    let owner = meteorology_owner(met);
    let columns = met.columns()?;
    let levels = u64::from(met.levels);
    let [resident, loading, cached] = [
        met.resident_analyses,
        met.loading_analyses,
        met.cached_analyses,
    ]
    .map(u64::from);
    let nodes = |name, words| product(name, &[columns, levels, words, WORD]);
    let entry = |name, lifetime, place, buffers, bytes| Resource {
        name,
        owner,
        lifetime,
        place,
        buffers,
        size: Size::Fixed(bytes),
    };
    let wind = nodes("prepared_winds", 1)?;
    let uv = nodes("native_uv_upload", NATIVE_UV_WORDS)?;
    let w = nodes("native_w_upload", NATIVE_W_WORDS)?;
    let status = product("wind_column_status", &[columns, WORD])?;
    let [fields, statuses] = prepared_buffers(met);
    let retained = if met.native_uploads_retained {
        resident
    } else {
        0
    };
    let mut all = vec![
        entry(
            "prepared_winds",
            Run,
            DeviceStorage,
            fields * resident,
            wind,
        ),
        entry(
            "wind_column_status",
            Run,
            DeviceStorage,
            statuses * resident,
            status,
        ),
        entry("cached_winds", Run, DeviceStorage, fields * cached, wind),
        entry(
            "cached_column_status",
            Run,
            DeviceStorage,
            statuses * cached,
            status,
        ),
        entry(
            "host_cached_analyses",
            Run,
            Host,
            cached.min(1),
            met.cached_host_bytes,
        ),
        entry("target_heights", Run, DeviceStorage, 1, levels * WORD),
        entry(
            "preparation_control",
            Run,
            DeviceControl,
            1,
            PREPARATION_CONTROL_ALLOWANCE,
        ),
        entry("native_uv_retained", Run, DeviceStorage, retained, uv),
        entry("native_w_retained", Run, DeviceStorage, retained, w),
        // The third analysis outlives its preparation. Every driver keeps U and V of its first
        // analysis until its end, next to the two of the bracket, and a cache of the complete
        // horizon has one entry more than `cached_winds` counts.
        entry("loading_winds", Run, DeviceStorage, fields * loading, wind),
        entry(
            "loading_column_status",
            Run,
            DeviceStorage,
            statuses * loading,
            status,
        ),
        entry("native_uv_upload", Preparation, DeviceStorage, loading, uv),
        entry("native_w_upload", Preparation, DeviceStorage, loading, w),
        entry("native_uv_staging", Preparation, Staging, loading, uv),
        entry("native_w_staging", Preparation, Staging, loading, w),
        entry(
            "column_status_readback",
            Preparation,
            Staging,
            statuses * loading,
            status,
        ),
        entry("host_native_uv_lanes", Preparation, Host, loading, uv),
        entry("host_native_w_lanes", Preparation, Host, loading, w),
    ];
    all.extend(requested_resources(met, [retained, loading])?);
    all.retain(|resource| resource.buffers > 0);
    Ok(all)
}

/// Resources of the fields that a run asks for in addition to the winds.
fn requested_resources(
    met: &MeteorologyResidency,
    [retained, loading]: [u64; 2],
) -> Result<Vec<Resource>, CohortPlanError> {
    let mut all = Vec::new();
    if met.air_density || met.pbl_surface || met.tropopause {
        all.extend(density_uploads(met, [retained, loading])?);
    }
    if met.pbl_surface {
        all.extend(pbl_resources(met, retained)?);
    }
    if met.tropopause {
        all.extend(tropopause_resources(met)?);
    }
    Ok(all)
}

/// Grids of the PBL derivation, and what exists only while an analysis is derived.
fn pbl_resources(
    met: &MeteorologyResidency,
    retained: u64,
) -> Result<[Resource; 10], CohortPlanError> {
    use ResourceLifetime::{Preparation, Run};
    use ResourcePlace::{DeviceStorage, Host, Staging};

    let columns = met.columns()?;
    let grid = product("derived_pbl_grids", &[columns, WORD])?;
    let surface = product(
        "native_surface_upload",
        &[columns, NATIVE_SURFACE_WORDS, WORD],
    )?;
    let planes = DERIVED_PBL_PLANES;
    let loading = u64::from(met.loading_analyses);
    let resident = u64::from(met.resident_analyses);
    let cached = u64::from(met.cached_analyses);
    Ok([
        (
            "derived_pbl_grids",
            Run,
            DeviceStorage,
            planes * resident,
            grid,
        ),
        (
            "cached_pbl_grids",
            Run,
            DeviceStorage,
            planes * cached,
            grid,
        ),
        (
            "loading_pbl_grids",
            Run,
            DeviceStorage,
            planes * loading,
            grid,
        ),
        // The kernel writes all planes into one buffer, from which they are copied.
        (
            "pbl_derivation_output",
            Preparation,
            DeviceStorage,
            planes * loading,
            grid,
        ),
        // The grids are created with zeros.
        (
            "pbl_grids_staging",
            Preparation,
            Staging,
            planes * loading,
            grid,
        ),
        (
            "pbl_selection_readback",
            Preparation,
            Staging,
            loading,
            grid,
        ),
        (
            "native_surface_retained",
            Run,
            DeviceStorage,
            retained,
            surface,
        ),
        (
            "native_surface_upload",
            Preparation,
            DeviceStorage,
            loading,
            surface,
        ),
        (
            "native_surface_staging",
            Preparation,
            Staging,
            loading,
            surface,
        ),
        (
            "host_native_surface_lanes",
            Preparation,
            Host,
            loading,
            surface,
        ),
    ]
    .map(|(name, lifetime, place, buffers, bytes)| Resource {
        name,
        owner: meteorology_owner(met),
        lifetime,
        place,
        buffers,
        size: Size::Fixed(bytes),
    }))
}

/// Height and status of the tropopause, and the readback of the status.
fn tropopause_resources(met: &MeteorologyResidency) -> Result<[Resource; 4], CohortPlanError> {
    use ResourceLifetime::{Preparation, Run};
    use ResourcePlace::{DeviceStorage, Staging};

    let field = product("tropopause_fields", &[met.columns()?, WORD])?;
    let [resident, cached, loading] = [
        met.resident_analyses,
        met.cached_analyses,
        met.loading_analyses,
    ]
    .map(u64::from);
    let planes = TROPOPAUSE_PLANES;
    Ok([
        ("tropopause_fields", Run, DeviceStorage, planes * resident),
        (
            "cached_tropopause_fields",
            Run,
            DeviceStorage,
            planes * cached,
        ),
        (
            "loading_tropopause_fields",
            Run,
            DeviceStorage,
            planes * loading,
        ),
        ("tropopause_status_readback", Preparation, Staging, loading),
    ]
    .map(|(name, lifetime, place, buffers)| Resource {
        name,
        owner: meteorology_owner(met),
        lifetime,
        place,
        buffers,
        size: Size::Fixed(field),
    }))
}

/// Temperature, humidity and coefficients of the analyses with density, PBL grids or tropopause.
fn density_uploads(
    met: &MeteorologyResidency,
    [retained, loading]: [u64; 2],
) -> Result<[Resource; 4], CohortPlanError> {
    use ResourceLifetime::{Preparation, Run};
    use ResourcePlace::{DeviceStorage, Host, Staging};

    // The coefficients are one more column.
    let levels = u64::from(met.levels);
    let factors = [met.columns()? + 1, levels, NATIVE_DENSITY_WORDS, WORD];
    let bytes = product("native_density_upload", &factors)?;
    Ok([
        ("native_density_retained", Run, DeviceStorage, retained),
        ("native_density_upload", Preparation, DeviceStorage, loading),
        ("native_density_staging", Preparation, Staging, loading),
        ("host_native_density_lanes", Preparation, Host, loading),
    ]
    .map(|(name, lifetime, place, buffers)| Resource {
        name,
        owner: meteorology_owner(met),
        lifetime,
        place,
        buffers,
        size: Size::Fixed(bytes),
    }))
}
