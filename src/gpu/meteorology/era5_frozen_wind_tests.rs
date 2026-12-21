//! Same-point hardware replay of the eight frozen FLEXPART #280 wind queries.

use super::*;
use crate::{
    gpu::{
        compare_finite_values,
        meteorology::resident::{ResidentQueryBatch, ResidentQueryKernels, ResidentQueryLane},
        ComparisonPolicy, GpuCalculationEvidence, GpuCalculationPath, GpuCandidateEvidence,
        GpuExecutionEvidence, GpuExecutionStatus, ParticleBuffers, PinnedOracleEvidence,
    },
    meteorology::SignConvention,
    particles::{Particle, ParticleInit},
    reference::m1::AdmittedRun,
};

const MIDNIGHT: i64 = EPOCHS[1];
const RELEASE_EPOCH: i64 = MIDNIGHT - 1800;
/// Frozen original evidence of one FLEXPART release; a replay never mixes two.
#[derive(Clone, Copy)]
struct FrozenOriginal {
    reference: M1Reference,
    case_path: &'static str,
    case: &'static [u8],
    trace: &'static [u8],
    decision: &'static [u8],
    manifest: &'static [u8],
    /// #320 handoff; the 11.1 receipts predate it.
    handoff: Option<&'static [u8]>,
    preflight: &'static [u8],
    eta_w_handoff: &'static [u8],
    reader_comparison: &'static [u8],
    probe: &'static ProbeReference,
}

const FROZEN_11_1: FrozenOriginal = FrozenOriginal {
    reference: M1Reference::Historical11_1,
    case_path: "fixtures/corpus/cases/M1-ERA5-DET-277.json",
    case: include_bytes!("../../../fixtures/corpus/cases/M1-ERA5-DET-277.json"),
    trace: include_bytes!("../../../fixtures/etex/m1-wind-decision-v1/frozen-trace.txt"),
    decision: include_bytes!("../../../fixtures/etex/m1-wind-decision-v1/decision.json"),
    manifest: include_bytes!("../../../fixtures/etex/m1-wind-decision-v1/run-manifest.json"),
    handoff: None,
    preflight: include_bytes!("../../../fixtures/etex/m1-oracle-preflight-v1.json"),
    eta_w_handoff: include_bytes!("../../../fixtures/etex/eta-w-handoff-v1/handoff-manifest.json"),
    reader_comparison: include_bytes!("../../../fixtures/etex/reader-envelope-v1/comparison.json"),
    // Lock `fixtures/etex/petterssen-v1/oracle-outputs.sha256.txt`.
    probe: &PROBE_REFERENCE_11_1,
};

const FROZEN_11_2: FrozenOriginal = FrozenOriginal {
    reference: M1Reference::Target11_2,
    case_path: "fixtures/corpus/cases/M1-ERA5-DET-320.json",
    case: include_bytes!("../../../fixtures/corpus/cases/M1-ERA5-DET-320.json"),
    trace: include_bytes!(
        "../../../fixtures/etex/m1-reference-11.2-v1/trajectory/frozen-trace.txt"
    ),
    decision: include_bytes!(
        "../../../fixtures/etex/m1-reference-11.2-v1/trajectory/decision.json"
    ),
    manifest: include_bytes!("../../../fixtures/etex/m1-reference-11.2-v1/run-manifest.json"),
    handoff: Some(include_bytes!(
        "../../../fixtures/etex/m1-reference-11.2-v1/handoff.json"
    )),
    preflight: include_bytes!("../../../fixtures/etex/m1-reference-11.2-v1/preflight-11.2.json"),
    eta_w_handoff: include_bytes!(
        "../../../fixtures/etex/m1-reference-11.2-v1/eta-w/handoff-manifest.json"
    ),
    reader_comparison: include_bytes!(
        "../../../fixtures/etex/m1-reference-11.2-v1/reader/comparison.json"
    ),
    probe: &PROBE_REFERENCE_11_2,
};

/// Explicit release selection shared with the #270 replay; unset replays 11.1.
fn frozen_original() -> &'static FrozenOriginal {
    M1Reference::from_env()
        .unwrap_or_else(|error| panic!("{error}"))
        .select(&FROZEN_11_1, &FROZEN_11_2)
}

const FIELDS: [FieldId; 3] = [FieldId::WindU, FieldId::WindV, FieldId::VerticalVelocity];
const SIGNS: [SignConvention; 3] = [
    SignConvention::PositiveEastward,
    SignConvention::PositiveNorthward,
    SignConvention::PositiveUpward,
];

#[derive(serde::Deserialize)]
struct TraceQuery {
    ipart: u32,
    grid: u32,
    itime: i64,
    sample_time_s: Option<i64>,
    stage: String,
    position: TracePosition,
    levels: [f64; 2],
    member_times_s: [i64; 2],
    sampled_wind_m_s: [f64; 3],
    applied_wind_m_s: [f64; 3],
}

