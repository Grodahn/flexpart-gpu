//! Additional #311 observations from the ordinary #272 hardware test.

use super::*;

pub(super) fn write_candidate(
    path: &Path,
    ctx: &GpuContext,
    snapshot: &Snapshot,
    runtime: VerticalRuntimeView<'_>,
    source: &SharedHeightSource,
    target: &SharedHeightTarget,
    downstream: &[Arc<PreparedSharedHeightUv>; 3],
    oracle: &Path,
) {
    let (x, y) = (44, 0);
    let columns = NX * NY;
    assert_eq!(
        snapshot.vertical_coordinate.ordering,
        VerticalOrdering::Increasing
    );
    let values = |id| {
        &snapshot
            .fields
            .iter()
            .find(|field| field.id == id)
            .unwrap()
            .values
    };
    let pressure = values(FieldId::SurfacePressure);
    let u10 = values(FieldId::WindU10m);
    let v10 = values(FieldId::WindV10m);
    let u = values(FieldId::WindU);
    let v = values(FieldId::WindV);
    let temperature = values(FieldId::Temperature);
    let humidity = values(FieldId::SpecificHumidity);
    let mut lanes = vec![[0.0_f32; 4]; LEVELS * columns];
    for column in 0..columns {
        let (cx, cy) = (column % NX, column / NX);
        let (heights, us) =
            physical_model_column_from_runtime(runtime, FieldId::WindU, u, cx, cy).unwrap();
        let (_, vs) =
            physical_model_column_from_runtime(runtime, FieldId::WindV, v, cx, cy).unwrap();
        lanes[column] = [0.0, u10[column], v10[column], pressure[column]];
        for k in 0..LEVELS - 1 {
            lanes[(k + 1) * columns + column] = [heights[k], us[k], vs[k], pressure[column]];
        }
    }
    let upload_hash = sha256_hex(bytemuck::cast_slice(&lanes));
    assert_eq!(upload_hash, source.identity().input_sha256);
    let native: Vec<_> = (0..LEVELS)
        .map(|k| lanes[k * columns + x][0].to_bits())
        .collect();
    let gpu = read_device::<u32>(ctx, target.heights(), LEVELS);
    assert_eq!(
        native, gpu,
        "device initializer must copy every uploaded height bit"
    );
    let status = read_device::<u32>(ctx, target.status(), 2);
    assert_eq!(status, [2, x as u32]);
    assert!(downstream
        .iter()
        .all(|member| std::ptr::eq(member.target().heights(), target.heights())));

    let terrain = runtime.terrain_asl_m(x, y).unwrap();
    let rows: Vec<_> = (0..LEVELS)
        .map(|slot| {
            let interface_index = LEVELS - 1 - slot;
            let interface = runtime.interface(x, y, interface_index).unwrap();
            let level = (slot > 0).then(|| {
                let k = LEVELS - 1 - slot;
                let index = k * columns + x;
                let point = runtime.level(x, y, k).unwrap();
                assert_eq!((point.height_agl_m + terrain).to_bits(), point.height_asl_m.to_bits());
                assert_eq!(point.height_agl_m.to_bits(), native[slot]);
                json!([k, temperature[index].to_bits(), humidity[index].to_bits(),
                    point.pressure_pa.to_bits(), point.height_agl_m.to_bits(), point.height_asl_m.to_bits()])
            });
            json!({
                "slot":slot,
                "interface":[interface_index,
                    snapshot.vertical_coordinate.hybrid_a_interface_pa.as_ref().unwrap()[interface_index].to_bits(),
                    snapshot.vertical_coordinate.hybrid_b_interface.as_ref().unwrap()[interface_index].to_bits(),
                    interface.pressure_pa.to_bits(), interface.height_agl_m.to_bits()],
                "level":level, "normalized_height_bits":native[slot], "device_height_bits":gpu[slot]
            })
        })
        .collect();
    let (original_xy, original_pressure, original) = target_reference(&oracle.join("era5.output"));
    assert_eq!(original_xy, [x, y]);
    assert_eq!(original_pressure.to_bits(), pressure[x].to_bits());
    let identical_profile = check_original_profile(ctx, &mut lanes, &original);
    let observation = json!({
        "identical_profile_device_height_sha256":sha256_hex(bytemuck::cast_slice(&identical_profile)),
        "selected_xy_zero_based":[x,y], "device_status":status, "upload_sha256":upload_hash,
        "downstream_same_target_buffer":true, "datum":"agl", "ordering":"surface_to_top",
        "surface_bits":[pressure[x].to_bits(), terrain.to_bits(),
            values(FieldId::Temperature2m)[x].to_bits(), values(FieldId::Dewpoint2m)[x].to_bits(),
            flexpart_gpu::constants::R_AIR.to_bits(), flexpart_gpu::constants::GA.to_bits()],
        "rows":rows
    });
    let mut output = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .unwrap();
    serde_json::to_writer(&mut output, &observation).unwrap();
}

