//! Air density of a synthetic canonical bracket, which every run with turbulence needs (#625).

use flexpart_gpu::gpu::shared_height::PreparedSharedHeightUv;
use flexpart_gpu::gpu::shared_height_density::{
    PreparedSharedHeightDensity, SharedHeightDensityPreparer, SharedHeightDensitySource,
};
use flexpart_gpu::gpu::GpuContext;
use flexpart_gpu::meteorology::{vertical::VerticalRuntimeView, Snapshot};
use std::sync::Arc;

/// Prepare density and gradient of the two analyses whose winds are `uv`.
pub fn prepared_density(
    ctx: &GpuContext,
    snapshots: [&Snapshot; 2],
    views: [VerticalRuntimeView<'_>; 2],
    uv: &[Arc<PreparedSharedHeightUv>; 2],
) -> [Arc<PreparedSharedHeightDensity>; 2] {
    let preparer =
        pollster::block_on(SharedHeightDensityPreparer::new(ctx)).expect("density preparer");
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let density = [0, 1].map(|i| {
        let source =
            SharedHeightDensitySource::upload(ctx, snapshots[i], views[i], Arc::clone(&uv[i]))
                .expect("density source");
        Arc::new(
            preparer
                .prepare(ctx, &source, &mut encoder)
                .expect("prepared density"),
        )
    });
    ctx.submit(encoder.finish()).expect("density submission");
    density
}
