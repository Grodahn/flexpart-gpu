"""Run a Windows test binary repeatedly and record where it crashes (#307).

Diagnostic only; not part of the build or of any gate. Uses the Windows debug
API and dbghelp, so no debugger has to be installed. It never contacts a
symbol server: frames of system modules are reported as module+offset.

Each run writes `<label>-<n>.log` (test output). With --debug, a crash also
writes `<label>-<n>.stack.txt`: the faulting instruction and the stack of every
thread. Rust names a test thread after its test, so the stacks identify the
tests that were active. `<label>.json` holds the exit code of every run.

Example:
  python crash_probe.py --exe target/debug/deps/integration-<hash>.exe
      --out target/crash-307 --label parallel --runs 12 --jobs 3 --debug
      [--env KEY=VALUE] [-- <test binary arguments>]
"""

import argparse
import concurrent.futures
import ctypes as C
import ctypes.wintypes as W
import functools
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time

ACCESS_VIOLATION = 0xC0000005
BREAKPOINT = 0x80000003
DBG_CONTINUE = 0x00010002
DBG_EXCEPTION_NOT_HANDLED = 0x80010001
DEBUG_ONLY_THIS_PROCESS = 0x2
CONTEXT_FULL_AMD64 = 0x0010000B
CONTEXT_SIZE = 1232
RIP_OFFSET, RSP_OFFSET, RBP_OFFSET = 0xF8, 0x98, 0xA0
IMAGE_FILE_MACHINE_AMD64 = 0x8664
MAX_FRAMES = 60
STACK_SCAN_WORDS = 1024
MODULE_EVENTS_SHOWN = 40
MAX_SYMBOL_NAME = 1024

k32 = C.WinDLL("kernel32", use_last_error=True)
dbghelp = C.WinDLL("dbghelp", use_last_error=True)
# dbghelp is documented as single-threaded.
dbghelp_lock = threading.Lock()


class ExceptionRecord(C.Structure):
    _fields_ = [("code", W.DWORD), ("flags", W.DWORD), ("nested", C.c_void_p),
                ("address", C.c_void_p), ("count", W.DWORD),
                ("info", C.c_uint64 * 15)]


class ExceptionInfo(C.Structure):
    _fields_ = [("record", ExceptionRecord), ("first_chance", W.DWORD)]


class CreateThreadInfo(C.Structure):
    _fields_ = [("thread", W.HANDLE), ("tls", C.c_void_p), ("start", C.c_void_p)]


class CreateProcessInfo(C.Structure):
    _fields_ = [("file", W.HANDLE), ("process", W.HANDLE), ("thread", W.HANDLE),
                ("base", C.c_void_p), ("debug_offset", W.DWORD),
                ("debug_size", W.DWORD), ("tls", C.c_void_p),
                ("start", C.c_void_p), ("name", C.c_void_p), ("unicode", W.WORD)]


class LoadDllInfo(C.Structure):
    _fields_ = [("file", W.HANDLE), ("base", C.c_void_p),
                ("debug_offset", W.DWORD), ("debug_size", W.DWORD),
                ("name", C.c_void_p), ("unicode", W.WORD)]


class EventUnion(C.Union):
    _fields_ = [("exception", ExceptionInfo), ("create_thread", CreateThreadInfo),
                ("create_process", CreateProcessInfo), ("load_dll", LoadDllInfo),
                ("unload_base", C.c_void_p), ("exit_code", W.DWORD),
                ("padding", C.c_byte * 160)]


class DebugEvent(C.Structure):
    _fields_ = [("code", W.DWORD), ("pid", W.DWORD), ("tid", W.DWORD),
                ("u", EventUnion)]


class Address64(C.Structure):
    _fields_ = [("offset", C.c_uint64), ("segment", W.WORD), ("mode", C.c_int)]