#[derive(serde::Deserialize)]
struct TracePosition {
    xlon: f64,
    ylat: f64,
    z: f64,
}

fn json_bytes(bytes: &[u8]) -> Value {
    serde_json::from_slice(bytes).unwrap()
}

/// Original receipts whose release identity, lineage and hashes were admitted.
struct AdmittedOriginal {
    execution: Value,
    preflight: Value,
    eta_w_handoff: Value,
    reader: Value,
}

fn ensure(condition: bool, reason: &str) -> Result<(), String> {
    condition.then_some(()).ok_or_else(|| reason.to_owned())
}

impl FrozenOriginal {
    /// Admit every compile-time receipt offline before any input or device is touched.
    fn admit(&self) -> Result<AdmittedOriginal, String> {
        let run = self
            .reference
            .admit_run(self.case, self.manifest, self.handoff)
            .map_err(|error| error.to_string())?;
        let bound = |historical: &str, target: &str, bytes: &[u8]| {
            run.require_output(("trace", historical), target, bytes)
                .map_err(|error| format!("{target}: {error}"))
        };
        bound(
            "frozen-trace.txt",
            "trajectory/frozen-trace.txt",
            self.trace,
        )?;
        bound("decision.json", "trajectory/decision.json", self.decision)?;
        ensure(
            json_bytes(self.decision)["checks"]["input_equivalence"]
                == "INPUT_EQUIVALENCE_NOT_DEMONSTRATED",
            "original decision claims input equivalence",
        )?;
        ensure(
            self.probe.revision == self.reference.pinned_commit(),
            "probe lock belongs to another release",
        )?;
        let preflight = json_bytes(self.preflight);
        let eta_w_handoff = json_bytes(self.eta_w_handoff);
        let reader = json_bytes(self.reader_comparison);
        match self.reference {
            M1Reference::Historical11_1 => {
                ensure(
                    preflight["case_sha256"] == sha256_hex(self.case)
                        && preflight["pinned_reference"]["commit"]
                            == self.reference.pinned_commit(),
                    "#277 preflight identity",
                )?;
                for (path, bytes) in [
                    (
                        "fixtures/etex/eta-w-handoff-v1/handoff-manifest.json",
                        self.eta_w_handoff,
                    ),
                    (
                        "fixtures/etex/reader-envelope-v1/comparison.json",
                        self.reader_comparison,
                    ),
                ] {
                    require_hash(bytes, &preflight["prior_evidence_sha256"][path])
                        .map_err(|error| format!("{path}: {error}"))?;
                }
            }
            M1Reference::Target11_2 => {
                self.admit_target_lineage(&run, &preflight, &eta_w_handoff, &reader)?;
            }
        }
        ensure(
            eta_w_handoff["pressure_representation"] == "same_fort15_parameter_134_pa",
            "pressure representation",
        )?;
        ensure(reader["state"] == "PASS", "reader comparison state")?;
        let execution = run
            .execution("trace", "trajectory/trace")
            .map_err(|error| error.to_string())?
            .clone();
        for case in &CASES[..3] {
            let sources = &preflight["original_reader_members"][case];
            let expected = sources.as_object().ok_or("missing reader member")?;
            ensure(
                expected.contains_key("complete.grib")
                    && expected
                        .iter()
                        .all(|(name, hash)| reader["cases"][case]["sha256"][name] == *hash)
                    && sources["complete.grib"]
                        == execution["inputs_sha256"][format!("meteo/{case}/complete.grib")],
                "reader member lineage",
            )?;
        }
        Ok(AdmittedOriginal {
            execution,
            preflight,
            eta_w_handoff,
            reader,
        })
    }

    /// The #320 receipts are bound by its handoff instead of the #277 preflight.
    fn admit_target_lineage(
        &self,
        run: &AdmittedRun,
        preflight: &Value,
        eta_w_handoff: &Value,
        reader: &Value,
    ) -> Result<(), String> {
        for (name, bytes) in [
            ("preflight-11.2.json", self.preflight),
            ("eta-w/handoff-manifest.json", self.eta_w_handoff),
            ("reader/comparison.json", self.reader_comparison),
            (
                "petterssen/oracle-outputs.sha256.txt",
                self.probe.output_lock.as_bytes(),
            ),
        ] {
            run.require_output(("trace", name), name, bytes)
                .map_err(|error| format!("{name}: {error}"))?;
        }
        ensure(
            preflight["state"] == "ORIGINAL_EXECUTED"
                && preflight["successor_case_id"] == self.reference.case_id()
                && preflight["reference"]["version"] == self.reference.version()
                && preflight["reference"]["commit"] == self.reference.pinned_commit()
                && reader["flexpart_reference"] == self.reference.version()
                && eta_w_handoff["original_reader_comparison_sha256"]
                    == sha256_hex(self.reader_comparison),
            "#320 preflight, reader or eta-W identity",
        )
    }

