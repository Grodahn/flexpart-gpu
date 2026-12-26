//! Physical memory of the computer and the peak of this process (#612).
//!
//! The plan of the cohorts only contains requested bytes. A run on a declared dataset therefore also
//! compares its host budget with what the operating system reports. An unreadable value is an error.

use anyhow::Result;

/// Physical memory of the computer [bytes].
#[derive(Debug, Clone, Copy, serde::Serialize)]
pub(super) struct PhysicalMemory {
    pub(super) total_bytes: u64,
    /// What a new allocation can use now without swapping, as the system estimates it.
    pub(super) available_bytes: u64,
}

#[cfg(windows)]
mod system {
    use super::PhysicalMemory;
    use anyhow::{ensure, Result};
    use std::{ffi::c_void, mem::size_of};

    /// `MEMORYSTATUSEX` of `sysinfoapi.h`.
    #[repr(C)]
    #[derive(Default)]
    struct MemoryStatus {
        length: u32,
        load: u32,
        total_physical: u64,
        available_physical: u64,
        /// Page file, virtual and extended sizes.
        other: [u64; 5],
    }

    /// `PROCESS_MEMORY_COUNTERS` of `psapi.h`.
    #[repr(C)]
    #[derive(Default)]
    struct ProcessCounters {
        length: u32,
        page_faults: u32,
        peak_working_set: usize,
        /// Working set, pool quotas and page file.
        other: [usize; 7],
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn GlobalMemoryStatusEx(status: *mut MemoryStatus) -> i32;
        fn GetCurrentProcess() -> *mut c_void;
        fn K32GetProcessMemoryInfo(
            process: *mut c_void,
            counters: *mut ProcessCounters,
            length: u32,
        ) -> i32;
    }

    pub(super) fn physical() -> Result<PhysicalMemory> {
        let mut status = MemoryStatus {
            length: u32::try_from(size_of::<MemoryStatus>())?,
            ..MemoryStatus::default()
        };
        // SAFETY: the structure has the layout and the declared length of `MEMORYSTATUSEX`.
        let read = unsafe { GlobalMemoryStatusEx(&raw mut status) };
        ensure!(read != 0, "the system does not report its physical memory");
        Ok(PhysicalMemory {
            total_bytes: status.total_physical,
            available_bytes: status.available_physical,
        })
    }

    pub(super) fn peak_resident_bytes() -> Result<u64> {
        let length = u32::try_from(size_of::<ProcessCounters>())?;
        let mut counters = ProcessCounters::default();
        // SAFETY: the pseudo handle needs no release, and the structure has the passed length.
        let read =
            unsafe { K32GetProcessMemoryInfo(GetCurrentProcess(), &raw mut counters, length) };
        ensure!(
            read != 0,
            "the system does not report the memory of the process"
        );
        Ok(counters.peak_working_set as u64)
    }
}

#[cfg(target_os = "linux")]
mod system {
    use super::PhysicalMemory;
    use anyhow::{Context, Result};

    /// A line `NAME: VALUE kB` of a file of the kernel [bytes].
    fn entry(file: &str, name: &str) -> Result<u64> {
        let text = std::fs::read_to_string(file).with_context(|| file.to_string())?;
        let line = text.lines().find_map(|line| line.strip_prefix(name));
        let value = line.and_then(|line| line.trim_start_matches(':').split_whitespace().next());
        let kibibytes: u64 = value
            .with_context(|| format!("{name} in {file}"))?
            .parse()?;
        Ok(kibibytes * 1024)
    }

    pub(super) fn physical() -> Result<PhysicalMemory> {
        Ok(PhysicalMemory {
            total_bytes: entry("/proc/meminfo", "MemTotal")?,
            available_bytes: entry("/proc/meminfo", "MemAvailable")?,
        })
    }

    pub(super) fn peak_resident_bytes() -> Result<u64> {
        entry("/proc/self/status", "VmHWM")
    }
}

#[cfg(not(any(windows, target_os = "linux")))]
mod system {
    use super::PhysicalMemory;
    use anyhow::{bail, Result};

    pub(super) fn physical() -> Result<PhysicalMemory> {
        bail!("the host memory can be checked on Windows and Linux only")
    }

    pub(super) fn peak_resident_bytes() -> Result<u64> {
        bail!("the host memory can be checked on Windows and Linux only")
    }
}

pub(super) fn physical() -> Result<PhysicalMemory> {
    system::physical()
}

/// Largest physical memory of this process so far: the peak working set or `VmHWM` [bytes].
/// The system records it, so no short peak is missed.
pub(super) fn peak_resident_bytes() -> Result<u64> {
    system::peak_resident_bytes()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_host_memory_reports_a_new_peak_of_the_process() {
        const BYTES: usize = 64 << 20;
        let physical = physical().expect("physical memory");
        assert!(physical.available_bytes <= physical.total_bytes);
        let block = std::hint::black_box(vec![1_u8; BYTES]);
        let peak = peak_resident_bytes().expect("peak of the process");
        assert!(peak >= block.len() as u64 && peak <= physical.total_bytes);
    }
}
