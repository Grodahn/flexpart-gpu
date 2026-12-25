//! Cost of each part of the meteorology preparation of one analysis (#570).
//!
//! It exists in test builds only. The runner and the library stay as they are, so nothing here can
//! change a simulation. Each analysis is prepared twice:
//!
//! * `production` calls exactly the functions of `WeatherStream::load` (#579) in its order,
//!   with the four timers of the runner. The laptop times are from the loader before #579, which
//!   called the same functions.
//! * `parts` times single operations. An operation that the library hides is rebuilt here from
//!   public accessors, and the test requires the digest or the values of the production result.
//!   A part is therefore never the time of other work.
//!
//! `experiments` are possible replacements. They must give the same bits and are no production code.
//!
//! The timings need prepared analyses and an adapter, and are ignored by default. See
//! `docs/research/meteorology-preparation-cost-570.md`.

use super::{
    identity_cost::{allocations, timed},
    milliseconds, read_bundle, sha256_hex, Preparation, PreparedMember,
};
use flexpart_gpu::{
    gpu::{
        meteorology::CanonicalGpuField,
        shared_height::{
            PreparedSharedHeightUv, SharedHeightInitialization, SharedHeightPreparer,
            SharedHeightSource, SharedHeightTarget,
        },
        shared_height_w::{PreparedSharedHeightW, SharedHeightWPreparer, SharedHeightWSource},
        vertical::physical_model_column_from_runtime,
        GpuAdapterEvidence, GpuContext,
    },
    meteorology::{
        vertical::{
            reconstruct_hybrid_pressure, reconstruct_vertical_geometry,
            reconstruct_vertical_geometry_with_motion, NativeVerticalMotion, VerticalRuntimeView,
            VerticalTransformResult,
        },
        ContentIdentityScheme, FieldId, IdentifiedSnapshot, Requirements, Snapshot, SnapshotRef,
        SnapshotSource,
    },
    simulation::CanonicalMeteorologyBracket,
};
use serde_json::{json, Map, Value};
use std::{
    collections::BTreeMap,
    fs::{self, File, OpenOptions},
    hint::black_box,
    io::Read,
    path::{Path, PathBuf},
    sync::Arc,
    thread,
    time::Instant,
};

const REPETITIONS: usize = 3;
const PREPARED: &str = "FLEXPART_GPU_570_PREPARED";
const OUTPUT: &str = "FLEXPART_GPU_570_OUTPUT";
/// Alignment of an uncached read. It is a multiple of the sector size of usual drives.
const BLOCK_BYTES: usize = 4096;
/// The analyses of the 24 h run of stage B.
const FIRST_AND_LAST: [&str; 2] = ["1994102318", "1994102418"];

/// Named times of one group in milliseconds.
#[derive(Default)]
struct Times(Map<String, Value>);

impl Times {
    fn time<T>(&mut self, name: &str, action: impl FnOnce() -> T) -> T {
        let (result, ms) = timed(action);
        self.0.insert(name.into(), json!(ms));
        result
    }
}

/// One analysis with its geometry and its resident winds, like `PreparedWeather`.
struct Member {
    snapshot: IdentifiedSnapshot,
    geometry: VerticalTransformResult,
    uv: Arc<PreparedSharedHeightUv>,
    w: Arc<PreparedSharedHeightW>,
}

/// The same call as `WeatherBracket::canonical`.
fn bracket_of<'m>(first: &'m Member, second: &'m Member) -> CanonicalMeteorologyBracket<'m> {
    let view = |member: &'m Member| member.geometry.runtime_view().expect("view");
    CanonicalMeteorologyBracket::from_shared_height_vector(
        [&first.snapshot, &second.snapshot],
        [view(first), view(second)],
        [Arc::clone(&first.uv), Arc::clone(&second.uv)],
        [Arc::clone(&first.w), Arc::clone(&second.w)],
    )
    .expect("bracket")
}

fn wind_requirements() -> Requirements {
    Requirements {
        required_fields: std::iter::once(FieldId::WindU).collect(),
    }
}

fn values(snapshot: &Snapshot, id: FieldId) -> &[f32] {
    let field = snapshot.fields.iter().find(|field| field.id == id);
    &field.expect("field of the bundle").values
}

/// Open a file so that a read goes to the drive and not to the file cache of the system.
fn open_uncached(path: &Path) -> std::io::Result<File> {
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(windows)]
    {
        const FILE_FLAG_NO_BUFFERING: u32 = 0x2000_0000;
        std::os::windows::fs::OpenOptionsExt::custom_flags(&mut options, FILE_FLAG_NO_BUFFERING);
    }
    #[cfg(all(target_os = "linux", target_arch = "x86_64"))]
    {
        const O_DIRECT: i32 = 0o40000;
        std::os::unix::fs::OpenOptionsExt::custom_flags(&mut options, O_DIRECT);
    }
    options.open(path)
}

