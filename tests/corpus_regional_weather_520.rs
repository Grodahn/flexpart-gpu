//! #520, #151: regional native weather of the revised PBL cases on the production input route.
//!
//! The declared dataset goes through the unchanged loader, stream and driver adoption. The device
//! resources are read back and compared with the stored columns of FLEXPART 11.2. The criteria are in
//! `fixtures/corpus/regional-weather-520-v1/registration.json`, committed before the first value.
//!
//! Here: equal words of the heights, uniform fields, and the controls that must fail.
//! `scripts/corpus/pbl_regional_weather.py compare` reads the written files and applies all criteria,
//! with the density rule of #760. There is no particle transport.
#![cfg(feature = "eccodes")]

#[path = "support/gpu_context.rs"]
mod gpu_context;

use flexpart_gpu::{
    config::SpeciesConfig,
    coords::GridDomain,
    gpu::{
        download_buffer_typed,
        meteorology::{
            resident::{ResidentQueryBatch, ResidentQueryKernels},
            shared_density_sample::{SharedDensitySampler, SharedDensitySamples},
            MeteorologyCompositionKernels, MeteorologyTimeSelection,
        },
        GpuAdapterEvidence, GpuContext, ParticleBuffers,
    },
    io::{prepared_flex_extract::PreparedAnalysisError, TimeBoundsBehavior},
    meteorology::{temporal::RequestedSampleTime, Calendar, FieldId, HorizontalGrid},
    particles::{Particle, ParticleInit},
    release::{ReleaseProfile, ReleaseQuantity, ReleaseSource, ReleaseSpec, ReleaseTime},
    simulation::{
        weather::{
            dataset_sha256, PreparedDatasetError, PreparedDatasetSource, WeatherBracket,
            WeatherInput, WeatherReadError, WeatherSource, WeatherStream, WeatherTimeline,
        },
        CanonicalMeteorologyResources, CanonicalMeteorologySlot, ForwardDepositionOperators,
        ForwardTimeLoopConfig, ForwardTimeLoopDriver, ForwardTimeLoopMode, TransportSettlingConfig,
    },
};
use pollster::block_on;
use serde_json::{json, Value};
use std::{
    path::{Path, PathBuf},
    sync::Arc,
};

const CASES: [&str; 3] = [
    "PBL-STABLE-004-R2",
    "PBL-NEUTRAL-005-R2",
    "PBL-UNSTABLE-006-R2",
];
const FIXTURE: &str = "fixtures/corpus/regional-weather-520-v1";
const OUTPUT: &str = "target/ci-gate/corpus-regional-weather-520";
/// 2024-01-01 00:00 UTC, the start of the cases.
const START: i64 = 1_704_067_200;
const END: i64 = START + 3600;
/// Release point of the cases, longitude and latitude [degrees].
const RELEASE: [f64; 2] = [10.0, 10.0];
/// Status of a complete column and of a valid lane.
const COMPLETE: u32 = 2;
/// Sampling times after the start, as in the observation of the original [s].
const SAMPLE_TIMES: [i64; 3] = [0, 1800, 3600];
const SURFACE: [&str; 4] = [
    "friction_velocity_m_s",
    "inv_obukhov_length_per_m",
    "convective_velocity_scale_m_s",
    "mixing_height_m",
];
const WIND: [&str; 3] = ["u_m_s", "v_m_s", "w_m_s"];

fn read_json(path: impl AsRef<Path>) -> Value {
    serde_json::from_slice(&std::fs::read(path).expect("file")).expect("JSON")
}

fn original(case: &str) -> Value {
    read_json(format!(
        "fixtures/corpus/original-resolved-151-v1/{case}.json"
    ))
}

fn manifest(case: &str) -> PathBuf {
    Path::new(FIXTURE).join(case).join("dataset.json")
}

fn open(case: &str) -> PreparedDatasetSource {
    PreparedDatasetSource::open(&manifest(case)).expect("admitted dataset")
}

