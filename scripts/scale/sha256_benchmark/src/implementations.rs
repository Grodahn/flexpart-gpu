//! The compared SHA-256 implementations behind the calls that the canonical encoder uses.

use std::fmt;

/// Digest that prints like the one of `sha2`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Output(pub [u8; 32]);

impl fmt::LowerHex for Output {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.iter().try_for_each(|byte| write!(f, "{byte:02x}"))
    }
}

/// The part of the `sha2` interface that production uses.
pub trait Digest: Sized {
    fn new() -> Self;
    fn update(&mut self, bytes: impl AsRef<[u8]>);
    fn finalize(self) -> Output;
    fn finish_hex(self) -> String {
        format!("{:x}", self.finalize())
    }
}

/// Lets `serde_json` write the historical JSON identity into any implementation.
pub struct Writer<H>(pub H);

impl<H: Digest> std::io::Write for Writer<H> {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.0.update(bytes);
        Ok(bytes.len())
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

macro_rules! rust_crypto {
    ($name:ident) => {
        pub mod $name {
            pub use super::Digest;
            pub struct Sha256(::$name::Sha256);
            impl Digest for Sha256 {
                fn new() -> Self {
                    Self(::$name::Digest::new())
                }
                #[inline]
                fn update(&mut self, bytes: impl AsRef<[u8]>) {
                    ::$name::Digest::update(&mut self.0, bytes);
                }
                fn finalize(self) -> super::Output {
                    super::Output(::$name::Digest::finalize(self.0).into())
                }
            }
        }
    };
}
rust_crypto!(sha2_010);
rust_crypto!(sha2_011);

macro_rules! ring_like {
    ($name:ident, $library:ident) => {
        pub mod $name {
            pub use super::Digest;
            use ::$library::digest::{Context, SHA256};
            pub struct Sha256(Context);
            impl Digest for Sha256 {
                fn new() -> Self {
                    Self(Context::new(&SHA256))
                }
                #[inline]
                fn update(&mut self, bytes: impl AsRef<[u8]>) {
                    self.0.update(bytes.as_ref());
                }
                fn finalize(self) -> super::Output {
                    super::Output(self.0.finish().as_ref().try_into().expect("32 bytes"))
                }
            }
        }
    };
}
ring_like!(ring, ring);
ring_like!(aws_lc, aws_lc_rs);

macro_rules! own {
    ($name:ident, $compress:path) => {
        pub mod $name {
            pub use super::Digest;
            pub struct Sha256(crate::portable::Stream);
            impl Digest for Sha256 {
                fn new() -> Self {
                    Self(crate::portable::Stream::new($compress))
                }
                #[inline]
                fn update(&mut self, bytes: impl AsRef<[u8]>) {
                    self.0.update(bytes.as_ref());
                }
                fn finalize(self) -> super::Output {
                    super::Output(self.0.finalize())
                }
            }
        }
    };
}
own!(portable, crate::portable::baseline);
own!(portable_bmi2, crate::portable::dispatched);

/// The library of the operating system: CNG on Windows. Other systems have no such interface, so
/// the arm is left out there.
pub mod system {
    pub use super::Digest;

    #[cfg(windows)]
    mod cng {
        use std::{ffi::c_void, ptr};
        /// `BCRYPT_SHA256_ALG_HANDLE`, a constant pseudo handle since Windows 10.
        const SHA256: *mut c_void = 0x41 as *mut c_void;
        #[link(name = "bcrypt")]
        extern "system" {
            fn BCryptCreateHash(
                algorithm: *mut c_void,
                hash: *mut *mut c_void,
                object: *mut u8,
                object_bytes: u32,
                secret: *const u8,
                secret_bytes: u32,
                flags: u32,
            ) -> i32;
            fn BCryptHashData(hash: *mut c_void, input: *const u8, bytes: u32, flags: u32) -> i32;
            fn BCryptFinishHash(hash: *mut c_void, output: *mut u8, bytes: u32, flags: u32) -> i32;
            fn BCryptDestroyHash(hash: *mut c_void) -> i32;
        }
        pub struct Hash(*mut c_void);
        impl Hash {
            pub fn new() -> Self {
                let mut hash = ptr::null_mut();
                // SAFETY: CNG allocates the object itself when none is given.
                let status = unsafe {
                    BCryptCreateHash(SHA256, &mut hash, ptr::null_mut(), 0, ptr::null(), 0, 0)
                };
                assert_eq!(status, 0, "BCryptCreateHash");
                Self(hash)
            }
            pub fn update(&mut self, bytes: &[u8]) {
                for part in bytes.chunks(1 << 30) {
                    // SAFETY: the handle is live, and the length belongs to the slice.
                    let status =
                        unsafe { BCryptHashData(self.0, part.as_ptr(), part.len() as u32, 0) };
                    assert_eq!(status, 0, "BCryptHashData");
                }
            }
            pub fn finish(&mut self) -> [u8; 32] {
                let mut output = [0; 32];
                // SAFETY: the output has the length of the digest.
                let status = unsafe { BCryptFinishHash(self.0, output.as_mut_ptr(), 32, 0) };
                assert_eq!(status, 0, "BCryptFinishHash");
                output
            }
        }
        impl Drop for Hash {
            fn drop(&mut self) {
                // SAFETY: the handle is destroyed once.
                unsafe { BCryptDestroyHash(self.0) };
            }
        }
    }
    #[cfg(not(windows))]
    mod cng {
        pub struct Hash;
        impl Hash {
            pub fn new() -> Self {
                unreachable!("this arm exists on Windows only")
            }
            pub fn update(&mut self, _: &[u8]) {}
            pub fn finish(&mut self) -> [u8; 32] {
                [0; 32]
            }
        }
    }

    pub struct Sha256(cng::Hash);
    impl Digest for Sha256 {
        fn new() -> Self {
            Self(cng::Hash::new())
        }
        #[inline]
        fn update(&mut self, bytes: impl AsRef<[u8]>) {
            self.0.update(bytes.as_ref());
        }
        fn finalize(mut self) -> super::Output {
            super::Output(self.0.finish())
        }
    }
}

/// Takes the bytes and does nothing: what remains is the encoding.
pub mod no_hash {
    pub use super::Digest;
    pub struct Sha256;
    impl Digest for Sha256 {
        fn new() -> Self {
            Self
        }
        #[inline]
        fn update(&mut self, bytes: impl AsRef<[u8]>) {
            std::hint::black_box(bytes.as_ref());
        }
        fn finalize(self) -> super::Output {
            super::Output([0; 32])
        }
    }
}