class StackFrame64(C.Structure):
    _fields_ = [("pc", Address64), ("ret", Address64), ("frame", Address64),
                ("stack", Address64), ("bstore", Address64),
                ("table", C.c_void_p), ("params", C.c_uint64 * 4),
                ("far", W.BOOL), ("virtual", W.BOOL),
                ("reserved", C.c_uint64 * 3), ("kdhelp", C.c_byte * 256)]


class SymbolInfo(C.Structure):
    _fields_ = [("size", W.ULONG), ("type_index", W.ULONG),
                ("reserved", C.c_uint64 * 2), ("index", W.ULONG),
                ("sym_size", W.ULONG), ("mod_base", C.c_uint64),
                ("flags", W.ULONG), ("value", C.c_uint64),
                ("address", C.c_uint64), ("register", W.ULONG),
                ("scope", W.ULONG), ("tag", W.ULONG), ("name_len", W.ULONG),
                ("max_name_len", W.ULONG), ("name", C.c_char * MAX_SYMBOL_NAME)]


class Line64(C.Structure):
    _fields_ = [("size", W.DWORD), ("key", C.c_void_p), ("line", W.DWORD),
                ("file", C.c_char_p), ("address", C.c_uint64)]


class StartupInfo(C.Structure):
    _fields_ = [("cb", W.DWORD), ("r1", W.LPWSTR), ("desktop", W.LPWSTR),
                ("title", W.LPWSTR), ("dims", W.DWORD * 7), ("flags", W.DWORD),
                ("show", W.WORD), ("r2", W.WORD), ("r3", C.c_void_p),
                ("stdin", W.HANDLE), ("stdout", W.HANDLE), ("stderr", W.HANDLE)]


class ProcessInformation(C.Structure):
    _fields_ = [("process", W.HANDLE), ("thread", W.HANDLE),
                ("pid", W.DWORD), ("tid", W.DWORD)]


k32.WaitForDebugEvent.argtypes = [C.POINTER(DebugEvent), W.DWORD]
k32.ContinueDebugEvent.argtypes = [W.DWORD, W.DWORD, W.DWORD]
k32.GetThreadContext.argtypes = [W.HANDLE, C.c_void_p]
k32.CloseHandle.argtypes = [W.HANDLE]
k32.GetFinalPathNameByHandleW.argtypes = [W.HANDLE, W.LPWSTR, W.DWORD, W.DWORD]
k32.GetThreadDescription.argtypes = [W.HANDLE, C.POINTER(C.c_void_p)]
k32.ReadProcessMemory.argtypes = [W.HANDLE, C.c_void_p, C.c_void_p, C.c_size_t,
                                  C.POINTER(C.c_size_t)]
k32.LocalFree.argtypes = [C.c_void_p]
k32.TerminateProcess.argtypes = [W.HANDLE, W.UINT]
dbghelp.SymInitializeW.argtypes = [W.HANDLE, W.LPCWSTR, W.BOOL]
dbghelp.SymCleanup.argtypes = [W.HANDLE]
dbghelp.SymLoadModuleExW.argtypes = [W.HANDLE, W.HANDLE, W.LPCWSTR, W.LPCWSTR,
                                     C.c_uint64, W.DWORD, C.c_void_p, W.DWORD]
dbghelp.SymLoadModuleExW.restype = C.c_uint64
dbghelp.SymFromAddr.argtypes = [W.HANDLE, C.c_uint64, C.POINTER(C.c_uint64),
                                C.POINTER(SymbolInfo)]
dbghelp.SymGetLineFromAddr64.argtypes = [W.HANDLE, C.c_uint64,
                                         C.POINTER(W.DWORD), C.POINTER(Line64)]
dbghelp.StackWalk64.argtypes = [W.DWORD, W.HANDLE, W.HANDLE,
                                C.POINTER(StackFrame64), C.c_void_p, C.c_void_p,
                                C.c_void_p, C.c_void_p, C.c_void_p]