/// The decoded analyses with one deliberate error. The file and its checks stay the same.
struct Changed<F> {
    inner: PreparedDatasetSource,
    change: F,
}

impl<F: FnMut(usize, &mut WeatherInput)> WeatherSource for Changed<F> {
    fn timeline(&self) -> &WeatherTimeline {
        self.inner.timeline()
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        let mut input = self.inner.read(index)?;
        (self.change)(index, &mut input);
        Ok(input)
    }
}

fn values(input: &mut WeatherInput, id: FieldId) -> &mut Vec<f32> {
    let mut fields = input.snapshot.fields.iter_mut();
    &mut fields.find(|field| field.id == id).expect("field").values
}

/// A standard forward driver with one particle at the release point. It only adopts the weather:
/// no test runs a step, so the particle is never released.
fn driver(ctx: &Arc<GpuContext>, grid: &HorizontalGrid) -> ForwardTimeLoopDriver {
    let species: SpeciesConfig =
        serde_json::from_value(json!({"name": "gas", "raw": {"pdensity": "-0.9E+9"}}))
            .expect("gas species");
    let at = ReleaseTime::parse_utc("20240101000000").expect("release time");
    let release: ReleaseSpec = serde_json::from_value(json!({
        "schema": "flexpart-gpu.release-spec", "schema_version": 1, "release": {
            "id": "regional-weather",
            "profile": ReleaseProfile::Instant { at },
            "horizontal_ref": "geographic_wgs84_degrees",
            "geometry": {"kind": "point", "lon_deg": RELEASE[0], "lat_deg": RELEASE[1]},
            "height": {"kind": "fixed", "reference": "agl", "height_m": 50.0},
            "inventories": [{"species_id": species.name, "mass_slot": 0,
                "quantity": ReleaseQuantity::Mass { kg: 1.0 }}],
            "particle_count": 1,
            "sampling_seed": null,
            "source": ReleaseSource::ExplicitV1 { source_id: "issue-520-fixture".into() },
        },
    }))
    .expect("release");
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(TransportSettlingConfig {
            species: vec![species.clone()],
            ..TransportSettlingConfig::default()
        }),
        start_timestamp: "20240101000000".into(),
        end_timestamp: "20240101010000".into(),
        timestep_seconds: 300,
        time_bounds_behavior: TimeBoundsBehavior::Strict,
        deposition: ForwardDepositionOperators::NONE,
        ..ForwardTimeLoopConfig::default()
    };
    let domain = GridDomain {
        xlon0: grid.xlon0_deg,
        ylat0: grid.ylat0_deg,
        dx: grid.dx_deg,
        dy: grid.dy_deg,
        nx: grid.nx,
        ny: grid.ny,
    };
    block_on(ForwardTimeLoopDriver::new_on_context(
        Arc::clone(ctx),
        config,
        &[release],
        &[species],
        domain,
        1,
        ForwardTimeLoopMode::Standard,
    ))
    .expect("driver")
}

/// Smallest and largest value of each level, with the sign of zero, in all cells and analyses.
fn cells(analyses: [&[f32]; 2], levels: usize) -> Value {
    let columns = analyses[0].len() / levels;
    let (mut min, mut max) = (Vec::new(), Vec::new());
    for level in 0..levels {
        let part = |values: &'_ [f32]| values[level * columns..][..columns].to_vec();
        let mut row = [part(analyses[0]), part(analyses[1])].concat();
        assert!(row.iter().all(|value| value.is_finite()));
        row.sort_by(f32::total_cmp);
        min.push(row[0]);
        max.push(row[row.len() - 1]);
    }
    json!({"cells": 2 * columns, "min": min, "max": max})
}

