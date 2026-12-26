//! Device error scopes of one operation, closed in the order that `wgpu` requires.

/// Open scopes for every kind of device error, on the current thread.
///
/// Without a scope, `wgpu` ends the process on a device error. A scope is a guard of the thread
/// that opened it, and `wgpu` panics unless the scopes close in reverse order. The fields are
/// therefore declared in reverse order of opening: Rust drops them from top to bottom, so an
/// early return closes them correctly and discards their errors.
#[must_use = "a scope that is not closed discards its errors"]
pub(crate) struct DeviceErrorScopes {
    validation: wgpu::ErrorScopeGuard,
    out_of_memory: wgpu::ErrorScopeGuard,
    internal: wgpu::ErrorScopeGuard,
}

impl DeviceErrorScopes {
    /// Collect the errors of all later calls on `device` until [`Self::close`].
    pub(crate) fn open(device: &wgpu::Device) -> Self {
        let internal = device.push_error_scope(wgpu::ErrorFilter::Internal);
        let out_of_memory = device.push_error_scope(wgpu::ErrorFilter::OutOfMemory);
        let validation = device.push_error_scope(wgpu::ErrorFilter::Validation);
        Self {
            validation,
            out_of_memory,
            internal,
        }
    }

    /// The first error of each kind: validation, then memory, then internal errors.
    pub(crate) fn close(self) -> Vec<wgpu::Error> {
        let Self {
            validation,
            out_of_memory,
            internal,
        } = self;
        let validation = pollster::block_on(validation.pop());
        let out_of_memory = pollster::block_on(out_of_memory.pop());
        let internal = pollster::block_on(internal.pop());
        [validation, out_of_memory, internal]
            .into_iter()
            .flatten()
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::gpu::GpuContext;

    /// A buffer for readback allows no usage besides a copy target.
    fn cause_validation_error(device: &wgpu::Device) {
        let _invalid = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("invalid usage"),
            size: 4,
            usage: wgpu::BufferUsages::MAP_READ | wgpu::BufferUsages::STORAGE,
            mapped_at_creation: false,
        });
    }

    fn return_early(device: &wgpu::Device) -> Result<(), &'static str> {
        let _scopes = DeviceErrorScopes::open(device);
        cause_validation_error(device);
        Err("early return")
    }

    #[test]
    fn test_error_scopes_report_an_error_once_and_only_in_the_open_scope() {
        let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
        let outer = DeviceErrorScopes::open(&ctx.device);
        let inner = DeviceErrorScopes::open(&ctx.device);
        cause_validation_error(&ctx.device);
        let errors = inner.close();
        assert!(matches!(errors[..], [wgpu::Error::Validation { .. }]));
        assert!(outer.close().is_empty());
    }

    #[test]
    fn test_error_scopes_early_return_closes_them_and_keeps_the_outer_scope() {
        let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
        let outer = DeviceErrorScopes::open(&ctx.device);
        return_early(&ctx.device).expect_err("early return");
        cause_validation_error(&ctx.device);
        assert_eq!(outer.close().len(), 1, "only the error after the return");
    }

    #[test]
    fn test_error_scopes_belong_to_the_thread_that_opened_them() {
        let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
        let scopes = DeviceErrorScopes::open(&ctx.device);
        let other = std::thread::scope(|scope| {
            let worker = scope.spawn(|| {
                let scopes = DeviceErrorScopes::open(&ctx.device);
                cause_validation_error(&ctx.device);
                scopes.close().len()
            });
            worker.join().expect("worker thread")
        });
        assert_eq!((other, scopes.close().len()), (1, 0));
    }
}