/// Bytes read past the file cache. `buffer` holds the file and two more blocks.
fn read_uncached(path: &Path, buffer: &mut [u8]) -> std::io::Result<usize> {
    let mut file = open_uncached(path)?;
    let start = buffer.as_ptr().align_offset(BLOCK_BYTES);
    let blocks = (buffer.len() - start) / BLOCK_BYTES;
    let aligned = &mut buffer[start..start + blocks * BLOCK_BYTES];
    let mut length = 0;
    loop {
        // Only the last block of a file is short, so every other read starts at an aligned offset.
        let count = file.read(&mut aligned[length..])?;
        length += count;
        if count == 0 || !length.is_multiple_of(BLOCK_BYTES) {
            return Ok(length);
        }
    }
}

/// The two copies of `read_bundle`: the complete sample vector, then one vector for each field.
fn decode_with_intermediate(bytes: &[u8], lengths: &[usize], times: &mut Times) -> Vec<Vec<f32>> {
    let samples: Vec<f32> = times.time("endian_decode", || {
        let words = bytes.as_chunks::<4>().0.iter();
        words.map(|word| f32::from_le_bytes(*word)).collect()
    });
    times.time("field_copies", || {
        let mut rest = samples.as_slice();
        let take = |length: &usize| {
            let (head, tail) = rest.split_at(*length);
            rest = tail;
            head.to_vec()
        };
        lengths.iter().map(take).collect()
    })
}

/// Experiment for #571: each field directly from the bytes, without the complete sample vector.
fn decode_direct(bytes: &[u8], lengths: &[usize]) -> Vec<Vec<f32>> {
    let mut rest = bytes.as_chunks::<4>().0;
    let take = |length: &usize| {
        let (head, tail) = rest.split_at(*length);
        rest = tail;
        head.iter().map(|word| f32::from_le_bytes(*word)).collect()
    };
    lengths.iter().map(take).collect()
}

/// The [height, U, V, ps] lanes in the column order of `SharedHeightSource::upload`.
fn uv_lanes(snapshot: &Snapshot, runtime: VerticalRuntimeView<'_>) -> Vec<[f32; 4]> {
    let (nx, ny, nz) = runtime.dimensions();
    let columns = nx * ny;
    let [u, v] = [FieldId::WindU, FieldId::WindV].map(|id| values(snapshot, id));
    let [u10, v10] = [FieldId::WindU10m, FieldId::WindV10m].map(|id| values(snapshot, id));
    let pressure = values(snapshot, FieldId::SurfacePressure);
    let mut lanes = vec![[0.0_f32; 4]; columns * (nz + 1)];
    for y in 0..ny {
        for x in 0..nx {
            let column = x + nx * y;
            let ps = pressure[column];
            let read = |id, values| {
                physical_model_column_from_runtime(runtime, id, values, x, y).expect("column")
            };
            let (heights, us) = read(FieldId::WindU, u);
            let (_, vs) = read(FieldId::WindV, v);
            lanes[column] = [0.0, u10[column], v10[column], ps];
            for z in 0..nz {
                lanes[(z + 1) * columns + column] = [heights[z], us[z], vs[z], ps];
            }
        }
    }
    lanes
}

/// Experiment for #571: the same lanes in storage order, with the same checks and without a vector
/// for each column. Levels are stored from top to bottom, lanes from bottom to top.
fn uv_lanes_in_storage_order(
    snapshot: &Snapshot,
    runtime: VerticalRuntimeView<'_>,
) -> Vec<[f32; 4]> {
    let (nx, ny, nz) = runtime.dimensions();
    let columns = nx * ny;
    let [u, v] = [FieldId::WindU, FieldId::WindV].map(|id| values(snapshot, id));
    let [u10, v10] = [FieldId::WindU10m, FieldId::WindV10m].map(|id| values(snapshot, id));
    let pressure = values(snapshot, FieldId::SurfacePressure);
    let mut lanes = Vec::with_capacity(columns * (nz + 1));
    lanes.extend((0..columns).map(|c| [0.0, u10[c], v10[c], pressure[c]]));
    for level in (0..nz).rev() {
        for y in 0..ny {
            for x in 0..nx {
                let column = x + nx * y;
                let height = runtime.level(x, y, level).expect("level").height_agl_m;
                let below: [f32; 4] = lanes[lanes.len() - columns];
                assert!(height.is_finite() && height > below[0], "unordered heights");
                let index = level * columns + column;
                lanes.push([height, u[index], v[index], pressure[column]]);
            }
        }
    }
    lanes
}

