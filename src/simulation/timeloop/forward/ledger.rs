//! Device-owned stable forward inventory and its explicit observation boundary.

use super::ForwardTimeLoopDriver;
use crate::gpu::advection_resident::{CountedPass, ResidentTransportStatus};
use crate::gpu::error_scopes::with_device_errors;
use crate::gpu::meteorology::resident::QueryPass;
use crate::gpu::release::ReleaseProducer;
use crate::gpu::retirement_records::RetirementRecords;
use crate::gpu::{download_buffer_typed, workgroups_1d, GpuContext, ParticleBuffers};
use crate::particles::{Particle, MAX_SPECIES};
use crate::release::ReleaseAllocationEntry;
use crate::simulation::timeloop::error::TimeLoopError;
use crate::validation::mass_ledger::{
    LedgerBalance, LedgerObservation, LedgerPhase, LedgerStep, MassInventory,
};
use wgpu::util::DeviceExt;

type SpeciesMass = [f32; MAX_SPECIES];

/// Digits of one exact mass sum, as in `exact_mass_sum.wgsl`.
const MASS_DIGITS: usize = 13;
/// Bits of one digit.
const MASS_DIGIT_BITS: u32 = 24;
const MASS_DIGIT_MASK: u64 = (1 << MASS_DIGIT_BITS) - 1;
/// Binary exponent of the lowest digit: the smallest binary32 value is 2^-149.
const MASS_UNIT_EXPONENT: i32 = -149;
/// Slots per first-pass workgroup and partial sums per combining workgroup. More terms could
/// overflow a digit (`MAX_TERMS` in `exact_mass_sum.wgsl`).
const REDUCTION_FAN_IN: u32 = 256;
/// Quantities that the reduction sums per species: arrived release, exits and airborne stock.
const OBSERVED_QUANTITIES: usize = 3;
/// Words of one partial result on the device: the fault and all digits.
const PARTIAL_SUM_WORDS: u64 = 1 + (OBSERVED_QUANTITIES * MAX_SPECIES * MASS_DIGITS) as u64;
/// Code and lane of a step that the run status refused, as in `forward_mass_ledger.wgsl`.
const TRANSPORT_FAILED: u32 = 1;
const NO_LANE: u32 = u32::MAX;
/// Invocations per audit workgroup.
const AUDIT_WORKGROUP: u32 = 64;

/// Exact sum of binary32 masses in kilograms: digits of 24 bits, lowest first, in units of
/// 2^-149 kg. `exact_mass_sum.wgsl` owns the format and its range.
#[repr(transparent)]
#[derive(Clone, Copy, bytemuck::Pod, bytemuck::Zeroable)]
struct ExactMass([u32; MASS_DIGITS]);

impl ExactMass {
    /// The sum as binary64 [kg]. The host audit subtracts these values. A binary32 value
    /// would lose a small transfer in the rounding of the stock (#505).
    fn kilograms(self) -> f64 {
        let mut weight = 2.0_f64.powi(MASS_UNIT_EXPONENT);
        self.0.iter().fold(0.0, |sum, &digit| {
            let next = sum + f64::from(digit) * weight;
            weight *= f64::from(1_u32 << MASS_DIGIT_BITS);
            next
        })
    }

    /// One mass of an admitted particle.
    fn of(mass: f32) -> Self {
        let mut sums = [0; MASS_DIGITS];
        add_mass(&mut sums, mass);
        Self::from_digit_sums(sums)
    }

    /// Carry digit sums, or `None` if the value does not fit.
    fn checked_carry(sums: [u64; MASS_DIGITS]) -> Option<Self> {
        let mut carry = 0_u64;
        let mut digits = [0; MASS_DIGITS];
        for (digit, sum) in digits.iter_mut().zip(sums) {
            let value = sum.checked_add(carry)?;
            carry = value >> MASS_DIGIT_BITS;
            *digit = (value & MASS_DIGIT_MASK) as u32;
        }
        (carry == 0).then_some(Self(digits))
    }

    fn checked_add(self, other: Self) -> Option<Self> {
        let mut sums = self.0.map(u64::from);
        for (sum, digit) in sums.iter_mut().zip(other.0) {
            *sum += u64::from(digit);
        }
        Self::checked_carry(sums)
    }

    fn checked_mul(self, count: u64) -> Option<Self> {
        let mut products = [0; MASS_DIGITS];
        for (product, digit) in products.iter_mut().zip(self.0) {
            *product = u64::from(digit).checked_mul(count)?;
        }
        Self::checked_carry(products)
    }

