//! Opt-in #313 observations for the W slope attribution on frozen diagnostic operands.
//!
//! The device probe dispatches the unmodified production slope shader on 3x3 stencils, so each
//! wind column owns its neighbours and one factor can change alone. The host probe reads the
//! operands of the candidate height integration. Neither probe is a production path; staging,
//! scoring and the original side live in `scripts/etex/w_slope_313/`.

use bytemuck::{Pod, Zeroable};
use flexpart_gpu::constants::{GA, R_AIR};
use flexpart_gpu::gpu::{
    buffers::download_buffer_typed, shared_height_w::W_SLOPE_SHADER, vertical::sha256_hex,
    GpuAdapterEvidence, GpuContext,
};
use flexpart_gpu::meteorology::{
    vertical::reconstruct_vertical_geometry, FieldId, Snapshot, VerticalOrdering,
};
use serde_json::{json, Value};
use std::{fs, io::Write, path::Path, path::PathBuf};
use wgpu::util::DeviceExt;

const MEMBERS: [&str; 3] = ["1994102321", "1994102400", "1994102403"];
/// Geometry cells in support order, southwest zero-based (x, y).
const CELLS: [[usize; 2]; 12] = [
    [23, 20],
    [23, 21],
    [24, 19],
    [24, 20],
    [24, 21],
    [24, 22],
    [25, 19],
    [25, 20],
    [25, 21],
    [25, 22],
    [26, 20],
    [26, 21],
];
/// Positions of the four wind columns inside `CELLS`.
const CENTRES: [usize; 4] = [3, 4, 7, 8];
const LEVELS: usize = 138;
const STENCIL: usize = 9;
const SCENARIOS: usize = 32;
/// Zero, X, Y and full correction on remapped W, then X and Y on zero W.
const CONTROLS: [([u32; 2], bool); 6] = [
    ([0, 0], true),
    ([1, 0], true),
    ([0, 1], true),
    ([1, 1], true),
    ([1, 0], false),
    ([0, 1], false),
];
/// Intermediates exposed by the instrumented shader copy, in lane order.
const LANES: [&str; 15] = [
    "f32(upper_index)",
    "dz1",
    "dz2",
    "dz",
    "slope_x_lower",
    "slope_x_upper",
    "slope_y_lower",
    "slope_y_upper",
    "slope_x",
    "slope_y",
    "dxconst",
    "dyconst",
    "inverse_latitude_cosine",
    "x_contribution",
    "y_contribution",
];

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct Parameters {
    grid: [u32; 4],
    geometry: [f32; 4],
    enabled: [u32; 4],
}

fn directory(name: &str) -> PathBuf {
    PathBuf::from(std::env::var_os(name).unwrap_or_else(|| panic!("{name} is required")))
}

fn create(path: &Path, bytes: &[u8]) {
    fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .and_then(|mut file| file.write_all(bytes))
        .unwrap_or_else(|error| panic!("{}: {error}", path.display()));
}

fn floats(path: &Path, count: usize) -> Vec<f32> {
    let bytes = fs::read(path).unwrap_or_else(|error| panic!("{}: {error}", path.display()));
    assert_eq!(bytes.len(), 4 * count, "{}", path.display());
    let mut values = vec![0.0; count];
    bytemuck::cast_slice_mut(&mut values).copy_from_slice(&bytes);
    values
}

/// Append intermediate values behind the ordinary output; the calculation text is unchanged.
fn instrumented_shader() -> String {
    let anchor = "            output[index]=value;\n";
    let source = W_SLOPE_SHADER.replace("\r\n", "\n");
    assert_eq!(source.matches(anchor).count(), 1, "slope shader changed");
    let stores: String = LANES
        .iter()
        .enumerate()
        .map(|(lane, expression)| {
            format!(
                "            output[{}u*params.levels*columns+index]={expression};\n",
                lane + 1
            )
        })
        .collect();
    source.replace(anchor, &format!("{anchor}{stores}"))
}

#[test]
fn test_w_slope_instrumentation_only_adds_stores() {
    let instrumented = instrumented_shader();
    let original: Vec<_> = W_SLOPE_SHADER.lines().collect();
    let kept: Vec<_> = instrumented
        .lines()
        .filter(|line| !line.contains("u*params.levels*columns+index]="))
        .collect();
    assert_eq!(kept, original);
    assert_eq!(
        instrumented.lines().count(),
        original.len() + LANES.len(),
        "every lane is stored once"
    );
}

/// One role's staged operands: target, native centre heights and [U, V, remapped W].
struct Operands<'a> {
    target: &'a [f32],
    heights: &'a [f32],
    winds: &'a [f32],
}