/// Stored surface fields and columns of both analyses.
fn stored(ctx: &GpuContext, bracket: &WeatherBracket, levels: usize) -> (Value, Value) {
    let analyses = bracket.analyses();
    let surface = analyses.map(|analysis| {
        let grids = analysis.pbl_surface().expect("PBL grids").read_grids(ctx);
        let state = block_on(grids).expect("PBL grids");
        [state.ustar, state.oli, state.wstar, state.hmix]
            .map(|grid| grid.iter().copied().collect::<Vec<_>>())
    });
    let columns = analyses.map(|analysis| {
        let density = analysis.density().expect("density");
        for status in [
            block_on(analysis.uv().read_status(ctx)),
            block_on(analysis.w().read_status(ctx)),
            block_on(density.read_status(ctx)),
        ] {
            assert!(status.expect("status").iter().all(|word| *word == COMPLETE));
        }
        let [u, v] = block_on(analysis.uv().read_winds(ctx)).expect("U and V");
        let w = block_on(analysis.w().read_wind(ctx)).expect("W");
        let [rho, gradient] = block_on(density.read_fields(ctx)).expect("density pair");
        [u, v, w, rho, gradient]
    });
    let entry = |set: &[[Vec<f32>; 5]; 2], i: usize| cells([&set[0][i], &set[1][i]], levels);
    let mut surface_report = json!({});
    for (i, name) in SURFACE.iter().enumerate() {
        surface_report[*name] = cells([&surface[0][i], &surface[1][i]], 1);
    }
    let mut level_report = json!({});
    let density = ["air_density_kg_m3", "density_gradient_kg_m4"];
    for (i, name) in WIND.iter().chain(&density).enumerate() {
        level_report[*name] = entry(&columns, i);
    }
    (surface_report, level_report)
}

/// Particles at one position and all heights that the original sampled.
fn lanes(document: &Value, grid: &HorizontalGrid) -> Vec<(Particle, [f64; 2])> {
    let extent = |name: &str| {
        let range = &document["particles"][name];
        [0, 1].map(|i| range[i].as_f64().expect("range"))
    };
    let (lon, lat) = (extent("lon_deg"), extent("lat_deg"));
    let mut positions = vec![RELEASE];
    positions.extend([0, 1, 2, 3].map(|i| [lon[i % 2], lat[i / 2]]));
    let mut result = Vec::new();
    for position in positions {
        // Far below the distance of two cells, so that no fraction rounds to one.
        let cell = |degrees: f64, first: f64, step: f64| {
            ((degrees - first) / step * 1_048_576.0).round() / 1_048_576.0
        };
        let x = cell(position[0], grid.xlon0_deg, grid.dx_deg);
        let y = cell(position[1], grid.ylat0_deg, grid.dy_deg);
        for sample in document["samples"].as_array().expect("samples") {
            let particle = Particle::new(&ParticleInit {
                cell_x: x.floor() as i32,
                cell_y: y.floor() as i32,
                pos_x: x.fract() as f32,
                pos_y: y.fract() as f32,
                pos_z: sample["height_m"].as_f64().expect("height") as f32,
                mass: [1.0, 0.0, 0.0, 0.0],
                release_point: 0,
                class: 0,
                time: 0,
            });
            result.push((particle, [x, y]));
        }
    }
    result
}