    /// Digit sums before the carry. 2^40 masses fit, so one release batch always does.
    fn from_digit_sums(sums: [u64; MASS_DIGITS]) -> Self {
        let mut carry = 0;
        Self(sums.map(|sum| {
            let value = sum + carry;
            carry = value >> MASS_DIGIT_BITS;
            (value & MASS_DIGIT_MASK) as u32
        }))
    }
}

/// Add the magnitude of one binary32 mass to digit sums.
fn add_mass(sum: &mut [u64; MASS_DIGITS], mass: f32) {
    let bits = mass.to_bits() & 0x7fff_ffff;
    let exponent = bits >> 23;
    let significand = u64::from(bits & 0x007f_ffff) | (u64::from(exponent != 0) << 23);
    let position = exponent.max(1) - 1;
    let digit = (position / MASS_DIGIT_BITS) as usize;
    let shifted = significand << (position % MASS_DIGIT_BITS);
    sum[digit] += shifted & MASS_DIGIT_MASK;
    sum[digit + 1] += shifted >> MASS_DIGIT_BITS;
}

/// Book the injection of one release batch per species slot, as the release producer.
///
/// This is one side of the balance and must not depend on the other side (#509). It reads the
/// admitted payload in host memory before the upload. The device audit reads the particles that
/// arrived on the device. A mass that is negative or not finite has no meaning here: the audit
/// refuses its slot whatever was booked.
fn book_release(batch: &[Particle]) -> SpeciesStock {
    let mut sums = [[0_u64; MASS_DIGITS]; MAX_SPECIES];
    for particle in batch {
        for (sum, mass) in sums.iter_mut().zip(particle.mass) {
            add_mass(sum, mass);
        }
    }
    sums.map(ExactMass::from_digit_sums)
}

type SpeciesStock = [ExactMass; MAX_SPECIES];

#[repr(C)]
#[derive(Clone, Copy, bytemuck::Pod, bytemuck::Zeroable)]
struct LedgerStatus {
    code: u32,
    step: u32,
    lane: u32,
    committed: u32,
}

impl LedgerStatus {
    fn validate(self, expected_step: u32) -> Result<(), TimeLoopError> {
        if self.code != 0 {
            return Err(TimeLoopError::MassLedgerRejected {
                code: self.code,
                step: self.step,
                lane: self.lane,
            });
        }
        if self.step != expected_step || self.committed != 1 {
            return Err(TimeLoopError::MassLedgerUnavailable);
        }
        Ok(())
    }
}

/// Observed stocks and exits of the last accepted step, for the reports only.
#[repr(C)]
#[derive(Clone, Copy, bytemuck::Pod, bytemuck::Zeroable)]
struct ObservedMass {
    before: SpeciesStock,
    sample: SpeciesStock,
    horizontal_exit: SpeciesStock,
    airborne: SpeciesStock,
}

#[repr(C)]
#[derive(Clone, Copy, bytemuck::Pod, bytemuck::Zeroable)]
struct DeviceInventory {
    status: LedgerStatus,
    injected: SpeciesStock,
    horizontal_exit: SpeciesStock,
    wet: SpeciesMass,
    dry: SpeciesMass,
    decayed: SpeciesMass,
    age_exit: SpeciesMass,
    mass_exit: SpeciesMass,
    age_and_mass_exit: SpeciesMass,
    released: SpeciesStock,
    last: ObservedMass,
}

impl DeviceInventory {
    /// The boundary in the v1 observation format.
    fn observations(&self, time_seconds: u64, species: usize, terminal: bool) -> LedgerStep {
        let species = (0..species)
            .map(|slot| {
                let before = self.last.before[slot].kilograms();
                let injection = self.released[slot].kilograms();
                let sample = self.last.sample[slot].kilograms();
                let exits = self.last.horizontal_exit[slot].kilograms();
                let airborne = self.last.airborne[slot].kilograms();
                let row = |phase, transfer_kg, airborne_kg| LedgerObservation {
                    phase,
                    transfer_kg,
                    airborne_kg,
                };
                let mut observations = vec![
                    row(LedgerPhase::Wet, 0.0, before),
                    row(LedgerPhase::Release, injection, sample),
                    row(LedgerPhase::Sample, 0.0, sample),
                ];
                if !terminal {
                    observations.extend([
                        row(LedgerPhase::HorizontalExit, exits, airborne),
                        row(LedgerPhase::Dry, 0.0, airborne),
                        row(LedgerPhase::MaximumAgeExit, 0.0, airborne),
                        row(LedgerPhase::MinimumMassExit, 0.0, airborne),
                        row(LedgerPhase::MinimumMassAndMaximumAgeExit, 0.0, airborne),
                    ]);
                }
                observations.push(row(LedgerPhase::Close, 0.0, airborne));
                observations
            })
            .collect();
        LedgerStep {
            time_seconds,
            species,
        }
    }
}

