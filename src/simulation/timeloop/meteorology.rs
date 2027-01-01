//! Explicit legacy and validated canonical meteorology preparation handoffs.

use crate::gpu::meteorology::pbl_surface::{
    preparation::PreparedPblSurface, CanonicalPblSurface, ValidatedPblSurface, PBL_SURFACE_FIELDS,
};
use crate::gpu::meteorology::shared_wind::SharedWindQualification;
use crate::gpu::meteorology::{
    validate_runtime_binding, CanonicalGpuField, MeteorologyCompositionError,
    MeteorologyTimeSelection,
};
use crate::gpu::{
    encode_pbl_diagnostics_gpu_with_kernel, pbl::PblDiagnosis, vertical_geometry_identity,
    GpuContext, SurfaceFieldBuffer,
};
use crate::gpu::{
    shared_height::{PreparedBuffer, PreparedSharedHeightUv},
    shared_height_density::{PreparedSharedHeightDensity, SharedHeightDensityIdentity},
    shared_height_w::PreparedSharedHeightW,
    tropopause::{PreparedTropopause, TROPOPAUSE_ALGORITHM_ID},
};
use crate::meteorology::{
    temporal::{RequestedSampleTime, ValidatedTemporalSeries},
    vertical::{
        NormalizedVerticalMotionProvenance, VerticalRuntimeView, VerticalTransformProvenance,
    },
    FieldId, HorizontalGrid, HorizontalStaggering, Requirements, Snapshot, SnapshotRef,
    SnapshotSource, VerticalStaggering,
};
use crate::simulation::timeloop::error::TimeLoopError;
use crate::wind::{SurfaceFields, WindField3D};
use serde::Serialize;
use std::sync::Arc;

/// Exact scalar components consumed by production resident Petterssen advection.
pub const CANONICAL_WIND_FIELDS: [FieldId; 3] =
    [FieldId::WindU, FieldId::WindV, FieldId::VerticalVelocity];

/// Per-step meteorological bracket used for temporal interpolation (IO-04).
pub struct MetTimeBracket<'a> {
    /// Complete #190 prepared U/V/W owners; required by production advection.
    pub canonical: Option<&'a CanonicalMeteorologyResources<'a>>,
    /// 3-D met field at lower timestamp bound.
    pub wind_t0: &'a WindField3D,
    /// 3-D met field at upper timestamp bound.
    pub wind_t1: &'a WindField3D,
    /// 2-D surface field at lower timestamp bound. The drivers read neither surface field if
    /// `canonical` carries the surface input of the PBL diagnosis (#113).
    pub surface_t0: &'a SurfaceFields,
    /// 2-D surface field at upper timestamp bound.
    pub surface_t1: &'a SurfaceFields,
    /// Lower timestamp bound [s since epoch].
    pub time_t0_seconds: i64,
    /// Upper timestamp bound [s since epoch].
    pub time_t1_seconds: i64,
}

/// Inputs for the existing forward timestep. Both modes can take canonical owners directly. With
/// turbulence the owners must have the PBL grids of their analyses (#113 P7).
#[derive(Clone, Copy)]
pub enum ForwardStepMeteorology<'a> {
    /// Standard input with surface fields, and canonical wind for production.
    WithSurface(&'a MetTimeBracket<'a>),
    /// Canonical weather alone. No host field exists in this input.
    CanonicalOnly(&'a CanonicalMeteorologyResources<'a>),
}

impl<'a> From<&'a MetTimeBracket<'a>> for ForwardStepMeteorology<'a> {
    fn from(bracket: &'a MetTimeBracket<'a>) -> Self {
        Self::WithSurface(bracket)
    }
}

impl<'a> From<&'a CanonicalMeteorologyResources<'a>> for ForwardStepMeteorology<'a> {
    fn from(resources: &'a CanonicalMeteorologyResources<'a>) -> Self {
        Self::CanonicalOnly(resources)
    }
}