/// The [height, W] lanes in the column order of `SharedHeightWSource::upload`.
fn w_lanes(runtime: VerticalRuntimeView<'_>) -> Vec<[f32; 2]> {
    let (nx, ny, nz) = runtime.dimensions();
    let columns = nx * ny;
    let motion = runtime.vertical_velocity().expect("motion").values_ms();
    let mut lanes = vec![[0.0; 2]; columns * (nz + 1)];
    for y in 0..ny {
        for x in 0..nx {
            let column = y * nx + x;
            let mut previous = -1.0;
            for z in 0..=nz {
                let stored = nz - z;
                let height = runtime
                    .interface(x, y, stored)
                    .expect("interface")
                    .height_agl_m;
                let value = motion[stored * columns + column];
                assert!(height.is_finite() && height > previous && value.is_finite());
                lanes[z * columns + column] = [height, value];
                previous = height;
            }
        }
    }
    lanes
}

/// Experiment: interface pressure `a + b * ps` in storage order instead of column order.
fn interface_pressure_in_storage_order(snapshot: &Snapshot) -> Vec<f32> {
    let vertical = &snapshot.vertical_coordinate;
    let a = vertical.hybrid_a_interface_pa.as_deref().expect("a");
    let b = vertical.hybrid_b_interface.as_deref().expect("b");
    let surface = values(snapshot, FieldId::SurfacePressure);
    let mut result = Vec::with_capacity(surface.len() * a.len());
    for (a, b) in a.iter().zip(b) {
        result.extend(surface.iter().map(|ps| a + b * ps));
    }
    result
}

/// The southern rows `rows` of an analysis as a complete snapshot of their own.
#[allow(clippy::cast_precision_loss)] // a row number of a weather grid is exact in binary64
fn band(snapshot: &Snapshot, rows: std::ops::Range<usize>) -> Snapshot {
    let grid = &snapshot.horizontal_grid;
    let (nx, plane) = (grid.nx, grid.nx * grid.ny);
    let mut result = snapshot.clone();
    result.horizontal_grid.ny = rows.len();
    result.horizontal_grid.ylat0_deg += grid.dy_deg * rows.start as f64;
    for field in &mut result.fields {
        field.shape[1] = rows.len();
        field.values = field
            .values
            .chunks_exact(plane)
            .flat_map(|level| &level[rows.start * nx..rows.end * nx])
            .copied()
            .collect();
    }
    result
}

/// Every geometry value of the rows of `part` has the bits of the complete geometry.
fn assert_same_columns(
    complete: &VerticalTransformResult,
    part: &VerticalTransformResult,
    first: usize,
) {
    let (complete, part) = (complete.runtime_view(), part.runtime_view());
    let (complete, part) = (complete.expect("view"), part.expect("view"));
    let (nx, ny, nz) = part.dimensions();
    for y in 0..ny {
        for x in 0..nx {
            for z in 0..=nz {
                let [a, b] = [(complete, y + first), (part, y)].map(|(view, y)| {
                    let point = view.interface(x, y, z).expect("interface");
                    [point.pressure_pa, point.height_agl_m, point.height_asl_m].map(f32::to_bits)
                });
                assert_eq!(a, b, "interface {z} of column {x}, {y}");
                if z < nz {
                    let [a, b] = [(complete, y + first), (part, y)].map(|(view, y)| {
                        let point = view.level(x, y, z).expect("level");
                        [point.pressure_pa, point.height_agl_m, point.height_asl_m]
                            .map(f32::to_bits)
                    });
                    assert_eq!(a, b, "level {z} of column {x}, {y}");
                }
            }
        }
    }
}

/// Experiment: the unchanged geometry function on row bands, one thread for each band.
/// Equal bits prove that a column needs no other column.
fn geometry_in_bands(
    snapshot: &Snapshot,
    complete: &VerticalTransformResult,
    threads: usize,
) -> f64 {
    let ny = snapshot.horizontal_grid.ny;
    let border = |index: usize| index * ny / threads;
    let bands: Vec<IdentifiedSnapshot> = (0..threads)
        .map(|index| band(snapshot, border(index)..border(index + 1)))
        .map(|band| IdentifiedSnapshot::new(band).expect("identity"))
        .collect();
    let (parts, ms) = timed(|| {
        thread::scope(|scope| {
            let work: Vec<_> = bands
                .iter()
                .map(|band| scope.spawn(move || reconstruct_vertical_geometry(band)))
                .collect();
            work.into_iter()
                .map(|thread| thread.join().expect("thread").expect("geometry"))
                .collect::<Vec<_>>()
        })
    });
    for (index, part) in parts.iter().enumerate() {
        assert_same_columns(complete, part, border(index));
    }
    ms
}

/// Device time of the preparation passes, if the adapter was opened with timestamps.
///
/// The library asks for no such feature. The `wgpu` probe of #472 adds it with `STEP_PROBE_GPU=1`.
struct DeviceTimer {
    set: wgpu::QuerySet,
    resolve: wgpu::Buffer,
    read: wgpu::Buffer,
}

impl DeviceTimer {
    const STAMPS: u32 = 3;
    const BYTES: u64 = Self::STAMPS as u64 * 8;