/// Exact mass inventory of one accepted boundary, of one cohort or of several (#577).
///
/// Cohorts are added digit by digit. Their binary64 kilograms would round once per cohort, so the
/// last bits of the sum would depend on the partition.
#[derive(Clone, Copy)]
pub(in crate::simulation::timeloop) struct BoundaryInventory(DeviceInventory);

impl BoundaryInventory {
    /// Add the same boundary of another cohort.
    ///
    /// # Errors
    /// Refuses another boundary, a transfer that the stable ledger does not represent exactly and
    /// a sum beyond the digits. The value is then unusable.
    pub(in crate::simulation::timeloop) fn merge(
        &mut self,
        other: &Self,
    ) -> Result<(), TimeLoopError> {
        let (sum, part) = (&mut self.0, &other.0);
        let exact_only = |inventory: &DeviceInventory| {
            [
                inventory.wet,
                inventory.dry,
                inventory.decayed,
                inventory.age_exit,
                inventory.mass_exit,
                inventory.age_and_mass_exit,
            ]
            .iter()
            .flatten()
            .all(|mass| *mass == 0.0)
        };
        if sum.status.step != part.status.step || !exact_only(sum) || !exact_only(part) {
            return Err(TimeLoopError::CohortRun("ledger boundaries do not match"));
        }
        for (stock, addend) in [
            (&mut sum.injected, &part.injected),
            (&mut sum.horizontal_exit, &part.horizontal_exit),
            (&mut sum.released, &part.released),
            (&mut sum.last.before, &part.last.before),
            (&mut sum.last.sample, &part.last.sample),
            (&mut sum.last.horizontal_exit, &part.last.horizontal_exit),
            (&mut sum.last.airborne, &part.last.airborne),
        ] {
            for (mass, addend) in stock.iter_mut().zip(addend) {
                *mass = mass
                    .checked_add(*addend)
                    .ok_or(TimeLoopError::MassLedgerRange)?;
            }
        }
        Ok(())
    }

    /// Step index of the boundary.
    pub(in crate::simulation::timeloop) fn step(&self) -> u32 {
        self.0.status.step
    }

    /// Whether the injected mass equals the admitted particle masses in every digit.
    pub(in crate::simulation::timeloop) fn injected_exactly(
        &self,
        releases: &[ReleaseAllocationEntry],
    ) -> bool {
        let mut expected = [ExactMass([0; MASS_DIGITS]); MAX_SPECIES];
        for release in releases {
            for lane in &release.lanes {
                let mass = f32::from_bits(lane.particle_mass_bits);
                let slot = &mut expected[usize::from(lane.mass_slot)];
                let Some(sum) = ExactMass::of(mass)
                    .checked_mul(release.particle_count)
                    .and_then(|lane_mass| slot.checked_add(lane_mass))
                else {
                    return false;
                };
                *slot = sum;
            }
        }
        expected.map(|mass| mass.0) == self.0.injected.map(|mass| mass.0)
    }

    /// The boundary in the v1 observation format, converted to kilograms once.
    pub(in crate::simulation::timeloop) fn observations(
        &self,
        time_seconds: u64,
        species: usize,
        terminal: bool,
    ) -> LedgerStep {
        self.0.observations(time_seconds, species, terminal)
    }
}

/// A release of one step: the device payload and the mass that its producer booked for it.
pub(super) struct BookedRelease {
    pub(super) payload: wgpu::Buffer,
    booked: SpeciesStock,
}

/// The particle state of a run that the device changes in place, and the records of its slots.
#[derive(Clone, Copy)]
pub(super) struct Population<'a> {
    pub(super) particles: &'a ParticleBuffers,
    pub(super) records: &'a RetirementRecords,
    pub(super) status: &'a ResidentTransportStatus,
}

/// Uniform words of one audit, as `Params` in the audit shaders.
#[repr(C)]
#[derive(Clone, Copy, bytemuck::Pod, bytemuck::Zeroable)]
struct AuditParams {
    /// Capacity, first release slot, released slots, species, step, outgoing interval, root of
    /// the reduction, slots of the reduction, then the workgroups of one transport pass, of the
    /// partial sums and of all combined sums, padding.
    words: [u32; 12],
    booked: SpeciesStock,
}