/// Density pair of the production sampler (#647) and wind of the scalar query route.
fn samples(
    ctx: &GpuContext,
    resources: &CanonicalMeteorologyResources<'_>,
    document: &Value,
    grid: &HorizontalGrid,
) -> Vec<Value> {
    let kernels = MeteorologyCompositionKernels::new(ctx).expect("kernels");
    let queries = ResidentQueryKernels::new(ctx).expect("query kernels");
    let sampler = SharedDensitySampler::new(ctx).expect("density sampler");
    let lanes = lanes(document, grid);
    let particles: Vec<_> = lanes.iter().map(|(particle, _)| *particle).collect();
    let count = u32::try_from(particles.len()).expect("lanes");
    let input = ParticleBuffers::from_particles(ctx, &particles);
    let valid = |status: &wgpu::Buffer| {
        let words = download_buffer_typed::<u32>(ctx, status, particles.len() + 1, "status");
        let words = block_on(words).expect("status");
        assert_eq!(words[0], 0);
        assert!(words[1..].iter().all(|word| *word == COMPLETE));
    };
    let batch = || ResidentQueryBatch::new(ctx, grid, count, count).expect("batch");
    let mut report = Vec::new();
    for time in SAMPLE_TIMES {
        let at = MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(
            Calendar::Gregorian,
            START + time,
        ));
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let owner = batch();
        let output = SharedDensitySamples::new(ctx, count).expect("samples");
        owner
            .encode_particles(ctx, &input, &queries, &mut encoder)
            .expect("queries");
        let fields = resources.density_fields().expect("density fields");
        let encoded = sampler
            .encode(ctx, fields, at, &owner, &output, &mut encoder)
            .expect("density samples");
        ctx.submit(encoder.finish()).expect("submission");
        valid(encoded.status);
        let pair = download_buffer_typed::<[f32; 2]>(ctx, encoded.values, particles.len(), "pair");
        let pair = block_on(pair).expect("density pair");
        let wind = resources.fields().each_ref().map(|field| {
            let mut owner = batch();
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            let mut plan = field
                .prepare_resident(ctx, &mut owner, at)
                .expect("wind query");
            let sample = plan
                .encode_from_particles(ctx, &input, &kernels, &queries, &mut encoder)
                .expect("wind samples");
            ctx.submit(encoder.finish()).expect("submission");
            valid(sample.status);
            let words = download_buffer_typed::<f32>(ctx, sample.values, particles.len(), "wind");
            block_on(words).expect("wind")
        });
        for (lane, (particle, [x, y])) in lanes.iter().enumerate() {
            report.push(
                json!({"x": x, "y": y, "time_s": time, "height_m": particle.pos_z,
                "u_m_s": wind[0][lane], "v_m_s": wind[1][lane], "w_m_s": wind[2][lane],
                "air_density_kg_m3": pair[lane][0], "density_gradient_kg_m4": pair[lane][1]}),
            );
        }
    }
    report
}

/// The device resources that a standard run of `case` would use, in the form of resolved-inputs-v1.
fn readback(
    ctx: &Arc<GpuContext>,
    case: &str,
    source: impl WeatherSource,
    grid: &HorizontalGrid,
) -> Value {
    let mut weather = block_on(WeatherStream::new(Arc::clone(ctx), source, START, END))
        .expect("covered run")
        .with_pbl_surface()
        .expect("PBL grids");
    weather = block_on(weather.with_air_density()).expect("air density");
    let bracket = block_on(weather.next_bracket())
        .expect("prepared weather")
        .expect("bracket");
    let driver = driver(ctx, grid);
    let mut slot = CanonicalMeteorologySlot::default();
    let canonical = bracket.canonical().expect("canonical bracket");
    let prepared = driver
        .prepare_canonical_meteorology(canonical, &mut slot)
        .expect("adopted weather");
    let resources = Arc::clone(prepared.resources());
    assert!(resources.pbl_surface().is_some());
    let heights = block_on(weather.heights())
        .expect("heights")
        .expect("heights");
    let (surface, levels) = stored(ctx, &bracket, heights.len());
    let document = original(case);
    json!({"schema": "flexpart-gpu.regional-weather-readback.v1", "side": "candidate",
        "case_id": case, "revision": revision(), "adapter": GpuAdapterEvidence::from_context(ctx),
        "software": ctx.is_software_adapter(),
        "dataset_sha256": read_json(manifest(case))["dataset_sha256"],
        "grid": resources.bracket().horizontal_grid(),
        "analysis_times_s": bracket.analyses().map(|analysis| analysis.epoch() - START),
        "model_heights_m": heights, "surface": surface, "levels": levels,
        "samples": samples(ctx, &resources, &document, grid)})
}

