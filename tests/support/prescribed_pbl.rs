//! Declared boundary-layer values for tests of a turbulence kernel alone (#113 P6).

use flexpart_gpu::gpu::{GpuContext, PrescribedPblSamples};
use flexpart_gpu::particles::Particle;
use flexpart_gpu::pbl::PblState;

/// Give each particle slot the values of the grid node that its cell names, without interpolation.
///
/// These tests put one registered case into each node and select it with the cell of the particle.
/// A cell outside the grid is an error of the test.
pub fn prescribed_pbl(
    ctx: &GpuContext,
    cases: &PblState,
    particles: &[Particle],
) -> PrescribedPblSamples {
    let lanes: Vec<[f32; 4]> = particles
        .iter()
        .map(|particle| {
            let node = [particle.cell_x, particle.cell_y]
                .map(|cell| usize::try_from(cell).expect("cell of a declared case"));
            [
                cases.ustar[node],
                cases.wstar[node],
                cases.oli[node],
                cases.hmix[node],
            ]
        })
        .collect();
    PrescribedPblSamples::new(ctx, &lanes)
}