    fn new(ctx: &GpuContext) -> Option<Self> {
        let needed =
            wgpu::Features::TIMESTAMP_QUERY | wgpu::Features::TIMESTAMP_QUERY_INSIDE_ENCODERS;
        ctx.device.features().contains(needed).then(|| {
            let buffer = |usage| {
                ctx.device.create_buffer(&wgpu::BufferDescriptor {
                    label: None,
                    size: Self::BYTES,
                    usage,
                    mapped_at_creation: false,
                })
            };
            Self {
                set: ctx.device.create_query_set(&wgpu::QuerySetDescriptor {
                    label: None,
                    ty: wgpu::QueryType::Timestamp,
                    count: Self::STAMPS,
                }),
                resolve: buffer(wgpu::BufferUsages::QUERY_RESOLVE | wgpu::BufferUsages::COPY_SRC),
                read: buffer(wgpu::BufferUsages::MAP_READ | wgpu::BufferUsages::COPY_DST),
            }
        })
    }

    fn finish(&self, encoder: &mut wgpu::CommandEncoder) {
        encoder.resolve_query_set(&self.set, 0..Self::STAMPS, &self.resolve, 0);
        encoder.copy_buffer_to_buffer(&self.resolve, 0, &self.read, 0, Self::BYTES);
    }

    /// Milliseconds of the U/V pass and of the two W passes, after their completion.
    #[allow(clippy::cast_precision_loss)] // tick differences of one submission are small
    fn read(&self, ctx: &GpuContext) -> [f64; 2] {
        let slice = self.read.slice(..);
        slice.map_async(wgpu::MapMode::Read, |result| result.expect("timestamps"));
        ctx.device.poll(wgpu::Maintain::Wait).panic_on_timeout();
        let ticks: Vec<u64> = {
            let bytes = slice.get_mapped_range();
            let words = bytes.as_chunks::<8>().0.iter();
            words.map(|word| u64::from_le_bytes(*word)).collect()
        };
        self.read.unmap();
        let period = f64::from(ctx.queue.get_timestamp_period()) / 1.0e6;
        [1, 2].map(|i| (ticks[i] - ticks[i - 1]) as f64 * period)
    }
}

/// The device objects of a run and its height target.
struct Device {
    ctx: GpuContext,
    uv: SharedHeightPreparer,
    w: SharedHeightWPreparer,
    target: Option<SharedHeightTarget>,
    timer: Option<DeviceTimer>,
}

impl Device {
    fn new() -> Self {
        let ctx = pollster::block_on(GpuContext::new()).expect("adapter");
        Self {
            uv: pollster::block_on(SharedHeightPreparer::new(&ctx)).expect("U/V pipeline"),
            w: pollster::block_on(SharedHeightWPreparer::new(&ctx)).expect("W pipelines"),
            target: None,
            timer: DeviceTimer::new(&ctx),
            ctx,
        }
    }

    fn encoder(&self) -> wgpu::CommandEncoder {
        let descriptor = wgpu::CommandEncoderDescriptor::default();
        self.ctx.device.create_command_encoder(&descriptor)
    }

    fn wait(&self) {
        let _ = self.ctx.device.poll(wgpu::Maintain::Wait);
    }

    /// `WeatherStream::load` with its four timers and nothing else in between.
    fn load(
        &mut self,
        preparation: &Preparation,
        member: &PreparedMember,
        path: &Path,
    ) -> (Member, NativeVerticalMotion, Value) {
        let read = Instant::now();
        let (snapshot, motion) = read_bundle(preparation, member, path).expect("bundle");
        let identity = Instant::now();
        let snapshot = IdentifiedSnapshot::new(snapshot).expect("identity");
        let identity_ms = milliseconds(identity);
        let read_ms = milliseconds(read);
        let (geometry, geometry_ms) = timed(|| {
            reconstruct_vertical_geometry_with_motion(&snapshot, &motion).expect("geometry")
        });
        let upload = Instant::now();
        let view = geometry.runtime_view().expect("view");
        let source = SharedHeightSource::upload(&self.ctx, &snapshot, view).expect("U/V upload");
        let mut encoder = self.encoder();
        if self.target.is_none() {
            let mode = SharedHeightInitialization::RegionalMother;
            let target = self.uv.initialize(&self.ctx, &source, mode, &mut encoder);
            self.target = Some(target.expect("target"));
        }
        let target = self.target.as_ref().expect("target");
        let uv = self.uv.prepare(&self.ctx, &source, target, &mut encoder);
        let uv = Arc::new(uv.expect("U/V"));
        let w_source = SharedHeightWSource::upload(&self.ctx, &snapshot, view, Arc::clone(&uv));
        let w = self
            .w
            .prepare(&self.ctx, &w_source.expect("W upload"), &mut encoder);
        let w = Arc::new(w.expect("W"));
        self.ctx.queue.submit(Some(encoder.finish()));
        let upload_ms = milliseconds(upload);
        let wait = Instant::now();
        pollster::block_on(w.release_native_uploads(&self.ctx)).expect("complete preparation");
        let times = json!({"read_and_hash_ms": read_ms, "identity_part_ms": identity_ms,
            "geometry_ms": geometry_ms, "upload_encode_submit_ms": upload_ms,
            "device_wait_and_status_ms": milliseconds(wait)});
        let member = Member {
            snapshot,
            geometry,
            uv,
            w,
        };
        (member, motion, times)
    }