    /// Recorded paired input status; selecting 11.2 keeps the #325 mismatch.
    fn paired_input_equivalence(&self) -> String {
        let Some(reference_handoff) = self.handoff else {
            return "INPUT_EQUIVALENCE_NOT_DEMONSTRATED".into();
        };
        let audit =
            include_bytes!("../../../fixtures/etex/m1-rebaseline-11.2-v1/input-equivalence.json");
        self.reference
            .admit_rebaseline(
                include_bytes!("../../../fixtures/etex/m1-rebaseline-11.2-v1/handoff.json"),
                include_bytes!("../../../fixtures/etex/m1-rebaseline-11.2-v1/run-manifest.json"),
                reference_handoff,
            )
            .unwrap()
            .require_artifact("input-equivalence.json", audit)
            .unwrap();
        let audit = json_bytes(audit);
        assert_eq!(audit["case_id"], self.reference.case_id());
        assert_eq!(audit["verdict"], "INPUT_MISMATCH");
        audit["verdict"].as_str().unwrap().to_owned()
    }
}

fn frozen_queries(frozen: &FrozenOriginal) -> Vec<TraceQuery> {
    let mut queries = Vec::new();
    for line in std::str::from_utf8(frozen.trace).unwrap().lines() {
        let row: Value = serde_json::from_str(line).unwrap();
        if row["ipart"] == 1 && matches!(row["stage"].as_str(), Some("current_pbl" | "endpoint")) {
            queries.push(serde_json::from_value::<TraceQuery>(row).unwrap());
        }
    }
    assert_eq!(queries.len(), 8);
    for (step, pair) in queries.chunks_exact(2).enumerate() {
        let start = i64::try_from(step).unwrap() * 900;
        assert_eq!(pair[0].stage, "current_pbl");
        assert_eq!(pair[1].stage, "endpoint");
        assert_eq!(pair[0].sample_time_s, None);
        assert_eq!(pair[1].sample_time_s, Some(start + 900));
        for query in pair {
            assert_eq!(query.itime, start);
            assert_eq!((query.ipart, query.grid), (1, 0));
            assert_eq!(query.sampled_wind_m_s, query.applied_wind_m_s);
        }
    }
    queries
}

fn require_hash(bytes: &[u8], expected: &Value) -> Result<(), &'static str> {
    (expected.as_str() == Some(sha256_hex(bytes).as_str()))
        .then_some(())
        .ok_or("source checksum mismatch")
}

fn application(time: i64, pair: [i64; 2]) -> Result<TemporalApplication, &'static str> {
    let [lower, upper] = pair;
    if lower >= upper || !(lower..=upper).contains(&time) {
        return Err("invalid or extrapolated source bracket");
    }
    Ok(if time == lower {
        TemporalApplication::FirstEndpoint
    } else if time == upper {
        TemporalApplication::LastEndpoint
    } else {
        TemporalApplication::LinearInterior
    })
}

fn require_pair(actual: [i64; 2], expected: [i64; 2]) -> Result<(), &'static str> {
    (actual == expected)
        .then_some(())
        .ok_or("wrong frozen bracket")
}

fn require_values(values: [Option<(f32, [u32; 2])>; 3]) -> Result<[f32; 3], &'static str> {
    let mut wind = [0.; 3];
    for (value, output) in wind.iter_mut().zip(values) {
        let (sample, status) = output.ok_or("missing GPU component")?;
        if status != [0, 2] || !sample.is_finite() {
            return Err("invalid GPU component");
        }
        *value = sample;
    }
    Ok(wind)
}

fn split_grid_coordinate(value: f64) -> (i32, f32) {
    assert!(value.is_finite() && value >= 0.);
    // The pinned Fortran calls pass REAL(part%position) to both interpolants.
    let value = f64::from(value as f32);
    let cell = value.floor();
    (cell as i32, (value - cell) as f32)
}