fn revision() -> String {
    let output = std::process::Command::new("git")
        .args(["describe", "--always", "--dirty", "--abbrev=40"])
        .output()
        .expect("git");
    String::from_utf8(output.stdout)
        .expect("revision")
        .trim()
        .into()
}

fn words(value: &Value) -> Vec<u32> {
    let numbers = value.as_array().expect("numbers").iter();
    numbers
        .map(|v| (v.as_f64().expect("number") as f32).to_bits())
        .collect()
}

/// The first quantity with more than one number in the cells and analyses of a height.
/// Both signs of zero are the same number.
fn not_uniform(readback: &Value) -> Option<String> {
    ["surface", "levels"].into_iter().find_map(|group| {
        let mut fields = readback[group].as_object().expect("fields").iter();
        let found = fields.find(|(_, field)| field["min"] != field["max"]);
        found.map(|(name, _)| name.clone())
    })
}

fn write(name: &str, document: &Value) {
    std::fs::create_dir_all(OUTPUT).expect("output folder");
    let text = serde_json::to_vec_pretty(document).expect("JSON");
    std::fs::write(Path::new(OUTPUT).join(name), text).expect("written report");
}

/// Regional weather gives the stored heights of the original and one number at each height. Each wrong
/// input is visible.
///
/// The registration also demands the words of the original for the surface fields and the wind. No
/// adapter gives them so far ([result](../docs/research/regional-weather-520.md)). The comparison of
/// the written files judges that, not this test.
#[test]
fn test_regional_weather_gives_the_stored_heights_of_the_original() {
    let ctx = Arc::new(gpu_context::open().expect("required device execution cannot skip"));
    let scope = ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
    let heights = |document: &Value| words(&document["model_heights_m"]);
    let inverse_length = |readback: &Value| {
        let field = &readback["surface"]["inv_obukhov_length_per_m"];
        field["min"][0].as_f64().expect("inverse Obukhov length")
    };
    for (index, case) in CASES.into_iter().enumerate() {
        let source = open(case);
        let grid = source.grid().clone();
        let expected = heights(&original(case));
        let actual = readback(&ctx, case, source, &grid);
        write(&format!("{case}.json"), &actual);
        assert_eq!(expected.len(), 38);
        assert_eq!(heights(&actual), expected, "{case}");
        assert_eq!(not_uniform(&actual), None, "{case}");
        let stored = original(case);
        assert!(inverse_length(&actual) * inverse_length(&stored) > 0.0);

        for other in CASES.into_iter().filter(|other| *other != case) {
            assert_ne!(heights(&original(other)), heights(&actual));
        }
        let control = |name: &str, change: &mut dyn FnMut(usize, &mut WeatherInput)| {
            let inner = open(case);
            let mut wrong = readback(&ctx, case, Changed { inner, change }, &grid);
            wrong["control"] = json!(name);
            write(&format!("{case}.{name}.json"), &wrong);
            wrong
        };
        let wrong = control("wrong_flux_sign", &mut |_, input| {
            for flux in values(input, FieldId::SensibleHeatFlux) {
                *flux = -*flux;
            }
        });
        assert!(
            inverse_length(&wrong) * inverse_length(&stored) < 0.0,
            "{case}"
        );
        let mut foreign = open(CASES[(index + 1) % 3]);
        let wrong = control("other_column", &mut |analysis, input| {
            let mut other = foreign.read(analysis).expect("other case");
            for id in [FieldId::Temperature, FieldId::SpecificHumidity] {
                *values(input, id) = std::mem::take(values(&mut other, id));
            }
        });
        assert_ne!(heights(&wrong), expected, "{case}");
        let wrong = control("changed_cell", &mut |analysis, input| {
            if analysis == 1 {
                // The 2 m temperature of one cell. It also changes the lowest height of its column.
                values(input, FieldId::Temperature2m)[100] += 1.0;
            }
        });
        assert!(not_uniform(&wrong).is_some(), "{case}");
    }
    assert!(block_on(scope.pop()).is_none());
    println!(
        "REGIONAL-520 cases={} adapter={} software={}",
        CASES.len(),
        ctx.device_name(),
        ctx.is_software_adapter()
    );
}

