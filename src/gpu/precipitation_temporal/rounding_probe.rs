//! Device probe that attributes the f32 rounding of the #119 kernel (#306).
//!
//! The kernel and the pinned original evaluate the same expression in the same order:
//! `(r0*dt2 + r1*dt1) / (dt/3)`. This probe runs every step alone, on operands that the host
//! rounded to nearest-even, and names the steps in which the adapter differs from IEEE 754.
//! It also records the real #87 -> #119 passes for the ten original control lanes.
//!
//! The assertions use existing contracts only: the #71 policy for a rate, and the accuracy that
//! WGSL section 15.7.4 requires of a single operation. An exact difference is recorded and is
//! never a failure by itself.

use serde_json::{json, Value};

use super::*;
use crate::{
    gpu::{precipitation_members::member_matches_oracle, GpuAdapterEvidence},
    meteorology::HorizontalGrid,
    physics::PhiloxRng,
};

const PROBE_SHADER: &str = include_str!("rounding_probe.wgsl");
/// WGSL 15.7.4: accuracy of f32 `x / y` for a normal `|y|` in `[2^-126, 2^126]`.
const WGSL_DIVISION_ULP: f64 = 2.5;
const REPEATS: usize = 3;
const GENERATED_ITEMS: usize = 16_384;
/// Sampled position of the `rain-layer-fields` control; all #87 weights are dyadic.
const CONTROL_POSITION: (f64, f64) = (1.25, 0.5);
/// `(elapsed seconds, [LSP, CP])` of the pinned original `arithmetic-control`, bracket 3600 s.
const CONTROLS: [(i32, [f32; 2]); 5] = [
    (0, [9.75, 1.5]),
    (900, [84.75, 2.25]),
    (1800, [159.75, 3.0]),
    (2700, [234.75, 3.75]),
    (3600, [309.75, 4.5]),
];
const CONTROL_BRACKET_SECONDS: i32 = 3600;

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct Item {
    r0: f32,
    r1: f32,
    dt1: f32,
    dt2: f32,
    dt: f32,
    left: f32,
    right: f32,
    numerator: f32,
    dtt: f32,
    pad: [f32; 3],
}

impl Item {
    /// Operands with every intermediate value rounded to nearest-even by the host.
    #[allow(clippy::cast_precision_loss)]
    fn new(r0: f32, r1: f32, elapsed: i32, bracket: i32) -> Self {
        let (dt1, dt2, dt) = (elapsed as f32, (bracket - elapsed) as f32, bracket as f32);
        let (left, right) = (r0 * dt2, r1 * dt1);
        Self {
            r0,
            r1,
            dt1,
            dt2,
            dt,
            left,
            right,
            numerator: left + right,
            dtt: dt / 3.0,
            pad: [0.0; 3],
        }
    }
}

fn hex(value: f32) -> String {
    format!("0x{:08x}", value.to_bits())
}

/// Signed distance in f32 steps; both values are positive and finite.
fn ulp_steps(candidate: f32, reference: f32) -> i64 {
    assert!(candidate.is_finite() && candidate > 0.0 && reference > 0.0);
    i64::from(candidate.to_bits()) - i64::from(reference.to_bits())
}

/// Distance from the exact value `exact` in units of the f32 spacing at that value.
fn ulp_error(candidate: f32, exact: f64) -> f64 {
    let exponent = exact.abs().log2().floor();
    (f64::from(candidate) - exact).abs() / (exponent - 23.0).exp2()
}

/// `1/d` rounded toward zero instead of to nearest.
#[allow(clippy::cast_possible_truncation)]
fn reciprocal_toward_zero(divisor: f32) -> f32 {
    let exact = 1.0 / f64::from(divisor);
    let nearest = exact as f32;
    if f64::from(nearest) > exact {
        f32::from_bits(nearest.to_bits() - 1)
    } else {
        nearest
    }
}

/// `wgpu` version of the build, from the lock file.
fn wgpu_version() -> String {
    include_str!("../../../Cargo.lock")
        .lines()
        .skip_while(|line| *line != "name = \"wgpu\"")
        .nth(1)
        .and_then(|line| line.strip_prefix("version = "))
        .expect("locked wgpu version")
        .trim_matches('"')
        .to_owned()
}

