//! Density pair and start wind of the turbulence in both production drivers (#625 D, #757). Required
//! adapter.
//!
//! `density_drift_tests.rs` compares the drift with FLEXPART 11.2. Here the drivers run complete steps
//! on synthetic canonical weather. The tests show which position and time the pair has, and that a step
//! without a valid pair or wind moves no particle. `wind_frame_tests.rs` compares the turn.

#[allow(clippy::wildcard_imports)]
use super::*;
use crate::gpu::{
    meteorology::{
        resident::{ResidentQueryBatch, ResidentQueryKernels},
        shared_density_sample::{SharedDensitySampler, SharedDensitySamples},
        MeteorologyTimeSelection,
    },
    turbulence_inputs::{SkippedSampler, TEST_SKIPPED_SAMPLER},
    ParticleBuffers,
};
use crate::meteorology::Calendar;
use crate::simulation::ForwardStepMeteorology;

/// Either production driver, after its particles entered.
enum Driver {
    Forward(Box<ForwardTimeLoopDriver>),
    Backward(Box<BackwardTimeLoopDriver>),
}

impl Driver {
    fn both() -> [Self; 2] {
        let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
        [
            Self::Forward(Box::new(forward_driver(ctx))),
            Self::Backward(Box::new(backward_driver())),
        ]
    }

    fn name(&self) -> &'static str {
        match self {
            Self::Forward(_) => "forward",
            Self::Backward(_) => "backward",
        }
    }

    fn context(&self) -> &GpuContext {
        match self {
            Self::Forward(driver) => driver.meteorology_context(),
            Self::Backward(driver) => driver.meteorology_context(),
        }
    }

    fn adopt<'a>(
        &self,
        bracket: CanonicalMeteorologyBracket<'a>,
    ) -> Arc<CanonicalMeteorologyResources<'a>> {
        let mut slot = CanonicalMeteorologySlot::default();
        let prepared = match self {
            Self::Forward(driver) => driver.prepare_canonical_meteorology(bracket, &mut slot),
            Self::Backward(driver) => driver.prepare_canonical_meteorology(bracket, &mut slot),
        };
        Arc::clone(prepared.unwrap().resources())
    }

    fn step(&mut self, owners: &CanonicalMeteorologyResources<'_>) -> Result<(), TimeLoopError> {
        let forcing = ForwardStepForcing::default();
        match self {
            Self::Forward(driver) => {
                let met = ForwardStepMeteorology::from(owners);
                pollster::block_on(driver.run_timestep(met, &forcing)).map(drop)
            }
            Self::Backward(driver) => {
                let wind = unused_wind();
                let absent = [0, 1].map(|_| SurfaceFields::zeros(SHAPE.0, SHAPE.1));
                let met = with_host_fields(owners, &wind, &absent);
                pollster::block_on(driver.run_timestep(&met, &forcing)).map(drop)
            }
        }
    }

    fn time(&self) -> i64 {
        match self {
            Self::Forward(driver) => driver.current_time_seconds(),
            Self::Backward(driver) => driver.current_time_seconds(),
        }
    }

    fn particles(&self) -> Vec<Particle> {
        match self {
            Self::Forward(driver) => pollster::block_on(driver.test_raw_particles()),
            Self::Backward(driver) => pollster::block_on(driver.test_raw_particles()),
        }
    }

    fn sampling(&self) -> Option<&TurbulenceSampling> {
        match self {
            Self::Forward(driver) => driver.test_turbulence_sampling(),
            Self::Backward(driver) => driver.test_turbulence_sampling(),
        }
    }

    /// Words of the density pairs that the last step used.
    fn pairs(&self) -> Vec<u32> {
        let sampling = self.sampling().expect("a step with turbulence");
        words(self.context(), sampling.test_density_pairs())
    }

    /// Whether the run ends with an error, at the latest when its result is asked for.
    fn has_failed(&mut self, step: Result<(), TimeLoopError>) -> bool {
        step.is_err()
            || match self {
                Self::Forward(driver) => pollster::block_on(driver.sync_particle_store()).is_err(),
                Self::Backward(_) => false,
            }
    }
}

fn words(ctx: &GpuContext, buffer: &wgpu::Buffer) -> Vec<u32> {
    let count = 2 * PARTICLES;
    let values = crate::gpu::download_buffer_typed(ctx, buffer, count, "density pairs");
    pollster::block_on(values).unwrap()
}

/// The pair of each particle from a sampler of its own, at these positions and this time.
fn sample(
    ctx: &GpuContext,
    owners: &CanonicalMeteorologyResources<'_>,
    particles: &[Particle],
    time: i64,
) -> Vec<u32> {
    let count = u32::try_from(particles.len()).unwrap();
    let grid = owners.bracket().horizontal_grid();
    let batch = ResidentQueryBatch::new(ctx, grid, count, count).unwrap();
    let samples = SharedDensitySamples::new(ctx, count).unwrap();
    let input = ParticleBuffers::from_particles(ctx, particles);
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    batch
        .encode_particles(
            ctx,
            &input,
            &ResidentQueryKernels::new(ctx).unwrap(),
            &mut encoder,
        )
        .unwrap();
    let time = MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(
        Calendar::Gregorian,
        time,
    ));
    SharedDensitySampler::new(ctx)
        .unwrap()
        .encode(
            ctx,
            owners.density_fields().unwrap(),
            time,
            &batch,
            &samples,
            &mut encoder,
        )
        .unwrap();
    ctx.submit(encoder.finish()).unwrap();
    words(ctx, samples.values())
}

