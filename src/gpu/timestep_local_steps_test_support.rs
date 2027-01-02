//! Prescribed numbers, exchanged rules, missing passes and the trace of the diagnostic local steps
//! (#630).

use super::{
    LocalStage, LocalStepRoute, LogicalParticlePopulation, ParticleBuffers, PhiloxCounter,
};
use crate::gpu::GpuContext;
use crate::physics::{LogicalPhiloxLayout, ParticlePhiloxProcess};
use std::cell::{Cell, RefCell};

/// A text of one of the two shaders and what stands there instead, with the number of its uses.
pub(crate) struct TestRule {
    pub(crate) from: &'static str,
    pub(crate) to: &'static str,
    pub(crate) uses: usize,
}

thread_local! {
    /// Numbers of a particle in an interval, for the next route. It reads them from a buffer, in the
    /// order of the original, and begins again behind the last one.
    pub(crate) static TEST_LOCAL_NUMBERS: Cell<Option<usize>> = const { Cell::new(None) };
    /// Rules that the next route exchanges.
    pub(crate) static TEST_LOCAL_RULES: RefCell<Vec<TestRule>> = const { RefCell::new(Vec::new()) };
    /// A pass (stage, local step) that is left out once.
    pub(crate) static TEST_SKIPPED_STAGE: Cell<Option<(u32, u32)>> = const { Cell::new(None) };
    /// The next route draws the numbers of production, which has one local step.
    pub(crate) static TEST_PRODUCTION_COUNTER: Cell<bool> = const { Cell::new(false) };
}

pub(super) fn with_test_rules(source: String) -> String {
    TEST_LOCAL_RULES.with_borrow_mut(|rules| {
        rules.iter_mut().fold(source, |source, rule| {
            let found = source.matches(rule.from).count();
            rule.uses += found;
            if found == 0 {
                return source;
            }
            source.replace(rule.from, rule.to)
        })
    })
}

/// The entries of the original: 0 and 1 for the pair, 3 + j for substep j (turbulence_mod.f90:75-184).
pub(super) fn test_draw_pair(table: usize) -> String {
    format!(
        "
@group(0) @binding(8) var<storage, read> test_numbers: array<f32>;
fn draw_pair(counter: vec4<u32>, offset: u32, pair: u32, key: vec2<u32>) -> vec2<f32> {{
    let particle = offset / ((2u + params.n_substeps + 3u) / 4u);
    let local_step = (params._pad1 % 4096u) / 4u;
    let entry = local_step * (3u + params.n_substeps) + select(1u + 2u * pair, 0u, pair == 0u);
    return vec2<f32>(test_numbers[particle * {table}u + entry % {table}u],
                     test_numbers[particle * {table}u + (entry + 1u) % {table}u]);
}}
"
    )
}

pub(super) struct TestLocalSteps {
    numbers: Option<wgpu::Buffer>,
    has_production_counter: bool,
    /// The particles after each local step in the layer.
    trace: RefCell<Vec<wgpu::Buffer>>,
}

impl TestLocalSteps {
    pub(super) fn new(ctx: &GpuContext, capacity: u32) -> Self {
        let numbers = TEST_LOCAL_NUMBERS.get().map(|table| {
            ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("prescribed numbers of the local steps"),
                size: u64::from(capacity) * table as u64 * 4,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
                mapped_at_creation: false,
            })
        });
        Self {
            numbers,
            has_production_counter: TEST_PRODUCTION_COUNTER.take(),
            trace: RefCell::default(),
        }
    }

    pub(super) fn storages(&self) -> usize {
        self.numbers.iter().len()
    }

    pub(super) const fn numbers(&self) -> Option<&wgpu::Buffer> {
        self.numbers.as_ref()
    }

    pub(super) fn is_skipped(&self, stage: LocalStage, local_step: u32) -> bool {
        let is_skipped = TEST_SKIPPED_STAGE.get() == Some((stage as u32, local_step));
        if is_skipped {
            TEST_SKIPPED_STAGE.set(None);
        }
        is_skipped
    }

    /// Counter of production for four substeps.
    pub(super) fn counter(
        &self,
        initial: PhiloxCounter,
        population: LogicalParticlePopulation,
        interval: u32,
    ) -> Option<PhiloxCounter> {
        let process = ParticlePhiloxProcess::Turbulence {
            vertical_substeps: 4,
        };
        let layout = LogicalPhiloxLayout::new(population, process).unwrap();
        self.has_production_counter
            .then(|| layout.step_counter(initial, interval))
    }

    pub(super) fn trace(
        &self,
        ctx: &GpuContext,
        stage: LocalStage,
        particles: &ParticleBuffers,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        match stage {
            LocalStage::Begin => self.trace.borrow_mut().clear(),
            LocalStage::Advance => {
                let source = &particles.particle_buffer;
                let copy = ctx.device.create_buffer(&wgpu::BufferDescriptor {
                    label: Some("particles after a local step"),
                    size: source.size(),
                    usage: wgpu::BufferUsages::COPY_SRC | wgpu::BufferUsages::COPY_DST,
                    mapped_at_creation: false,
                });
                encoder.copy_buffer_to_buffer(source, 0, &copy, 0, source.size());
                self.trace.borrow_mut().push(copy);
            }
            _ => {}
        }
    }
}

impl LocalStepRoute {
    /// Go on with another arm. The pipelines and lanes do not depend on it.
    pub(crate) fn test_set_arm(&mut self, arm: super::LocalStepArm) {
        self.arm = arm;
    }

    /// Numbers of all particles for the next interval, in logical order.
    pub(crate) fn test_write_numbers(&self, ctx: &GpuContext, numbers: &[f32]) {
        let buffer = self.test.numbers.as_ref().expect("prescribed numbers");
        assert_eq!(buffer.size(), size_of_val(numbers) as u64);
        ctx.queue
            .write_buffer(buffer, 0, bytemuck::cast_slice(numbers));
    }

    /// The particles after each local step of the last interval.
    pub(crate) fn test_trace(&self) -> Vec<wgpu::Buffer> {
        self.test.trace.borrow().clone()
    }
}