fn storage(ctx: &GpuContext, contents: &[u8]) -> wgpu::Buffer {
    ctx.device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("rounding_probe_items"),
            contents,
            usage: wgpu::BufferUsages::STORAGE,
        })
}

struct Probe<'ctx> {
    ctx: &'ctx GpuContext,
    shader: wgpu::ShaderModule,
    layout: wgpu::BindGroupLayout,
}

impl<'ctx> Probe<'ctx> {
    fn new(ctx: &'ctx GpuContext) -> Self {
        let entries = [true, false].map(|read_only| wgpu::BindGroupLayoutEntry {
            binding: u32::from(!read_only),
            visibility: wgpu::ShaderStages::COMPUTE,
            ty: wgpu::BindingType::Buffer {
                ty: wgpu::BufferBindingType::Storage { read_only },
                has_dynamic_offset: false,
                min_binding_size: None,
            },
            count: None,
        });
        Self {
            ctx,
            shader: ctx.load_shader("rounding_probe", PROBE_SHADER),
            layout: ctx
                .device
                .create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                    label: Some("rounding_probe"),
                    entries: &entries,
                }),
        }
    }

    /// Run one step `REPEATS` times; returns the first values and whether all runs agree bitwise.
    fn run(&self, step: &str, items: &[Item]) -> (Vec<f32>, bool) {
        let device = &self.ctx.device;
        let pipeline = self
            .ctx
            .create_compute_pipeline(step, &self.shader, step, &[&self.layout]);
        let input = storage(self.ctx, bytemuck::cast_slice(items));
        let runs: Vec<Vec<f32>> = (0..REPEATS)
            .map(|_| {
                let output = device.create_buffer(&wgpu::BufferDescriptor {
                    label: Some("rounding_probe_results"),
                    size: (items.len() * 4) as u64,
                    usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
                    mapped_at_creation: false,
                });
                let bindings = device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some("rounding_probe"),
                    layout: &self.layout,
                    entries: &[
                        wgpu::BindGroupEntry {
                            binding: 0,
                            resource: input.as_entire_binding(),
                        },
                        wgpu::BindGroupEntry {
                            binding: 1,
                            resource: output.as_entire_binding(),
                        },
                    ],
                });
                let mut encoder = device.create_command_encoder(&Default::default());
                {
                    let mut pass = encoder.begin_compute_pass(&Default::default());
                    pass.set_pipeline(&pipeline);
                    pass.set_bind_group(0, &bindings, &[]);
                    let groups = u32::try_from(items.len().div_ceil(64)).expect("groups");
                    pass.dispatch_workgroups(groups, 1, 1);
                }
                self.ctx.queue.submit(Some(encoder.finish()));
                pollster::block_on(download_buffer_typed(
                    self.ctx,
                    &output,
                    items.len(),
                    "rounding_probe",
                ))
                .expect("probe readback")
            })
            .collect();
        let bits = |run: &[f32]| run.iter().map(|v| v.to_bits()).collect::<Vec<_>>();
        let repeated = runs.iter().all(|run| bits(run) == bits(&runs[0]));
        (runs[0].clone(), repeated)
    }
}

/// Counts of the signed distance between a device value and a reference value.
fn histogram(candidate: &[f32], reference: &[f32]) -> Value {
    let mut counts = std::collections::BTreeMap::new();
    for (c, r) in candidate.iter().zip(reference) {
        *counts.entry(ulp_steps(*c, *r)).or_insert(0_usize) += 1;
    }
    json!(counts
        .into_iter()
        .map(|(steps, count)| json!([steps, count]))
        .collect::<Vec<_>>())
}

fn generated_items() -> Vec<Item> {
    let mut rng = PhiloxRng::new([306, 119], [0; 4]);
    (0..GENERATED_ITEMS)
        .map(|_| {
            let hours = i32::try_from(rng.next_u32() % 12).expect("hours") + 1;
            let elapsed = i32::try_from(rng.next_u32() % 3600).expect("seconds") * hours;
            // Rates between 0 and 100 mm/h; the offset keeps the numerator positive.
            let [r0, r1] = [0, 1].map(|_| 1e-3 + 100.0 * rng.next_uniform());
            Item::new(r0, r1, elapsed, hours * 3600)
        })
        .collect()
}