    /// `create_buffer_init` in its three steps: staging memory, host copy, and the recorded copy.
    fn staged_upload(&self, name: &str, bytes: &[u8], times: &mut Times) -> wgpu::Buffer {
        let buffer = times.time(&format!("{name}_buffer_allocation"), || {
            self.ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some(name),
                size: bytes.len() as u64,
                usage: wgpu::BufferUsages::STORAGE,
                mapped_at_creation: true,
            })
        });
        times.time(&format!("{name}_staging_copy"), || {
            buffer
                .slice(..)
                .get_mapped_range_mut()
                .copy_from_slice(bytes);
        });
        times.time(&format!("{name}_unmap"), || buffer.unmap());
        buffer
    }

    /// The upload of `WeatherStream::load` split into its parts, and a wait after each submission.
    fn upload_parts(&self, member: &Member, times: &mut Times) {
        let ctx = &self.ctx;
        let snapshot: &Snapshot = &member.snapshot;
        let view = member.geometry.runtime_view().expect("view");
        let target = self.target.as_ref().expect("target");

        let lanes = times.time("uv_pack", || uv_lanes(snapshot, view));
        let digest = times.time("uv_lane_digest", || {
            sha256_hex(bytemuck::cast_slice(&lanes))
        });
        assert_eq!(digest, member.uv.source_identity().input_sha256, "U/V");
        drop(self.staged_upload("uv", bytemuck::cast_slice(&lanes), times));
        let lanes = times.time("w_pack", || w_lanes(view));
        let digest = times.time("w_lane_digest", || sha256_hex(bytemuck::cast_slice(&lanes)));
        assert_eq!(
            digest,
            member.w.source().identity().interface_input_sha256,
            "W"
        );
        drop(self.staged_upload("w", bytemuck::cast_slice(&lanes), times));
        // Submits and frees the two buffers above, so they are no part of what follows.
        ctx.queue.submit(None);
        self.wait();

        let source = times.time("uv_upload_total", || {
            SharedHeightSource::upload(ctx, &member.snapshot, view).expect("U/V upload")
        });
        let mut encoder = self.encoder();
        let stamp = |encoder: &mut wgpu::CommandEncoder, index| {
            if let Some(timer) = &self.timer {
                encoder.write_timestamp(&timer.set, index);
            }
        };
        stamp(&mut encoder, 0);
        let uv = times.time("uv_prepare_call", || {
            let prepared = self.uv.prepare(ctx, &source, target, &mut encoder);
            Arc::new(prepared.expect("U/V"))
        });
        stamp(&mut encoder, 1);
        let w_source = times.time("w_upload_total", || {
            let source = SharedHeightWSource::upload(ctx, &member.snapshot, view, Arc::clone(&uv));
            source.expect("W upload")
        });
        let w = times.time("w_prepare_call", || {
            self.w.prepare(ctx, &w_source, &mut encoder).expect("W")
        });
        stamp(&mut encoder, 2);
        if let Some(timer) = &self.timer {
            timer.finish(&mut encoder);
        }
        let commands = times.time("encoder_finish", || encoder.finish());
        // An empty submission sends only the recorded staging copies.
        times.time("copy_submit", || ctx.queue.submit(None));
        times.time("copy_wait", || self.wait());
        times.time("pass_submit", || ctx.queue.submit(Some(commands)));
        times.time("pass_wait", || self.wait());
        times.time("status_readback", || {
            pollster::block_on(w.release_native_uploads(ctx)).expect("complete preparation");
        });
        if let Some(timer) = &self.timer {
            let [uv_ms, w_ms] = timer.read(ctx);
            times.0.insert("device_uv_pass".into(), json!(uv_ms));
            times.0.insert("device_w_passes".into(), json!(w_ms));
        }
        // The allocation alone, with the sizes and usages of the prepared outputs.
        let columns = snapshot.horizontal_grid.nx * snapshot.horizontal_grid.ny * 4;
        let volume = columns * (snapshot.vertical_coordinate.level_values.len() + 1);
        let outputs = times.time("output_buffer_allocation", || {
            [volume, volume, volume, columns, columns].map(|size| {
                ctx.device.create_buffer(&wgpu::BufferDescriptor {
                    label: Some("allocation cost"),
                    size: size as u64,
                    usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
                    mapped_at_creation: false,
                })
            })
        });
        drop(outputs);
        ctx.queue.submit(None);
        self.wait();
    }
}

