//! Explicit host particle synchronization and configured spatial sorting.

use super::ForwardTimeLoopDriver;
use crate::simulation::timeloop::error::TimeLoopError;

impl ForwardTimeLoopDriver {
    /// Download the particle state once at an explicit host output boundary.
    ///
    /// A run without [`sync_particle_store_each_step`] keeps its particles on the device.
    /// This drains the pending submission, requires the device ledger verdict of
    /// [`finalize`](Self::finalize) and then replaces the host store.
    ///
    /// [`sync_particle_store_each_step`]: crate::simulation::ForwardTimeLoopConfig::sync_particle_store_each_step
    ///
    /// # Errors
    /// Fails like [`finalize`](Self::finalize), or when the particle download fails.
    pub async fn sync_particle_store(&mut self) -> Result<(), TimeLoopError> {
        self.finalize().await?;
        let result = self.sync_store_from_gpu().await;
        let result = self.timed_out_wait.record(result);
        if self.timed_out_wait.check().is_err() {
            self.fail_run();
        }
        result
    }

    pub(super) async fn sync_store_from_gpu(&mut self) -> Result<(), TimeLoopError> {
        let updated = self
            .particle_buffers
            .download_particles(&self.gpu_context)
            .await?;
        self.particle_store.as_mut_slice().copy_from_slice(&updated);
        self.particle_store.recount_active();
        Ok(())
    }

    pub(super) fn apply_spatial_sort_if_enabled(&mut self) -> Result<(), TimeLoopError> {
        let Some(sort_config) = self.config.spatial_sort else {
            return Ok(());
        };
        if self.step_index % sort_config.interval_steps != 0 {
            return Ok(());
        }

        let reorder = self
            .particle_store
            .sort_spatially(sort_config.sort_options)?;
        if !reorder.is_identity() {
            self.particle_buffers
                .upload_store(&self.gpu_context, &self.particle_store)?;
        }
        Ok(())
    }
}