impl<'a> Operands<'a> {
    fn new(words: &'a [f32]) -> Self {
        let (target, rest) = words.split_at(LEVELS);
        let (heights, winds) = rest.split_at(CELLS.len() * LEVELS);
        Self {
            target,
            heights,
            winds,
        }
    }
    fn height(&self, cell: usize) -> &'a [f32] {
        &self.heights[cell * LEVELS..][..LEVELS]
    }
    fn wind(&self, column: usize, quantity: usize) -> &'a [f32] {
        &self.winds[(3 * column + quantity) * LEVELS..][..LEVELS]
    }
}

struct Probe<'a> {
    ctx: &'a GpuContext,
    pipeline: wgpu::ComputePipeline,
}

impl Probe<'_> {
    fn new<'a>(ctx: &'a GpuContext, source: &str) -> Probe<'a> {
        let module = ctx.load_shader("#313 slope", source);
        let pipeline = ctx
            .device
            .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
                label: Some("#313 slope"),
                layout: None,
                module: &module,
                entry_point: Some("main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                cache: None,
            });
        Probe { ctx, pipeline }
    }

    fn storage<T: Pod>(&self, values: &[T]) -> wgpu::Buffer {
        self.ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("#313 operands"),
                contents: bytemuck::cast_slice(values),
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
            })
    }

    /// Run one wind column and return the centre column, including any instrumented lanes.
    async fn run(
        &self,
        stencil: &[wgpu::Buffer; 4],
        initial_w: &[f32],
        latitude_origin: f32,
        enabled: [u32; 2],
        lanes: usize,
    ) -> Vec<f32> {
        let mut output = vec![0.0_f32; STENCIL * LEVELS * (1 + lanes)];
        for (level, &value) in initial_w.iter().enumerate() {
            output[level * STENCIL..][..STENCIL].fill(value);
        }
        let output_buffer = self.storage(&output);
        let target_status = self.storage(&[2_u32]);
        let uv_status = self.storage(&[2_u32; STENCIL]);
        // The slope pass admits columns that completed the remap.
        let status = self.storage(&[1_u32; STENCIL]);
        let uniform = self
            .ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("#313 geometry"),
                contents: bytemuck::bytes_of(&Parameters {
                    grid: [3, 3, u32::try_from(LEVELS).expect("levels"), 0],
                    geometry: [0.25, 0.25, latitude_origin, 0.0],
                    enabled: [enabled[0], enabled[1], 0, 0],
                }),
                usage: wgpu::BufferUsages::UNIFORM,
            });
        let resources: Vec<_> = [
            &stencil[0],
            &stencil[1],
            &stencil[2],
            &stencil[3],
            &target_status,
            &uv_status,
            &output_buffer,
            &status,
        ]
        .into_iter()
        .zip(0_u32..)
        .map(|(buffer, binding)| wgpu::BindGroupEntry {
            binding,
            resource: buffer.as_entire_binding(),
        })
        .collect();
        let geometry = [wgpu::BindGroupEntry {
            binding: 0,
            resource: uniform.as_entire_binding(),
        }];
        let groups = [&[][..], &resources, &geometry]
            .into_iter()
            .zip(0_u32..)
            .map(|(entries, index)| {
                self.ctx
                    .device
                    .create_bind_group(&wgpu::BindGroupDescriptor {
                        label: None,
                        layout: &self.pipeline.get_bind_group_layout(index),
                        entries,
                    })
            })
            .collect::<Vec<_>>();
        let mut encoder = self
            .ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        {
            let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor::default());
            pass.set_pipeline(&self.pipeline);
            for (group, index) in groups.iter().zip(0_u32..) {
                pass.set_bind_group(index, group, &[]);
            }
            pass.dispatch_workgroups(1, 1, 1);
        }
        self.ctx.queue.submit(Some(encoder.finish()));
        let completed: Vec<u32> = download_buffer_typed(self.ctx, &status, STENCIL, "status")
            .await
            .expect("status readback");
        assert_eq!(completed[4], 2, "slope pass rejected the wind column");
        let values: Vec<f32> =
            download_buffer_typed(self.ctx, &output_buffer, output.len(), "corrected W")
                .await
                .expect("W readback");
        values.iter().skip(4).step_by(STENCIL).copied().collect()
    }
}