/// Immutable source identity shared by all three canonical field owners.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct CanonicalMeteorologyIdentity {
    /// Exact U/V/W field identities, in owner order.
    pub field_ids: [FieldId; 3],
    /// Complete canonical source hashes in ascending validity-time order.
    pub source_snapshot_sha256: [String; 2],
    /// Source validity times, including the canonical calendar.
    pub source_times: [RequestedSampleTime; 2],
    /// Exact #30 runtime identities in the same source order.
    pub geometry_identity: [String; 2],
    /// Complete geometry lineage; no consumer needs to infer height semantics.
    pub geometry_provenance: [VerticalTransformProvenance; 2],
    /// Native-to-geometric W lineage, including native input hashes.
    pub motion_provenance: [NormalizedVerticalMotionProvenance; 2],
    /// Thermodynamic lineage of the density pair; absent unless the run asked for it (#625).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub density: Option<[SharedHeightDensityIdentity; 2]>,
    /// Surface fields of the PBL diagnosis from the same sources; absent unless the run asked for
    /// them (#113).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pbl_surface: Option<[FieldId; PBL_SURFACE_FIELDS.len()]>,
    /// Derivation of the tropopause height from the same sources; absent unless the run asked for it
    /// (#643).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tropopause: Option<&'static str>,
}

