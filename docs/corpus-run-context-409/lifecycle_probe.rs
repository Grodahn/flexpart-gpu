//! Temporary #409 diagnostic: cycles GPU contexts and reports the first access violation.
//! Copy to `examples/` to build it; see `../corpus-run-context-409.md`.
#[allow(non_snake_case, non_camel_case_types, dead_code)]
mod veh {
    use std::ffi::c_void;
    use std::sync::atomic::{AtomicU32, AtomicUsize, Ordering::SeqCst};
    pub static PHASE: AtomicUsize = AtomicUsize::new(0);
    pub static ITER: AtomicUsize = AtomicUsize::new(0);
    static MAIN: AtomicU32 = AtomicU32::new(0);
    pub const NAMES: [&str; 8] = [
        "start",
        "create",
        "run",
        "drop",
        "probe-create",
        "probe-drop",
        "write",
        "idle",
    ];
    #[repr(C)]
    struct Rec {
        code: u32,
        flags: u32,
        next: *mut c_void,
        addr: *mut c_void,
        n: u32,
        info: [usize; 15],
    }
    #[repr(C)]
    struct Ptrs {
        rec: *mut Rec,
        ctx: *mut c_void,
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn AddVectoredExceptionHandler(
            first: u32,
            h: unsafe extern "system" fn(*mut Ptrs) -> i32,
        ) -> *mut c_void;
        fn GetModuleHandleExA(f: u32, a: *const c_void, m: *mut *mut c_void) -> i32;
        fn GetModuleFileNameA(m: *mut c_void, b: *mut u8, n: u32) -> u32;
        fn GetCurrentThreadId() -> u32;
        fn RtlCaptureStackBackTrace(s: u32, n: u32, b: *mut *mut c_void, h: *mut u32) -> u16;
    }
    static SEEN: std::sync::Mutex<Vec<(usize, usize, String)>> = std::sync::Mutex::new(Vec::new());
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentProcess() -> *mut c_void;
        fn GetCurrentThread() -> *mut c_void;
        fn K32EnumProcessModules(
            p: *mut c_void,
            m: *mut *mut c_void,
            cb: u32,
            need: *mut u32,
        ) -> i32;
        fn K32GetModuleInformation(
            p: *mut c_void,
            m: *mut c_void,
            i: *mut [usize; 3],
            cb: u32,
        ) -> i32;
    }
    #[link(name = "ntdll")]
    extern "system" {
        fn NtQueryInformationThread(
            t: *mut c_void,
            c: u32,
            o: *mut usize,
            n: u32,
            r: *mut u32,
        ) -> i32;
    }
    /// Remember module ranges so unloaded code can still be named.
    pub fn snapshot() {
        unsafe {
            let mut m = [std::ptr::null_mut(); 512];
            let mut need = 0;
            K32EnumProcessModules(GetCurrentProcess(), m.as_mut_ptr(), 4096, &mut need);
            let mut s = SEEN.lock().unwrap();
            for &h in &m[..(need as usize / 8).min(512)] {
                let mut i = [0usize; 3];
                K32GetModuleInformation(GetCurrentProcess(), h, &mut i, 24);
                let (b, z) = (i[0], i[1] & 0xffff_ffff);
                if !s.iter().any(|x| x.0 == b && x.1 == z) {
                    let n = name(h);
                    s.push((b, z, n.split('+').next().unwrap().to_owned()));
                }
            }
        }
    }
    fn past(a: usize) -> Option<String> {
        SEEN.try_lock()
            .ok()?
            .iter()
            .find(|x| a >= x.0 && a < x.0 + x.1)
            .map(|x| format!("UNLOADED {}+0x{:x}", x.2, a - x.0))
    }
    #[repr(C)]
    struct Te {
        size: u32,
        usage: u32,
        tid: u32,
        pid: u32,
        pri: i32,
        dpri: i32,
        flags: u32,
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn CreateToolhelp32Snapshot(f: u32, p: u32) -> *mut c_void;
        fn Thread32First(h: *mut c_void, e: *mut Te) -> i32;
        fn Thread32Next(h: *mut c_void, e: *mut Te) -> i32;
        fn OpenThread(a: u32, i: i32, t: u32) -> *mut c_void;
        fn CloseHandle(h: *mut c_void) -> i32;
        fn GetCurrentProcessId() -> u32;
    }
    /// Every live thread with the module owning its start address.
    pub fn census() -> Vec<(u32, String)> {
        unsafe {
            let s = CreateToolhelp32Snapshot(4, 0);
            let mut e = Te {
                size: 28,
                usage: 0,
                tid: 0,
                pid: 0,
                pri: 0,
                dpri: 0,
                flags: 0,
            };
            let mut out = Vec::new();
            let me = GetCurrentProcessId();
            let mut ok = Thread32First(s, &mut e);
            while ok != 0 {
                if e.pid == me {
                    let t = OpenThread(0x40, 0, e.tid);
                    let mut st = 0usize;
                    if !t.is_null() {
                        NtQueryInformationThread(t, 9, &mut st, 8, std::ptr::null_mut());
                        CloseHandle(t);
                        out.push((e.tid, name(st as *const c_void)));
                    }
                }
                ok = Thread32Next(s, &mut e);
            }
            CloseHandle(s);
            out
        }
    }
    pub fn stale() -> Vec<(u32, String)> {
        census()
            .into_iter()
            .filter(|t| t.1.contains("UNLOADED") || t.1.contains("<no"))
            .collect()
    }
    unsafe fn name(a: *const c_void) -> String {
        let mut m = std::ptr::null_mut();
        if GetModuleHandleExA(6, a, &mut m) == 0 {
            return past(a as usize).unwrap_or_else(|| format!("{a:p} <no module>"));
        }
        let mut b = [0u8; 300];
        let n = GetModuleFileNameA(m, b.as_mut_ptr(), 300) as usize;
        let p = String::from_utf8_lossy(&b[..n]).into_owned();
        format!(
            "{}+0x{:x}",
            p.rsplit('\\').next().unwrap_or(""),
            a as usize - m as usize
        )
    }
    unsafe extern "system" fn h(p: *mut Ptrs) -> i32 {
        let r = &*(*p).rec;
        if r.code == 0xC0000005 {
            let t = GetCurrentThreadId();
            eprintln!(
                "VEH AV at {} access={} target=0x{:x} thread={} phase={} iter={}",
                name(r.addr),
                r.info[0],
                r.info[1],
                if t == MAIN.load(SeqCst) {
                    "main"
                } else {
                    "other"
                },
                NAMES[PHASE.load(SeqCst)],
                ITER.load(SeqCst)
            );
            let mut st = 0usize;
            NtQueryInformationThread(GetCurrentThread(), 9, &mut st, 8, std::ptr::null_mut());
            eprintln!("  VEH thread start {}", name(st as *const c_void));
            let rsp = *((*p).ctx.cast::<u8>().add(0x98).cast::<usize>()) as *const usize;
            for k in 0..48 {
                let q = *rsp.add(k);
                if q > 0x7ff0_0000_0000 {
                    let s = name(q as *const c_void);
                    if !s.contains("<no") {
                        eprintln!("  VEH stack[{k}] {s}");
                    }
                }
            }
            for (t, s) in census() {
                eprintln!("  VEH thread {t} {s}");
            }
            let mut f = [std::ptr::null_mut(); 40];
            let n = RtlCaptureStackBackTrace(0, 40, f.as_mut_ptr(), std::ptr::null_mut());
            for x in &f[..n as usize] {
                eprintln!("  VEH frame {}", name(*x));
            }
        }
        0
    }
    pub fn install() {
        unsafe {
            MAIN.store(GetCurrentThreadId(), SeqCst);
            AddVectoredExceptionHandler(1, h);
        }
    }
    pub fn phase(p: usize) {
        PHASE.store(p, SeqCst);
    }
    pub fn iter(i: usize) {
        ITER.store(i, SeqCst);
    }
    pub fn loaded(m: &str) -> bool {
        #[link(name = "kernel32")]
        extern "system" {
            fn GetModuleHandleA(n: *const u8) -> *mut c_void;
        }
        let c = format!("{m}\0");
        unsafe { !GetModuleHandleA(c.as_ptr()).is_null() }
    }
}
use flexpart_gpu::gpu::{GpuContext, ParticleBuffers};
use flexpart_gpu::particles::{Particle, ParticleInit};
fn work(c: &GpuContext) {
    let p: Vec<Particle> = (0..1000)
        .map(|_| {
            Particle::new(&ParticleInit {
                cell_x: 1,
                cell_y: 1,
                pos_x: 0.5,
                pos_y: 0.5,
                pos_z: 10.0,
                mass: [1.0, 0.0, 0.0, 0.0],
                release_point: 0,
                class: 0,
                time: 0,
            })
        })
        .collect();
    let b = ParticleBuffers::from_particles(c, &p);
    let r = pollster::block_on(b.download_particles(c)).unwrap();
    assert_eq!(r.len(), 1000);
}
fn instance(b: wgpu::Backends) -> wgpu::Instance {
    wgpu::Instance::new(&wgpu::InstanceDescriptor {
        backends: b,
        ..Default::default()
    })
}
fn device(i: &wgpu::Instance) -> Option<(wgpu::Device, wgpu::Queue)> {
    let a = pollster::block_on(i.request_adapter(&wgpu::RequestAdapterOptions {
        power_preference: wgpu::PowerPreference::HighPerformance,
        ..Default::default()
    }))?;
    Some(pollster::block_on(a.request_device(&Default::default(), None)).unwrap())
}
fn main() {
    veh::install();
    let mode = std::env::args().nth(1).unwrap();
    let secs: u64 = std::env::args().nth(2).unwrap().parse().unwrap();
    let load: usize = std::env::args().nth(3).map_or(0, |s| s.parse().unwrap());
    for _ in 0..load {
        std::thread::spawn(|| {
            let mut x = 1u64;
            loop {
                x = std::hint::black_box(x.wrapping_mul(6364136223846793005).wrapping_add(1));
            }
        });
    }
    let mods = [
        "vulkan-1.dll",
        "nvoglv64.dll",
        "igvk64.dll",
        "opengl32.dll",
        "ig9icd64.dll",
        "d3d12.dll",
        "d3d12core.dll",
        "dxgi.dll",
    ];
    let show = |l: &str| {
        eprintln!(
            "modules {l}: {}",
            mods.iter()
                .filter(|m| veh::loaded(m))
                .copied()
                .collect::<Vec<_>>()
                .join(" ")
        )
    };
    let anchor = (mode == "anchored").then(|| pollster::block_on(GpuContext::new()).unwrap());
    let shared = (mode == "shared").then(|| pollster::block_on(GpuContext::new()).unwrap());
    let shared_i = (mode == "shared-instance").then(|| instance(wgpu::Backends::all()));
    let t = std::time::Instant::now();
    let mut n = 0usize;
    let mut stale_iters = 0usize;
    show("before");
    let max = std::env::var("FP_CYCLES").map_or(usize::MAX, |s| s.parse().unwrap());
    while t.elapsed().as_secs() < secs && n < max {
        veh::iter(n);
        veh::phase(1);
        match mode.as_str() {
            "ctx" | "anchored" => {
                let c = pollster::block_on(GpuContext::new()).unwrap();
                if n == 0 {
                    eprintln!("adapter {} {:?}", c.device_name(), c.backend());
                    show("live");
                }
                if n < 2 {
                    veh::snapshot();
                }
                veh::phase(2);
                work(&c);
                veh::phase(3);
                drop(c);
            }
            "shared" => {
                veh::phase(2);
                work(shared.as_ref().unwrap());
            }
            "shared-instance" => {
                let d = device(shared_i.as_ref().unwrap());
                veh::phase(3);
                drop(d);
            }
            m => {
                // letters V D G pick the backends; a trailing "i" stops after adapter enumeration
                let mut b = wgpu::Backends::empty();
                if m.contains('V') {
                    b |= wgpu::Backends::VULKAN;
                }
                if m.contains('D') {
                    b |= wgpu::Backends::DX12;
                }
                if m.contains('G') {
                    b |= wgpu::Backends::GL;
                }
                assert!(!b.is_empty(), "mode");
                let i = instance(b);
                if m.ends_with('i') {
                    let a = i.enumerate_adapters(b);
                    if n < 2 {
                        veh::snapshot();
                    }
                    veh::phase(3);
                    drop(a);
                } else {
                    let d = device(&i);
                    if n < 2 {
                        veh::snapshot();
                    }
                    veh::phase(3);
                    drop(d);
                }
                drop(i);
            }
        }
        veh::phase(7);
        if n == 0 {
            show("after first drop");
        }
        let st = if n < 2 { veh::stale() } else { Vec::new() };
        if !st.is_empty() {
            stale_iters += 1;
            if stale_iters <= 3 {
                eprintln!("STALE iter {n}: {st:?}");
            }
        }
        if n == 0 {
            for t in veh::census() {
                eprintln!("thread after first drop {t:?}");
            }
        }
        n += 1;
    }
    drop(anchor);
    drop(shared);
    drop(shared_i);
    eprintln!("mode {mode}: {n} cycles completed; {stale_iters} with stale threads");
}