fn admit_sources(
    report: &mut Value,
    frozen: &FrozenOriginal,
) -> ([(Snapshot, VerticalTransformResult); 3], Vec<f64>) {
    let AdmittedOriginal {
        execution: original,
        preflight,
        eta_w_handoff: lock,
        reader,
    } = frozen.admit().unwrap();
    let handoff = replay_dir("FLEXPART_270_HANDOFF");
    let staging = replay_dir("FLEXPART_270_MEMBERS");
    let oracle = replay_dir("FLEXPART_270_ORACLE");
    let envelopes = replay_dir("FLEXPART_281_READER");
    let staged_bytes = fs::read(staging.join("members.json")).unwrap();
    let inputs = json_bytes(&staged_bytes);
    let envelope_hashes = std::array::from_fn::<_, 3, _>(|index| {
        let case = CASES[index];
        let sources = &preflight["original_reader_members"][case];
        let staged = &inputs[case]["sources_sha256"];
        // The #320 preflight names the consumed envelope only; #277 named all sources.
        if frozen.reference == M1Reference::Historical11_1 {
            assert_eq!(*staged, *sources);
        }
        for (name, expected) in sources.as_object().unwrap() {
            assert_eq!(staged[name], *expected, "{case} {name}");
        }
        for (name, expected) in staged.as_object().unwrap() {
            assert_eq!(
                reader["cases"][case]["sha256"][name], *expected,
                "{case} {name}"
            );
        }
        let expected = &sources["complete.grib"];
        assert_eq!(
            *expected,
            original["inputs_sha256"][format!("meteo/{case}/complete.grib")]
        );
        let raw = fs::read(envelopes.join(case).join("complete.grib")).unwrap();
        require_hash(&raw, expected).unwrap();
        expected.clone()
    });
    let mut changed_source = envelope_hashes[0].as_str().unwrap().as_bytes().to_vec();
    changed_source[0] = if changed_source[0] == b'0' {
        b'1'
    } else {
        b'0'
    };
    let envelope = fs::read(envelopes.join(CASES[0]).join("complete.grib")).unwrap();
    assert!(require_hash(
        &envelope,
        &json!(String::from_utf8(changed_source).unwrap())
    )
    .is_err());

    let hashes: BTreeMap<_, _> = frozen
        .probe
        .output_lock
        .lines()
        .map(|line| {
            let (hash, name) = line.split_once("  ").unwrap();
            (name.trim_start_matches("./"), hash)
        })
        .collect();
    let reference = verified_bytes(&oracle.join("oracle.txt"), hashes["oracle.txt"]);
    let reference_heights: Vec<f64> = std::str::from_utf8(&reference)
        .unwrap()
        .lines()
        .next()
        .unwrap()
        .split_whitespace()
        .map(|word| word.parse().unwrap())
        .collect();
    assert_eq!(reference_heights.len(), LEVELS);
    let members = std::array::from_fn::<_, 3, _>(|i| {
        let name = format!("{}.uv.f32", CASES[i]);
        verified_bytes(&oracle.join(&name), hashes[name.as_str()]);
        read_member(&handoff, &staging, &oracle, &inputs, &lock["cases"], i)
    });
    report["input"] = json!({
        "preflight_sha256":sha256_hex(frozen.preflight), "case_sha256":sha256_hex(frozen.case),
        "original_manifest_sha256":sha256_hex(frozen.manifest), "original_run_execution_id":original["execution_id"],
        "original_trace_sha256":sha256_hex(frozen.trace),"original_executable_sha256":original["oracle_executable_sha256"],
        "original_decision_sha256":sha256_hex(frozen.decision), "staged_manifest_sha256":sha256_hex(&staged_bytes),
        "reader_comparison_sha256":sha256_hex(frozen.reader_comparison), "handoff_sha256":sha256_hex(frozen.eta_w_handoff),
        "pressure_representation":lock["pressure_representation"], "cases":CASES[..3],
        "complete_envelope_sha256":envelope_hashes,
        "staged_members":CASES[..3].iter().map(|case| &inputs[*case]).collect::<Vec<_>>(),
        "reader_uv_sha256":CASES[..3].iter().map(|case| hashes[format!("{case}.uv.f32").as_str()]).collect::<Vec<_>>(),
        "height_reference_sha256":hashes["oracle.txt"]
    });
    if let Some(reference_handoff) = frozen.handoff {
        report["input"]["reference_version"] = json!(frozen.reference.version());
        report["input"]["reference_handoff_sha256"] = json!(sha256_hex(reference_handoff));
    }

    (members, reference_heights)
}