#[cfg(test)]
#[path = "ledger_faults.rs"]
mod faults;
#[cfg(test)]
pub(crate) use faults::{
    LedgerFault, ALL_SUMS, EXIT_SUM, FLAGS_WORD, MASS_WORD, TEST_LEDGER_FAULT, TEST_MISSING_AUDIT,
};

/// Requested sizes of the run-owned ledger buffers [bytes], for the memory plan of a run (#575).
pub(crate) struct LedgerBufferBytes {
    /// Device inventory. An explicit observation needs a staging buffer of the same size.
    pub(crate) state: u64,
    /// Stand-in for the release payload of a step without a release.
    pub(crate) absent_input: u64,
    /// Partial sums of the reduction tree, the only ledger buffer that grows with the capacity.
    pub(crate) partial_sums: u64,
}

impl LedgerBufferBytes {
    /// Sizes for a run of `capacity` particle slots.
    pub(crate) fn of(capacity: u32) -> Self {
        let (_, root) = ReductionTree::plan(ReductionTree::leaves(capacity));
        Self {
            state: std::mem::size_of::<DeviceInventory>() as u64,
            absent_input: std::mem::size_of::<Particle>() as u64,
            partial_sums: (u64::from(root) + 1)
                * PARTIAL_SUM_WORDS
                * std::mem::size_of::<u32>() as u64,
        }
    }
}

/// One dispatch that adds neighbouring partial sums.
struct CombineLevel {
    params: wgpu::Buffer,
    groups: u32,
}

/// The exact reduction tree of one particle capacity: its partial sums and inner levels.
struct ReductionTree {
    partials: wgpu::Buffer,
    leaves: u32,
    levels: Vec<CombineLevel>,
    root: u32,
}

impl ReductionTree {
    /// Partial sums that read the particles.
    fn leaves(capacity: u32) -> u32 {
        capacity.div_ceil(REDUCTION_FAN_IN).max(1)
    }

    /// `(first input, inputs, first output)` of every inner level, and the index of the root.
    fn plan(leaves: u32) -> (Vec<[u32; 3]>, u32) {
        let (mut first, mut count, mut levels) = (0, leaves, Vec::new());
        while count > 1 {
            levels.push([first, count, first + count]);
            first += count;
            count = count.div_ceil(REDUCTION_FAN_IN);
        }
        (levels, first)
    }

    fn new(ctx: &GpuContext, capacity: usize) -> Result<Self, TimeLoopError> {
        let capacity = u32::try_from(capacity).map_err(|_| TimeLoopError::MassLedgerRange)?;
        let leaves = Self::leaves(capacity);
        let (plan, root) = Self::plan(leaves);
        let levels = plan
            .into_iter()
            .map(|[first_input, inputs, first_output]| CombineLevel {
                params: ctx
                    .device
                    .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("forward mass combine parameters"),
                        contents: bytemuck::cast_slice(&[
                            first_input,
                            inputs,
                            first_output,
                            capacity,
                        ]),
                        usage: wgpu::BufferUsages::UNIFORM,
                    }),
                groups: inputs.div_ceil(REDUCTION_FAN_IN),
            })
            .collect();
        Ok(Self {
            partials: ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("forward mass partial sums"),
                size: LedgerBufferBytes::of(capacity).partial_sums,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
                mapped_at_creation: false,
            }),
            leaves,
            levels,
            root,
        })
    }
}

pub(super) struct ForwardMassLedger {
    state: wgpu::Buffer,
    empty: wgpu::Buffer,
    tree: ReductionTree,
    partial: QueryPass,
    combine: QueryPass,
    audit: QueryPass,
}

impl ForwardMassLedger {
    /// Allocate the ledger and its reduction for a run of `capacity` particle slots.
    pub(super) fn new(ctx: &GpuContext, capacity: usize) -> Result<Self, TimeLoopError> {
        with_device_errors(&ctx.device, || Self::create(ctx, capacity))
            .map_err(crate::gpu::meteorology::MeteorologyCompositionError::ResidentDevice)?
    }

