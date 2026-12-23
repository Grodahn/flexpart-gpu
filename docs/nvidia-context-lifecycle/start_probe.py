"""Observe one NVIDIA driver worker thread at the moment it first runs (#347, #409).

Diagnostic only; not part of the build or of any gate. It reuses the Windows
debug API wrappers of ../integration-crash-307/crash_probe.py.

The thread procedure at nvoglv64.dll+0xa0d170 (driver 582.42) gets the address of
a start object and calls the function pointer at offset 0x10 of it. The debugger
stops the process before the thread runs its first instruction, so the probe can
record for every such thread:
  - when the kernel created it and when it first ran,
  - its priority,
  - whether the function pointer still points into the driver.
A start object that does not is "invalid": its memory was already released.

--affinity and --spin starve the observed process on its own CPU cores, which
delays the low-priority thread without loading the rest of the host.
--hold-ms suspends the thread at its start; --only limits that to one kind.

Example:
  python start_probe.py --exe lifecycle_probe.exe --out target/probe --affinity 0x4
      --spin 1 --env WGPU_BACKEND=vulkan --env FP_CYCLES=40 -- ctx 45
"""

import argparse
import collections
import ctypes as C
import ctypes.wintypes as W
import json
import msvcrt
import os
import pathlib
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "integration-crash-307"))
import crash_probe as cp  # noqa: E402

WORKER_START = "nvoglv64.dll+0xa0d170"
DRIVER_PREFIX = "nvoglv64.dll+"
FUNCTION_POINTER_WORD = 2
OBJECT_WORDS = 12
RDX_OFFSET = 0x88
CONTEXT_FLAGS_OFFSET = 0x30
UNIX_EPOCH_AS_FILETIME_S = 11644473600
DEBUG_FLAGS = cp.DEBUG_ONLY_THIS_PROCESS | 0x400
KILLED_BY_TIMEOUT = 0xDEAD

k32, dbghelp = cp.k32, cp.dbghelp
k32.SuspendThread.argtypes = k32.ResumeThread.argtypes = [W.HANDLE]
k32.GetThreadPriority.argtypes = [W.HANDLE]
k32.SetProcessAffinityMask.argtypes = [W.HANDLE, C.c_size_t]
k32.GetThreadTimes.argtypes = [W.HANDLE] + [C.POINTER(W.FILETIME)] * 4


def creation_time(thread):
    """Unix time at which the kernel created the thread, not when it first ran."""
    times = [W.FILETIME() for _ in range(4)]
    if not k32.GetThreadTimes(thread, *map(C.byref, times)):
        raise C.WinError(C.get_last_error())
    ticks = (times[0].dwHighDateTime << 32) + times[0].dwLowDateTime
    return ticks / 1e7 - UNIX_EPOCH_AS_FILETIME_S


def start_argument(thread):
    """A new thread enters RtlUserThreadStart with its argument in rdx."""
    raw = C.create_string_buffer(cp.CONTEXT_SIZE + 16)
    aligned = (C.addressof(raw) + 15) & ~15
    C.c_uint32.from_address(aligned + CONTEXT_FLAGS_OFFSET).value = cp.CONTEXT_FULL_AMD64
    if not k32.GetThreadContext(thread, aligned):
        raise C.WinError(C.get_last_error())
    return C.c_uint64.from_address(aligned + RDX_OFFSET).value


def read_words(process, address, count):
    words, done = (C.c_uint64 * count)(), C.c_size_t()
    if not k32.ReadProcessMemory(process, address, words, 8 * count, C.byref(done)):
        return None
    return list(words)


def restrict(process, mask):
    if mask and not k32.SetProcessAffinityMask(process, mask):
        raise C.WinError(C.get_last_error())