/// Bits 1/2/4/8/16 take neighbour heights, centre heights, target, U/V and remapped W
/// from the candidate; clear bits keep the original operand.
async fn factor_matrix(
    probe: &Probe<'_>,
    traced: &Probe<'_>,
    words: &[f32],
) -> (Vec<f32>, Vec<f32>) {
    let (original, candidate) = words.split_at(words.len() / 2);
    let roles = [Operands::new(original), Operands::new(candidate)];
    let (mut results, mut traces) = (Vec::new(), Vec::new());
    for scenario in 0..SCENARIOS {
        let role = |bit: usize| &roles[(scenario >> bit) & 1];
        for (column, &centre) in CENTRES.iter().enumerate() {
            let [x, y] = CELLS[centre];
            let mut native = vec![[0.0_f32; 4]; STENCIL * LEVELS];
            for slot in 0..STENCIL {
                let position = [x + slot % 3 - 1, y + slot / 3 - 1];
                let neighbour = slot % 2 == 1;
                // Corners are never read by the centre column; keep them a valid profile.
                let height = if neighbour {
                    let cell = CELLS.iter().position(|cell| *cell == position);
                    role(0).height(cell.expect("complete stencil"))
                } else {
                    role(1).height(centre)
                };
                for (level, &value) in height.iter().enumerate() {
                    native[level * STENCIL + slot][0] = value;
                }
            }
            let spread = |values: &[f32]| -> Vec<f32> {
                values.iter().flat_map(|&value| [value; STENCIL]).collect()
            };
            let stencil = [
                probe.storage(&native),
                probe.storage(&spread(role(3).wind(column, 0))),
                probe.storage(&spread(role(3).wind(column, 1))),
                probe.storage(role(2).target),
            ];
            let remapped = role(4).wind(column, 2);
            // Multiples of 0.25 degrees are exact, so the shader sees the production latitude.
            #[allow(clippy::cast_precision_loss)]
            let origin = 43.0 + (y - 1) as f32 * 0.25;
            for (enabled, with_w) in CONTROLS {
                let initial = if with_w { remapped } else { &[0.0; LEVELS][..] };
                results.extend(probe.run(&stencil, initial, origin, enabled, 0).await);
            }
            if scenario == 0 || scenario == SCENARIOS - 1 {
                let full = &results[results.len() - 3 * LEVELS..][..LEVELS];
                let trace = traced
                    .run(&stencil, remapped, origin, [1, 1], LANES.len())
                    .await;
                assert!(
                    trace[..LEVELS]
                        .iter()
                        .zip(full)
                        .all(|(a, b)| a.to_bits() == b.to_bits()),
                    "instrumentation changed the corrected W"
                );
                traces.extend_from_slice(&trace[LEVELS..]);
            }
        }
    }
    (results, traces)
}

fn bytes(values: &[f32]) -> Vec<u8> {
    values
        .iter()
        .flat_map(|value| value.to_le_bytes())
        .collect()
}

#[test]
#[ignore = "requires staged #313 operands and Vulkan hardware"]
fn test_w_slope_factor_matrix_on_device() {
    let operands = directory("FLEXPART_313_OPERANDS");
    let out = directory("FLEXPART_313_DEVICE");
    pollster::block_on(async {
        let ctx = GpuContext::new().await.expect("GPU context");
        let adapter = GpuAdapterEvidence::from_context(&ctx);
        assert!(!ctx.is_software_adapter(), "hardware adapter required");
        let instrumented = instrumented_shader();
        ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
        let probe = Probe::new(&ctx, W_SLOPE_SHADER);
        let traced = Probe::new(&ctx, &instrumented);
        let mut outputs = serde_json::Map::new();
        for member in MEMBERS {
            let path = operands.join(format!("{member}.operands.f32"));
            let words = floats(&path, 2 * LEVELS * (1 + CELLS.len() + 3 * CENTRES.len()));
            let (matrix, trace) = factor_matrix(&probe, &traced, &words).await;
            for (kind, values) in [("matrix", matrix), ("trace", trace)] {
                let name = format!("{member}.{kind}.f32");
                let raw = bytes(&values);
                create(&out.join(&name), &raw);
                outputs.insert(name, json!(sha256_hex(&raw)));
            }
        }
        assert!(ctx.device.pop_error_scope().await.is_none());
        let report = json!({
            "adapter": adapter,
            "calculation_path": "wgsl_device",
            "executable_sha256": sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
            "shader_sha256": sha256_hex(W_SLOPE_SHADER.as_bytes()),
            "instrumented_shader_sha256": sha256_hex(instrumented.as_bytes()),
            "lanes": LANES,
            "outputs_sha256": outputs,
        });
        create(&out.join("device.json"), report.to_string().as_bytes());
    });
}

