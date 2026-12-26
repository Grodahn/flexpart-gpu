//! Backend and software (fallback) WGSL adapter selection.
//!
//! This module centralises how `flexpart-gpu` requests a `wgpu` adapter so that
//! development machines without a hardware GPU can still run the real
//! WGSL compute path through a software rasterizer (Mesa Lavapipe / `LLVMpipe`
//! on Linux, D3D12 WARP on Windows).
//!
//! The software adapter executes the same WGSL shaders as hardware. It must
//! not be confused with a CPU reference implementation that bypasses the
//! shaders. Wall-clock timings measured on a software adapter must never be
//! reported as GPU performance values.
//!
//! Selection precedence for `force_fallback_adapter`:
//! 1. explicit [`GpuAdapterOptions::force_software_fallback`] passed by the caller,
//! 2. `FLEXPART_GPU_SOFTWARE` environment variable (primary project toggle),
//! 3. `WGPU_FORCE_FALLBACK_ADAPTER` environment variable (alias for users
//!    familiar with `wgpu` naming).
//!
//! A truthy value is one of `1`, `true`, `yes`, `on` (case-insensitive,
//! surrounding whitespace ignored).
//!
//! [`BackendSelector`] decides which `wgpu` backends a context may open. An
//! explicit request opens only the named backends, so an unavailable one fails
//! instead of running on another.

use thiserror::Error;

/// Environment variable naming the `wgpu` backends a context may open.
pub const BACKEND_ENV: &str = "WGPU_BACKEND";

/// Canonical selector that leaves the backend choice to `wgpu`.
const AUTOMATIC_BACKEND: &str = "auto";

/// Environment variable requesting the software fallback adapter (primary).
pub const SOFTWARE_ADAPTER_ENV: &str = "FLEXPART_GPU_SOFTWARE";

/// Alias environment variable requesting the software fallback adapter.
pub const SOFTWARE_ADAPTER_ENV_ALIAS: &str = "WGPU_FORCE_FALLBACK_ADAPTER";

/// Options controlling `wgpu` adapter selection.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct GpuAdapterOptions {
    /// When `true`, request the software fallback adapter
    /// (`force_fallback_adapter: true`).
    pub force_software_fallback: bool,
    /// Backend selector that takes precedence over [`BACKEND_ENV`], in the
    /// syntax of [`BackendSelector::parse`]. `None` follows the environment.
    pub backend_override: Option<String>,
}

/// A backend selector that `wgpu` does not support here.
#[derive(Debug, Clone, PartialEq, Eq, Error)]
#[error("invalid backend selector `{selector}`: {reason}")]
pub struct InvalidBackendSelector {
    /// Selector as supplied by the caller or the environment.
    pub selector: String,
    /// Why the selector was rejected.
    pub reason: String,
}

/// Validated choice of the `wgpu` backends that a context may open.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BackendSelector {
    canonical: String,
    backends: wgpu::Backends,
}

impl BackendSelector {
    /// Parse `auto` (or `all`) or a comma-separated list of backend names.
    ///
    /// # Errors
    ///
    /// Returns [`InvalidBackendSelector`] when the selector is empty or names
    /// an unknown backend.
    pub fn parse(selector: &str) -> Result<Self, InvalidBackendSelector> {
        let invalid = |reason: String| InvalidBackendSelector {
            selector: selector.to_string(),
            reason,
        };
        let normalized = selector.trim().to_lowercase();
        if normalized.is_empty() {
            return Err(invalid("value cannot be empty".to_string()));
        }
        if normalized == AUTOMATIC_BACKEND || normalized == "all" {
            return Ok(Self::automatic());
        }

        let mut names: Vec<&str> = Vec::new();
        let mut backends = wgpu::Backends::empty();
        for token in normalized.split(',').map(str::trim) {
            let (name, backend) = match token {
                "vulkan" => ("vulkan", wgpu::Backends::VULKAN),
                "metal" => ("metal", wgpu::Backends::METAL),
                "dx12" | "d3d12" => ("dx12", wgpu::Backends::DX12),
                "gl" | "opengl" => ("gl", wgpu::Backends::GL),
                "webgpu" | "browser_webgpu" => ("webgpu", wgpu::Backends::BROWSER_WEBGPU),
                "" => return Err(invalid("contains an empty backend token".to_string())),
                _ => {
                    return Err(invalid(format!(
                        "unsupported backend `{token}` (allowed: auto,vulkan,metal,dx12,gl,webgpu)"
                    )));
                }
            };
            if !backends.contains(backend) {
                names.push(name);
                backends |= backend;
            }
        }
        Ok(Self {
            canonical: names.join(","),
            backends,
        })
    }

