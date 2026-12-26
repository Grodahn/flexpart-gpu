//! #312 diagnostic: attribute the prepared U/V remap residuals on the frozen M1 support.
//!
//! Research only. The unchanged production shader runs on the frozen original and
//! candidate operands, and one dispatch per operation exposes its binary32 graph.
//! No result of this harness enters the production path.
#[path = "support/gpu_context.rs"]
mod gpu_context;

use flexpart_gpu::{
    gpu::{
        download_buffer_typed, shared_height::SHARED_HEIGHT_SHADER, vertical::sha256_hex,
        GpuAdapterEvidence, GpuContext,
    },
    meteorology::{
        vertical::{reconstruct_vertical_geometry, VerticalRuntimeView},
        FieldId, Snapshot,
    },
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{fs, path::PathBuf, thread};
use wgpu::util::DeviceExt;

const STAGES: &str = include_str!("../scripts/etex/v_remap_312/stages.wgsl");
const STAGE_ENTRIES: [&str; 5] = ["bracket", "difference", "product", "numerator", "quotient"];
const MEMBERS: [&str; 3] = ["1994102321", "1994102400", "1994102403"];
const COLUMNS: [[usize; 2]; 4] = [[24, 20], [24, 21], [25, 20], [25, 21]];
/// Column selected by the device initializer at the first analysis (#272).
const INITIALIZER: [usize; 2] = [44, 0];
const NX: usize = 65;
const CELLS: usize = NX * 41;
const LEVELS: usize = 138;
const LANES: usize = MEMBERS.len() * COLUMNS.len();
const WORDS: usize = 20;
/// Height origins: original, candidate, candidate with q narrowed through binary64.
const ORIGINS: usize = 3;

/// The same document read as binary64, before any narrowing to binary32.
#[derive(Deserialize)]
struct WideSnapshot {
    fields: Vec<WideField>,
}
#[derive(Deserialize)]
struct WideField {
    id: FieldId,
    values: Vec<f64>,
}

struct HostMember {
    parsed_q: Vec<f32>,
    narrowed_q: Vec<f32>,
    parsed_t: Vec<f32>,
    /// Centers bottom up with ground: parsed then narrowed, per observed column.
    heights: [Vec<f32>; 2],
    initializer: [Vec<f32>; 2],
    census: Value,
}

fn column(values: &[f32], [x, y]: [usize; 2]) -> impl Iterator<Item = f32> + '_ {
    values.iter().skip(y * NX + x).step_by(CELLS).rev().copied()
}

fn words_of(bytes: &[u8]) -> Vec<f32> {
    let word = |chunk: &[u8]| f32::from_le_bytes(chunk.try_into().unwrap());
    bytes.chunks_exact(4).map(word).collect()
}

/// AGL centers bottom up with the artificial ground, read through the #30 runtime boundary.
fn profile(view: VerticalRuntimeView<'_>, [x, y]: [usize; 2]) -> Vec<f32> {
    let center = |z| view.level(x, y, z).unwrap().height_agl_m;
    std::iter::once(0.0)
        .chain((0..LEVELS - 1).rev().map(center))
        .collect()
}