async fn prepare_shared_height(
    ctx: &GpuContext,
    snapshots: &[&Snapshot; 3],
    views: &[crate::meteorology::vertical::VerticalRuntimeView<'_>; 3],
    reference_heights: &[f64],
    report: &mut Value,
) -> (
    SharedHeightTarget,
    [Arc<PreparedSharedHeightUv>; 3],
    [Arc<PreparedSharedHeightW>; 3],
) {
    for filter in [
        wgpu::ErrorFilter::Internal,
        wgpu::ErrorFilter::OutOfMemory,
        wgpu::ErrorFilter::Validation,
    ] {
        ctx.device.push_error_scope(filter);
    }
    let preparer = SharedHeightPreparer::new(ctx).await.unwrap();
    let w_preparer = SharedHeightWPreparer::new(ctx).await.unwrap();
    let sources = std::array::from_fn::<_, 3, _>(|i| {
        SharedHeightSource::upload(ctx, snapshots[i], views[i]).unwrap()
    });
    assert!(SharedHeightSource::upload(ctx, snapshots[0], views[1]).is_err());
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let target = preparer
        .initialize(
            ctx,
            &sources[0],
            SharedHeightInitialization::RegionalMother,
            &mut encoder,
        )
        .unwrap();
    let uv = sources.each_ref().map(|source| {
        Arc::new(
            preparer
                .prepare(ctx, source, &target, &mut encoder)
                .unwrap(),
        )
    });
    let w = std::array::from_fn::<_, 3, _>(|i| {
        let source =
            SharedHeightWSource::upload(ctx, snapshots[i], views[i], Arc::clone(&uv[i])).unwrap();
        Arc::new(w_preparer.prepare(ctx, &source, &mut encoder).unwrap())
    });
    let missing_motion =
        crate::meteorology::vertical::reconstruct_vertical_geometry(snapshots[0]).unwrap();
    assert!(SharedHeightWSource::upload(
        ctx,
        snapshots[0],
        missing_motion.runtime_view().unwrap(),
        Arc::clone(&uv[0])
    )
    .is_err());
    ctx.queue.submit(Some(encoder.finish()));
    for _ in 0..3 {
        assert!(ctx.device.pop_error_scope().await.is_none());
    }
    let target_status = readback::<u32>(ctx, target.status(), 2).await;
    assert_eq!(target_status, [2, 44]);
    for (horizontal, vertical) in uv.iter().zip(&w) {
        for status in [horizontal.status(), vertical.status()] {
            assert!(readback::<u32>(ctx, status, CELLS)
                .await
                .iter()
                .all(|word| *word == 2));
        }
    }
    let heights = readback::<f32>(ctx, target.heights(), LEVELS).await;
    let height_comparison = crate::gpu::compare_finite_values(
        reference_heights,
        &heights.iter().copied().map(f64::from).collect::<Vec<_>>(),
        crate::gpu::ComparisonPolicy::new(0.02, 1e-5).unwrap(),
    )
    .unwrap();
    assert_eq!(
        height_comparison.verdict,
        crate::gpu::NumericalVerdict::Passed
    );
    report["target"] = json!({"identity":target.identity(),"status":target_status,"heights_m_agl":heights,
        "height_sha256":sha256_hex(bytemuck::cast_slice(&heights)), "comparison":height_comparison,
        "dispatches":{"shared_height_initialize":1,"shared_height_uv":3,
            "shared_height_w_remap":3,"interior_w_slope":3}});

    (target, uv, w)
}

async fn replay(report: &mut Value) {
    let frozen = frozen_original();
    let queries = frozen_queries(frozen);
    let (members, reference_heights) = admit_sources(report, frozen);
    let ctx = &GpuContext::new().await.unwrap();
    let adapter = GpuAdapterEvidence::from_context(ctx);
    report["adapter"] = json!(adapter);
    assert_eq!(adapter.adapter_class, GpuAdapterClass::HardwareGpu);
    let snapshots = members.each_ref().map(|(snapshot, _)| snapshot);
    let views = members
        .each_ref()
        .map(|(_, geometry)| geometry.runtime_view().unwrap());
    let (target, uv, w) =
        prepare_shared_height(ctx, &snapshots, &views, &reference_heights, report).await;

    for filter in [
        wgpu::ErrorFilter::Internal,
        wgpu::ErrorFilter::OutOfMemory,
        wgpu::ErrorFilter::Validation,
    ] {
        ctx.device.push_error_scope(filter);
    }
    let kernels = MeteorologyCompositionKernels::new(ctx).unwrap();
    let resident = ResidentQueryKernels::new(ctx).unwrap();
    let mut maximum = [0_f64; 3];
    for (lower, group) in queries.chunks_exact(4).enumerate() {
        let indices = [lower, lower + 1];
        let epochs = indices.map(|i| EPOCHS[i]);
        let members = indices.map(|i| snapshots[i]);
        let runtimes = indices.map(|i| views[i]);
        let prepared_uv = indices.map(|i| Arc::clone(&uv[i]));
        let prepared_w = indices.map(|i| Arc::clone(&w[i]));
        let bracket = CanonicalMeteorologyBracket::from_shared_height_vector(
            members,
            runtimes,
            prepared_uv.clone(),
            prepared_w.clone(),
        )
        .unwrap();
        let identity = bracket.identity();
        require_pair(identity.source_times.map(|time| time.epoch_seconds), epochs).unwrap();
        let fields = CanonicalGpuField::from_shared_height_vector(
            ctx,
            &members,
            &runtimes,
            &prepared_uv,
            &prepared_w,
        )
        .unwrap();
        assert!(CanonicalGpuField::from_shared_height_vector(
            ctx,
            &members,
            &runtimes,
            &prepared_uv,
            &[]
        )
        .is_err());
        let stale_w = [Arc::clone(&w[1 - lower]), Arc::clone(&w[lower + 1])];
        assert!(CanonicalGpuField::from_shared_height_vector(
            ctx,
            &members,
            &runtimes,
            &prepared_uv,
            &stale_w
        )
        .is_err());
        let wrong_epochs = [EPOCHS[1 - lower], EPOCHS[2 - lower]];
        assert!(require_pair(wrong_epochs, epochs).is_err());
        let outside = MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(
            identity.source_times[0].calendar,
            epochs[1] + 1,
        ));
        let mut batch = ResidentQueryBatch::new(ctx, &members[0].horizontal_grid, 1, 1).unwrap();
        assert!(fields[0]
            .prepare_resident(ctx, &mut batch, outside)
            .is_err());

        for query in group {
            assert_eq!(
                query.member_times_s.map(|value| RELEASE_EPOCH + value),
                epochs
            );
            let epoch = RELEASE_EPOCH + query.sample_time_s.unwrap_or(query.itime);
            let application = application(epoch, epochs).unwrap();
            let position = &query.position;
            let (cell_x, pos_x) = split_grid_coordinate(position.xlon);
            let (cell_y, pos_y) = split_grid_coordinate(position.ylat);
            let particle = Particle::new(&ParticleInit {
                cell_x,
                cell_y,
                pos_x,
                pos_y,
                pos_z: position.z as f32,
                mass: [1., 0., 0., 0.],
                release_point: 0,
                class: 0,
                time: 0,
            });
            let particles = ParticleBuffers::from_particles(ctx, &[particle]);
            let time = MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(
                identity.source_times[0].calendar,
                epoch,
            ));
            let mut proof = Vec::new();
            let mut output = [None; 3];
            let mut batches = std::array::from_fn::<_, 3, _>(|_| {
                ResidentQueryBatch::new(ctx, &members[0].horizontal_grid, 1, 1).unwrap()
            });
            let mut plans = fields
                .iter()
                .zip(&mut batches)
                .map(|(field, batch)| field.prepare_resident(ctx, batch, time).unwrap())
                .collect::<Vec<_>>();
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            let samples: Vec<_> = plans
                .iter_mut()
                .map(|plan| {
                    plan.encode_from_particles(ctx, &particles, &kernels, &resident, &mut encoder)
                        .unwrap()
                })
                .collect();
            ctx.queue.submit(Some(encoder.finish()));
            for (i, sample) in samples.iter().enumerate() {
                let meta = sample.metadata;
                assert_eq!(
                    (meta.field_id, meta.sign, meta.time),
                    (FIELDS[i], SIGNS[i], time)
                );
                assert_eq!((meta.capacity, meta.active_count), (1, 1));
                assert_eq!(meta.source_snapshot_sha256, identity.source_snapshot_sha256);
                assert_eq!(meta.geometry_identity, identity.geometry_identity);
                let weights = meta.temporal_bracket.as_ref().unwrap();
                require_pair(
                    [
                        weights.source_timestamps.lower_epoch_seconds,
                        weights.source_timestamps.upper_epoch_seconds,
                    ],
                    epochs,
                )
                .unwrap();
                assert_eq!(weights.application, application);
                assert_eq!(weights.weights.dt1_seconds, (epoch - epochs[0]) as f64);
                assert_eq!(weights.weights.dt2_seconds, (epochs[1] - epoch) as f64);
                let shared = meta.shared_height.as_ref().unwrap();
                assert_eq!(
                    shared.target_identity_sha256,
                    target.identity().identity_sha256
                );
                assert_eq!(shared.corrected_w.len(), 2);
                for (lineage, source) in shared.corrected_w.iter().zip(indices) {
                    assert_eq!(
                        &lineage.normalization,
                        &w[source].source().identity().normalization
                    );
                }
                assert_eq!(
                    sample.stages.len(),
                    2 * (LEVELS + 1) + 1,
                    "incomplete spatial/temporal dispatch sequence"
                );
                let status: [u32; 2] = readback(ctx, sample.status, 2).await.try_into().unwrap();
                let value = readback::<f32>(ctx, sample.values, 1).await[0];
                output[i] = Some((value, status));
                proof.push(
                    json!({"field":meta.field_id,"sign":meta.sign,"unit":meta.unit,
                    "status_words":status,"value_bits":value.to_bits(),"shared_height":shared,
                    "temporal_bracket":weights,
                        "dispatches":{"resident_status_reset":1,"particle_query":1,
                            "resident_query_adapter":2,"shared_height_query_status":2,
                            "horizontal_interpolation":2*LEVELS,"vertical_sample":2,
                            "temporal_interpolation":1,"resident_sample_status":1,
                            "scientific_stage_trace_sha256":sha256_hex(&serde_json::to_vec(sample.stages).unwrap())}}),
                );
            }
            drop(samples);
            drop(plans);
            let lane: ResidentQueryLane =
                readback(ctx, batches[0].write_target().lanes, 1).await[0];
            assert_eq!((lane.cell_x, lane.cell_y, lane.active), (cell_x, cell_y, 1));
            assert_eq!(
                [lane.fraction_x, lane.fraction_y, lane.height_agl_m],
                [pos_x, pos_y, particle.pos_z]
            );
            let mut missing = output;
            missing[2] = None;
            assert!(require_values(missing).is_err());
            let mut invalid = output;
            invalid[2] = Some((f32::NAN, [0, 2]));
            assert!(require_values(invalid).is_err());
            invalid[2] = Some((0., [8, 8]));
            assert!(require_values(invalid).is_err());
            let wind = require_values(output).unwrap();
            let components = std::array::from_fn::<_, 3, _>(|i| {
                let gpu = f64::from(wind[i]);
                let original = query.applied_wind_m_s[i];
                let absolute_error = (gpu - original).abs();
                let limit = WIND_ABS_M_S + WIND_REL * gpu.abs().max(original.abs());
                maximum[i] = maximum[i].max(absolute_error);
                json!({"field":FIELDS[i],"gpu_m_s":gpu,"original_m_s":original,"absolute_error_m_s":absolute_error,
                    "limit_m_s":limit,"state":if absolute_error <= limit { "PASS" } else { "FAIL" }})
            });
            let passed = components
                .iter()
                .all(|component| component["state"] == "PASS");
            report["queries"].as_array_mut().unwrap().push(json!({
                "stage":query.stage, "routine":if query.stage == "current_pbl" {"adv_in_pbl"} else {"interpol_wind_short"},
                "time_epoch_seconds":epoch, "bracket_epoch_seconds":epochs, "original_target_bounds_m_agl":query.levels,
                "position_grid_xy_and_m_agl":[position.xlon, position.ylat, position.z],
                "longitude_latitude_deg":[-8. + 0.25 * position.xlon, 43. + 0.25 * position.ylat],
                "gpu_query_lane":lane,
                "components":components,"sample_evidence":proof,"state":if passed {"PASS"} else {"FAIL"}
            }));
        }
        report["brackets"]
            .as_array_mut()
            .unwrap()
            .push(json!(identity));
    }
    for _ in 0..3 {
        let error = ctx.device.pop_error_scope().await;
        assert!(error.is_none(), "GPU validation error: {error:?}");
    }
    report["negative_controls"] = json!([
        "wrong_source_hash",
        "foreign_geometry",
        "missing_w_motion",
        "missing_or_stale_prepared_w",
        "wrong_midnight_bracket",
        "out_of_bracket_time",
        "missing_gpu_output",
        "nonfinite_gpu_output",
        "invalid_gpu_status"
    ]);
    report["max_absolute_error_m_s"] = json!({"u":maximum[0],"v":maximum[1],"w":maximum[2]});
    report["calculation_path"] = json!("wgsl_device");
}