    fn create(ctx: &GpuContext, capacity: usize) -> Result<Self, TimeLoopError> {
        let buffer = |label, size| {
            ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some(label),
                size,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
                mapped_at_creation: false,
            })
        };
        // The shaders write all workgroup memory before they read it. The generated
        // zeroing makes WARP compile for about 30 s (#348).
        let reduction = |label, source, read_only: &[bool]| {
            QueryPass::with_compilation_options(
                ctx,
                label,
                source,
                read_only,
                wgpu::PipelineCompilationOptions {
                    zero_initialize_workgroup_memory: false,
                    ..Default::default()
                },
            )
        };
        let tree = ReductionTree::new(ctx, capacity);
        let sizes = LedgerBufferBytes::of(0);
        tree.map(|tree| Self {
            state: buffer("forward mass ledger", sizes.state),
            empty: buffer("absent forward operator input", sizes.absent_input),
            tree,
            partial: reduction(
                "forward mass partial sums",
                concat!(
                    include_str!("../../../shaders/exact_mass_sum.wgsl"),
                    include_str!("../../../shaders/pass_completion.wgsl"),
                    include_str!("../../../shaders/forward_mass_partial.wgsl")
                ),
                &[true, true, true, false, false],
            ),
            combine: reduction(
                "forward mass combined sums",
                concat!(
                    include_str!("../../../shaders/exact_mass_sum.wgsl"),
                    include_str!("../../../shaders/pass_completion.wgsl"),
                    include_str!("../../../shaders/forward_mass_combine.wgsl")
                ),
                &[false, false],
            ),
            audit: QueryPass::new(
                ctx,
                "forward mass audit",
                concat!(
                    include_str!("../../../shaders/exact_mass_sum.wgsl"),
                    include_str!("../../../shaders/pass_completion.wgsl"),
                    include_str!("../../../shaders/forward_mass_ledger.wgsl")
                ),
                &[true, false, false],
            ),
        })
    }

    /// Put an admitted batch into the population and book its mass, without submitting.
    #[allow(clippy::too_many_arguments)]
    pub(super) fn encode_release(
        ctx: &GpuContext,
        producer: &ReleaseProducer,
        population: Population<'_>,
        first_slot: usize,
        batch: &[Particle],
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<Option<BookedRelease>, TimeLoopError> {
        let word = |n| u32::try_from(n).map_err(|_| TimeLoopError::MassLedgerRange);
        let slots = [word(first_slot)?, word(batch.len())?];
        Ok(producer.encode_payload(ctx, batch, encoder).map(|payload| {
            producer.encode_placement(
                ctx,
                &payload,
                slots,
                population.particles,
                population.status,
                population.records,
                encoder,
            );
            BookedRelease {
                payload,
                booked: book_release(batch),
            }
        }))
    }

    /// Encode the audit of one step over the population that the step has already changed.
    ///
    /// The audit cannot undo the step. It accepts the step, or it refuses the rest of the run.
    #[allow(clippy::too_many_arguments)]
    pub(super) fn encode_audit(
        &self,
        ctx: &GpuContext,
        population: Population<'_>,
        release: Option<&BookedRelease>,
        outgoing: bool,
        release_slots: std::ops::Range<usize>,
        species: usize,
        step: usize,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), TimeLoopError> {
        let status = population.status.buffer();
        let word = |n| u32::try_from(n).map_err(|_| TimeLoopError::MassLedgerRange);
        // Counted from the capacity here, not where the passes are encoded: a pass that the
        // code forgets must leave a gap (#530).
        let capacity = word(population.particles.capacity())?;
        let groups = |invocations| workgroups_1d(invocations, AUDIT_WORKGROUP).iter().product();
        let level_groups = |level: &CombineLevel| -> u32 { groups(level.groups * AUDIT_WORKGROUP) };
        let words = [
            capacity,
            word(release_slots.start)?,
            word(release_slots.len())?,
            word(species)?,
            word(step)?,
            u32::from(outgoing),
            self.tree.root,
            capacity,
            groups(capacity),
            groups(self.tree.leaves * AUDIT_WORKGROUP),
            self.tree.levels.iter().map(level_groups).sum(),
            0,
        ];
        #[cfg(test)]
        let fault = TEST_LEDGER_FAULT.with(std::cell::Cell::take);
        let booked = release.map_or_else(bytemuck::Zeroable::zeroed, |release| release.booked);
        #[cfg(test)]
        let booked = fault.map_or(booked, |fault| fault.booking(booked));
        let params = ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("forward ledger boundary parameters"),
                contents: bytemuck::bytes_of(&AuditParams { words, booked }),
                usage: wgpu::BufferUsages::UNIFORM,
            });
        let reduced = &params;
        #[cfg(test)]
        let omitting = fault.and_then(|fault| fault.reduction_params(ctx, words));
        #[cfg(test)]
        let reduced = omitting.as_ref().unwrap_or(reduced);
        #[cfg(test)]
        if let Some(fault) = fault {
            fault.encode_transition(ctx, population, step, encoder);
        }
        self.partial.encode(
            ctx,
            &[
                &population.particles.particle_buffer,
                release.map_or(&self.empty, |release| &release.payload),
                population.records.buffer(),
                &self.tree.partials,
                status,
                reduced,
            ],
            CountedPass::PartialSums.invocations(self.tree.leaves * AUDIT_WORKGROUP),
            encoder,
        );
        for level in &self.tree.levels {
            self.combine.encode(
                ctx,
                &[&self.tree.partials, status, &level.params],
                CountedPass::CombinedSums.invocations(level.groups * AUDIT_WORKGROUP),
                encoder,
            );
        }
        #[cfg(test)]
        if let Some(fault) = fault {
            fault.encode_sums(ctx, &self.tree, encoder);
        }
        #[cfg(test)]
        if faults::TEST_MISSING_AUDIT.take() {
            return Ok(());
        }
        self.audit.encode(
            ctx,
            &[&self.tree.partials, status, &self.state, &params],
            1,
            encoder,
        );
        Ok(())
    }

    async fn download(
        &self,
        ctx: &GpuContext,
        step: u32,
    ) -> Result<DeviceInventory, TimeLoopError> {
        let inventory =
            download_buffer_typed::<DeviceInventory>(ctx, &self.state, 1, "forward ledger")
                .await?
                .pop()
                .ok_or(TimeLoopError::MassLedgerUnavailable)?;
        inventory.status.validate(step)?;
        Ok(inventory)
    }

    pub(super) async fn require_success(
        &self,
        ctx: &GpuContext,
        step: u32,
    ) -> Result<(), TimeLoopError> {
        download_buffer_typed::<LedgerStatus>(ctx, &self.state, 1, "forward ledger status")
            .await?
            .pop()
            .ok_or(TimeLoopError::MassLedgerUnavailable)?
            .validate(step)
    }
}