/// Production JSON admission and #30 geometry, repeated with q narrowed as in the native decoder.
fn host_member(bytes: &[u8]) -> HostMember {
    let mut snapshot: Snapshot = serde_json::from_slice(bytes).unwrap();
    let wide: WideSnapshot = serde_json::from_slice(bytes).unwrap();
    let mut census = serde_json::Map::new();
    let mut narrowed_q = Vec::new();
    for (field, wide) in snapshot.fields.iter().zip(&wide.fields) {
        assert_eq!(field.id, wide.id);
        #[allow(clippy::cast_possible_truncation)]
        let narrowed: Vec<f32> = wide.values.iter().map(|&value| value as f32).collect();
        let distance = |(a, b): (&f32, &f32)| a.to_bits().abs_diff(b.to_bits());
        let distances = field.values.iter().zip(&narrowed).map(distance);
        census.insert(
            serde_json::to_value(field.id)
                .unwrap()
                .as_str()
                .unwrap()
                .into(),
            json!({"values": narrowed.len(), "differing": distances.clone().filter(|&d| d != 0).count(),
                   "max_ulp": distances.max()}),
        );
        if field.id == FieldId::SpecificHumidity {
            narrowed_q = narrowed;
        }
    }
    let find = |snapshot: &Snapshot, id| {
        snapshot
            .fields
            .iter()
            .position(|field| field.id == id)
            .unwrap()
    };
    let q = find(&snapshot, FieldId::SpecificHumidity);
    let t = find(&snapshot, FieldId::Temperature);
    let gather = |values: &[f32]| COLUMNS.iter().flat_map(|&c| column(values, c)).collect();
    let parsed_q = gather(&snapshot.fields[q].values);
    let parsed_t = gather(&snapshot.fields[t].values);
    let observed_q = gather(&narrowed_q);
    let parsed = reconstruct_vertical_geometry(&snapshot).unwrap();
    snapshot.fields[q].values = narrowed_q;
    let narrowed = reconstruct_vertical_geometry(&snapshot).unwrap();
    let views = [&parsed, &narrowed].map(|geometry| geometry.runtime_view().unwrap());
    HostMember {
        parsed_q,
        narrowed_q: observed_q,
        parsed_t,
        heights: views.map(|view| {
            COLUMNS
                .iter()
                .flat_map(|&cell| profile(view, cell))
                .collect()
        }),
        initializer: views.map(|view| profile(view, INITIALIZER)),
        census: census.into(),
    }
}

fn buffer(ctx: &GpuContext, contents: &[u8], usage: wgpu::BufferUsages) -> wgpu::Buffer {
    ctx.device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("#312 operand"),
            contents,
            usage: usage | wgpu::BufferUsages::COPY_SRC,
        })
}

fn pipeline(
    ctx: &GpuContext,
    module: &wgpu::ShaderModule,
    entry: &str,
    layouts: &[&wgpu::BindGroupLayout],
) -> wgpu::ComputePipeline {
    let layouts: Vec<_> = layouts.iter().copied().map(Some).collect();
    let layout = ctx
        .device
        .create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: None,
            bind_group_layouts: &layouts,
            immediate_size: 0,
        });
    ctx.device
        .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
            label: Some(entry),
            layout: Some(&layout),
            module,
            entry_point: Some(entry),
            compilation_options: wgpu::PipelineCompilationOptions::default(),
            cache: None,
        })
}

/// `kinds`: 'r' read-only storage, 'w' writable storage, 'u' uniform.
fn layout(ctx: &GpuContext, kinds: &str) -> wgpu::BindGroupLayout {
    let entries: Vec<_> = kinds
        .chars()
        .zip(0_u32..)
        .map(|(kind, binding)| wgpu::BindGroupLayoutEntry {
            binding,
            visibility: wgpu::ShaderStages::COMPUTE,
            ty: wgpu::BindingType::Buffer {
                ty: if kind == 'u' {
                    wgpu::BufferBindingType::Uniform
                } else {
                    wgpu::BufferBindingType::Storage {
                        read_only: kind == 'r',
                    }
                },
                has_dynamic_offset: false,
                min_binding_size: None,
            },
            count: None,
        })
        .collect();
    ctx.device
        .create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: None,
            entries: &entries,
        })
}

fn group(
    ctx: &GpuContext,
    layout: &wgpu::BindGroupLayout,
    buffers: &[&wgpu::Buffer],
) -> wgpu::BindGroup {
    let entries: Vec<_> = buffers
        .iter()
        .zip(0_u32..)
        .map(|(buffer, binding)| wgpu::BindGroupEntry {
            binding,
            resource: buffer.as_entire_binding(),
        })
        .collect();
    ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: None,
        layout,
        entries: &entries,
    })
}

