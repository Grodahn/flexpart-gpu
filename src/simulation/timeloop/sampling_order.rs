//! Admission of the opt-in cell index order for the transport sampler (#618).
//!
//! The order changes no result, but its benefit depends on the grid and on the distribution of the
//! particles. It was measured for one workload only (#589): the stage B release of #574. So this is
//! the only shape that a run or a plan may select. Another one needs its own measurement and issue.

use super::config::{ForwardTimeLoopConfig, ForwardTimeLoopMode};
use crate::coords::GridDomain;

/// Order in which the wind sampler of a forward run visits the particle slots.
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub enum TransportSamplingOrder {
    /// One slot after the other.
    #[default]
    Slot,
    /// Slots of one horizontal grid cell together, rebuilt on the device in every step.
    ///
    /// Admitted only for deterministic forward transport of one release on the stage B grid, with at
    /// most the measured population, steps and heights. Particles do not move in memory.
    CellIndex,
}

/// Stage B grid of #466: ERA5 at 0.25 degrees, 10 W to 20 E and 40 N to 60 N.
const GRID: GridDomain = GridDomain {
    xlon0: -10.0,
    ylat0: 40.0,
    dx: 0.25,
    dy: 0.25,
    nx: 121,
    ny: 81,
};
/// Common heights: 137 model levels and the ground.
const LEVELS: u32 = 138;
const TIMESTEP_SECONDS: i64 = 900;
const MAX_INTERVALS: u64 = 96;
const MAX_PARTICLES: u64 = 1_000_000;

/// Reason why a run or a plan may not use the cell index order.
pub(super) type Refusal = &'static str;

/// Refuse with `reason` unless `admitted`.
fn require(admitted: bool, reason: Refusal) -> Result<(), Refusal> {
    if admitted {
        Ok(())
    } else {
        Err(reason)
    }
}

impl TransportSamplingOrder {
    /// Check the configuration of a forward run without any device. The deterministic mode itself
    /// admits exactly one release and one passive species. The driver passes whether the process
    /// compacts particles, because only the driver reads that setting.
    pub(super) fn admit_run(
        self,
        config: &ForwardTimeLoopConfig,
        mode: ForwardTimeLoopMode,
        grid: &GridDomain,
        particles: u64,
        intervals: u64,
        compaction: bool,
    ) -> Result<(), Refusal> {
        if self == Self::Slot {
            return Ok(());
        }
        require(
            mode == ForwardTimeLoopMode::DeterministicAdvectionOnly,
            "only deterministic forward advection",
        )?;
        require(!compaction, "no particle compaction")?;
        require(
            [grid.xlon0, grid.ylat0, grid.dx, grid.dy].map(f64::to_bits)
                == [GRID.xlon0, GRID.ylat0, GRID.dx, GRID.dy].map(f64::to_bits)
                && (grid.nx, grid.ny) == (GRID.nx, GRID.ny),
            "only the stage B grid",
        )?;
        require(
            config.timestep_seconds == TIMESTEP_SECONDS,
            "only time steps of 900 s",
        )?;
        admit_size(particles, intervals)
    }

    /// Check a memory plan, which knows the size of the grid but not its position.
    pub(super) fn admit_plan(
        self,
        [nx, ny, levels]: [u32; 3],
        particles: u64,
        intervals: u64,
    ) -> Result<(), Refusal> {
        if self == Self::Slot {
            return Ok(());
        }
        require(
            (nx as usize, ny as usize) == (GRID.nx, GRID.ny),
            "only the stage B grid",
        )?;
        self.admit_levels(levels)?;
        admit_size(particles, intervals)
    }

    /// Check the common heights of a prepared bracket.
    pub(super) fn admit_levels(self, levels: u32) -> Result<(), Refusal> {
        require(
            self == Self::Slot || levels == LEVELS,
            "only the 138 stage B heights",
        )
    }
}

fn admit_size(particles: u64, intervals: u64) -> Result<(), Refusal> {
    require(particles <= MAX_PARTICLES, "at most 1,000,000 particles")?;
    require(intervals <= MAX_INTERVALS, "at most 96 transport intervals")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stage_b() -> (ForwardTimeLoopConfig, GridDomain) {
        let config = ForwardTimeLoopConfig {
            timestep_seconds: TIMESTEP_SECONDS,
            ..ForwardTimeLoopConfig::default()
        };
        (config, GRID)
    }

    #[test]
    fn test_sampling_order_refuses_every_other_run_by_name() {
        use ForwardTimeLoopMode::{DeterministicAdvectionOnly, Standard};
        let order = TransportSamplingOrder::CellIndex;
        let (config, grid) = stage_b();
        let admit = |config: &ForwardTimeLoopConfig, mode, grid: &GridDomain, size: [u64; 2]| {
            order.admit_run(config, mode, grid, size[0], size[1], false)
        };
        let full = [MAX_PARTICLES, MAX_INTERVALS];
        let mode = DeterministicAdvectionOnly;
        assert_eq!(admit(&config, mode, &grid, full), Ok(()));
        assert_eq!(admit(&config, mode, &grid, [1, 1]), Ok(()));

        let shifted = |change: fn(&mut GridDomain)| {
            let mut grid = GRID;
            change(&mut grid);
            grid
        };
        for grid in [
            // Europe at 0.25 degrees (#613), then the same size elsewhere.
            shifted(|g| (g.xlon0, g.ylat0, g.nx, g.ny) = (-15.0, 35.0, 241, 161)),
            shifted(|g| g.xlon0 = -9.75),
            shifted(|g| g.ylat0 = 40.25),
            shifted(|g| g.dx = 0.5),
            shifted(|g| g.dy = 0.5),
        ] {
            assert_eq!(
                admit(&config, mode, &grid, full),
                Err("only the stage B grid")
            );
        }
        let other_step = ForwardTimeLoopConfig {
            timestep_seconds: 450,
            ..config.clone()
        };
        let refused = [
            admit(&config, Standard, &grid, full),
            admit(&other_step, mode, &grid, full),
            admit(&config, mode, &grid, [MAX_PARTICLES + 1, 96]),
            admit(&config, mode, &grid, [1, MAX_INTERVALS + 1]),
            order.admit_levels(LEVELS - 1),
            order.admit_run(&config, mode, &grid, 1, 1, true),
        ];
        let names: std::collections::BTreeSet<_> =
            refused.iter().map(|r| r.expect_err("refused")).collect();
        assert_eq!(names.len(), refused.len(), "{names:?}");
        // The default order has no condition.
        let direct = TransportSamplingOrder::default();
        assert_eq!(direct.admit_levels(4), Ok(()));
        assert_eq!(
            direct.admit_run(&config, Standard, &grid, u64::MAX, u64::MAX, true),
            Ok(())
        );
    }
}