impl ForwardTimeLoopDriver {
    /// Workgroups of every audit dispatch in order, and the bytes of the partial sums.
    #[cfg(test)]
    pub(crate) fn test_ledger_dispatches(&self) -> (Vec<u32>, u64) {
        let tree = &self.mass_ledger.tree;
        let mut groups = vec![tree.leaves];
        groups.extend(tree.levels.iter().map(|level| level.groups));
        groups.push(1);
        (groups, tree.partials.size())
    }

    /// Whether booked injection equals observed stock plus exits in every digit, per species.
    #[cfg(test)]
    pub(crate) async fn test_ledger_closes_without_residual(
        &self,
    ) -> Result<Vec<bool>, TimeLoopError> {
        let step = self
            .latest_submitted_ledger_step
            .ok_or(TimeLoopError::MassLedgerUnavailable)?;
        let inventory = self.download_inventory(step).await?;
        Ok((0..self.ledger_species_count())
            .map(|slot| {
                let mut accounted = inventory.last.airborne[slot].0.map(u64::from);
                for (sum, exit) in accounted.iter_mut().zip(inventory.horizontal_exit[slot].0) {
                    *sum += u64::from(exit);
                }
                ExactMass::from_digit_sums(accounted).0 == inventory.injected[slot].0
            })
            .collect())
    }

    /// Read the last committed production ledger boundary in the stable v1
    /// observation format. Time is relative to the configured start, in seconds.
    ///
    /// # Errors
    /// Returns an error for a rejected run, failed readback, or missing boundary.
    pub async fn download_mass_ledger_step(&self) -> Result<LedgerStep, TimeLoopError> {
        self.require_valid_run()?;
        let step = self
            .latest_submitted_ledger_step
            .ok_or(TimeLoopError::MassLedgerUnavailable)?;
        let inventory = self.download_inventory(step).await?;
        let time_seconds = u64::from(step) * self.config.timestep_seconds.unsigned_abs();
        Ok(inventory.observations(
            time_seconds,
            self.ledger_species_count(),
            self.is_terminal_ledger_step(step)?,
        ))
    }

    /// Read the exact inventory of the last committed boundary, to add it to other cohorts.
    ///
    /// # Errors
    /// Returns an error for a rejected run, failed readback, or missing boundary.
    pub(in crate::simulation::timeloop) async fn download_boundary_inventory(
        &self,
    ) -> Result<BoundaryInventory, TimeLoopError> {
        self.require_valid_run()?;
        let step = self
            .latest_submitted_ledger_step
            .ok_or(TimeLoopError::MassLedgerUnavailable)?;
        let device = self.download_inventory(step).await?;
        Ok(BoundaryInventory(device))
    }