/// A copy of a dataset with a changed manifest that has its correct identity.
fn copy_with(case: &str, change: impl FnOnce(&mut Value)) -> (tempfile::TempDir, PathBuf) {
    let folder = tempfile::tempdir().expect("temporary folder");
    let mut content = read_json(manifest(case));
    for analysis in content["analyses"].as_array().expect("analyses") {
        let file = analysis["file"].as_str().expect("file");
        let target = folder.path().join(file);
        std::fs::create_dir_all(target.parent().expect("folder")).expect("folder");
        std::fs::copy(Path::new(FIXTURE).join(case).join(file), target).expect("copy");
    }
    change(&mut content);
    content["dataset_sha256"] = json!(dataset_sha256(&content));
    let path = folder.path().join("dataset.json");
    std::fs::write(&path, content.to_string()).expect("manifest");
    (folder, path)
}

fn decoder_error(source: &mut PreparedDatasetSource) -> PreparedAnalysisError {
    let error = source.read(0).expect_err("unusable analysis");
    *error
        .downcast::<PreparedAnalysisError>()
        .expect("decoder error")
}

/// The production source refuses exchanged analyses, a changed file and the grid of the original.
#[test]
fn test_unadmitted_regional_weather_is_refused() {
    let case = CASES[0];
    let (_folder, path) = copy_with(case, |_| {});
    let mut source = PreparedDatasetSource::open(&path).expect("unchanged copy");
    source.read(0).expect("unchanged analysis");

    // The files exchanged under their times.
    let (_folder, path) = copy_with(case, |content| {
        for key in ["file", "sha256"] {
            let first = content["analyses"][0][key].clone();
            content["analyses"][0][key] = content["analyses"][1][key].clone();
            content["analyses"][1][key] = first;
        }
    });
    let mut source = PreparedDatasetSource::open(&path).expect("only the content is wrong");
    let error = decoder_error(&mut source);
    assert!(
        matches!(error, PreparedAnalysisError::Key { .. }),
        "{error}"
    );

    // The entries exchanged.
    let (_folder, path) = copy_with(case, |content| {
        content["analyses"].as_array_mut().expect("list").swap(0, 1);
    });
    let error = PreparedDatasetSource::open(&path)
        .err()
        .expect("wrong order");
    assert!(
        matches!(error, PreparedDatasetError::Timeline(_)),
        "{error}"
    );

    // The global grid that the original reads. No file is opened for this decision.
    let (folder, path) = copy_with(case, |content| {
        let grid = &mut content["grid"];
        (grid["dx_deg"], grid["dy_deg"]) = (json!(11.25), json!(180.0 / 31.0));
        (grid["xlon0_deg"], grid["ylat0_deg"]) = (json!(0.0), json!(-90.0));
        grid["longitude_domain"] = json!("zero_to360");
    });
    std::fs::remove_dir_all(folder.path().join("members")).expect("no files");
    let error = PreparedDatasetSource::open(&path).err().expect("periodic");
    assert!(error.to_string().contains("regional"), "{error}");

    // One changed byte of a file.
    let (_folder, path) = copy_with(case, |_| {});
    let member = path
        .with_file_name("members")
        .join("2024010100/complete.grib");
    let mut bytes = std::fs::read(&member).expect("member");
    let middle = bytes.len() / 2;
    bytes[middle] ^= 1;
    std::fs::write(&member, bytes).expect("member");
    let mut source = PreparedDatasetSource::open(&path).expect("declaration");
    let error = decoder_error(&mut source);
    assert!(
        matches!(error, PreparedAnalysisError::SourceIdentity { .. }),
        "{error}"
    );
}