def path_of(handle):
    buffer = C.create_unicode_buffer(1024)
    if not handle or not k32.GetFinalPathNameByHandleW(handle, buffer, 1024, 0):
        return "<unknown>"
    return buffer.value.removeprefix("\\\\?\\")


@functools.lru_cache(maxsize=None)
def image_size(path):
    """SizeOfImage from the PE header; dbghelp needs it to unwind."""
    try:
        with open(path, "rb") as image:
            header = image.read(4096)
    except OSError:
        return 0
    pe = int.from_bytes(header[0x3C:0x40], "little")
    return int.from_bytes(header[pe + 0x50:pe + 0x54], "little")


def thread_name(handle):
    pointer = C.c_void_p()
    if k32.GetThreadDescription(handle, C.byref(pointer)) < 0 or not pointer.value:
        return ""
    name = C.wstring_at(pointer.value)
    k32.LocalFree(pointer)
    return name


class Stacks:
    """Symbolizes and walks all threads of one stopped process."""

    def __init__(self, process, modules, unloaded=()):
        self.process = process
        self.modules = modules
        self.unloaded = unloaded

    def in_unloaded(self, address):
        for base, size, path in reversed(self.unloaded):
            if base <= address < base + size:
                return f"UNLOADED {os.path.basename(path)}+{address - base:#x}"
        return None

    def describe(self, address):
        base = max((b for b in self.modules if b <= address), default=None)
        if base is None or address - base >= image_size(self.modules[base]):
            return self.in_unloaded(address) or f"<no loaded module> {address:#x}"
        path = self.modules[base]
        text = f"{os.path.basename(path)}+{address - base:#x}"
        symbol = SymbolInfo()
        symbol.size = SymbolInfo.name.offset + 4
        symbol.max_name_len = MAX_SYMBOL_NAME - 1
        shift = C.c_uint64()
        if path.lower().endswith(".exe") and dbghelp.SymFromAddr(
                self.process, address, C.byref(shift), C.byref(symbol)):
            text += " " + symbol.name.decode("utf-8", "replace")
            line, column = Line64(), W.DWORD()
            line.size = C.sizeof(Line64)
            if dbghelp.SymGetLineFromAddr64(self.process, address,
                                            C.byref(column), C.byref(line)):
                source = line.file.decode("utf-8", "replace")
                source = re.sub(r".*[\\/](registry[\\/]src[\\/][^\\/]+|worktrees[\\/][^\\/]+)[\\/]", "", source)
                text += f" ({source}:{line.line})"
        return text

    def walk(self, thread):
        raw = C.create_string_buffer(CONTEXT_SIZE + 16)
        aligned = (C.addressof(raw) + 15) & ~15
        C.c_uint32.from_address(aligned + 0x30).value = CONTEXT_FULL_AMD64
        if not k32.GetThreadContext(thread, aligned):
            return [f"<no context, error {C.get_last_error()}>"]
        frame = StackFrame64()
        for field, offset in (("pc", RIP_OFFSET), ("stack", RSP_OFFSET),
                              ("frame", RBP_OFFSET)):
            address = getattr(frame, field)
            address.offset = C.c_uint64.from_address(aligned + offset).value
            address.mode = 3
        frames = []
        while len(frames) < MAX_FRAMES and dbghelp.StackWalk64(
                IMAGE_FILE_MACHINE_AMD64, self.process, thread, C.byref(frame),
                aligned, None,
                C.cast(dbghelp.SymFunctionTableAccess64, C.c_void_p),
                C.cast(dbghelp.SymGetModuleBase64, C.c_void_p), None):
            if not frame.pc.offset:
                break
            frames.append(self.describe(frame.pc.offset))
        return frames

    def scan(self, thread):
        """Code addresses on the raw stack, for a fault that cannot be unwound."""
        raw = C.create_string_buffer(CONTEXT_SIZE + 16)
        aligned = (C.addressof(raw) + 15) & ~15
        C.c_uint32.from_address(aligned + 0x30).value = CONTEXT_FULL_AMD64
        k32.GetThreadContext(thread, aligned)
        top = C.c_uint64.from_address(aligned + RSP_OFFSET).value
        found = [f"rsp={top:#x}"]
        word, done = C.c_uint64(), C.c_size_t()
        for index in range(STACK_SCAN_WORDS):
            if not k32.ReadProcessMemory(self.process, top + 8 * index,
                                         C.byref(word), 8, C.byref(done)):
                found.append(f"stack ends at +{8 * index:#x}")
                break
            text = self.describe(word.value)
            if not text.startswith("<no loaded"):
                found.append(f"[+{8 * index:#x}] {text}")
        return found

    def report(self, faulting_tid, threads, record, starts, events):
        lines = []
        kind = {0: "read", 1: "write", 8: "execute"}.get(record.info[0], "?")
        lines.append(f"exception {record.code:#x} at "
                     f"{self.describe(record.address or 0)}: {kind} of "
                     f"{record.info[1]:#x}")
        order = sorted(threads, key=lambda tid: tid != faulting_tid)
        for tid in order:
            mark = " FAULTING" if tid == faulting_tid else ""
            name = thread_name(threads[tid]) or "<unnamed>"
            lines.append(f"\nthread {tid}{mark} name={name} start={starts.get(tid)}")
            lines += [f"  {frame}" for frame in self.walk(threads[tid])]
            if tid == faulting_tid and not record.address:
                lines.append("  raw stack:")
                lines += [f"    {entry}" for entry in self.scan(threads[tid])]
        lines.append("\nlast module and thread events (seconds since start):")
        lines += [f"  {event}" for event in events[-MODULE_EVENTS_SHOWN:]]
        return "\n".join(lines) + "\n"