/// #87 samples and the #119 rate pair of the production passes for the original control lanes.
fn production_lanes(ctx: &GpuContext) -> Vec<([f32; 4], [f32; 2])> {
    let kernels = PrecipitationTemporalKernels::new(ctx).expect("kernels");
    let snapshot: Value = serde_json::from_str(include_str!(
        "../../../fixtures/vertical/synthetic-column-v1.json"
    ))
    .expect("snapshot");
    let mut grid: HorizontalGrid =
        serde_json::from_value(snapshot["horizontal_grid"].clone()).expect("grid");
    (grid.nx, grid.ny, grid.dx_deg, grid.dy_deg) = (4, 3, 1.0, 1.0);
    let ramp = |start: u8| (start..start + 12).map(f32::from).collect::<Vec<_>>();
    let fields = [ramp(0), ramp(100), vec![0.5; 12], vec![1.5; 12]];
    CONTROLS
        .iter()
        .map(|(elapsed, _)| {
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            let queries = |values: &[f32]| {
                create_horizontal_query_buffers(
                    ctx,
                    &grid,
                    values,
                    HorizontalStaggering::CellCenter,
                    &[CONTROL_POSITION],
                )
                .expect("query")
                .0
            };
            let resources = SampleResources {
                planes: [0, 1, 2, 3].map(|index| SpatialPlane {
                    field: HorizontalFieldBuffers::from_grid_and_values(
                        ctx,
                        &grid,
                        &fields[index],
                        HorizontalStaggering::CellCenter,
                    )
                    .expect("field"),
                    output: create_horizontal_output_buffer(ctx, 1).expect("output"),
                }),
                queries: queries(&fields[0]),
                uniforms: create_horizontal_uniform_buffer(ctx, &grid, 1).expect("uniforms"),
                parameters: ctx
                    .device
                    .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("control_time_parameters"),
                        contents: bytemuck::bytes_of(&TimeParameters {
                            dt1_seconds: *elapsed,
                            dt2_seconds: CONTROL_BRACKET_SECONDS - elapsed,
                            dt_seconds: CONTROL_BRACKET_SECONDS,
                            output_pair: 0,
                        }),
                        usage: wgpu::BufferUsages::UNIFORM,
                    }),
            };
            for (plane, values) in resources.planes.iter().zip(&fields) {
                encode_horizontal_samples(
                    ctx,
                    &plane.field,
                    &queries(values),
                    &plane.output,
                    &resources.uniforms,
                    &kernels.horizontal,
                    &mut encoder,
                )
                .expect("#87");
            }
            let words = |label, count: usize| {
                ctx.device
                    .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some(label),
                        contents: bytemuck::cast_slice(&vec![0_u32; count]),
                        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
                    })
            };
            let (status, rates) = (words("control_status", 1), words("control_rates", 2));
            encode_time(ctx, &kernels, &resources, &rates, &status, &mut encoder);
            ctx.queue.submit(Some(encoder.finish()));
            let read = |buffer: &wgpu::Buffer, len| -> Vec<f32> {
                pollster::block_on(download_buffer_typed(ctx, buffer, len, "control"))
                    .expect("readback")
            };
            assert_eq!(read(&status, 1)[0].to_bits(), 0, "control status");
            let samples = [0, 1, 2, 3].map(|i| read(&resources.planes[i].output.buffer, 1)[0]);
            let rates = read(&rates, 2);
            (samples, [rates[0], rates[1]])
        })
        .collect()
}