    /// Download the committed species and total inventories in kilograms.
    /// This is an explicit output boundary.
    ///
    /// # Errors
    /// Returns an error for a rejected run, failed readback, or missing boundary.
    pub async fn download_mass_ledger_balance(&self) -> Result<LedgerBalance, TimeLoopError> {
        self.require_valid_run()?;
        let step = self
            .latest_submitted_ledger_step
            .ok_or(TimeLoopError::MassLedgerUnavailable)?;
        let inventory = self.download_inventory(step).await?;
        let species: Vec<_> = (0..self.ledger_species_count())
            .map(|slot| MassInventory {
                injected_kg: inventory.injected[slot].kilograms(),
                airborne_kg: inventory.last.airborne[slot].kilograms(),
                horizontal_exit_kg: inventory.horizontal_exit[slot].kilograms(),
                wet_kg: f64::from(inventory.wet[slot]),
                dry_kg: f64::from(inventory.dry[slot]),
                decayed_kg: f64::from(inventory.decayed[slot]),
                maximum_age_exit_kg: f64::from(inventory.age_exit[slot]),
                minimum_mass_exit_kg: f64::from(inventory.mass_exit[slot]),
                minimum_mass_and_maximum_age_exit_kg: f64::from(inventory.age_and_mass_exit[slot]),
            })
            .collect();
        let total = species
            .iter()
            .copied()
            .fold(MassInventory::default(), MassInventory::sum);
        Ok(LedgerBalance { species, total })
    }

    pub(super) fn ledger_species_count(&self) -> usize {
        self.config
            .transport_settling
            .as_ref()
            .map_or(0, |route| route.species.len())
            .min(MAX_SPECIES)
    }

    pub(super) fn is_terminal_ledger_step(&self, index: u32) -> Result<bool, TimeLoopError> {
        let duration = self
            .config
            .timestep_seconds
            .checked_mul(i64::from(index) + 1)
            .ok_or(TimeLoopError::MassLedgerRange)?;
        Ok(duration > self.ledger_duration_seconds)
    }

    /// Fail after a step whose submission, confirmation or verdict failed.
    pub(super) fn require_valid_run(&self) -> Result<(), TimeLoopError> {
        if self.run_failed {
            return Err(TimeLoopError::RunFailed);
        }
        Ok(())
    }

    /// Read the verdict of the device about all steps up to the latest one.
    ///
    /// The legacy path has no ledger. Its only verdict is that of the turbulence (#113).
    pub(super) async fn require_forward_ledger_success(&self) -> Result<(), TimeLoopError> {
        self.require_accepted_legacy_steps()?;
        if let Some(step) = self.latest_submitted_ledger_step {
            self.mass_ledger
                .require_success(&self.gpu_context, step)
                .await
                .map_err(|error| self.name_refused_release(error))?;
        }
        self.require_valid_run()
    }

    /// Read the inventory of one boundary with the verdict of the device about all steps up to it.
    async fn download_inventory(&self, step: u32) -> Result<DeviceInventory, TimeLoopError> {
        self.mass_ledger
            .download(&self.gpu_context, step)
            .await
            .map_err(|error| self.name_refused_release(error))
    }