def debug_run(command, environment, log_path, stack_path, timeout):
    """Run under the debug API; must stay on one thread per process."""
    import msvcrt
    with open(log_path, "wb") as log:
        output = msvcrt.get_osfhandle(log.fileno())
        os.set_handle_inheritable(output, True)
        startup, info = StartupInfo(), ProcessInformation()
        startup.cb, startup.flags = C.sizeof(StartupInfo), 0x100
        startup.stdout = startup.stderr = output
        block = "".join(f"{k}={v}\0" for k, v in sorted(environment.items())) + "\0"
        line = C.create_unicode_buffer(subprocess.list2cmdline(command))
        if not k32.CreateProcessW(None, line, None, None, True,
                                  DEBUG_ONLY_THIS_PROCESS | 0x400,
                                  C.create_unicode_buffer(block, len(block)),
                                  None, C.byref(startup), C.byref(info)):
            raise C.WinError(C.get_last_error())
    modules, threads, starts, unloaded, events = {}, {}, {}, [], []
    started = time.time()

    def note(text):
        events.append(f"{time.time() - started:8.3f} {text}")

    event, exit_code = DebugEvent(), None
    deadline = time.time() + timeout
    while exit_code is None:
        if not k32.WaitForDebugEvent(C.byref(event), 1000):
            if time.time() > deadline:
                k32.TerminateProcess(info.process, 0xDEAD)
            continue
        status, u = DBG_CONTINUE, event.u
        if event.code == 3:
            modules[u.create_process.base] = path_of(u.create_process.file)
            threads[event.tid] = u.create_process.thread
            k32.CloseHandle(u.create_process.file)
        elif event.code == 2:
            threads[event.tid] = u.create_thread.thread
            starts[event.tid] = Stacks(info.process, modules, unloaded).describe(
                u.create_thread.start or 0).split(" ")[0]
            note(f"thread {event.tid} starts at {starts[event.tid]}")
        elif event.code == 4:
            threads.pop(event.tid, None)
            note(f"thread {event.tid} ends")
        elif event.code == 6:
            modules[u.load_dll.base] = path_of(u.load_dll.file)
            k32.CloseHandle(u.load_dll.file)
            note(f"load {os.path.basename(modules[u.load_dll.base])}")
        elif event.code == 7:
            path = modules.pop(u.unload_base, None)
            if path:
                unloaded.append((u.unload_base, image_size(path), path))
                note(f"unload {os.path.basename(path)}")
        elif event.code == 5:
            exit_code = u.exit_code
        elif event.code == 1:
            record = u.exception.record
            if record.code != BREAKPOINT:
                status = DBG_EXCEPTION_NOT_HANDLED
            if record.code != BREAKPOINT and not u.exception.first_chance:
                with dbghelp_lock:
                    dbghelp.SymSetOptions(0x2 | 0x10)
                    dbghelp.SymInitializeW(info.process,
                                           os.path.dirname(command[0]), False)
                    for base, path in modules.items():
                        dbghelp.SymLoadModuleExW(info.process, None, path, None,
                                                 base, image_size(path), None, 0)
                    text = Stacks(info.process, modules, unloaded).report(
                        event.tid, threads, record, starts, events)
                    dbghelp.SymCleanup(info.process)
                pathlib.Path(stack_path).write_text(text, encoding="utf-8")
        k32.ContinueDebugEvent(event.pid, event.tid, status)
    k32.CloseHandle(info.process)
    k32.CloseHandle(info.thread)
    return exit_code