/// Every host part from the file to the finished geometry.
fn host_parts(
    preparation: &Preparation,
    path: &Path,
    member: &Member,
    motion: &NativeVerticalMotion,
    warm: &mut Vec<u8>,
    times: &mut Times,
) {
    let snapshot: &Snapshot = &member.snapshot;
    let size = usize::try_from(fs::metadata(path).expect("bundle").len()).expect("size");
    warm.resize(size + 2 * BLOCK_BYTES, 0);
    let length = times.time("file_read_uncached", || {
        read_uncached(path, warm).expect("uncached read")
    });
    assert_eq!(length, size);
    // An uncached read may remove the file from the cache. This read brings it back.
    drop(fs::read(path).expect("bundle"));
    times.time("file_read_cached_into_used_memory", || {
        let mut file = File::open(path).expect("bundle");
        file.read_exact(&mut warm[..size]).expect("bundle");
    });
    let bytes = times.time("file_read_cached", || fs::read(path).expect("bundle"));
    let file_digest = times.time("file_digest", || sha256_hex(&bytes));

    let mut lengths: Vec<usize> = snapshot.fields.iter().map(|f| f.values.len()).collect();
    lengths.push(motion.values.len());
    let copies = decode_with_intermediate(&bytes, &lengths, times);
    let direct = times.time("experiment_direct_decode", || {
        decode_direct(&bytes, &lengths)
    });
    let expected = snapshot.fields.iter().map(|f| &f.values);
    for (index, expected) in expected.chain([&motion.values]).enumerate() {
        assert!(
            copies[index] == *expected && direct[index] == *expected,
            "field"
        );
    }
    drop((copies, direct));

    times.time("snapshot_validate_once", || {
        snapshot.validate(&wind_requirements()).expect("valid");
    });
    let scheme = ContentIdentityScheme::CURRENT;
    let identity = times.time("snapshot_identity", || scheme.sha256(snapshot));
    assert_eq!(identity.expect("identity"), member.snapshot.sha256());
    times.time("motion_identity", || {
        scheme.sha256(motion).expect("identity")
    });
    let pressure = times.time("geometry_pressure_with_validate", || {
        reconstruct_hybrid_pressure(snapshot).expect("pressure")
    });
    let reordered = times.time("experiment_interface_pressure_in_storage_order", || {
        interface_pressure_in_storage_order(snapshot)
    });
    assert!(reordered == pressure.interface_pressure_pa, "pressure");
    drop((reordered, pressure));
    times.time("geometry_without_motion", || {
        reconstruct_vertical_geometry(&member.snapshot).expect("geometry")
    });
    times.time("geometry_with_motion", || {
        reconstruct_vertical_geometry_with_motion(&member.snapshot, motion).expect("geometry")
    });
    let view = member.geometry.runtime_view().expect("view");
    let reordered = times.time("experiment_uv_pack_in_storage_order", || {
        uv_lanes_in_storage_order(snapshot, view)
    });
    let lane_digest = sha256_hex(bytemuck::cast_slice(&reordered));
    assert_eq!(lane_digest, member.uv.source_identity().input_sha256);

    // The five digests of one analysis at the same time, each on its own thread.
    let interfaces = w_lanes(view);
    let digests = times.time("experiment_five_digests_on_threads", || {
        thread::scope(|scope| {
            let work = [
                scope.spawn(|| sha256_hex(&bytes)),
                scope.spawn(|| scheme.sha256(snapshot).expect("identity")),
                scope.spawn(|| scheme.sha256(motion).expect("identity")),
                scope.spawn(|| sha256_hex(bytemuck::cast_slice(&reordered))),
                scope.spawn(|| sha256_hex(bytemuck::cast_slice(&interfaces))),
            ];
            work.map(|thread| thread.join().expect("digest"))
        })
    });
    assert_eq!(digests[0], file_digest);
    assert_eq!(digests[1], member.snapshot.sha256());
    for threads in [1, 2, 4, 6] {
        let ms = geometry_in_bands(snapshot, &member.geometry, threads);
        let name = format!("experiment_geometry_{threads}_bands");
        times.0.insert(name, json!(ms));
    }
    assert_eq!(preparation.model_levels, view.dimensions().2);
}