/// Every step on its own, against the IEEE 754 result of the same operands.
fn step_report(probe: &Probe, items: &[Item]) -> Value {
    let map = |f: fn(&Item) -> f32| items.iter().map(f).collect::<Vec<f32>>();
    let mut steps = serde_json::Map::new();
    let mut outputs = std::collections::BTreeMap::new();
    let references: [(&str, Vec<f32>); 9] = [
        ("third", map(|i| i.dtt)),
        ("left_product", map(|i| i.left)),
        ("right_product", map(|i| i.right)),
        ("sum", map(|i| i.numerator)),
        ("numerator", map(|i| i.numerator)),
        ("quotient", map(|i| i.numerator / i.dtt)),
        ("reciprocal", map(|i| 1.0 / i.dtt)),
        ("reciprocal_product", map(|i| i.numerator / i.dtt)),
        ("complete", map(|i| i.numerator / i.dtt)),
    ];
    for (step, reference) in references {
        let (values, repeated) = if step.ends_with("_product") && step != "reciprocal_product" {
            // A zero elapsed time gives a zero product; it is exact and has no ULP distance.
            let (values, repeated) = probe.run(step, items);
            for (value, expected) in values.iter().zip(&reference) {
                assert!(*expected > 0.0 || *value == 0.0, "{step}: zero product");
            }
            (values, repeated)
        } else {
            probe.run(step, items)
        };
        let nonzero: (Vec<f32>, Vec<f32>) = values
            .iter()
            .zip(&reference)
            .filter(|(_, r)| **r > 0.0)
            .map(|(v, r)| (*v, *r))
            .unzip();
        steps.insert(
            step.into(),
            json!({
                "ulp_steps_and_counts": histogram(&nonzero.0, &nonzero.1),
                "repeats_bit_identical": repeated,
            }),
        );
        outputs.insert(step, values);
    }
    let agree = |name: &str, expected: &[f32]| {
        outputs[name]
            .iter()
            .zip(expected)
            .filter(|(a, b)| a.to_bits() == b.to_bits())
            .count()
    };
    let device_reciprocal = &outputs["reciprocal"];
    let mut divisors: Vec<u32> = items.iter().map(|i| i.dtt.to_bits()).collect();
    divisors.sort_unstable();
    divisors.dedup();
    // Which formula reproduces the device value, in number of equal bit patterns.
    let models = json!({
        "distinct_divisors": divisors.len(),
        "reciprocal_is_ieee_nearest": agree("reciprocal", &map(|i| 1.0 / i.dtt)),
        "reciprocal_is_rounded_toward_zero":
            agree("reciprocal", &map(|i| reciprocal_toward_zero(i.dtt))),
        "items": items.len(),
        "numerator_is_separate_operations": agree("numerator", &map(|i| i.r0 * i.dt2 + i.r1 * i.dt1)),
        "numerator_is_fused_left": agree("numerator", &map(|i| i.r0.mul_add(i.dt2, i.right))),
        "numerator_is_fused_right": agree("numerator", &map(|i| i.r1.mul_add(i.dt1, i.left))),
        "quotient_is_ieee_quotient": agree("quotient", &map(|i| i.numerator / i.dtt)),
        "quotient_is_numerator_times_ieee_reciprocal":
            agree("quotient", &map(|i| i.numerator * (1.0 / i.dtt))),
        "quotient_is_numerator_times_device_reciprocal": agree(
            "quotient",
            &items.iter().zip(device_reciprocal).map(|(i, r)| i.numerator * r).collect::<Vec<_>>(),
        ),
        "quotient_is_device_reciprocal_product": agree("quotient", &outputs["reciprocal_product"]),
    });
    for (index, item) in items.iter().enumerate() {
        let error = |step: &str, exact: f64| ulp_error(outputs[step][index], exact);
        let [n, d] = [item.numerator, item.dtt].map(f64::from);
        for (step, exact) in [
            ("quotient", n / d),
            ("reciprocal", 1.0 / d),
            ("third", f64::from(item.dt) / 3.0),
        ] {
            assert!(
                error(step, exact) <= WGSL_DIVISION_ULP,
                "{step} {index}: outside the WGSL accuracy"
            );
        }
        // WGSL leaves the rounding direction open, so bit equality is only recorded.
        for (step, exact) in [
            ("left_product", f64::from(item.r0) * f64::from(item.dt2)),
            ("right_product", f64::from(item.r1) * f64::from(item.dt1)),
            ("sum", f64::from(item.left) + f64::from(item.right)),
        ] {
            assert!(
                exact == 0.0 || error(step, exact) < 1.0,
                "{step} {index}: not a correctly rounded result"
            );
        }
        // The #71 policy against the same expression in the precision of the original.
        assert!(
            member_matches_oracle(
                f64::from(outputs["complete"][index]),
                f64::from(item.numerator / item.dtt)
            ),
            "complete {index}: #71 policy"
        );
    }
    json!({"steps": steps, "bit_equal_counts": models})
}