// Exercise the same shader with identical pinned target inputs on a diagnostic buffer.
fn check_original_profile(ctx: &GpuContext, lanes: &mut [[f32; 4]], original: &[f64]) -> Vec<u32> {
    use wgpu::util::DeviceExt;

    let columns = NX * NY;
    for (level, &height) in original.iter().enumerate() {
        lanes[level * columns + 44][0] = height as f32;
    }
    let initialize = |label, contents, usage| {
        ctx.device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label,
                contents,
                usage,
            })
    };
    let native = initialize(
        Some("#311 diagnostic original input"),
        bytemuck::cast_slice(lanes),
        wgpu::BufferUsages::STORAGE,
    );
    let params = initialize(
        Some("#311 diagnostic initializer parameters"),
        bytemuck::cast_slice(&[columns as u32, LEVELS as u32, 1, 0]),
        wgpu::BufferUsages::UNIFORM,
    );
    let storage = |size| {
        ctx.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("#311 diagnostic initializer output"),
            size,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
            mapped_at_creation: false,
        })
    };
    let height = storage((LEVELS * size_of::<f32>()) as u64);
    let status = storage(8);
    let dummy_u = storage(4);
    let dummy_v = storage(4);
    let dummy_status = storage(4);
    let shader = ctx.load_shader("#311 identical-profile control", SHARED_HEIGHT_SHADER);
    let pipeline = ctx
        .device
        .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
            label: Some("#311 identical-profile control"),
            layout: None,
            module: &shader,
            entry_point: Some("main"),
            compilation_options: Default::default(),
            cache: None,
        });
    let buffers = [&native, &height, &status, &dummy_u, &dummy_v, &dummy_status];
    let entries: Vec<_> = buffers
        .iter()
        .enumerate()
        .map(|(binding, buffer)| wgpu::BindGroupEntry {
            binding: binding as u32,
            resource: buffer.as_entire_binding(),
        })
        .collect();
    let groups = [
        ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: None,
            layout: &pipeline.get_bind_group_layout(0),
            entries: &entries,
        }),
        ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: None,
            layout: &pipeline.get_bind_group_layout(1),
            entries: &[],
        }),
        ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: None,
            layout: &pipeline.get_bind_group_layout(2),
            entries: &[wgpu::BindGroupEntry {
                binding: 0,
                resource: params.as_entire_binding(),
            }],
        }),
    ];
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    {
        let mut pass = encoder.begin_compute_pass(&Default::default());
        pass.set_pipeline(&pipeline);
        for (index, group) in groups.iter().enumerate() {
            pass.set_bind_group(index as u32, group, &[]);
        }
        pass.dispatch_workgroups(1, 1, 1);
    }
    ctx.queue.submit(Some(encoder.finish()));
    assert_eq!(read_device::<u32>(ctx, &status, 2), [2, 44]);
    let actual = read_device::<u32>(ctx, &height, LEVELS);
    assert_eq!(
        actual,
        original
            .iter()
            .map(|&z| (z as f32).to_bits())
            .collect::<Vec<_>>()
    );
    actual
}
