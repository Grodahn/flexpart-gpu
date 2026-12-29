//! Order of the transport sampler: where the cell index order may run and where it is the normal one (#618).
//!
//! The order changes no result, but its benefit depends on the grid, the device and the distribution of
//! the particles. Two limits follow:
//!
//! - **Admission** (`admit_*`): the shape for which equal results are proven. A driver or plan with the
//!   order outside of it is refused.
//! - **Qualification** ([`TransportRunFacts`]): the runs whose complete process was measured to be faster.
//!   Only they get the order without being asked. The conditions are equalities with measured runs, no
//!   thresholds, so nothing between or beyond them is assumed. Another run needs its own measurement
//!   and issue. Evidence: `docs/benchmarks/cell-index-order-618.md`.

use super::config::{ForwardTimeLoopConfig, ForwardTimeLoopMode};
use crate::coords::GridDomain;
use crate::gpu::GpuAdapterEvidence;
use serde::Serialize;

/// Order in which the wind sampler of a forward run visits the particle slots.
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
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

/// PCI vendor and device of the `GeForce MX150`, and the backend of the measurement.
const QUALIFIED_ADAPTER: (u32, u32, &str) = (0x10de, 0x1c90, "vulkan");
/// Uniform release box of #574: longitude, latitude [degrees] and height above ground [m].
const QUALIFIED_RELEASE_BOX: [[f64; 2]; 3] = [[-9.5, 19.5], [40.5, 59.5], [50.0, 9000.0]];

/// Reason why a run or a plan does not use the cell index order.
type Refusal = &'static str;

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
        require_grid(grid)?;
        require_timestep(config.timestep_seconds)?;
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

/// What a deterministic forward run with one release does, and where.
///
/// The sampling seed, the mass and the weather are no conditions: they do not change what the
/// measurement was about, and no result depends on the order.
#[derive(Debug, Clone)]
pub struct TransportRunFacts {
    /// Selected adapter.
    pub adapter: GpuAdapterEvidence,
    /// Horizontal grid.
    pub grid: GridDomain,
    /// Common heights of the prepared winds.
    pub heights: u32,
    /// Time step [s].
    pub timestep_seconds: i64,
    /// Transport intervals of the run.
    pub intervals: u64,
    /// Complete logical population.
    pub particles: u64,
    /// Longitude, latitude [degrees] and height above ground [m] of a uniform release box. `None` for
    /// a point, whose particles are together without any order.
    pub release_box: Option<[[f64; 2]; 3]>,
    /// Whether all particles start with the run.
    pub released_at_start: bool,
}

impl TransportRunFacts {
    /// Check whether the cell index order is qualified for this run in `cohorts` cohorts. In three
    /// batches too little of its gain reached the complete process.
    ///
    /// # Errors
    /// Names the first condition that differs from the measured runs. The direct order is then the
    /// normal one.
    pub fn require_cell_index_qualification(&self, cohorts: u64) -> Result<(), &'static str> {
        let adapter = &self.adapter;
        require(
            (
                adapter.vendor_id,
                adapter.device_id,
                adapter.backend.as_str(),
            ) == QUALIFIED_ADAPTER,
            "not measured on this adapter and backend",
        )?;
        require_grid(&self.grid)?;
        TransportSamplingOrder::CellIndex.admit_levels(self.heights)?;
        require_timestep(self.timestep_seconds)?;
        require(
            (self.particles, self.intervals) == (MAX_PARTICLES, MAX_INTERVALS),
            "measured for 1,000,000 particles and 96 intervals only",
        )?;
        require(
            self.release_box == Some(QUALIFIED_RELEASE_BOX) && self.released_at_start,
            "measured for the stage B release box at the start only",
        )?;
        require(cohorts == 1, "qualified for one cohort only")
    }
}

fn require_grid(grid: &GridDomain) -> Result<(), Refusal> {
    require(
        [grid.xlon0, grid.ylat0, grid.dx, grid.dy].map(f64::to_bits)
            == [GRID.xlon0, GRID.ylat0, GRID.dx, GRID.dy].map(f64::to_bits)
            && (grid.nx, grid.ny) == (GRID.nx, GRID.ny),
        "only the stage B grid",
    )
}

fn require_timestep(seconds: i64) -> Result<(), Refusal> {
    require(seconds == TIMESTEP_SECONDS, "only time steps of 900 s")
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

    /// The measured run.
    fn qualified() -> TransportRunFacts {
        TransportRunFacts {
            adapter: GpuAdapterEvidence {
                name: "NVIDIA GeForce MX150".into(),
                backend: "vulkan".into(),
                device_type: "discrete_gpu".into(),
                vendor_id: QUALIFIED_ADAPTER.0,
                device_id: QUALIFIED_ADAPTER.1,
                driver: "NVIDIA".into(),
                driver_info: "582.42".into(),
                adapter_class: crate::gpu::GpuAdapterClass::HardwareGpu,
                software_fallback_requested: false,
            },
            grid: GRID,
            heights: LEVELS,
            timestep_seconds: TIMESTEP_SECONDS,
            intervals: MAX_INTERVALS,
            particles: MAX_PARTICLES,
            release_box: Some(QUALIFIED_RELEASE_BOX),
            released_at_start: true,
        }
    }

    /// The order is the normal one for the measured runs only. One changed fact is enough for the
    /// direct order, also where the order would be admitted.
    #[test]
    fn test_sampling_order_is_qualified_for_the_measured_runs_only() {
        let decide = |cohorts| qualified().require_cell_index_qualification(cohorts);
        assert_eq!(decide(1), Ok(()));
        for cohorts in [2, 3] {
            assert_eq!(decide(cohorts), Err("qualified for one cohort only"));
        }
        type Change = fn(&mut TransportRunFacts);
        let changes: [(Change, &str); 15] = [
            (|f| f.adapter.vendor_id = 0x1414, "adapter"),
            (|f| f.adapter.device_id += 1, "adapter"),
            (|f| f.adapter.backend = "dx12".into(), "adapter"),
            // Europe at 0.25 degrees (#613).
            (|f| (f.grid.nx, f.grid.ny) = (281, 169), "grid"),
            (|f| f.grid.xlon0 = -9.75, "grid"),
            (|f| f.heights = 137, "heights"),
            (|f| f.timestep_seconds = 450, "time steps"),
            (|f| f.particles = 999_999, "particles"),
            (|f| f.particles = 1_000_001, "particles"),
            (|f| f.intervals = 95, "intervals"),
            (|f| f.intervals = 97, "intervals"),
            (|f| f.release_box = None, "release box"),
            (
                |f| f.release_box = Some([[-9.5, 19.5], [40.5, 59.5], [50.0, 100.0]]),
                "release box",
            ),
            (
                |f| f.release_box = Some([[-2.0, -1.0], [48.0, 49.0], [50.0, 9000.0]]),
                "release box",
            ),
            (|f| f.released_at_start = false, "at the start"),
        ];
        for (change, part) in changes {
            let mut facts = qualified();
            change(&mut facts);
            let reason = facts.require_cell_index_qualification(1).expect_err(part);
            assert!(reason.contains(part), "{part}: {reason}");
        }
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