    /// Resolve the explicit override, else [`BACKEND_ENV`], else `auto`.
    ///
    /// # Errors
    ///
    /// Returns [`InvalidBackendSelector`] when the applicable selector is
    /// invalid, including an environment value that is not Unicode.
    pub fn resolve(backend_override: Option<&str>) -> Result<Self, InvalidBackendSelector> {
        Self::resolve_from(backend_override, std::env::var(BACKEND_ENV))
    }

    fn resolve_from(
        backend_override: Option<&str>,
        environment: Result<String, std::env::VarError>,
    ) -> Result<Self, InvalidBackendSelector> {
        if let Some(selector) = backend_override {
            return Self::parse(selector);
        }
        match environment {
            Ok(selector) => Self::parse(&selector),
            Err(std::env::VarError::NotPresent) => Ok(Self::automatic()),
            Err(std::env::VarError::NotUnicode(value)) => Err(InvalidBackendSelector {
                selector: value.to_string_lossy().into_owned(),
                reason: format!("{BACKEND_ENV} is not valid Unicode"),
            }),
        }
    }

    fn automatic() -> Self {
        Self {
            canonical: AUTOMATIC_BACKEND.to_string(),
            backends: wgpu::Backends::all(),
        }
    }

    /// Normalized selector recorded as provenance.
    #[must_use]
    pub fn canonical(&self) -> &str {
        &self.canonical
    }

    /// Whether the backend choice is left to `wgpu`.
    #[must_use]
    pub fn is_automatic(&self) -> bool {
        self.canonical == AUTOMATIC_BACKEND
    }

    /// Whether every backend of `other` may be opened under this selection.
    #[must_use]
    pub const fn admits(&self, other: &Self) -> bool {
        self.backends.contains(other.backends)
    }

    /// Create a `wgpu` instance that opens only the selected backends.
    ///
    /// DX12 always compiles with FXC. Since `wgpu` 29 the default is DXC wherever the host has a
    /// `dxcompiler.dll`, so results would depend on what else is installed.
    #[must_use]
    pub fn create_instance(&self) -> wgpu::Instance {
        let mut descriptor = wgpu::InstanceDescriptor::new_without_display_handle();
        descriptor.backends = self.backends;
        descriptor.backend_options.dx12.shader_compiler = wgpu::Dx12Compiler::Fxc;
        wgpu::Instance::new(descriptor)
    }
}

impl GpuAdapterOptions {
    /// Create options that force the software fallback adapter.
    #[must_use]
    pub const fn software() -> Self {
        Self {
            force_software_fallback: true,
            backend_override: None,
        }
    }

    /// Create options that request a hardware adapter (default behaviour).
    #[must_use]
    pub const fn hardware() -> Self {
        Self {
            force_software_fallback: false,
            backend_override: None,
        }
    }

    /// Resolve options from the process environment.
    ///
    /// Reads [`SOFTWARE_ADAPTER_ENV`] and [`SOFTWARE_ADAPTER_ENV_ALIAS`].
    /// Either variable set to a truthy value enables the fallback adapter.
    /// [`BACKEND_ENV`] is validated when the context is created.
    #[must_use]
    pub fn from_env() -> Self {
        Self {
            force_software_fallback: is_software_adapter_requested_from_env(),
            backend_override: None,
        }
    }

    /// Build the `wgpu` request options for these settings.
    #[must_use]
    pub const fn to_request_adapter_options(
        &self,
    ) -> wgpu::RequestAdapterOptions<'static, 'static> {
        wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::HighPerformance,
            compatible_surface: None,
            force_fallback_adapter: self.force_software_fallback,
            apply_limit_buckets: false,
        }
    }
}

/// Check whether the process environment requests the software adapter.
///
/// Returns `true` when either [`SOFTWARE_ADAPTER_ENV`] or
/// [`SOFTWARE_ADAPTER_ENV_ALIAS`] holds a truthy value.
#[must_use]
pub fn is_software_adapter_requested_from_env() -> bool {
    env_flag_truthy(SOFTWARE_ADAPTER_ENV) || env_flag_truthy(SOFTWARE_ADAPTER_ENV_ALIAS)
}

/// Check whether a `wgpu` adapter is a software (CPU) adapter.
///
/// Software rasterizers such as Lavapipe and WARP report
/// [`wgpu::DeviceType::Cpu`].
#[must_use]
pub const fn is_software_adapter(info: &wgpu::AdapterInfo) -> bool {
    matches!(info.device_type, wgpu::DeviceType::Cpu)
}

/// Parse a truthy flag value (`1`, `true`, `yes`, `on`, case-insensitive).
#[must_use]
pub fn parse_truthy_flag(value: &str) -> bool {
    matches!(
        value.trim().to_ascii_lowercase().as_str(),
        "1" | "true" | "yes" | "on"
    )
}

