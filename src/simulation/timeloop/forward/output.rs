//! Explicit caller-requested GPU concentration output boundary, and output files of an open run.

use super::ForwardTimeLoopDriver;
use crate::gpu::{
    accumulate_concentration_grid_gpu, ConcentrationGridOutput, ConcentrationGridShape,
    ConcentrationGriddingParams,
};
use crate::simulation::timeloop::error::TimeLoopError;
use std::path::{Path, PathBuf};

impl ForwardTimeLoopDriver {
    /// Accumulate current particle state into a concentration grid on GPU.
    ///
    /// If a GPU submission is still pending from the last timestep, call
    /// [`finalize`](Self::finalize) first to ensure particle positions are
    /// up to date.
    pub async fn accumulate_concentration_grid(
        &self,
        shape: ConcentrationGridShape,
        params: ConcentrationGriddingParams,
    ) -> Result<ConcentrationGridOutput, TimeLoopError> {
        self.require_forward_ledger_success().await?;
        accumulate_concentration_grid_gpu(&self.gpu_context, &self.particle_buffers, shape, params)
            .await
            .map_err(Into::into)
    }
}

/// An output file that a forward run writes before it is complete.
///
/// A later step can still fail and end the run without a result (#511). Until the run is confirmed,
/// the content therefore has the suffix `.unconfirmed`, and no file has the final name.
#[derive(Debug)]
pub struct ProvisionalOutput {
    path: PathBuf,
}

impl ProvisionalOutput {
    /// Write or replace the provisional content for the final `path`.
    ///
    /// A file with the final name is removed first, so an earlier result cannot pass for this one.
    ///
    /// # Errors
    /// Fails when a file cannot be removed or written.
    pub fn write(path: &Path, bytes: &[u8]) -> std::io::Result<Self> {
        match std::fs::remove_file(path) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound => return Err(error),
            _ => {}
        }
        let output = Self {
            path: path.to_path_buf(),
        };
        std::fs::write(output.provisional_path(), bytes)?;
        Ok(output)
    }

    /// Name of the content until the run is confirmed.
    #[must_use]
    pub fn provisional_path(&self) -> PathBuf {
        let mut name = self.path.clone().into_os_string();
        name.push(".unconfirmed");
        name.into()
    }

    /// Give the content its final name after the device has confirmed the complete run.
    ///
    /// # Errors
    /// Fails like [`ForwardTimeLoopDriver::finalize`], when time steps remain, or when the file
    /// cannot be renamed. The file then keeps its provisional name.
    pub async fn confirm(self, run: &mut ForwardTimeLoopDriver) -> Result<(), TimeLoopError> {
        run.finalize().await?;
        if run.has_remaining_steps() {
            return Err(TimeLoopError::RunIncomplete);
        }
        std::fs::rename(self.provisional_path(), &self.path)?;
        Ok(())
    }
}
