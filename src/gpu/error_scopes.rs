//! Device error scopes of one operation, closed in the order that `wgpu` requires.

use std::{
    future::{poll_fn, Future},
    panic::{catch_unwind, resume_unwind, AssertUnwindSafe},
    pin::pin,
    task::Poll,
};

#[cfg(test)]
thread_local! {
    /// Error that the next operation reports in addition, as if the device had refused a resource.
    pub(crate) static TEST_DEVICE_ERROR: std::cell::Cell<Option<wgpu::Error>> = const { std::cell::Cell::new(None) };
}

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

/// Run `operation` in its own scopes and return its value, or the description of the device errors.
///
/// After a refused allocation `create_buffer_init` panics, because it cannot map the buffer. Such a
/// panic is a consequence of the device error and ends here. A panic without a device error goes on.
/// The caller must not use the state of a failed operation again.
pub(crate) fn with_device_errors<T>(
    device: &wgpu::Device,
    operation: impl FnOnce() -> T,
) -> Result<T, String> {
    let scopes = DeviceErrorScopes::open(device);
    let outcome = catch_unwind(AssertUnwindSafe(operation));
    #[allow(unused_mut)] // only a test adds an error
    let mut errors = scopes.close();
    #[cfg(test)]
    errors.extend(TEST_DEVICE_ERROR.take());
    if errors.is_empty() {
        outcome.map_err(|panic| resume_unwind(panic))
    } else {
        Err(describe(errors))
    }
}

/// [`with_device_errors`] for an asynchronous operation.
///
/// The scopes are open only while the operation runs, never while it waits. They therefore stay on
/// the thread that opened them.
pub(crate) async fn await_with_device_errors<F: Future>(
    device: &wgpu::Device,
    operation: F,
) -> Result<F::Output, String> {
    let mut operation = pin!(operation);
    poll_fn(
        |context| match with_device_errors(device, || operation.as_mut().poll(context)) {
            Ok(Poll::Pending) => Poll::Pending,
            Ok(Poll::Ready(value)) => Poll::Ready(Ok(value)),
            Err(error) => Poll::Ready(Err(error)),
        },
    )
    .await
}

/// All errors in one text. Missing memory comes first, because an invalid buffer causes the others.
fn describe(mut errors: Vec<wgpu::Error>) -> String {
    errors.sort_by_key(|error| !matches!(error, wgpu::Error::OutOfMemory { .. }));
    let texts = errors.iter().map(|error| match error {
        // The text of this kind names neither the call nor the buffer.
        wgpu::Error::OutOfMemory { source } => format!("{error} ({source})"),
        _ => error.to_string(),
    });
    texts.collect::<Vec<_>>().join("; ")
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

    /// A device of `wgpu` that only allocates. It takes no memory of a graphics card.
    fn allocating_device() -> wgpu::Device {
        let mut descriptor = wgpu::InstanceDescriptor::new_without_display_handle();
        descriptor.backends = wgpu::Backends::NOOP;
        descriptor.backend_options.noop.enable = true;
        descriptor.backend_options.noop.limits = Some(wgpu::Limits {
            max_buffer_size: i64::MAX as u64,
            ..wgpu::Limits::unlimited()
        });
        // The validation of indirect calls would limit every buffer to 4 GiB.
        descriptor.flags = wgpu::InstanceFlags::empty();
        let instance = wgpu::Instance::new(descriptor);
        let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
            ..Default::default()
        }))
        .expect("noop adapter");
        let limits = wgpu::DeviceDescriptor {
            required_limits: adapter.limits(),
            ..Default::default()
        };
        pollster::block_on(adapter.request_device(&limits))
            .expect("noop device")
            .0
    }

    /// Ask for the largest buffer that this device admits, which is larger than an address space.
    /// `wgpu` itself reports the missing memory.
    fn exhaust_memory(device: &wgpu::Device, mapped_at_creation: bool) -> wgpu::Buffer {
        device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("too large"),
            size: device.limits().max_buffer_size & !(wgpu::COPY_BUFFER_ALIGNMENT - 1),
            usage: wgpu::BufferUsages::STORAGE,
            mapped_at_creation,
        })
    }

    #[test]
    fn test_device_errors_name_missing_memory_and_the_buffer() {
        let device = allocating_device();
        let error = with_device_errors(&device, || {
            cause_validation_error(&device);
            exhaust_memory(&device, false);
        })
        .expect_err("out of memory");
        assert!(error.starts_with("Out of Memory"), "{error}");
        assert!(error.contains("too large"), "{error}");
        assert!(error.contains("invalid usage"), "{error}");
        assert_eq!(with_device_errors(&device, || 7), Ok(7), "no error is left");
    }

    #[test]
    fn test_device_errors_replace_the_panic_that_a_refused_buffer_causes() {
        let device = allocating_device();
        // `create_buffer_init` maps the new buffer in this way.
        let upload = || {
            let buffer = exhaust_memory(&device, true);
            let mapped = buffer.get_mapped_range_mut(..).map(drop);
            mapped.expect("Failed to get mapped range");
        };
        let error = with_device_errors(&device, upload).expect_err("out of memory");
        assert!(error.starts_with("Out of Memory"), "{error}");
        let operation = async { upload() };
        let error = pollster::block_on(await_with_device_errors(&device, operation));
        let error = error.expect_err("out of memory");
        assert!(error.starts_with("Out of Memory"), "{error}");
    }

    #[test]
    #[should_panic(expected = "a defect of the program")]
    fn test_device_errors_keep_a_panic_without_a_device_error() {
        let device = allocating_device();
        let _ = with_device_errors(&device, || panic!("a defect of the program"));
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