fn env_flag_truthy(name: &str) -> bool {
    std::env::var(name).is_ok_and(|value| parse_truthy_flag(&value))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_truthy_flag_accepts_documented_values() {
        for value in ["1", "true", "TRUE", " True ", "yes", "YES", "on", "ON"] {
            assert!(parse_truthy_flag(value), "expected truthy: {value}");
        }
    }

    #[test]
    fn test_parse_truthy_flag_rejects_other_values() {
        for value in ["", "0", "false", "no", "off", "2", "auto"] {
            assert!(!parse_truthy_flag(value), "expected falsy: {value}");
        }
    }

    #[test]
    fn test_backend_selector_maps_each_name_to_exactly_one_backend() {
        for (selector, canonical, backends) in [
            ("vulkan", "vulkan", wgpu::Backends::VULKAN),
            (" DX12 ", "dx12", wgpu::Backends::DX12),
            ("d3d12", "dx12", wgpu::Backends::DX12),
            ("metal", "metal", wgpu::Backends::METAL),
            ("opengl", "gl", wgpu::Backends::GL),
            ("webgpu", "webgpu", wgpu::Backends::BROWSER_WEBGPU),
        ] {
            let parsed = BackendSelector::parse(selector).expect("known backend");
            assert_eq!(parsed.canonical(), canonical);
            assert_eq!(parsed.backends, backends);
            assert!(!parsed.is_automatic());
        }
    }

    #[test]
    fn test_backend_selector_list_opens_only_the_named_backends() {
        let parsed = BackendSelector::parse("vulkan, gl, vulkan").expect("known backends");
        assert_eq!(parsed.canonical(), "vulkan,gl");
        assert_eq!(parsed.backends, wgpu::Backends::VULKAN | wgpu::Backends::GL);
        assert!(!parsed.admits(&BackendSelector::parse("dx12").expect("known backend")));
    }

    #[test]
    fn test_backend_selector_unset_or_auto_keeps_wgpu_default_backends() {
        let unset = BackendSelector::resolve_from(None, Err(std::env::VarError::NotPresent));
        for automatic in [
            unset,
            BackendSelector::parse("auto"),
            BackendSelector::parse("ALL"),
        ] {
            let automatic = automatic.expect("automatic selection");
            assert!(automatic.is_automatic());
            assert_eq!(
                automatic.backends,
                wgpu::InstanceDescriptor::new_without_display_handle().backends
            );
        }
    }

    #[test]
    fn test_backend_selector_override_takes_precedence_over_environment() {
        let environment = || Ok("vulkan".to_string());
        let from_environment = BackendSelector::resolve_from(None, environment());
        assert_eq!(from_environment.expect("valid").canonical(), "vulkan");
        let overridden = BackendSelector::resolve_from(Some("dx12"), environment());
        assert_eq!(overridden.expect("valid").canonical(), "dx12");
    }

    #[test]
    fn test_backend_selector_invalid_values_are_errors() {
        for selector in ["", "  ", "cuda", "vulkan,", "vulkan,cuda", "auto,vulkan"] {
            let from_environment = BackendSelector::resolve_from(None, Ok(selector.to_string()));
            let error = from_environment.expect_err("must not fall back to auto");
            assert_eq!(error.selector, selector);
        }
        let not_unicode = std::env::VarError::NotUnicode("raw".into());
        assert!(BackendSelector::resolve_from(None, Err(not_unicode)).is_err());
    }

    #[test]
    fn test_software_options_request_fallback_adapter() {
        let options = GpuAdapterOptions::software();
        assert!(options.force_software_fallback);
        assert!(options.to_request_adapter_options().force_fallback_adapter);
    }

    #[test]
    fn test_hardware_options_do_not_request_fallback_adapter() {
        let options = GpuAdapterOptions::hardware();
        assert!(!options.force_software_fallback);
        assert!(!options.to_request_adapter_options().force_fallback_adapter);
    }

    #[test]
    fn test_from_env_reads_primary_and_alias_variables() {
        // Single sequential test to avoid parallel interference on process env.
        std::env::remove_var(SOFTWARE_ADAPTER_ENV);
        std::env::remove_var(SOFTWARE_ADAPTER_ENV_ALIAS);
        assert!(!GpuAdapterOptions::from_env().force_software_fallback);

        std::env::set_var(SOFTWARE_ADAPTER_ENV, "1");
        assert!(GpuAdapterOptions::from_env().force_software_fallback);
        std::env::remove_var(SOFTWARE_ADAPTER_ENV);

        std::env::set_var(SOFTWARE_ADAPTER_ENV_ALIAS, "true");
        assert!(GpuAdapterOptions::from_env().force_software_fallback);
        std::env::remove_var(SOFTWARE_ADAPTER_ENV_ALIAS);

        assert!(!GpuAdapterOptions::from_env().force_software_fallback);
    }
}