/// Caller-owned, canonical-valid source pair and its exact derived #30 geometry.
///
/// Construction validates all three components before any device allocation or
/// physics submission. The borrows prevent source mutation during resource use, so the
/// identity of each source stays valid for the life of the bracket (#473). For the same
/// reason a step resolves its times without reading the source values again (#475).
/// Legacy wind fields are never accepted or converted at this boundary.
/// A fixed pair makes missing runtime slots or insufficient member counts
/// unrepresentable; duplicate/reversed validity times still fail explicitly.
///
/// ```compile_fail,E0502
/// # use flexpart_gpu::{meteorology::{vertical::VerticalRuntimeView, Snapshot}, simulation::CanonicalMeteorologyBracket};
/// # fn change(mut snapshots: [Snapshot; 2], runtimes: [VerticalRuntimeView<'_>; 2]) {
/// let bracket = CanonicalMeteorologyBracket::new([&snapshots[0], &snapshots[1]], runtimes);
/// snapshots[1].fields[0].values[0] = f32::NAN;
/// # drop(bracket);
/// # }
/// ```
#[derive(Clone)]
pub struct CanonicalMeteorologyBracket<'source> {
    sources: [SnapshotRef<'source>; 2],
    runtimes: [VerticalRuntimeView<'source>; 2],
    identity: CanonicalMeteorologyIdentity,
    /// One series per checked component of `sources`, in U/V/W order.
    time_series: Vec<ValidatedTemporalSeries>,
    prepared_vector: Option<PreparedCanonicalVector>,
    pbl_surface: Option<ValidatedPblSurface>,
}

#[derive(Clone)]
struct PreparedCanonicalVector {
    uv: [Arc<PreparedSharedHeightUv>; 2],
    w: [Arc<PreparedSharedHeightW>; 2],
    density: Option<[Arc<PreparedSharedHeightDensity>; 2]>,
    tropopause: Option<[Arc<PreparedTropopause>; 2]>,
}

impl PreparedCanonicalVector {
    /// Whether both hold the same owners, not only equal content.
    fn same_owners(&self, other: &Self) -> bool {
        fn same<T>(a: &[Arc<T>; 2], b: &[Arc<T>; 2]) -> bool {
            a.iter().zip(b).all(|(a, b)| Arc::ptr_eq(a, b))
        }
        fn same_optional<T>(a: Option<&[Arc<T>; 2]>, b: Option<&[Arc<T>; 2]>) -> bool {
            match (a, b) {
                (Some(own), Some(other)) => same(own, other),
                (None, None) => true,
                _ => false,
            }
        }
        same(&self.uv, &other.uv)
            && same(&self.w, &other.w)
            && same_optional(self.density.as_ref(), other.density.as_ref())
            && same_optional(self.tropopause.as_ref(), other.tropopause.as_ref())
    }
}

/// Check the values and times of all components once, at the construction of a bracket.
fn validated_series(
    fields: &[FieldId],
    snapshots: &[&Snapshot],
) -> Result<Vec<ValidatedTemporalSeries>, MeteorologyCompositionError> {
    Ok(fields
        .iter()
        .map(|id| ValidatedTemporalSeries::validate(*id, snapshots))
        .collect::<Result<_, _>>()?)
}

impl<'source> CanonicalMeteorologyBracket<'source> {
    /// Lend the complete #190 vector to both real production drivers.
    /// The caller encodes #184/#188 preparation before the timestep in queue order;
    /// The first timestep checks all preparation statuses and values on device, and every
    /// timestep of the bracket reads that verdict (#476). Owners retain
    /// the original run target and native uploads through their final consumer.
    /// An [`IdentifiedSnapshot`](crate::meteorology::IdentifiedSnapshot) lends the identity
    /// that it carries. A plain snapshot is hashed here once, and not again at adoption.
    /// # Errors
    /// Rejects invalid source chronology, geometry or missing normalized motion.
    /// Exact prepared resource identities are checked by #190 at driver adoption.
    pub fn from_shared_height_vector<S: SnapshotSource<'source>>(
        snapshots: [S; 2],
        runtimes: [VerticalRuntimeView<'source>; 2],
        uv: [Arc<PreparedSharedHeightUv>; 2],
        w: [Arc<PreparedSharedHeightW>; 2],
    ) -> Result<Self, MeteorologyCompositionError> {
        let sources = [snapshots[0].bind()?, snapshots[1].bind()?];
        let snapshots = sources.each_ref().map(SnapshotRef::snapshot);
        let mut times = Vec::new();
        let mut motions = Vec::new();
        for (source, runtime) in sources.iter().zip(runtimes) {
            source.require_valid(&Requirements {
                required_fields: [FieldId::WindU, FieldId::WindV].into_iter().collect(),
            })?;
            let field = source
                .snapshot()
                .fields
                .iter()
                .find(|f| f.id == FieldId::WindU)
                .ok_or(MeteorologyCompositionError::Missing("canonical U"))?;
            times.push(RequestedSampleTime::new(
                field.time.calendar,
                field.time.valid_time_epoch_seconds,
            ));
            motions.push(
                runtime
                    .vertical_velocity()
                    .ok_or(MeteorologyCompositionError::Missing(
                        "#30 normalized interface motion",
                    ))?
                    .provenance()
                    .clone(),
            );
        }
        // W has no snapshot field here. Its motion was checked by #30 and its times are those of U/V.
        let time_series = validated_series(&CANONICAL_WIND_FIELDS[..2], &snapshots)?;
        Ok(Self {
            runtimes,
            time_series,
            identity: CanonicalMeteorologyIdentity {
                field_ids: CANONICAL_WIND_FIELDS,
                source_snapshot_sha256: sources.each_ref().map(|s| s.sha256().to_string()),
                source_times: [times[0], times[1]],
                geometry_identity: runtimes.map(vertical_geometry_identity),
                geometry_provenance: runtimes.map(|r| r.provenance().clone()),
                motion_provenance: [motions[0].clone(), motions[1].clone()],
                density: None,
                pbl_surface: None,
                tropopause: None,
            },
            prepared_vector: Some(PreparedCanonicalVector {
                uv,
                w,
                density: None,
                tropopause: None,
            }),
            pbl_surface: None,
            sources,
        })
    }

    /// Add air density and its vertical gradient of the same two analyses (#625).
    ///
    /// Only physics that reads them asks for them. A bracket without them needs no further
    /// preparation, memory or meteorology, and its identity does not change.
    /// # Errors
    /// Rejects a bracket without prepared winds and members that were not derived from exactly its
    /// U/V owners, which fix snapshot, geometry, time, run target and device.
    pub fn with_air_density(
        mut self,
        density: [Arc<PreparedSharedHeightDensity>; 2],
    ) -> Result<Self, MeteorologyCompositionError> {
        let vector = self
            .prepared_vector
            .as_mut()
            .ok_or(MeteorologyCompositionError::Missing(
                "prepared winds for the air density",
            ))?;
        if !density.iter().zip(&vector.uv).all(|(d, uv)| d.uses(uv)) {
            return Err(MeteorologyCompositionError::Incompatible(
                "air density belongs to another prepared U/V member",
            ));
        }
        self.identity.density = Some(density.each_ref().map(|d| d.source_identity().clone()));
        vector.density = Some(density);
        Ok(self)
    }

    /// [`Self::with_tropopause`] with declared heights and status of both analyses, for a test.
    #[cfg(test)]
    pub(crate) fn with_test_tropopause(
        self,
        context: &GpuContext,
        columns: [(&[f32], &[u32]); 2],
    ) -> Self {
        let vector = self.prepared_vector.as_ref().expect("prepared winds");
        let density = vector.density.as_ref().expect("air density");
        let prescribed = [0, 1].map(|i| {
            let (heights, status) = columns[i];
            let source = density[i].test_source();
            Arc::new(PreparedTropopause::test_prescribed(
                context, source, heights, status,
            ))
        });
        self.with_tropopause(prescribed)
            .expect("declared tropopause")
    }

    /// Take the PBL grids that were derived from the same two analyses (#113, #667).
    ///
    /// Only a run with turbulence asks for them. The drivers then read no host surface field. A
    /// bracket without them needs no further meteorology or memory, and its identity does not change.
    /// # Errors
    /// Rejects a bracket without prepared winds, grids that were not derived from exactly its U/V
    /// owners, and grids whose device status nobody has read.
    pub fn with_pbl_surface(
        mut self,
        prepared: [Arc<PreparedPblSurface>; 2],
    ) -> Result<Self, MeteorologyCompositionError> {
        let vector = self
            .prepared_vector
            .as_ref()
            .ok_or(MeteorologyCompositionError::Missing(
                "prepared winds for the PBL grids",
            ))?;
        self.pbl_surface = Some(ValidatedPblSurface::new(
            &self.sources,
            &vector.uv,
            prepared,
        )?);
        self.identity.pbl_surface = Some(PBL_SURFACE_FIELDS);
        Ok(self)
    }

    /// Add the tropopause height of the same two analyses (#643).
    ///
    /// Only the turbulence above the mixing height reads it. Without it the device refuses the first
    /// particle that starts a step there. A column without a tropopause is admitted: the device checks
    /// the status of each column that a particle reads.
    /// # Errors
    /// Rejects a bracket without prepared winds, fields that were not derived from exactly its U/V
    /// owners, and fields whose device status nobody has read.
    pub fn with_tropopause(
        mut self,
        tropopause: [Arc<PreparedTropopause>; 2],
    ) -> Result<Self, MeteorologyCompositionError> {
        let vector = self
            .prepared_vector
            .as_mut()
            .ok_or(MeteorologyCompositionError::Missing(
                "prepared winds for the tropopause",
            ))?;
        if !tropopause.iter().zip(&vector.uv).all(|(t, uv)| t.uses(uv)) {
            return Err(MeteorologyCompositionError::Incompatible(
                "tropopause belongs to another prepared U/V member",
            ));
        }
        if !tropopause.iter().all(|t| t.is_confirmed()) {
            return Err(MeteorologyCompositionError::IncompletePreparation(
                "tropopause height",
            ));
        }
        vector.tropopause = Some(tropopause);
        self.identity.tropopause = Some(TROPOPAUSE_ALGORITHM_ID);
        Ok(self)
    }

    /// Validate the retained #173 native handoff for diagnostic query consumers.
    /// Production timesteps reject this representation; use `from_shared_height_vector`.
    ///
    /// # Errors
    /// Reuses #29/#30/#76/#89 errors for invalid sources, chronology or geometry.
    /// This diagnostic compatibility handoff supports normalized center W only.
    pub fn new(
        snapshots: [&'source Snapshot; 2],
        runtimes: [VerticalRuntimeView<'source>; 2],
    ) -> Result<Self, MeteorologyCompositionError> {
        for snapshot in snapshots {
            snapshot.validate(&Requirements::advection())?;
            for field in snapshot
                .fields
                .iter()
                .filter(|f| CANONICAL_WIND_FIELDS.contains(&f.id))
            {
                if field.horizontal_staggering != HorizontalStaggering::CellCenter
                    || field.vertical_staggering != VerticalStaggering::LevelCenter
                {
                    return Err(MeteorologyCompositionError::Unsupported(
                        "canonical driver v1 requires cell-center U/V and normalized model-center W; interface-W is unsupported",
                    ));
                }
            }
        }
        if snapshots[0].horizontal_grid != snapshots[1].horizontal_grid
            || snapshots[0].vertical_coordinate != snapshots[1].vertical_coordinate
        {
            return Err(MeteorologyCompositionError::Incompatible(
                "canonical bracket grid or vertical coordinate changes",
            ));
        }
        let sources = [snapshots[0].bind()?, snapshots[1].bind()?];
        let mut times = Vec::with_capacity(2);
        let mut motions = Vec::with_capacity(2);
        for ((snapshot, runtime), source) in snapshots.iter().zip(runtimes).zip(&sources) {
            for id in CANONICAL_WIND_FIELDS {
                let field = snapshot.fields.iter().find(|f| f.id == id).ok_or(
                    MeteorologyCompositionError::Missing("canonical wind component"),
                )?;
                validate_runtime_binding(snapshot, field, runtime, source.sha256())?;
                if id == FieldId::WindU {
                    times.push(RequestedSampleTime::new(
                        field.time.calendar,
                        field.time.valid_time_epoch_seconds,
                    ));
                }
            }
            if runtime.dimensions().2 < 2 {
                return Err(MeteorologyCompositionError::Unsupported(
                    "#171 resident model fields require at least two levels",
                ));
            }
            let motion =
                runtime
                    .vertical_velocity()
                    .ok_or(MeteorologyCompositionError::Missing(
                        "normalized #30 center-W",
                    ))?;
            if motion.provenance().source_id.is_empty() {
                return Err(MeteorologyCompositionError::Missing(
                    "#30 native motion source identity",
                ));
            }
            motions.push(motion.provenance().clone());
        }
        let time_series = validated_series(&CANONICAL_WIND_FIELDS, &snapshots)?;
        Ok(Self {
            runtimes,
            time_series,
            prepared_vector: None,
            pbl_surface: None,
            identity: CanonicalMeteorologyIdentity {
                field_ids: CANONICAL_WIND_FIELDS,
                source_snapshot_sha256: sources.each_ref().map(|s| s.sha256().to_string()),
                source_times: [times[0], times[1]],
                geometry_identity: runtimes.map(vertical_geometry_identity),
                geometry_provenance: runtimes.map(|r| r.provenance().clone()),
                motion_provenance: [motions[0].clone(), motions[1].clone()],
                density: None,
                pbl_surface: None,
                tropopause: None,
            },
            sources,
        })
    }

    fn snapshots(&self) -> [&'source Snapshot; 2] {
        self.sources.each_ref().map(SnapshotRef::snapshot)
    }

    /// Borrow the validated source/grid/geometry identity for downstream auditing.
    #[must_use]
    pub fn identity(&self) -> &CanonicalMeteorologyIdentity {
        &self.identity
    }

    /// Borrow the canonical horizontal grid without reconstructing it from legacy wind.
    #[must_use]
    pub fn horizontal_grid(&self) -> &HorizontalGrid {
        &self.sources[0].snapshot().horizontal_grid
    }

    /// Resolve current and signed predicted-step coverage using the existing #89 policy.
    ///
    /// This resolves control metadata only, without querying particle positions.
    /// # Errors
    /// Rejects time overflow and either request outside the supplied source pair.
    pub fn resolve_step_times(
        &self,
        current_epoch_seconds: i64,
        signed_timestep_seconds: i64,
    ) -> Result<CanonicalMeteorologyStepTimes, MeteorologyCompositionError> {
        let predicted = current_epoch_seconds
            .checked_add(signed_timestep_seconds)
            .ok_or(MeteorologyCompositionError::Incompatible(
                "predicted canonical time overflows",
            ))?;
        let calendar = self.identity.source_times[0].calendar;
        let current = RequestedSampleTime::new(calendar, current_epoch_seconds);
        let predicted = RequestedSampleTime::new(calendar, predicted);
        for series in &self.time_series {
            series.resolve(current)?;
            series.resolve(predicted)?;
        }
        Ok(CanonicalMeteorologyStepTimes {
            current: MeteorologyTimeSelection::Instantaneous(current),
            predicted: MeteorologyTimeSelection::Instantaneous(predicted),
        })
    }
}

/// Distinct #89 selections for the current and predicted signed-step time.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct CanonicalMeteorologyStepTimes {
    /// Current source-time selection for all U/V/W components.
    pub current: MeteorologyTimeSelection,
    /// Predicted selection; forward adds dt and backward subtracts dt.
    pub predicted: MeteorologyTimeSelection,
}

/// Source-lifetime canonical owners; production requires the complete prepared vector.
///
/// The caller retains this owner through the last submitted consumer. The existing
/// context token prevents device mixing while runtime/source borrows prevent
/// geometry mutation. No driver/context self-reference or second field layout exists.
pub struct CanonicalMeteorologyResources<'source> {
    bracket: CanonicalMeteorologyBracket<'source>,
    fields: [CanonicalGpuField<'source>; 3],
    density: Option<[CanonicalGpuField<'source>; 2]>,
    pbl_surface: Option<CanonicalPblSurface>,
    /// Device verdict of the prepared vector; the native diagnostic pair has none (#476).
    qualification: Option<SharedWindQualification>,
}

impl<'source> CanonicalMeteorologyResources<'source> {
    /// Reject unsupported production sources before releases or scientific encoding.
    pub(crate) fn validate_production(
        &self,
        context: &GpuContext,
    ) -> Result<(), MeteorologyCompositionError> {
        if !self.fields.iter().all(|field| field.belongs_to(context)) {
            return Err(MeteorologyCompositionError::Incompatible(
                "production vector device context",
            ));
        }
        crate::gpu::meteorology::SharedHeightTransportBoundary::new(
            context,
            &self.fields,
            self.bracket.horizontal_grid(),
        )?;
        Ok(())
    }
    /// Verdict of this bracket on its prepared vector, which every transport step must read.
    pub(crate) fn wind_qualification(
        &self,
    ) -> Result<&SharedWindQualification, MeteorologyCompositionError> {
        self.qualification
            .as_ref()
            .ok_or(MeteorologyCompositionError::Missing(
                "qualification of the prepared wind vector",
            ))
    }

    /// Tell the bracket that a transport step was submitted, with the scan if one was due.
    pub(crate) fn transport_submitted(&self) {
        if let Some(qualification) = &self.qualification {
            qualification.mark_submitted();
        }
    }

    /// Borrow all field owners in the exact U/V/W order declared by the identity.
    #[must_use]
    pub fn fields(&self) -> &[CanonicalGpuField<'source>; 3] {
        &self.fields
    }

    /// Air density and its vertical gradient, in this order (#625).
    /// # Errors
    /// The bracket was built without them. A consumer must stop and not substitute a value.
    pub fn density_fields(
        &self,
    ) -> Result<&[CanonicalGpuField<'source>; 2], MeteorologyCompositionError> {
        self.density
            .as_ref()
            .ok_or(MeteorologyCompositionError::Missing(
                "prepared air density and its gradient",
            ))
    }

    /// Height and column status of the tropopause at the analysis that a step above the boundary layer
    /// reads, if the bracket was built with it (#643).
    ///
    /// FLEXPART 11.2 takes the field `memind(1)` (`interpol_mod.f90:1150`): the analysis at or before the
    /// step in the direction of time (getfields_mod.f90:155-187). That is the earlier one of the bracket
    /// forward and the later one backward. It is no interpolation and not the nearer one.
    pub(crate) fn tropopause(&self, is_backward: bool) -> Option<[&wgpu::Buffer; 2]> {
        let vector = self.bracket.prepared_vector.as_ref()?;
        let analysis = &vector.tropopause.as_ref()?[usize::from(is_backward)];
        Some(analysis.resident().map(PreparedBuffer::read_only))
    }

    /// Canonical input of the PBL diagnosis, if the bracket was built with it (#113).
    #[must_use]
    pub fn pbl_surface(&self) -> Option<&CanonicalPblSurface> {
        self.pbl_surface.as_ref()
    }

    /// Whether the diagnosis of this step takes the canonical input instead of host fields.
    /// # Errors
    /// The diagnostic host replacement of the PBL kernel cannot read canonical device fields.
    pub(crate) fn drives_pbl(
        &self,
        use_gpu_pbl: bool,
    ) -> Result<bool, MeteorologyCompositionError> {
        if self.pbl_surface.is_some() && !use_gpu_pbl {
            return Err(MeteorologyCompositionError::Unsupported(
                "FLEXPART_GPU_PBL_CPU cannot replace the PBL diagnosis of canonical surface fields",
            ));
        }
        Ok(self.pbl_surface.is_some())
    }

    /// Borrow source/time/geometry metadata and resolve subsequent step selections.
    #[must_use]
    pub fn bracket(&self) -> &CanonicalMeteorologyBracket<'source> {
        &self.bracket
    }
}

/// Record the PBL diagnosis of one step.
///
/// A bracket with canonical surface fields derives the grids at both analyses and interpolates them
/// to the current time, as FLEXPART 11.2 does. Otherwise the input is `host`, which the driver has
/// blended and filled before.
/// # Errors
/// Rejects canonical surface fields without a resolved step time, and errors of their stages.
pub(super) fn encode_pbl_diagnosis(
    context: &GpuContext,
    canonical: Option<&CanonicalMeteorologyResources<'_>>,
    times: Option<CanonicalMeteorologyStepTimes>,
    host: &SurfaceFieldBuffer,
    diagnosis: PblDiagnosis<'_>,
    encoder: &mut wgpu::CommandEncoder,
) -> Result<(), TimeLoopError> {
    let Some(surface) = canonical.and_then(CanonicalMeteorologyResources::pbl_surface) else {
        encode_pbl_diagnostics_gpu_with_kernel(
            context,
            host,
            diagnosis.output,
            diagnosis.options,
            diagnosis.kernel,
            encoder,
        )?;
        return Ok(());
    };
    let times = times.ok_or(MeteorologyCompositionError::Missing(
        "step time of the canonical PBL surface",
    ))?;
    Ok(surface.encode(context, times.current, diagnosis, encoder)?)
}

/// One caller-held bracket slot, reused by either actual driver preparation boundary.
///
/// A transition replaces the slot only after all three uploads succeed. Outstanding
/// prepared owners retain earlier resources through their last in-flight consumer.
/// This is a wind-bracket owner, not a generic GPU cache or runtime.
#[derive(Default)]
pub struct CanonicalMeteorologySlot<'source> {
    resources: Option<Arc<CanonicalMeteorologyResources<'source>>>,
}

/// Scoped driver preparation result; it performs no advection or GPU submission.
pub struct PreparedCanonicalMeteorology<'step, 'source> {
    context: &'step GpuContext,
    resources: Arc<CanonicalMeteorologyResources<'source>>,
    /// Validated current and predicted time selections for #112.
    pub times: CanonicalMeteorologyStepTimes,
    /// True exactly when the existing bracket owners were reused without uploads.
    pub reused: bool,
}

impl<'step, 'source> PreparedCanonicalMeteorology<'step, 'source> {
    /// Borrow the exact driver context for #171 preparation and caller-owned encoding.
    #[must_use]
    pub fn context(&self) -> &'step GpuContext {
        self.context
    }

    /// Retain the three source owners independently of this timestep borrow.
    #[must_use]
    pub fn resources(&self) -> &Arc<CanonicalMeteorologyResources<'source>> {
        &self.resources
    }
}