/// Replays one column of `model_levels.rs` to expose operands; the caller checks every height.
fn integrate(pressure: &[f32], tv: &[f32]) -> [Vec<f32>; 3] {
    let (mut height, mut log_pressure, mut log_tv) = (vec![0.0], vec![0.0], vec![0.0]);
    for level in 1..LEVELS {
        let ratio = (pressure[level - 1] / pressure[level]).ln();
        let ratio_tv = (tv[level] / tv[level - 1]).ln();
        let change = tv[level] - tv[level - 1];
        let scale = R_AIR / GA;
        let thickness = if change.abs() > 0.2 {
            scale * ratio * change / ratio_tv
        } else {
            scale * ratio * tv[level]
        };
        height.push(height[level - 1] + thickness);
        log_pressure.push(ratio);
        log_tv.push(ratio_tv);
    }
    [height, log_pressure, log_tv]
}

#[test]
#[ignore = "requires the staged ERA5 members"]
fn test_w_slope_height_operands_on_host() {
    let staged = directory("FLEXPART_313_MEMBERS");
    let out = directory("FLEXPART_313_THERMO");
    let lock: Value = serde_json::from_slice(
        &fs::read(
            Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("fixtures/etex/m1-rebaseline-11.2-v1/candidate/wind-294-candidate.json"),
        )
        .unwrap(),
    )
    .unwrap();
    for (index, member) in MEMBERS.iter().enumerate() {
        let raw = fs::read(staged.join(format!("{member}.json"))).unwrap();
        assert_eq!(
            lock["input"]["staged_members"][index]["candidate_snapshot_sha256"],
            sha256_hex(&raw),
            "foreign member {member}"
        );
        let snapshot: Snapshot = serde_json::from_slice(&raw).unwrap();
        assert_eq!(
            snapshot.vertical_coordinate.ordering,
            VerticalOrdering::Increasing
        );
        let geometry = reconstruct_vertical_geometry(&snapshot).unwrap();
        let view = geometry.runtime_view().unwrap();
        let field = |id: FieldId| {
            let found = snapshot.fields.iter().find(|field| field.id == id);
            &found.expect("required field").values
        };
        let mut words = Vec::new();
        for [x, y] in CELLS {
            let cell = y * 65 + x;
            let native = |id: FieldId| -> Vec<f32> {
                let mut column = vec![0.0];
                column.extend(field(id).iter().skip(cell).step_by(65 * 41).rev());
                column
            };
            let temperature = native(FieldId::Temperature);
            let humidity = native(FieldId::SpecificHumidity);
            let surface = field(FieldId::SurfacePressure)[cell];
            let mut pressure = vec![surface];
            let mut observed = vec![0.0];
            for level in (0..LEVELS - 1).rev() {
                let point = view.level(x, y, level).unwrap();
                pressure.push(point.pressure_pa);
                observed.push(point.height_agl_m);
            }
            let mut tv: Vec<f32> = temperature
                .iter()
                .zip(&humidity)
                .map(|(t, q)| t * (1.0 + 0.608 * q))
                .collect();
            // The integration keeps its ground value private; the height check covers the replay.
            let t2m = field(FieldId::Temperature2m)[cell];
            let td2m = field(FieldId::Dewpoint2m)[cell];
            tv[0] = surface_tv(t2m, td2m, surface);
            let [height, log_pressure, log_tv] = integrate(&pressure, &tv);
            assert!(
                height
                    .iter()
                    .zip(&observed)
                    .all(|(a, b)| a.to_bits() == b.to_bits()),
                "{member} ({x},{y}): replay differs from the production heights"
            );
            words.extend([surface, t2m, td2m, tv[0]]);
            for lane in [
                &temperature,
                &humidity,
                &pressure,
                &tv,
                &height,
                &log_pressure,
                &log_tv,
            ] {
                words.extend_from_slice(lane);
            }
        }
        create(&out.join(format!("{member}.thermo.f32")), &bytes(&words));
    }
}

/// Goff-Gratch ground value of `model_levels.rs`, needed only to expose operands.
#[allow(clippy::approx_constant)] // The pinned qvsat_mod.f90 literal, not LOG10_E.
fn surface_tv(t2m: f32, td2m: f32, pressure: f32) -> f32 {
    let y = 373.16 / td2m;
    let mut exponent = -7.90298 * (y - 1.0);
    exponent += 5.02808 * 0.43429 * y.ln();
    let c = -1.3816 * (10.0_f32.powf((1.0 - 1.0 / y) * 11.344) - 1.0) / 10.0_f32.powi(7);
    let d = 8.1328 * (10.0_f32.powf((1.0 - y) * 3.49149) - 1.0) / 10.0_f32.powi(3);
    exponent += c + d;
    let vapour_pressure = 101_324.6 * 10.0_f32.powf(exponent);
    t2m * (1.0 + 0.378 * vapour_pressure / pressure)
}