/// Each step uses the pair at the position and time of its start, before the transport.
#[test]
fn test_turbulence_density_is_sampled_at_the_start_of_each_step() {
    let weather = Weather::new();
    for mut driver in Driver::both() {
        let name = driver.name();
        let owners = driver.adopt(weather.bracket(driver.context()));
        // The forward source emits its particles at the start of the second step.
        for _ in 0..2 {
            driver.step(&owners).unwrap();
        }
        for step in 2..STEPS {
            let (before, start) = (driver.particles(), driver.time());
            assert!(before.iter().all(Particle::is_active), "{name} step {step}");
            driver.step(&owners).unwrap();
            let used = driver.pairs();
            let ctx = driver.context();
            assert!(
                used == sample(ctx, &owners, &before, start),
                "{name} {step}"
            );
            let (after, end) = (driver.particles(), driver.time());
            assert!(used != sample(ctx, &owners, &after, start), "{name} {step}");
            assert!(used != sample(ctx, &owners, &before, end), "{name} {step}");
            let distinct: std::collections::BTreeSet<_> = used.chunks(2).collect();
            assert!(distinct.len() > PARTICLES / 2, "{name}: one value for many");
        }
        println!(
            "DENSITY-DRIFT-625 {name} production steps: {}",
            json!(GpuAdapterEvidence::from_context(driver.context()))
        );
    }
}

/// Canonical weather without air density is refused before anything changes.
#[test]
fn test_turbulence_without_air_density_is_refused_by_both_drivers() {
    let weather = Weather::new();
    for mut driver in Driver::both() {
        let (uv, w) = winds(driver.context(), &weather);
        let bracket = weather.bracket_without_density(driver.context(), uv, w);
        let owners = driver.adopt(bracket);
        let (before, start) = (driver.particles(), driver.time());
        let error = driver.step(&owners).unwrap_err();
        assert!(
            matches!(
                error,
                TimeLoopError::CanonicalMeteorology(MeteorologyCompositionError::Missing(_))
            ),
            "{error}"
        );
        assert_eq!(driver.time(), start);
        assert!(driver.sampling().is_none());
        let bytes = |particles: &[Particle]| bytemuck::cast_slice::<_, u8>(particles).to_vec();
        assert!(bytes(&before) == bytes(&driver.particles()));
    }
}

/// Reasons why a step has no valid samples.
#[derive(Clone, Copy, Debug)]
enum Fault {
    /// Overwrite density (0) or gradient (1) of these analyses everywhere. One analysis is enough
    /// for a value that is not finite.
    Field(&'static [usize], usize, f32),
    /// Overwrite U (0) or V (1) of one analysis everywhere, after the scan of the bracket.
    Wind(usize, usize, f32),
    Skipped(SkippedSampler),
}

/// A step without valid samples moves nothing and ends the run.
#[test]
fn test_turbulence_without_valid_density_or_wind_ends_both_runs() {
    let faults = [
        Fault::Field(&[0], 0, f32::NAN),
        Fault::Field(&[0, 1], 0, 0.0),
        Fault::Field(&[0, 1], 0, -1.0),
        Fault::Field(&[1], 0, f32::INFINITY),
        Fault::Field(&[0], 1, f32::NAN),
        Fault::Field(&[1], 1, f32::NEG_INFINITY),
        Fault::Skipped(SkippedSampler::Pbl),
        Fault::Skipped(SkippedSampler::Density),
        Fault::Wind(0, 0, f32::NAN),
        Fault::Wind(1, 1, f32::INFINITY),
    ];
    let weather = Weather::new();
    for fault in faults {
        for mut driver in Driver::both() {
            let label = format!("{} {fault:?}", driver.name());
            let (uv, w) = winds(driver.context(), &weather);
            let density = weather.density(driver.context(), &uv);
            let wind_sources = uv.clone();
            let bracket = weather
                .bracket_without_density(driver.context(), uv, w)
                .with_air_density(density.clone())
                .unwrap();
            let owners = driver.adopt(bracket);
            for _ in 0..2 {
                driver.step(&owners).unwrap();
            }
            match fault {
                Fault::Field(analyses, field, value) => {
                    for analysis in analyses {
                        let buffer = density[*analysis].resident()[field].read_only();
                        let count = u32::try_from(buffer.size() / 4).unwrap();
                        overwrite_at(driver.context(), buffer, value.to_bits(), count, 0);
                    }
                }
                Fault::Wind(analysis, component, value) => {
                    let buffer = wind_sources[analysis].resident()[component].read_only();
                    let count = u32::try_from(buffer.size() / 4).unwrap();
                    overwrite_at(driver.context(), buffer, value.to_bits(), count, 0);
                }
                Fault::Skipped(sampler) => TEST_SKIPPED_SAMPLER.set(Some(sampler)),
            }
            let before = driver.particles();
            assert!(before.iter().all(Particle::is_active), "{label}");
            let result = driver.step(&owners);
            TEST_SKIPPED_SAMPLER.set(None);
            assert_eq!(permit(driver.context(), driver.sampling())[1], 1, "{label}");
            for (before, after) in before.iter().zip(driver.particles()) {
                // The forward run stops the particles where they are. The backward run publishes nothing.
                let mut expected = *before;
                expected.flags = after.flags;
                assert_eq!(
                    bytemuck::bytes_of(&expected),
                    bytemuck::bytes_of(&after),
                    "{label}"
                );
            }
            assert!(driver.has_failed(result), "{label}");
        }
    }
}