/// Run the production shader and the staged graph for every target x native-height pair.
async fn device_matrix(
    ctx: &GpuContext,
    targets: &[f32],
    heights: &[f32],
    native: &[f32],
    ps: &[f32],
) -> (Vec<f32>, Vec<u32>) {
    let storage = wgpu::BufferUsages::STORAGE;
    let production = ctx.load_shader("production shared-height U/V", SHARED_HEIGHT_SHADER);
    let staged = ctx.load_shader("#312 staged graph", STAGES);
    let resources = layout(ctx, "rwwwww");
    let empty = layout(ctx, "");
    let uniform = layout(ctx, "u");
    let stage_layout = layout(ctx, "rrwu");
    let production = pipeline(ctx, &production, "main", &[&resources, &empty, &uniform]);
    let staged = STAGE_ENTRIES.map(|entry| pipeline(ctx, &staged, entry, &[&stage_layout]));
    let parameters = buffer(
        ctx,
        bytemuck::cast_slice(&[u32::try_from(LANES).unwrap(), 138, 0, 0]),
        wgpu::BufferUsages::UNIFORM,
    );
    let words = LANES * LEVELS;
    let (mut values, mut stages) = (Vec::new(), Vec::new());
    for target in targets.chunks_exact(LEVELS) {
        for origin in heights.chunks_exact(words) {
            let mut lanes = vec![[0.0_f32; 4]; words];
            for lane in 0..LANES {
                for level in 0..LEVELS {
                    let wind = |c: usize| native[(lane * 2 + c) * LEVELS + level];
                    lanes[level * LANES + lane] =
                        [origin[lane * LEVELS + level], wind(0), wind(1), ps[lane]];
                }
            }
            let native_buffer = buffer(ctx, bytemuck::cast_slice(&lanes), storage);
            let target_buffer = buffer(ctx, bytemuck::cast_slice(target), storage);
            let ready = buffer(ctx, bytemuck::cast_slice(&[2_u32, 0]), storage);
            let blank = vec![0_u32; words * WORDS];
            let outputs = [words, words, LANES]
                .map(|n| buffer(ctx, bytemuck::cast_slice(&blank[..n]), storage));
            let stage_words = buffer(ctx, bytemuck::cast_slice(&blank), storage);
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            {
                let mut pass = encoder.begin_compute_pass(&Default::default());
                pass.set_pipeline(&production);
                pass.set_bind_group(
                    0,
                    &group(
                        ctx,
                        &resources,
                        &[
                            &native_buffer,
                            &target_buffer,
                            &ready,
                            &outputs[0],
                            &outputs[1],
                            &outputs[2],
                        ],
                    ),
                    &[],
                );
                pass.set_bind_group(1, &group(ctx, &empty, &[]), &[]);
                pass.set_bind_group(2, &group(ctx, &uniform, &[&parameters]), &[]);
                pass.dispatch_workgroups(1, 1, 1);
            }
            for stage in &staged {
                let mut pass = encoder.begin_compute_pass(&Default::default());
                pass.set_pipeline(stage);
                pass.set_bind_group(
                    0,
                    &group(
                        ctx,
                        &stage_layout,
                        &[&native_buffer, &target_buffer, &stage_words, &parameters],
                    ),
                    &[],
                );
                pass.dispatch_workgroups(3, 3, 1);
            }
            ctx.queue.submit(Some(encoder.finish()));
            let status: Vec<u32> = download_buffer_typed(ctx, &outputs[2], LANES, "#312 status")
                .await
                .unwrap();
            assert!(status.iter().all(|&word| word == 2), "{status:?}");
            for output in &outputs[..2] {
                let field: Vec<f32> = download_buffer_typed(ctx, output, words, "#312 wind")
                    .await
                    .unwrap();
                values.extend(
                    (0..LANES).flat_map(|lane| field.iter().skip(lane).step_by(LANES).copied()),
                );
            }
            stages.extend(
                download_buffer_typed::<u32>(ctx, &stage_words, words * WORDS, "#312 stages")
                    .await
                    .unwrap(),
            );
        }
    }
    (values, stages)
}

fn directory(name: &str) -> PathBuf {
    std::env::var_os(name)
        .unwrap_or_else(|| panic!("missing {name}"))
        .into()
}