/// Run-owned target token survives replacement of every caller bracket slot.
pub(super) type CanonicalRunTarget = std::sync::OnceLock<Arc<PreparedSharedHeightUv>>;

impl CanonicalMeteorologyBracket<'_> {
    pub(super) fn require_run_target(
        &self,
        target: &CanonicalRunTarget,
    ) -> Result<(), MeteorologyCompositionError> {
        if let (Some(retained), Some(vector)) = (target.get(), &self.prepared_vector) {
            if !retained.shares_target(&vector.uv[0]) {
                return Err(MeteorologyCompositionError::Incompatible(
                    "driver run target cannot change across bracket slots",
                ));
            }
        }
        Ok(())
    }

    fn retain_run_target(
        &self,
        target: &CanonicalRunTarget,
    ) -> Result<(), MeteorologyCompositionError> {
        if let Some(vector) = &self.prepared_vector {
            target.get_or_init(|| Arc::clone(&vector.uv[0]));
            self.require_run_target(target)?;
        }
        Ok(())
    }
}

impl<'source> CanonicalMeteorologySlot<'source> {
    pub(super) fn prepare<'step>(
        &mut self,
        context: &'step GpuContext,
        bracket: CanonicalMeteorologyBracket<'source>,
        current_epoch_seconds: i64,
        signed_timestep_seconds: i64,
        run_target: &CanonicalRunTarget,
    ) -> Result<PreparedCanonicalMeteorology<'step, 'source>, MeteorologyCompositionError> {
        let times = bracket.resolve_step_times(current_epoch_seconds, signed_timestep_seconds)?;
        bracket.require_run_target(run_target)?;
        if let Some(previous) = &self.resources {
            if previous.bracket.prepared_vector.is_some() && bracket.prepared_vector.is_none() {
                return Err(MeteorologyCompositionError::Incompatible(
                    "prepared run cannot revert to native meteorology",
                ));
            }
            if !previous
                .fields
                .iter()
                .all(|field| field.belongs_to(context))
            {
                return Err(MeteorologyCompositionError::Incompatible(
                    "canonical bracket slot belongs to another driver context",
                ));
            }
            let same_preparations =
                match (&previous.bracket.prepared_vector, &bracket.prepared_vector) {
                    (Some(old), Some(new)) => old.same_owners(new),
                    (None, None) => true,
                    _ => false,
                };
            if let (Some(old), Some(new)) =
                (&previous.bracket.prepared_vector, &bracket.prepared_vector)
            {
                if !old.uv[0].shares_target(&new.uv[0]) {
                    return Err(MeteorologyCompositionError::Incompatible(
                        "driver run target cannot change",
                    ));
                }
            }
            if previous.bracket.identity == bracket.identity && same_preparations {
                bracket.retain_run_target(run_target)?;
                return Ok(PreparedCanonicalMeteorology {
                    context,
                    resources: Arc::clone(previous),
                    times,
                    reused: true,
                });
            }
        }
        let snapshots = &bracket.snapshots();
        let runtimes = &bracket.runtimes.map(Some);
        let fields = if let Some(vector) = &bracket.prepared_vector {
            CanonicalGpuField::from_shared_height_vector(
                context,
                &bracket.sources,
                &bracket.runtimes,
                &vector.uv,
                &vector.w,
            )?
        } else {
            [
                CanonicalGpuField::upload(context, FieldId::WindU, snapshots, runtimes)?,
                CanonicalGpuField::upload(context, FieldId::WindV, snapshots, runtimes)?,
                CanonicalGpuField::upload(context, FieldId::VerticalVelocity, snapshots, runtimes)?,
            ]
        };
        let density = match &bracket.prepared_vector {
            Some(PreparedCanonicalVector {
                uv,
                density: Some(density),
                ..
            }) => Some(CanonicalGpuField::from_shared_height_density(
                context,
                &bracket.sources,
                &bracket.runtimes,
                uv,
                density,
            )?),
            _ => None,
        };
        let pbl_surface = bracket
            .pbl_surface
            .as_ref()
            .map(|validated| {
                let previous = self.resources.as_ref().and_then(|r| r.pbl_surface());
                CanonicalPblSurface::upload(context, &bracket.sources, validated, previous)
            })
            .transpose()?;
        let qualification = bracket
            .prepared_vector
            .is_some()
            .then(|| SharedWindQualification::new(context, &fields))
            .transpose()?;
        let resources = Arc::new(CanonicalMeteorologyResources {
            bracket,
            fields,
            density,
            pbl_surface,
            qualification,
        });
        for field in resources
            .fields
            .iter()
            .chain(resources.density.iter().flatten())
        {
            field.validate_resident_source()?;
        }
        resources.bracket.retain_run_target(run_target)?;
        self.resources = Some(Arc::clone(&resources));
        Ok(PreparedCanonicalMeteorology {
            context,
            resources,
            times,
            reused: false,
        })
    }
}