#[test]
fn test_precipitation_temporal_rounding_is_attributed_per_operation() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required rounding probe adapter");
    let probe = Probe::new(&ctx);

    let runs: Vec<_> = (0..REPEATS).map(|_| production_lanes(&ctx)).collect();
    let control_items: Vec<[Item; 2]> = runs[0]
        .iter()
        .zip(CONTROLS)
        .map(|(([a, b, c, d], _), (elapsed, _))| {
            [(*a, *b), (*c, *d)].map(|(r0, r1)| Item::new(r0, r1, elapsed, CONTROL_BRACKET_SECONDS))
        })
        .collect();
    let flat: Vec<Item> = control_items.iter().flatten().copied().collect();
    let [third, numerator, quotient, reciprocal, complete] =
        ["third", "numerator", "quotient", "reciprocal", "complete"]
            .map(|step| probe.run(step, &flat).0);
    let mut lanes = Vec::new();
    for (lane, item) in flat.iter().enumerate() {
        let (time, component) = (lane / 2, lane % 2);
        let expected = CONTROLS[time].1[component];
        let actual = runs[0][time].1[component];
        assert!(
            member_matches_oracle(f64::from(actual), f64::from(expected)),
            "lane {lane}: {actual} vs original {expected}"
        );
        lanes.push(json!({
            "index": lane,
            "component": if component == 0 { "large_scale" } else { "convective" },
            "seconds": {"dt1": item.dt1, "dt2": item.dt2, "dt": item.dt},
            "samples_87": [hex(item.r0), hex(item.r1)],
            "numerator": {"ieee": hex(item.numerator), "device": hex(numerator[lane])},
            "dtt": {"ieee": hex(item.dtt), "device": hex(third[lane])},
            "reciprocal": {"ieee": hex(1.0 / item.dtt), "device": hex(reciprocal[lane])},
            "quotient_alone": hex(quotient[lane]),
            "expression_in_one_pass": hex(complete[lane]),
            "expected": {"value": expected, "bits": hex(expected)},
            "production": {"value": actual, "bits": hex(actual)},
            "signed_difference": f64::from(actual) - f64::from(expected),
            "ulp_steps": ulp_steps(actual, expected),
            "repeats_bit_identical":
                runs.iter().all(|run| run[time].1[component].to_bits() == actual.to_bits()),
        }));
    }

    let adapter = GpuAdapterEvidence::from_context(&ctx);
    let class = serde_json::to_value(adapter.adapter_class).expect("class");
    let name = format!(
        "{}-{}-{:04x}.json",
        class.as_str().expect("class"),
        adapter.backend,
        adapter.vendor_id
    );
    let report = json!({
        "schema": "flexpart-gpu.precipitation-rounding-306.v1",
        "adapter": adapter,
        "wgpu_version": wgpu_version(),
        "production_shader_sha256": precipitation_temporal_shader_sha256(),
        "probe_shader_sha256": format!("{:x}", Sha256::digest(PROBE_SHADER.as_bytes())),
        "repeats": REPEATS,
        "control_position": [CONTROL_POSITION.0, CONTROL_POSITION.1],
        "control_lanes": lanes,
        "generated": step_report(&probe, &generated_items()),
    });
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("target/ci-gate/precipitation-rounding")
        .join(name);
    std::fs::create_dir_all(path.parent().expect("parent")).expect("report directory");
    let text = serde_json::to_string_pretty(&report).expect("report") + "\n";
    std::fs::write(&path, &text).expect("report");
    println!("{}\n{text}", path.display());
}
