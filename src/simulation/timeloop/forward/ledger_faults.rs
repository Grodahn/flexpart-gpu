//! Faults that the device tests inject into one step of the forward mass ledger.
//!
//! A fault is taken by the next audit. A persistent fault is set again before each step.

use super::{
    AuditParams, ExactMass, Population, ReductionTree, SpeciesStock, MASS_DIGITS, PARTIAL_SUM_WORDS,
};
use crate::gpu::meteorology::resident::QueryPass;
use crate::gpu::retirement_records::RetirementRecords;
use crate::gpu::GpuContext;
use crate::particles::{Particle, MAX_SPECIES};
use bytemuck::Zeroable;
use wgpu::util::DeviceExt;

thread_local! {
    pub(crate) static TEST_LEDGER_FAULT: std::cell::Cell<Option<LedgerFault>> = const { std::cell::Cell::new(None) };
    /// Leave out the next audit dispatch, after all counted passes of its step (#530).
    pub(crate) static TEST_MISSING_AUDIT: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

/// Observed quantities in the order of `exact_mass_sum.wgsl`, as bits of a selection.
pub(crate) const EXIT_SUM: u32 = 1 << 1;
pub(crate) const ALL_SUMS: u32 = 0b111;
const AIRBORNE_SUM: usize = 2;
/// Word of the flags and of the first species mass in a particle record.
pub(crate) const FLAGS_WORD: usize = 5;
pub(crate) const MASS_WORD: usize = 6;

#[derive(Clone, Copy, Debug)]
pub(crate) enum LedgerFault {
    /// Empty all retirement records after the transport.
    ClearRecords,
    /// Record an exit of this step for the live particle in slot 0.
    CreditLiveExit,
    /// Record that the particle in the given slot retired for the given reason, `back` steps
    /// before this one.
    Record {
        slot: usize,
        reason: u32,
        back: usize,
    },
    /// Overwrite one word of two particles, given by slot, after the transport.
    ParticleWord {
        slots: [usize; 2],
        word: usize,
        bits: u32,
    },
    /// Replace one digit of the summed closing stock of species slot 0 before the closure test.
    AirborneDigit { digit: usize, value: u32 },
    /// Change the selected device sums of every species by the share `2^-shift`: a systematic
    /// error of the reduction. A shift of zero removes a sum or counts it twice.
    BiasedSums {
        quantities: u32,
        shift: u32,
        add: bool,
    },
    /// Tell the reduction that the population ends this many slots earlier. Every device sum
    /// then lacks the same particles.
    OmittedSlots(u32),
    /// The release producer books nothing for a released batch.
    MissingBooking,
    /// The release producer books a batch twice.
    DoubleBooking,
}

/// `sum += sum >> shift` or `sum -= sum >> shift` for the selected quantities of the root.
const BIAS_SHADER: &str = "
struct Params { root: u32, quantities: u32, shift: u32, add: u32 };
@group(0) @binding(0) var<storage, read_write> partials: array<PartialSums>;
@group(0) @binding(1) var<uniform> params: Params;
@compute @workgroup_size(1)
fn main() {
    let root = params.root;
    for (var sum = 0u; sum < SUMS; sum++) {
        if ((params.quantities & (1u << (sum / SPECIES))) == 0u) { continue; }
        var carry = 0u;
        for (var i = 0u; i < DIGITS; i++) {
            let at = sum * DIGITS + i;
            var above = 0u;
            if (i + 1u < DIGITS) { above = partials[root].digits[at + 1u]; }
            let low = above & ((1u << params.shift) - 1u);
            let share = (partials[root].digits[at] >> params.shift) | (low << (DIGIT_BITS - params.shift));
            var value = partials[root].digits[at];
            if (params.add != 0u) {
                value += share + carry;
                carry = value >> DIGIT_BITS;
            } else {
                value += DIGIT_MASK + 1u - share - carry;
                carry = 1u - (value >> DIGIT_BITS);
            }
            partials[root].digits[at] = value & DIGIT_MASK;
        }
    }
}";

fn overwrite(
    ctx: &GpuContext,
    encoder: &mut wgpu::CommandEncoder,
    target: &wgpu::Buffer,
    word: u64,
    bits: u32,
) {
    let source = ctx
        .device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("injected ledger fault"),
            contents: bytemuck::bytes_of(&bits),
            usage: wgpu::BufferUsages::COPY_SRC,
        });
    encoder.copy_buffer_to_buffer(&source, 0, target, word * 4, 4);
}

impl LedgerFault {
    /// The booking that reaches the audit.
    pub(super) fn booking(self, booked: SpeciesStock) -> SpeciesStock {
        match self {
            Self::MissingBooking => SpeciesStock::zeroed(),
            Self::DoubleBooking => booked
                .map(|sum| ExactMass::from_digit_sums(sum.0.map(|digit| 2 * u64::from(digit)))),
            _ => booked,
        }
    }

    /// Parameters of the first reduction pass if they differ from those of the audit.
    pub(super) fn reduction_params(
        self,
        ctx: &GpuContext,
        mut words: [u32; 12],
    ) -> Option<wgpu::Buffer> {
        let Self::OmittedSlots(slots) = self else {
            return None;
        };
        words[7] -= slots;
        Some(
            ctx.device
                .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("injected reduction range"),
                    contents: bytemuck::bytes_of(&AuditParams {
                        words,
                        booked: SpeciesStock::zeroed(),
                    }),
                    usage: wgpu::BufferUsages::UNIFORM,
                }),
        )
    }

    /// Faults of the transport result, before the audit reads it.
    pub(super) fn encode_transition(
        self,
        ctx: &GpuContext,
        population: Population<'_>,
        step: usize,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        let records = population.records;
        let tag = |step| RetirementRecords::tag(step).expect("recorded step");
        match self {
            Self::ClearRecords => records.encode_clear(encoder),
            Self::CreditLiveExit => overwrite(ctx, encoder, records.buffer(), 0, tag(step) | 4),
            Self::Record { slot, reason, back } => {
                let record = tag(step - back) | reason;
                overwrite(ctx, encoder, records.buffer(), slot as u64, record);
            }
            Self::ParticleWord { slots, word, bits } => {
                for slot in slots {
                    let word = slot * std::mem::size_of::<Particle>() / 4 + word;
                    let target = &population.particles.particle_buffer;
                    overwrite(ctx, encoder, target, word as u64, bits);
                }
            }
            _ => {}
        }
    }

    /// Faults of the finished sums, before the closure test reads them.
    pub(super) fn encode_sums(
        self,
        ctx: &GpuContext,
        tree: &ReductionTree,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        match self {
            Self::AirborneDigit { digit, value } => {
                let airborne = 1 + AIRBORNE_SUM * MAX_SPECIES * MASS_DIGITS + digit;
                let word = u64::from(tree.root) * PARTIAL_SUM_WORDS + airborne as u64;
                overwrite(ctx, encoder, &tree.partials, word, value);
            }
            Self::BiasedSums {
                quantities,
                shift,
                add,
            } => {
                let params = ctx
                    .device
                    .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("injected bias parameters"),
                        contents: bytemuck::cast_slice(&[
                            tree.root,
                            quantities,
                            shift,
                            u32::from(add),
                        ]),
                        usage: wgpu::BufferUsages::UNIFORM,
                    });
                let format = include_str!("../../../shaders/exact_mass_sum.wgsl");
                QueryPass::new(
                    ctx,
                    "injected reduction bias",
                    &format!("{format}{BIAS_SHADER}"),
                    &[false],
                )
                .encode(ctx, &[&tree.partials, &params], 1, encoder);
            }
            _ => {}
        }
    }
}