/// Host parts of a bracket adoption that need no driver.
fn adoption_parts(ctx: &GpuContext, first: &Member, second: &Member) -> Value {
    let mut times = Times::default();
    let bracket = times.time("bracket", || bracket_of(first, second));
    drop(bracket);
    let sources: [SnapshotRef<'_>; 2] =
        [&first.snapshot, &second.snapshot].map(|s| s.bind().expect("identity"));
    let views = [&first.geometry, &second.geometry].map(|g| g.runtime_view().expect("view"));
    let uv = [Arc::clone(&first.uv), Arc::clone(&second.uv)];
    let w = [Arc::clone(&first.w), Arc::clone(&second.w)];
    let fields = times.time("three_fields", || {
        CanonicalGpuField::from_shared_height_vector(ctx, &sources, &views, &uv, &w)
    });
    drop(fields.expect("fields"));
    times.time("two_snapshot_validates", || {
        for source in &sources {
            let valid = source.snapshot().validate(&wind_requirements());
            valid.expect("valid");
        }
    });
    Value::Object(times.0)
}

/// Host allocations of the four steps of `WeatherStream::load`. The driver of the adapter is not counted.
fn allocation_parts(
    device: &Device,
    preparation: &Preparation,
    member: &PreparedMember,
    path: &Path,
    loaded: &Member,
    motion: &NativeVerticalMotion,
) -> Value {
    let view = loaded.geometry.runtime_view().expect("view");
    let mut kept = None;
    let read = allocations(|| kept = Some(read_bundle(preparation, member, path).expect("bundle")));
    let (snapshot, _) = kept.expect("bundle");
    let identity = allocations(|| drop(IdentifiedSnapshot::new(snapshot).expect("identity")));
    let geometry = allocations(|| {
        drop(reconstruct_vertical_geometry_with_motion(
            &loaded.snapshot,
            motion,
        ));
    });
    let uv = allocations(|| {
        drop(SharedHeightSource::upload(
            &device.ctx,
            &loaded.snapshot,
            view,
        ));
    });
    let w = allocations(|| {
        let uv = Arc::clone(&loaded.uv);
        drop(SharedHeightWSource::upload(
            &device.ctx,
            &loaded.snapshot,
            view,
            uv,
        ));
    });
    device.ctx.queue.submit(None);
    device.wait();
    json!({"read_bundle": read, "identity": identity, "geometry": geometry, "uv_upload": uv,
        "w_upload": w})
}

fn measure(prepared: &Path, repetitions: usize) -> Value {
    let text = fs::read(prepared.join("preparation.json")).expect("preparation");
    let preparation: Preparation = serde_json::from_slice(&text).expect("preparation");
    let mut device = Device::new();
    let adapter = GpuAdapterEvidence::from_context(&device.ctx);
    let mut warm = Vec::new();
    let (mut rows, mut adoptions, mut previous) = (Vec::new(), Vec::new(), None::<Member>);
    let mut allocated = Value::Null;
    let used = |stamp: &str| (FIRST_AND_LAST[0]..=FIRST_AND_LAST[1]).contains(&stamp);
    let members: BTreeMap<_, _> = preparation
        .members
        .iter()
        .filter(|(stamp, _)| used(stamp))
        .collect();
    for (stamp, member) in &members {
        let path = prepared.join("members").join(stamp.as_str());
        let path = path.join(&preparation.bundle.file);
        let mut last = None;
        // One excluded warm-up pass before everything else.
        for repetition in usize::from(!rows.is_empty())..=repetitions {
            let (loaded, motion, production) = device.load(&preparation, member, &path);
            let mut times = Times::default();
            host_parts(&preparation, &path, &loaded, &motion, &mut warm, &mut times);
            device.upload_parts(&loaded, &mut times);
            if repetition > 0 {
                rows.push(json!({"analysis": stamp, "repetition": repetition,
                    "production": production, "parts_ms": times.0}));
            }
            if allocated.is_null() {
                allocated =
                    allocation_parts(&device, &preparation, member, &path, &loaded, &motion);
            }
            last = Some(loaded);
        }
        let last = last.expect("one repetition");
        if let Some(previous) = &previous {
            for repetition in 0..=repetitions {
                let row = adoption_parts(&device.ctx, previous, &last);
                if repetition > 0 {
                    adoptions.push(row);
                }
            }
        }
        previous = Some(black_box(last));
    }
    json!({"schema": "flexpart-gpu.meteorology-preparation-cost.v1", "issue": 570,
        "domain": preparation.domain, "preparation_sha256": sha256_hex(&text),
        "analyses": members.len(), "repetitions": repetitions,
        "grid": [preparation.grid.nx, preparation.grid.ny, preparation.model_levels],
        "adapter": adapter, "device_timestamps": device.timer.is_some(),
        "threads_available": thread::available_parallelism().map_or(0, usize::from),
        "allocations": allocated, "rows": rows, "adoptions": adoptions})
}

/// Analyses with the format and size of stage B and smooth invented weather. They carry the
/// domain `synthetic`, which the runner refuses for every registered workload.
#[allow(clippy::cast_precision_loss, clippy::cast_possible_truncation)]
fn write_synthetic(folder: &Path, nx: usize, ny: usize, stamps: &[&str]) {
    let receipt = fs::read("fixtures/scale/m1-scale-b-466-v1/preparation.json").expect("receipt");
    let mut receipt: Value = serde_json::from_slice(&receipt).expect("receipt");
    receipt["domain"] = json!("synthetic");
    receipt["grid"]["nx"] = json!(nx);
    receipt["grid"]["ny"] = json!(ny);
    let table = |name: &str| -> Vec<f32> {
        let values = receipt[name].as_array().expect("table");
        values
            .iter()
            .map(|v| v.as_f64().expect("number") as f32)
            .collect()
    };
    let (a, b) = (table("hybrid_a_interface_pa"), table("hybrid_b_interface"));
    let levels = a.len() - 1;
    let mut members = Map::new();
    for (index, stamp) in stamps.iter().enumerate() {
        // Repeatable noise, so that the values use all bits of their mantissas.
        let mut state = 0x9E37_79B9_u32.wrapping_add(index as u32);
        let mut noise = move || {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            (state >> 8) as f32 / 16_777_216.0
        };
        let cells = nx * ny;
        let wave = |cell: usize| {
            ((cell % nx) as f32 * 0.11).sin() * ((cell / nx) as f32 * 0.07 + index as f32).cos()
        };
        // The first column has more than 1000 hPa, which the height target needs.
        let orography: Vec<f32> = (0..cells).map(|c| 100.0 * (1.0 + wave(c))).collect();
        let pressure: Vec<f32> = orography.iter().map(|z| 101_500.0 - 11.5 * z).collect();
        let mut samples = pressure.clone();
        samples.extend(&orography);
        samples.extend(orography.iter().map(|z| 288.0 - 0.0065 * z + noise()));
        samples.extend(orography.iter().map(|z| 281.0 - 0.0065 * z + noise()));
        samples.extend((0..2 * cells).map(|c| 5.0 * wave(c % cells) + noise()));
        let sigma = |level: usize, cell: usize| {
            f32::midpoint(a[level], a[level + 1]) / pressure[cell]
                + f32::midpoint(b[level], b[level + 1])
        };
        let at = |i: usize| (i / cells, i % cells);
        for i in 0..cells * levels {
            let (level, cell) = at(i);
            samples.push((288.0 * sigma(level, cell).powf(0.19)).max(210.0) + noise());
        }
        for i in 0..cells * levels {
            let (level, cell) = at(i);
            samples.push(0.008 * sigma(level, cell).powi(3) * (0.5 + 0.5 * noise()));
        }
        for i in 0..2 * cells * levels {
            let (level, cell) = at(i % (cells * levels));
            samples.push(30.0 * (1.0 - sigma(level, cell)) + 8.0 * wave(cell) + noise());
        }
        samples.extend((0..cells * (levels + 1)).map(|i| 0.3 * wave(i % cells) + 0.1 * noise()));
        let bytes: &[u8] = bytemuck::cast_slice(&samples);
        let target = folder.join("members").join(stamp);
        fs::create_dir_all(&target).expect("new directory");
        fs::write(target.join("member.f32"), bytes).expect("bundle");
        members.insert(
            (*stamp).into(),
            json!({"epoch_s": 782_935_200 + 10_800 * index,
                "sha256": {"member.f32": sha256_hex(bytes), "fort.15": "synthetic"}}),
        );
    }
    receipt["members"] = Value::Object(members);
    let text = serde_json::to_vec_pretty(&receipt).expect("preparation");
    fs::write(folder.join("preparation.json"), text).expect("preparation");
}

/// Every rebuilt part has the digest or the bits of the production result, on a small grid.
#[test]
fn test_preparation_cost_parts_equal_production_on_small_grid() {
    let folder = tempfile::tempdir().expect("temporary directory");
    write_synthetic(folder.path(), 9, 8, &FIRST_AND_LAST);
    let report = measure(folder.path(), 1);
    assert_eq!(report["rows"].as_array().map(Vec::len), Some(2));
    assert_eq!(report["adoptions"].as_array().map(Vec::len), Some(1));
}

#[test]
#[ignore = "writes 250 MB of synthetic analyses to the new directory FLEXPART_GPU_570_PREPARED"]
fn write_synthetic_stage_b() {
    let folder = PathBuf::from(std::env::var(PREPARED).expect(PREPARED));
    fs::create_dir(&folder).expect("new directory");
    let stamps = [
        "1994102318",
        "1994102321",
        "1994102400",
        "1994102403",
        "1994102406",
        "1994102409",
        "1994102412",
        "1994102415",
        "1994102418",
    ];
    write_synthetic(&folder, 121, 81, &stamps);
}

#[test]
#[ignore = "timing on prepared analyses, needs FLEXPART_GPU_570_PREPARED and _OUTPUT"]
fn measure_preparation_cost() {
    let path = |name: &str| PathBuf::from(std::env::var(name).unwrap_or_else(|_| panic!("{name}")));
    let report = measure(&path(PREPARED), REPETITIONS);
    super::write_new(&path(OUTPUT), &report).expect("new report");
}