fn gpu_evidence(report: &Value) -> GpuCalculationEvidence {
    // The shared evidence comparator accepts an absolute bound on the error divided
    // by each component's exact issue-owned absolute-plus-relative limit.
    let ratios: Vec<f64> = report["queries"]
        .as_array()
        .unwrap()
        .iter()
        .flat_map(|query| query["components"].as_array().unwrap())
        .map(|component| {
            component["absolute_error_m_s"].as_f64().unwrap()
                / component["limit_m_s"].as_f64().unwrap()
        })
        .collect();
    assert_eq!(ratios.len(), 24);
    let field = |key: &str| report[key].as_str().unwrap().to_owned();
    GpuCalculationEvidence {
        schema: crate::gpu::GpuEvidenceSchema::default(),
        case_id: field("case_id"),
        candidate: GpuCandidateEvidence {
            implementation_id: "canonical-resident-wind/component-error-in-limit-units".into(),
            revision: field("candidate_revision"),
            shader_sha256: sha256_hex(&serde_json::to_vec(&report["shader_sha256"]).unwrap()),
            input_sha256: field("input_sha256"),
        },
        execution: GpuExecutionEvidence {
            status: GpuExecutionStatus::Passed,
            calculation_path: GpuCalculationPath::WgslDevice,
            adapter: Some(serde_json::from_value(report["adapter"].clone()).unwrap()),
            failure: None,
            skip_reason: None,
        },
        oracle: Some(PinnedOracleEvidence {
            implementation_id: format!(
                "{} adv_in_pbl and interpol_wind_short",
                frozen_original().reference.release_label()
            ),
            revision: field("oracle_revision"),
            executable_sha256: report["input"]["original_executable_sha256"]
                .as_str()
                .unwrap()
                .into(),
            output_sha256: report["input"]["original_trace_sha256"]
                .as_str()
                .unwrap()
                .into(),
        }),
        comparison: compare_finite_values(
            &vec![0.0; ratios.len()],
            &ratios,
            ComparisonPolicy::new(1.0, 0.0).unwrap(),
        )
        .unwrap(),
    }
}

