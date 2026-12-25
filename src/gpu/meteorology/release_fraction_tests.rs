//! Releases whose cell fraction rounds to 1.0 are placed on the cell edge and sampled (#565).
//! Required adapter.
use super::transport_status_tests::{encode_step, fatal_words, with_meteorology};
use super::wind_qualification_tests::{sources, CAPACITY};
use super::*;
use crate::config::ReleaseConfig;
use crate::gpu::advection_resident::{
    ResidentAdvectionKernels, ResidentTransportScratch, ResidentTransportStatus,
};
use crate::gpu::retirement_records::RetirementRecords;
use crate::gpu::ParticleBuffers;
use crate::particles::{Particle, ParticleStore};
use crate::release::{ReleaseManager, ReleaseSpec};
use crate::simulation::ForwardTimeLoopMode;

/// Far less than 2^-25 of a cell, and well above the spacing of f64 at these coordinates.
const BELOW_EDGE_DEG: f64 = 1.0e-11;
/// Six transport steps and the terminal boundary.
const STEPS: usize = 7;
const START: &str = "20240101000000";

fn grid() -> GridDomain {
    GridDomain {
        xlon0: 6.0,
        ylat0: 50.0,
        dx: 0.25,
        dy: 0.25,
        nx: 8,
        ny: 4,
    }
}

struct Source {
    lon: [f64; 2],
    lat: [f64; 2],
    particles: usize,
    seed: Option<u64>,
}

fn point(lon: f64, lat: f64) -> Source {
    Source {
        lon: [lon; 2],
        lat: [lat; 2],
        particles: 1,
        seed: None,
    }
}

fn releases(sources: &[Source], species: &[crate::config::SpeciesConfig]) -> Vec<ReleaseSpec> {
    let input: Vec<String> = sources
        .iter()
        .enumerate()
        .map(|(index, source)| {
            let seed = source
                .seed
                .map_or(String::new(), |seed| format!(",SAMPLING_SEED={seed}"));
            format!(
                "ID=q565-{index},START={START},END={START},LON_MIN={:?},LON_MAX={:?},\
                 LAT_MIN={:?},LAT_MAX={:?},Z1=100,Z2=100,VERTICAL_REF=agl,PARTICLES={},\
                 MASS_SPECIES='12'{seed}",
                source.lon[0], source.lon[1], source.lat[0], source.lat[1], source.particles
            )
        })
        .collect();
    let parsed =
        ReleaseConfig::parse_many(&input.join("\n"), std::path::Path::new("q565/RELEASES"))
            .unwrap();
    ReleaseConfig::normalize_forward_mass(&parsed, species).unwrap()
}

fn bytes(particles: &[Particle]) -> &[u8] {
    bytemuck::cast_slice(particles)
}

fn assert_canonical(particles: &[Particle]) {
    for p in particles {
        assert!((0.0..1.0).contains(&p.pos_x), "fraction {}", p.pos_x);
        assert!((0.0..1.0).contains(&p.pos_y), "fraction {}", p.pos_y);
    }
}

/// Run the production driver to its end. Returns the released and the final particles.
fn run_forward(sources_of_run: &[Source]) -> (Vec<Particle>, Vec<Particle>) {
    let (config, _) = sources();
    let species = config.transport_settling.as_ref().unwrap().species.clone();
    let capacity = sources_of_run.iter().map(|source| source.particles).sum();
    let mut driver = pollster::block_on(ForwardTimeLoopDriver::new_with_mode(
        config,
        &releases(sources_of_run, &species),
        &species,
        grid(),
        capacity,
        ForwardTimeLoopMode::DeterministicAdvectionOnly,
    ))
    .expect("admitted releases on the required forward WGSL adapter");
    let snapshots = [0, 6].map(|offset| analytic_snapshot(START_SECONDS + offset, true));
    let runtimes = snapshots
        .each_ref()
        .map(|s| runtime(s, "#565 declared synthetic geometry"));
    let mut slot = CanonicalMeteorologySlot::default();
    let source = bracket(
        driver.meteorology_context(),
        snapshots.each_ref(),
        runtimes.each_ref(),
    );
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let mut released = Vec::new();
    for step in 0..STEPS {
        pollster::block_on(driver.run_timestep(&*owners, &ForwardStepForcing::default())).unwrap();
        if step == 0 {
            released = pollster::block_on(driver.download_last_release()).unwrap();
        }
    }
    pollster::block_on(driver.finalize()).expect("the sampler accepts every released position");
    let (last, ..) = pollster::block_on(driver.test_advection_state());
    (released, last)
}

