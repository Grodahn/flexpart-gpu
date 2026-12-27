//! Why and when each particle slot of a run retired.

use super::{GpuContext, ParticleBuffers};

/// One word for each particle slot: `(step + 1) << 4 | reason`, or zero for a slot that has not
/// retired.
///
/// The reasons are the stop bits of the Petterssen kernels: 1 for the top boundary of the predictor, 2
/// for that of the corrector or of the turbulence after it, 4 for a horizontal exit and 8 for a polar
/// crossing. FLEXPART stores
/// the end of a trajectory in `terminate_particle` (`particle_mod.f90:357-381`) with a time only.
/// The mass audit also needs the reason and the exact step, because one population cannot show what
/// a slot held before. `docs/mass-ledger.md`, "Retired slots on one population", owns the invariant.
///
/// The transport writes a record once, for a live particle. Nothing changes it later, except that a
/// release into a used slot marks the fault with the reason 15. Only a compaction, which gives all
/// slots a new meaning, empties the records.
pub(crate) struct RetirementRecords {
    words: wgpu::Buffer,
    capacity: usize,
    owner_context: std::sync::Arc<()>,
}

impl RetirementRecords {
    /// Steps that 28 bits can name; the value zero is the empty record.
    pub(crate) const MAX_STEPS: usize = (1 << 28) - 1;
    /// Bits of the reason.
    #[cfg(test)]
    pub(crate) const REASON: u32 = 15;

    /// Allocate empty records for a new run.
    pub(crate) fn new(ctx: &GpuContext, capacity: usize) -> Self {
        Self {
            words: ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("retirement records of the run"),
                // A binding cannot be empty, but a run can have no particle slot.
                size: (capacity.max(1) * std::mem::size_of::<u32>()) as u64,
                usage: wgpu::BufferUsages::STORAGE
                    | wgpu::BufferUsages::COPY_SRC
                    | wgpu::BufferUsages::COPY_DST,
                mapped_at_creation: false,
            }),
            capacity,
            owner_context: std::sync::Arc::clone(&ctx.identity),
        }
    }

    /// The step part of the records that `step` writes, or `None` beyond [`Self::MAX_STEPS`].
    pub(crate) fn tag(step: usize) -> Option<u32> {
        let step = u32::try_from(step).ok()?;
        ((step as usize) < Self::MAX_STEPS).then(|| (step + 1) << 4)
    }

    pub(crate) fn buffer(&self) -> &wgpu::Buffer {
        &self.words
    }

    /// Empty all records. Only for slots that got a new meaning since the last step.
    pub(crate) fn encode_clear(&self, encoder: &mut wgpu::CommandEncoder) {
        encoder.clear_buffer(&self.words, 0, None);
    }

    pub(crate) fn belongs_to(&self, ctx: &GpuContext, particles: &ParticleBuffers) -> bool {
        std::sync::Arc::ptr_eq(&self.owner_context, &ctx.identity)
            && self.capacity == particles.capacity()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_retirement_tag_never_equals_an_empty_record_or_another_step() {
        assert_eq!(RetirementRecords::tag(0), Some(16));
        assert_eq!(RetirementRecords::tag(1), Some(32));
        let last = RetirementRecords::MAX_STEPS - 1;
        assert_eq!(RetirementRecords::tag(last), Some(0xffff_fff0));
        assert_eq!(RetirementRecords::tag(last + 1), None);
    }
}