#[test]
fn test_era5_frozen_original_winds_on_resident_gpu() {
    use std::{
        io::Write,
        panic::{catch_unwind, AssertUnwindSafe},
    };
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(replay_dir("FLEXPART_281_REPORT"))
        .unwrap();
    let revision = std::process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    assert!(revision.status.success());
    let mut shader_hashes = shaders();
    shader_hashes
        .retain(|name, _| !name.starts_with("advection_") && !name.starts_with("forward_mass_"));
    let frozen = frozen_original();
    let mut report = json!({"schema":"flexpart-gpu.era5-frozen-wind-281.v1","case_id":frozen.reference.case_id(),
        "candidate_revision":String::from_utf8(revision.stdout).unwrap().trim(),
        "candidate_executable_sha256":sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
        "replay_source_sha256":sha256_hex(include_bytes!("era5_frozen_wind_tests.rs")),
        "oracle_revision":frozen.reference.pinned_commit(),"paired_input_equivalence":frozen.paired_input_equivalence(),
        "shader_sha256":shader_hashes,"wind_abs_m_s":WIND_ABS_M_S,"wind_rel":WIND_REL,
        "queries":[],"brackets":[]});
    let result = catch_unwind(AssertUnwindSafe(|| pollster::block_on(replay(&mut report))));
    let rows = report["queries"].as_array().unwrap();
    let passed = result.is_ok() && rows.len() == 8 && rows.iter().all(|row| row["state"] == "PASS");
    report["state"] = json!(if result.is_err() {
        "BLOCKED"
    } else if passed {
        "PASS"
    } else {
        "FAIL"
    });
    if let Err(failure) = &result {
        report["failure"] = json!(failure
            .downcast_ref::<String>()
            .map(String::as_str)
            .or_else(|| failure.downcast_ref::<&str>().copied())
            .unwrap_or("test panic"));
    }
    report["input_sha256"] = json!(sha256_hex(&serde_json::to_vec(&report["input"]).unwrap()));
    report["output_sha256"] = json!(sha256_hex(&serde_json::to_vec(&report["queries"]).unwrap()));
    if result.is_ok() {
        let evidence = gpu_evidence(&report);
        evidence.validate().unwrap();
        assert_eq!(evidence.require_paired_pass().is_ok(), passed);
        report["gpu_execution_evidence"] = json!(evidence);
    }
    serde_json::to_writer_pretty(&mut file, &report).unwrap();
    writeln!(file).unwrap();
    if let Err(error) = result {
        std::panic::resume_unwind(error);
    }
    assert!(
        passed,
        "frozen FLEXPART wind comparison failed; see FLEXPART_281_REPORT"
    );
}