/// A point, a stratified box and a seeded box start just below a cell edge on both axes. Each
/// particle has the words of the same release that starts exactly on the edge.
#[test]
fn test_device_release_just_below_a_cell_edge_runs_like_one_on_the_edge() {
    let (lon, lat) = (6.75, 50.25);
    let (west, south) = (lon - BELOW_EDGE_DEG, lat - BELOW_EDGE_DEG);
    let area = |lon, lat, seed| Source {
        lon: [lon, 6.95],
        lat: [lat, 50.45],
        particles: 4,
        seed,
    };
    // The deterministic route admits one release for each run.
    for [below, edge] in [
        [point(west, south), point(lon, lat)],
        [area(west, south, None), area(lon, lat, None)],
        [area(west, south, Some(91)), area(lon, lat, Some(91))],
    ] {
        let count = below.particles;
        let (released, last) = run_forward(&[below]);
        let (edge_released, edge_last) = run_forward(&[edge]);
        assert_eq!(released.len(), count);
        assert_canonical(&released);
        if count == 1 {
            let corner = released[0];
            assert_eq!((corner.cell_x, corner.cell_y), (3, 1));
            assert_eq!((corner.pos_x.to_bits(), corner.pos_y.to_bits()), (0, 0));
        }
        // Position, mass, release ordinal, logical identity and the seeded draws.
        assert_eq!(bytes(&released), bytes(&edge_released));
        assert!(last.iter().all(Particle::is_active));
        assert_ne!(bytes(&last), bytes(&released), "no particle moved");
        assert_eq!(bytes(&last), bytes(&edge_last));
    }
}

/// The host scheduler stores the edge itself, also where that edge bounds the domain. The sampler
/// accepts all three places. Transport then applies its own exit rule: east exclusive, north inclusive.
#[test]
fn test_host_release_just_below_a_cell_edge_is_sampled() {
    with_meteorology(|driver, owners| {
        let ctx = driver.meteorology_context();
        let (config, _) = sources();
        let species = &config.transport_settling.as_ref().unwrap().species;
        let below = [
            point(6.75 - BELOW_EDGE_DEG, 50.25 - BELOW_EDGE_DEG),
            point(7.75 - BELOW_EDGE_DEG, 50.375),
            point(6.875, 50.75 - BELOW_EDGE_DEG),
        ];
        let mut manager = ReleaseManager::from_specs(&releases(&below, species), grid()).unwrap();
        let mut store = ParticleStore::with_capacity(CAPACITY);
        let report = manager.inject_for_time(START, &mut store).unwrap();
        assert_eq!(report.released_count, CAPACITY);
        let start = store.as_slice().to_vec();
        assert_canonical(&start);
        let places: Vec<_> = start
            .iter()
            .map(|p| (p.cell_x, p.pos_x, p.cell_y, p.pos_y))
            .collect();
        assert_eq!(
            places,
            [(3, 0.0, 1, 0.0), (7, 0.0, 1, 0.5), (3, 0.5, 3, 0.0)]
        );

        let population = ParticleBuffers::from_particles(ctx, &start);
        let status = ResidentTransportStatus::new(ctx, CAPACITY).unwrap();
        let records = RetirementRecords::new(ctx, CAPACITY);
        let scratch = ResidentTransportScratch::new(ctx, CAPACITY).unwrap();
        let kernels = ResidentAdvectionKernels::new(ctx).unwrap();
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        let step = encode_step(
            ctx,
            owners,
            &population,
            &status,
            &records,
            &scratch,
            &kernels,
            0,
            &mut encoder,
        )
        .unwrap();
        ctx.queue.submit(Some(encoder.finish()));
        let read = |buffer: &wgpu::Buffer| {
            let size = usize::try_from(buffer.size()).unwrap();
            pollster::block_on(crate::gpu::download_buffer_bytes(ctx, buffer, size)).unwrap()
        };
        assert_eq!(
            fatal_words(bytemuck::cast_slice(&read(&step.status))),
            [0; 7]
        );
        let after = read(&population.particle_buffer);
        let after: &[Particle] = bytemuck::cast_slice(&after);
        // Wind blows to the north-east, so only the interior particle stays.
        assert_eq!(
            after.iter().map(Particle::is_active).collect::<Vec<_>>(),
            [true, false, false]
        );
        assert!(after[0].vel_u > 0.0 && after[0].vel_v > 0.0);
        assert_canonical(&after[..1]);
    });
}
