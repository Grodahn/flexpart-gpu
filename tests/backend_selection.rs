//! Device proof that `WGPU_BACKEND` decides which backend a context runs on (#427).
//!
//! Every case runs in its own process, because the selector is read from the
//! process environment. Available backends are enumerated independently of the
//! selection code. No case is skipped: a backend that this host lacks has to fail.

use std::ffi::OsStr;
use std::process::{Command, Output};

use flexpart_gpu::gpu::{
    GpuAdapterClass, GpuPreflightRecord, SOFTWARE_ADAPTER_ENV, SOFTWARE_ADAPTER_ENV_ALIAS,
};

#[path = "support/gpu_context.rs"]
mod gpu_context;

const BACKENDS: [(&str, wgpu::Backends); 4] = [
    ("vulkan", wgpu::Backends::VULKAN),
    ("dx12", wgpu::Backends::DX12),
    ("metal", wgpu::Backends::METAL),
    ("gl", wgpu::Backends::GL),
];

/// Run a child with an exact `WGPU_BACKEND` and software fallback request.
fn run(
    binary: impl AsRef<OsStr>,
    arguments: &[&str],
    backend: Option<&str>,
    software: bool,
) -> Output {
    let mut command = Command::new(binary);
    command
        .args(arguments)
        .env("RUST_LOG", "flexpart_gpu=info")
        .env(SOFTWARE_ADAPTER_ENV, if software { "1" } else { "0" })
        .env_remove(SOFTWARE_ADAPTER_ENV_ALIAS)
        .env_remove("WGPU_BACKEND");
    if let Some(backend) = backend {
        command.env("WGPU_BACKEND", backend);
    }
    command.output().expect("binary starts")
}

/// Exercise the environment-driven constructor directly, as the retired binary did.
#[test]
#[ignore = "subprocess entry point for the backend-selection tests"]
fn gpu_context_probe() {
    env_logger::init();
    gpu_context::open().unwrap_or_else(|error| panic!("{error}"));
}

fn probe_context(backend: &str) -> Output {
    run(
        std::env::current_exe().expect("backend-selection test executable"),
        &["--exact", "gpu_context_probe", "--ignored", "--nocapture"],
        Some(backend),
        false,
    )
}

/// Run the preflight, which also executes WGSL, and return its validated record.
fn preflight(backend: Option<&str>, software: bool) -> (bool, GpuPreflightRecord) {
    let directory = tempfile::tempdir().expect("temporary directory");
    let path = directory.path().join("record.json");
    let output = run(
        env!("CARGO_BIN_EXE_gpu-preflight"),
        &["--json-output", path.to_str().expect("Unicode path")],
        backend,
        software,
    );
    let json = std::fs::read_to_string(&path)
        .unwrap_or_else(|error| panic!("{backend:?} left no record ({error}): {output:?}"));
    let record: GpuPreflightRecord = serde_json::from_str(&json).expect("preflight record");
    record.validate().expect("consistent record");
    (output.status.success(), record)
}

fn adapters(backends: wgpu::Backends) -> Vec<wgpu::AdapterInfo> {
    let mut descriptor = wgpu::InstanceDescriptor::new_without_display_handle();
    descriptor.backends = backends;
    pollster::block_on(wgpu::Instance::new(descriptor).enumerate_adapters(backends))
        .iter()
        .map(wgpu::Adapter::get_info)
        .collect()
}

#[test]
fn test_wgpu_backend_selects_the_requested_adapter_or_fails() {
    let mut selected = 0;
    for (name, backends) in BACKENDS {
        let available = !adapters(backends).is_empty();
        let (succeeded, record) = preflight(Some(name), false);
        assert_eq!(record.requested_backend, name);
        assert_eq!(succeeded, record.report.is_some());
        if let Some(report) = &record.report {
            assert_eq!(report.adapter.backend, name, "ran on another backend");
            println!("BACKEND-427: {name} -> {}", report.adapter.name);
            selected += 1;
        } else {
            println!("BACKEND-427: {name} -> {:?}", record.failure);
        }
        // An OpenGL adapter may exist without the limits that a device needs.
        if name != "gl" || !available {
            assert_eq!(succeeded, available, "{name}: {:?}", record.failure);
        }
    }
    assert!(selected > 0, "device proof needs at least one adapter");
}

#[test]
fn test_software_fallback_stays_on_the_requested_backend() {
    for (name, backends) in BACKENDS.into_iter().filter(|(name, _)| *name != "gl") {
        let available = adapters(backends)
            .iter()
            .any(|adapter| adapter.device_type == wgpu::DeviceType::Cpu);
        let (succeeded, record) = preflight(Some(name), true);
        assert_eq!(succeeded, available, "{name}: {:?}", record.failure);
        if let Some(report) = &record.report {
            assert_eq!(report.adapter.backend, name, "ran on another backend");
            assert_eq!(report.adapter.adapter_class, GpuAdapterClass::SoftwareWgsl);
        }
        let adapter = record.report.map(|report| report.adapter.name);
        println!("BACKEND-427: software {name} -> {adapter:?}");
    }
}

#[test]
fn test_gpu_context_new_opens_only_the_requested_backend() {
    for (name, backends) in BACKENDS.into_iter().filter(|(name, _)| *name != "gl") {
        let output = probe_context(name);
        let log = String::from_utf8_lossy(&output.stderr);
        assert_eq!(
            output.status.success(),
            !adapters(backends).is_empty(),
            "{log}"
        );
        if output.status.success() {
            let adapter = log.lines().find(|line| line.contains("wgpu adapter: "));
            let adapter = adapter.expect("adapter log line").to_lowercase();
            assert!(adapter.contains(&format!("({name}, ")), "{adapter}");
        } else {
            let expected = format!("no suitable GPU adapter on the requested backend `{name}`");
            assert!(log.contains(&expected), "{log}");
        }
    }
}

#[test]
fn test_invalid_wgpu_backend_fails_without_opening_an_adapter() {
    for selector in ["", "cuda", "vulkan,cuda", "vulkan,"] {
        let (succeeded, record) = preflight(Some(selector), false);
        assert!(!succeeded && record.report.is_none(), "{selector:?}");

        let output = probe_context(selector);
        let log = String::from_utf8_lossy(&output.stderr);
        assert!(!output.status.success(), "{selector:?}");
        assert!(log.contains("invalid backend selector"), "{log}");
        assert!(!log.contains("wgpu adapter"), "{log}");
    }
}

#[test]
fn test_unset_and_auto_select_the_adapter_that_wgpu_ranks_first() {
    let expected = pollster::block_on(wgpu::Instance::default().request_adapter(
        &wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::HighPerformance,
            ..wgpu::RequestAdapterOptions::default()
        },
    ))
    .expect("device proof needs an adapter")
    .get_info();
    for selector in [None, Some("auto")] {
        let (succeeded, record) = preflight(selector, false);
        assert!(succeeded, "{:?}", record.failure);
        assert_eq!(record.requested_backend, "auto");
        let adapter = record.report.expect("report").adapter;
        assert_eq!(adapter.name, expected.name);
        assert_eq!(adapter.backend, expected.backend.to_str());
        assert_eq!(adapter.device_id, expected.device);
    }
}