#[test]
fn test_era5_frozen_originals_admit_each_release_separately() {
    for (frozen, equivalence) in [
        (&FROZEN_11_1, "INPUT_EQUIVALENCE_NOT_DEMONSTRATED"),
        (&FROZEN_11_2, "INPUT_MISMATCH"),
    ] {
        frozen.admit().unwrap();
        assert_eq!(frozen_queries(frozen).len(), 8);
        assert_eq!(frozen.paired_input_equivalence(), equivalence);
    }
}

#[test]
fn test_era5_frozen_originals_reject_mixed_or_changed_receipts() {
    type Mutation = fn(&mut FrozenOriginal, &FrozenOriginal);
    let mutations: [(&str, Mutation); 10] = [
        ("case", |frozen, other| frozen.case = other.case),
        ("decision", |frozen, other| frozen.decision = other.decision),
        ("manifest", |frozen, other| frozen.manifest = other.manifest),
        ("handoff", |frozen, other| frozen.handoff = other.handoff),
        ("preflight", |frozen, other| {
            frozen.preflight = other.preflight;
        }),
        ("eta-W", |frozen, other| {
            frozen.eta_w_handoff = other.eta_w_handoff;
        }),
        ("reader", |frozen, other| {
            frozen.reader_comparison = other.reader_comparison;
        }),
        ("probe", |frozen, other| frozen.probe = other.probe),
        ("release", |frozen, other| {
            frozen.reference = other.reference;
        }),
        // The original traces are byte-identical, so only changed bytes can differ.
        ("trace", |frozen, _| frozen.trace = &frozen.trace[1..]),
    ];
    for (frozen, other) in [(FROZEN_11_1, FROZEN_11_2), (FROZEN_11_2, FROZEN_11_1)] {
        for (name, mutate) in mutations {
            let mut mixed = frozen;
            mutate(&mut mixed, &other);
            assert!(mixed.admit().is_err(), "{name} must fail closed");
        }
    }
}

#[path = "m1_paired_production.rs"]
mod m1_paired_production;

#[path = "m1_native_geometry.rs"]
mod m1_native_geometry;

#[path = "m1_prepared_wind.rs"]
mod m1_prepared_wind;