class Probe:
    def __init__(self, options):
        self.options = options
        self.exe = str(pathlib.Path(options.exe).resolve())
        self.modules, self.threads, self.starts = {}, {}, {}
        self.records, self.held, self.events = [], {}, []
        self.crash = None
        self.symbols = set()

    def now(self):
        return round(time.time() - self.started, 4)

    def note(self, text):
        self.events.append(f"{self.now():9.3f} {text}")
        del self.events[:-80]

    def launch(self, log):
        output = msvcrt.get_osfhandle(log.fileno())
        os.set_handle_inheritable(output, True)
        startup, info = cp.StartupInfo(), cp.ProcessInformation()
        startup.cb, startup.flags = C.sizeof(startup), 0x100
        startup.stdout = startup.stderr = output
        environment = dict(os.environ, _NO_DEBUG_HEAP="1")
        environment.update(item.split("=", 1) for item in self.options.env)
        block = "".join(f"{k}={v}\0" for k, v in sorted(environment.items())) + "\0"
        line = subprocess.list2cmdline([self.exe, *self.options.args])
        if not k32.CreateProcessW(None, C.create_unicode_buffer(line), None, None, True, DEBUG_FLAGS,
                                  C.create_unicode_buffer(block, len(block)), None,
                                  C.byref(startup), C.byref(info)):
            raise C.WinError(C.get_last_error())
        restrict(info.process, self.options.affinity)
        self.process = info.process
        self.started = time.time()
        self.stacks = cp.Stacks(self.process, self.modules)

    def all_stacks(self):
        if not self.symbols:
            dbghelp.SymSetOptions(0x2 | 0x10)
            dbghelp.SymInitializeW(self.process, os.path.dirname(self.exe), False)
        for base in set(self.modules) - self.symbols:
            dbghelp.SymLoadModuleExW(self.process, None, self.modules[base], None, base,
                                     cp.image_size(self.modules[base]), None, 0)
        self.symbols = set(self.modules)
        return {f"{tid} {cp.thread_name(handle)} start={self.starts.get(tid)}": self.stacks.walk(handle)
                for tid, handle in self.threads.items()}

    def on_worker_start(self, tid):
        handle = self.threads[tid]
        argument = start_argument(handle)
        words = read_words(self.process, argument, OBJECT_WORDS)
        target = self.stacks.describe(words[FUNCTION_POINTER_WORD]) if words else None
        record = {"thread": tid, "created": round(creation_time(handle) - self.started, 4),
                  "first_ran": self.now(), "ended": None, "start_object": hex(argument),
                  "function": target, "priority": k32.GetThreadPriority(handle),
                  "valid": bool(target) and target.startswith(DRIVER_PREFIX)}
        if not record["valid"]:
            record["object_words"] = [hex(word) for word in words or []]
            record["stacks"] = self.all_stacks()
        self.records.append(record)
        if self.options.hold_ms and self.options.only in (None, target):
            k32.SuspendThread(handle)
            self.held[tid] = time.time() + self.options.hold_ms / 1000

    def release_held(self):
        for tid, until in list(self.held.items()):
            if time.time() > until:
                k32.ResumeThread(self.threads[tid])
                del self.held[tid]

    def on_event(self, event):
        """Handle one debug event; return the continue status."""
        data = event.u
        if event.code == 3:
            self.modules[data.create_process.base] = cp.path_of(data.create_process.file)
            self.threads[event.tid] = data.create_process.thread
            k32.CloseHandle(data.create_process.file)
        elif event.code == 2:
            self.threads[event.tid] = data.create_thread.thread
            start = self.stacks.describe(data.create_thread.start or 0).split(" ")[0]
            self.starts[event.tid] = start
            self.note(f"thread {event.tid} first runs at {start}")
            if start == WORKER_START:
                self.on_worker_start(event.tid)
        elif event.code == 4:
            self.note(f"thread {event.tid} ends")
            self.threads.pop(event.tid, None)
            self.held.pop(event.tid, None)
            for record in self.records:
                if record["thread"] == event.tid and record["ended"] is None:
                    record["ended"] = self.now()
        elif event.code == 6:
            path = cp.path_of(data.load_dll.file)
            self.modules[data.load_dll.base] = path
            k32.CloseHandle(data.load_dll.file)
            self.note(f"load {os.path.basename(path)}")
        elif event.code == 7:
            path = self.modules.pop(data.unload_base, "<unknown>")
            self.symbols.discard(data.unload_base)
            self.note(f"unload {os.path.basename(path)}")
        elif event.code == 1 and data.exception.record.code != cp.BREAKPOINT:
            record = data.exception.record
            if record.code == cp.ACCESS_VIOLATION and self.crash is None:
                self.crash = {"at": self.now(), "address": self.stacks.describe(record.address or 0),
                              "access_target": hex(record.info[1]), "thread": event.tid,
                              "thread_start": self.starts.get(event.tid),
                              "stacks": self.all_stacks(), "last_events": list(self.events)}
            return cp.DBG_EXCEPTION_NOT_HANDLED
        return cp.DBG_CONTINUE

    def run(self, log):
        self.launch(log)
        event, exit_code = cp.DebugEvent(), None
        deadline = time.time() + self.options.timeout
        while exit_code is None:
            arrived = k32.WaitForDebugEvent(C.byref(event), 2 if self.held else 200)
            self.release_held()
            if not arrived:
                if time.time() > deadline:
                    k32.TerminateProcess(self.process, KILLED_BY_TIMEOUT)
                continue
            if event.code == 5:
                exit_code = event.u.exit_code
            k32.ContinueDebugEvent(event.pid, event.tid, self.on_event(event))
        return exit_code


def parse_arguments():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--exe", required=True)
    parser.add_argument("--out", required=True, help="path prefix of the .json and .log files")
    parser.add_argument("--env", action="append", default=[])
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--affinity", type=lambda text: int(text, 0), default=0)
    parser.add_argument("--spin", type=int, default=0, help="busy processes on the same CPU cores")
    parser.add_argument("--hold-ms", type=int, default=0)
    parser.add_argument("--only", help="hold only workers with this function")
    parser.add_argument("args", nargs="*")
    return parser.parse_args()


def main():
    options = parse_arguments()
    out = pathlib.Path(options.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    probe = Probe(options)
    spinners = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(options.spin)]
    try:
        for spinner in spinners:
            restrict(int(spinner._handle), options.affinity)
        with open(f"{out}.log", "wb") as log:
            exit_code = probe.run(log)
    finally:
        for spinner in spinners:
            spinner.kill()
    kinds = collections.Counter((r["function"] if r["valid"] else "<invalid>", r["priority"])
                                for r in probe.records)
    pathlib.Path(f"{out}.json").write_text(json.dumps({
        "args": options.args, "env": options.env, "affinity": options.affinity, "spin": options.spin,
        "hold_ms": options.hold_ms, "only": options.only, "exit": f"{exit_code:#010x}",
        "invalid_start_objects": sum(not r["valid"] for r in probe.records),
        "workers": [{"function": f, "priority": p, "count": n} for (f, p), n in kinds.most_common()],
        "crash": probe.crash, "records": probe.records}, indent=1) + "\n", encoding="utf-8")
    print(f"{out.name}: exit {exit_code:#010x}, {len(probe.records)} workers, "
          f"{sum(not r['valid'] for r in probe.records)} invalid start objects")


if __name__ == "__main__":
    main()
