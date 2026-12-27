//! Air density on two complete prepared analyses, and the device memory that it adds (#625).
//!
//! It exists in test builds only and uses the production stream. The memory is the counter of the
//! `wgpu` allocator, before and after, so it contains the padding of the allocator.

use super::{sha256_hex, BundleSource, Preparation};
use flexpart_gpu::{
    gpu::{buffers::wait_for_submitted_work, GpuContext},
    simulation::weather::WeatherStream,
};
use std::{path::PathBuf, sync::Arc};

const PREPARED: &str = "FLEXPART_GPU_625_PREPARED";
/// Dry air at 1 bar and -70 degree C. No density of the atmosphere is larger.
const LARGEST_DENSITY_KG_M3: f32 = 1.75;

fn allocated_bytes(ctx: &GpuContext) -> u64 {
    wait_for_submitted_work(ctx).expect("device");
    let report = ctx.device.generate_allocator_report();
    report.expect("allocator report").total_allocated_bytes
}

#[test]
#[ignore = "complete prepared analyses, needs FLEXPART_GPU_625_PREPARED and an adapter"]
fn measure_density_of_two_complete_analyses() {
    let folder = PathBuf::from(std::env::var(PREPARED).expect(PREPARED));
    let text = std::fs::read(folder.join("preparation.json")).expect("preparation");
    let preparation: Preparation = serde_json::from_slice(&text).expect("preparation");
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("adapter"));
    let adapter = ctx.adapter_info();
    println!("DENSITY-625 adapter {} {:?}", adapter.name, adapter.backend);
    let epochs: Vec<_> = preparation.members.values().map(|m| m.epoch_s).collect();
    let mut resident = Vec::new();
    for density in [false, true] {
        let before = allocated_bytes(&ctx);
        let source = BundleSource::new(&preparation, &folder).expect("source");
        let stream = WeatherStream::new(Arc::clone(&ctx), source, epochs[0], epochs[1]);
        let mut stream = pollster::block_on(stream).expect("stream");
        if density {
            stream = pollster::block_on(stream.with_air_density()).expect("density");
        }
        let bracket = pollster::block_on(stream.next_bracket())
            .expect("complete device status")
            .expect("bracket");
        resident.push(allocated_bytes(&ctx) - before);
        for analysis in bracket.analyses() {
            let Some(prepared) = analysis.density() else {
                assert!(!density);
                continue;
            };
            let fields = pollster::block_on(prepared.read_fields(&ctx));
            let [rho, gradient] = fields.expect("values");
            assert!(gradient.iter().all(|value| value.is_finite()));
            assert!(rho
                .iter()
                .all(|value| *value > 0.0 && *value < LARGEST_DENSITY_KG_M3));
            let range = |values: &[f32]| {
                values
                    .iter()
                    .fold([f32::MAX, f32::MIN], |[low, high], value| {
                        [low.min(*value), high.max(*value)]
                    })
            };
            println!(
                "DENSITY-625 analysis nodes={} rho={:?} gradient={:?} sha256={}",
                rho.len(),
                range(&rho),
                range(&gradient),
                sha256_hex(bytemuck::cast_slice(&rho))
            );
        }
    }
    println!(
        "DENSITY-625 memory winds={} with_density={} added_per_analysis={}",
        resident[0],
        resident[1],
        (resident[1] - resident[0]) / 2
    );
}