#[test]
#[ignore = "requires the #312 staged operands, hashed ERA5 members and a Vulkan adapter"]
fn test_m1_v_remap_attribution_matrix() {
    let [operands, members, output] =
        ["OPERANDS", "MEMBERS", "OUTPUT"].map(|n| directory(&format!("FLEXPART_312_{n}")));
    let operand_bytes = fs::read(operands.join("device-operands.f32")).unwrap();
    let staged: Vec<f32> = words_of(&operand_bytes);
    let words = LANES * LEVELS;
    assert_eq!(staged.len(), 2 * LEVELS + 4 * words + LANES);
    let (targets, rest) = staged.split_at(2 * LEVELS);
    let (heights, rest) = rest.split_at(2 * words);
    let (native, ps) = rest.split_at(2 * words);

    let member_bytes = MEMBERS.map(|name| fs::read(members.join(format!("{name}.json"))).unwrap());
    let manifest: Value =
        serde_json::from_slice(&fs::read(members.join("members.json")).unwrap()).unwrap();
    let host = thread::scope(|scope| {
        member_bytes
            .each_ref()
            .map(|bytes| scope.spawn(move || (sha256_hex(bytes), host_member(bytes))))
            .map(|worker| worker.join().unwrap())
    });
    for ((hash, _), name) in host.iter().zip(MEMBERS) {
        assert_eq!(manifest[name]["candidate_snapshot_sha256"], *hash);
    }
    let join = |select: fn(&HostMember) -> &Vec<f32>| -> Vec<f32> {
        host.iter()
            .flat_map(|(_, member)| select(member))
            .copied()
            .collect()
    };
    let parsed = join(|member| &member.heights[0]);
    let narrowed = join(|member| &member.heights[1]);
    // The host replay must be the frozen candidate geometry before any substitution counts.
    assert_eq!(parsed, heights[words..], "host geometry differs from #325");
    assert_eq!(host[0].1.initializer[0], targets[LEVELS..], "host target");
    let targets = [targets, &host[0].1.initializer[1]].concat();
    let heights = [heights, &narrowed].concat();

    let device = pollster::block_on(async {
        let ctx = gpu_context::open().unwrap();
        let scope = ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
        let first = device_matrix(&ctx, &targets, &heights, native, ps).await;
        let second = device_matrix(&ctx, &targets, &heights, native, ps).await;
        assert!(scope.pop().await.is_none());
        let bits = |v: &[f32]| v.iter().map(|x| x.to_bits()).collect::<Vec<_>>();
        assert!(
            bits(&first.0) == bits(&second.0) && first.1 == second.1,
            "unstable device"
        );
        (first, json!(GpuAdapterEvidence::from_context(&ctx)))
    });
    let ((values, stages), adapter) = device;
    assert_eq!(values.len(), ORIGINS * ORIGINS * 2 * words);
    fs::create_dir(&output).unwrap();
    let mut files = serde_json::Map::new();
    let host_words = [
        ("parsed-t.f32", join(|member| &member.parsed_t)),
        ("parsed-q.f32", join(|member| &member.parsed_q)),
        ("narrowed-q.f32", join(|member| &member.narrowed_q)),
        ("targets.f32", targets),
        ("heights.f32", heights),
        ("production-uv.f32", values),
    ];
    for (name, bytes) in host_words
        .iter()
        .map(|(name, values)| (*name, bytemuck::cast_slice::<f32, u8>(values)))
        .chain([("stages.u32", bytemuck::cast_slice::<u32, u8>(&stages))])
    {
        fs::write(output.join(name), bytes).unwrap();
        files.insert(name.into(), sha256_hex(bytes).into());
    }
    let report = json!({
        "schema": "flexpart-gpu.v-remap-312-device.v1", "adapter": adapter, "outputs_sha256": files,
        "operands_sha256": sha256_hex(&operand_bytes),
        "members_sha256": host.iter().map(|(hash, _)| hash).collect::<Vec<_>>(),
        "json_narrowing_census": MEMBERS.iter().zip(&host)
            .map(|(name, (_, member))| ((*name).to_string(), member.census.clone()))
            .collect::<serde_json::Map<_, _>>(),
        "executable_sha256": sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
        "shader_sha256": {"shared_height_uv": sha256_hex(SHARED_HEIGHT_SHADER.as_bytes()),
                          "stages": sha256_hex(STAGES.as_bytes())},
        "repeat_dispatch_identical": true,
    });
    fs::write(
        output.join("device.json"),
        serde_json::to_vec_pretty(&report).unwrap(),
    )
    .unwrap();
}