def plain_run(command, environment, log_path, timeout):
    with open(log_path, "wb") as log:
        try:
            return subprocess.run(command, env=environment, stdout=log,
                                  stderr=subprocess.STDOUT,
                                  timeout=timeout).returncode & 0xFFFFFFFF
        except subprocess.TimeoutExpired:
            return 0xDEAD


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--exe", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--env", action="append", default=[])
    parser.add_argument("args", nargs="*")
    options = parser.parse_args()

    out = pathlib.Path(options.out)
    out.mkdir(parents=True, exist_ok=True)
    exe = str(pathlib.Path(options.exe).resolve())
    environment = dict(os.environ, _NO_DEBUG_HEAP="1")
    environment.update(item.split("=", 1) for item in options.env)

    def one(index):
        log = out / f"{options.label}-{index:03}.log"
        stack = out / f"{options.label}-{index:03}.stack.txt"
        started = time.time()
        command = [exe, *options.args]
        if options.debug:
            code = debug_run(command, environment, log, stack, options.timeout)
        else:
            code = plain_run(command, environment, log, options.timeout)
        text = log.read_text(encoding="utf-8", errors="replace")
        return {"run": index, "exit": f"{code:#010x}",
                "ok": len(re.findall(r"\.\.\. ok|^ok$", text, re.M)),
                "failed": len(re.findall(r"\.\.\. FAILED", text)),
                "seconds": round(time.time() - started, 1)}

    with concurrent.futures.ThreadPoolExecutor(options.jobs) as pool:
        runs = list(pool.map(one, range(options.runs)))
    crashes = sum(run["exit"] == f"{ACCESS_VIOLATION:#010x}" for run in runs)
    clean = sum(run["exit"] == "0x00000000" for run in runs)
    record = {"label": options.label, "args": options.args, "env": options.env,
              "debugger": options.debug, "jobs": options.jobs,
              "exe": os.path.basename(exe),
              "exe_sha256": hashlib.sha256(pathlib.Path(exe).read_bytes()).hexdigest(),
              "access_violations": crashes, "clean": clean,
              "other": len(runs) - crashes - clean, "runs": runs}
    (out / f"{options.label}.json").write_text(json.dumps(record, indent=1) + "\n",
                                               encoding="utf-8")
    print(f"{options.label}: {len(runs)} runs, {clean} clean, {crashes} access "
          f"violations, {record['other']} other")
    return 0


if __name__ == "__main__":
    sys.exit(main())