    /// Say that the refused step initialized a turbulent release (#650).
    ///
    /// The run status has one word for every refusal without a lane, so the device does not say
    /// which stage raised it.
    fn name_refused_release(&self, error: TimeLoopError) -> TimeLoopError {
        match error {
            TimeLoopError::MassLedgerRejected {
                code: TRANSPORT_FAILED,
                step,
                lane: NO_LANE,
            } if self.turbulent_release_steps.binary_search(&step).is_ok() => {
                TimeLoopError::TurbulentReleaseStepRejected { step }
            }
            other => other,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Digits of one binary32 mass, by the definition of the format.
    fn digits(mass: f32) -> ExactMass {
        let bits = mass.to_bits();
        let exponent = bits >> 23;
        let significand = u128::from(bits & 0x007f_ffff) | (u128::from(exponent != 0) << 23);
        let position = exponent.max(1) - 1;
        let mut value = significand << (position % 24);
        let mut result = ExactMass([0; MASS_DIGITS]);
        for digit in &mut result.0[(position / 24) as usize..] {
            *digit = (value & 0x00ff_ffff) as u32;
            value >>= 24;
        }
        result
    }

    #[test]
    fn test_release_booking_is_the_exact_sum_of_the_payload_masses() {
        let mut batch = vec![<Particle as bytemuck::Zeroable>::zeroed(); 1000];
        // Units of 2^-60 kg hold every bit of these masses.
        let mut expected = [0_i128; MAX_SPECIES];
        for (index, particle) in batch.iter_mut().enumerate() {
            particle.mass = [0.1, 1.0e7, 5.9e-5 * index as f32, 0.0];
            for (sum, mass) in expected.iter_mut().zip(particle.mass) {
                *sum += (f64::from(mass) * 2.0_f64.powi(60)) as i128;
            }
        }
        let units = |stock: ExactMass| {
            // Digit 0 counts 2^-149 kg. The lowest 89 bits are zero in units of 2^-60 kg.
            assert!(stock.0[..3].iter().all(|digit| *digit == 0));
            stock.0[3..8].iter().rev().fold(0_i128, |value, digit| {
                (value << MASS_DIGIT_BITS) + i128::from(*digit)
            }) >> 17
        };
        assert_eq!(book_release(&batch).map(units), expected);
        batch.reverse();
        assert_eq!(book_release(&batch).map(units), expected);
        assert_eq!(book_release(&batch[..1]).map(units)[0], expected[0] / 1000);
        for bits in [1, 0x007f_ffff, 0x0080_0000, 0x7f7f_ffff] {
            batch[0].mass = [f32::from_bits(bits); MAX_SPECIES];
            assert_eq!(
                book_release(&batch[..1])[3].0,
                digits(f32::from_bits(bits)).0
            );
        }
    }

    #[test]
    fn test_exact_mass_kilograms_reproduces_every_binary32_scale() {
        for mass in [
            0.0,
            f32::from_bits(1),
            f32::MIN_POSITIVE,
            5.9e-5,
            0.1,
            1.0,
            1.0e8,
            f32::MAX,
        ] {
            assert_eq!(
                digits(mass).kilograms().to_bits(),
                f64::from(mass).to_bits()
            );
        }
        // 1e8 kg plus 1 kg has no binary32 value, but the ledger must report it.
        let mut stock = digits(1.0e8);
        for (digit, small) in stock.0.iter_mut().zip(digits(1.0).0) {
            *digit += small;
        }
        assert_eq!(stock.kilograms(), 100_000_001.0);
    }

    #[test]
    fn test_reduction_tree_covers_every_leaf_once_within_the_digit_headroom() {
        for leaves in [1, 2, 256, 257, 391, 3907, 65_536, 65_537, 1 << 24] {
            let (levels, root) = ReductionTree::plan(leaves);
            let (mut first, mut count) = (0, leaves);
            for [input, inputs, output] in &levels {
                assert_eq!((*input, *inputs, *output), (first, count, first + count));
                first += count;
                count = inputs.div_ceil(REDUCTION_FAN_IN);
            }
            assert_eq!((first, count), (root, 1));
        }
        // 256 stored digits below 2^24 and one carry fit a 32-bit word.
        assert!(u64::from(REDUCTION_FAN_IN) * 0x00ff_ffff + 0xff <= u64::from(u32::MAX));
    }

    /// Sums of parts equal the sum of all masses in every digit, whatever the parts are (#577).
    #[test]
    fn test_exact_mass_of_parts_adds_to_the_complete_sum() {
        let masses = [
            0.1_f32,
            f32::MIN_POSITIVE / 8.0,
            3.0e9,
            1.0 / 3.0,
            7.7e-20,
            0.1,
        ];
        let sum = |masses: &[f32]| {
            let zero = ExactMass([0; MASS_DIGITS]);
            let exact = masses.iter().map(|mass| ExactMass::of(*mass));
            exact.fold(zero, |sum, mass| sum.checked_add(mass).unwrap())
        };
        for cut in 0..=masses.len() {
            let (first, second) = masses.split_at(cut);
            let parts = sum(second).checked_add(sum(first)).unwrap();
            assert_eq!(parts.0, sum(&masses).0, "cut {cut}");
        }
        let product = ExactMass::of(0.1).checked_mul(1000).unwrap();
        assert_eq!(product.0, sum(&[0.1; 1000]).0);
        let largest = ExactMass([MASS_DIGIT_MASK as u32; MASS_DIGITS]);
        assert!(largest
            .checked_add(ExactMass::of(f32::from_bits(1)))
            .is_none());
        assert!(largest.checked_mul(2).is_none());
    }
}
