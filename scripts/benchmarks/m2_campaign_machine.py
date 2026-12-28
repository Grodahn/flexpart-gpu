"""The computer of the M2 hardware campaign (#154): processes, outside samples, conditions and builds.

``Machine`` starts and records a process on any system. ``WindowsMachine`` adds the sampling of the existing
campaigns of the reference device: ``nvidia-smi`` sensors (#466), peak memory of the process (#466), foreign programs
(#574) and power supply (#549). Only the memory samples are new, because #618 and #663 require one at least every
100 ms, and the PowerShell counter of #466 cannot give it.
"""
from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import m2_campaign_evidence as evidence

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_PERIOD_S = 0.03  # The clock of Windows makes this 30 to 50 ms.
DEVICE_PROGRAMS = {"m1-scale-run.exe", "bench-canonical.exe", "plain.exe", "probe.exe"}  # the others of #574 compile
SAMPLER_CHECK_S = 2


class Machine:
    """Portable part. A subclass supplies everything that depends on the computer."""

    root = ROOT

    def command(self, program, arguments):
        return [str(program), *arguments]

    def environment(self, registered):
        """The caller's environment without any switch of this project or of wgpu, plus the registered values."""
        kept = {key: value for key, value in os.environ.items() if not key.startswith(("FLEXPART_GPU_", "WGPU_"))}
        return kept | registered | {"CARGO_MANIFEST_DIR": str(self.root)}

    def observe(self, command, folder, environment, limit_s, required_gap_ms=None):
        """Run one process to its end and keep its log, the times of its bracket lines and all samples."""
        marks, sampler_cpu = [], [0.0]
        ended = threading.Event()

        def read():
            with process.stdout, (folder / "run.log").open("xb") as log:
                for line in process.stdout:
                    if line.startswith(b"bracket "):
                        marks.append(time.perf_counter() - begin)
                    log.write(line)
                    log.flush()

        def sample():
            with (folder / "samples.csv").open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(",".join(evidence.SAMPLE_COLUMNS) + "\n")
                read_memory = self.memory_reader(process)
                while not ended.is_set():
                    start = time.perf_counter()
                    values = read_memory()
                    if process.poll() is None:  # The counters of an ended process are no sample.
                        stream.write(f"{start - begin:.4f}," + ",".join(str(value) for value in values) + "\n")
                    ended.wait(max(0.0, SAMPLE_PERIOD_S - (time.perf_counter() - start)))
                sampler_cpu[0] = time.thread_time()

        threads = [threading.Thread(target=target, daemon=True) for target in (read, sample)]
        timed_out = False
        with self.sensors(folder) as sensors:
            begin = time.perf_counter()
            process = subprocess.Popen(command, cwd=self.root, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            for thread in threads:
                thread.start()
            try:
                code = process.wait(limit_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                process.kill()
                code = process.wait()
            finally:
                if process.poll() is None:  # an interruption by the user
                    process.kill()
                    process.wait()
                wall = time.perf_counter() - begin
                ended.set()
                for thread in threads:
                    thread.join(10)
        return {"command": command, "exit_code": code, "timed_out": timed_out, "wall_s": wall, "bracket_marks_s": marks,
                "samples": evidence.summarize_samples(folder / "samples.csv", marks, wall, required_gap_ms),
                "sensors": sensors.summary(), "sampler_cpu_s": sampler_cpu[0]} | self.peak_memory(process)

    @contextmanager
    def awake(self):
        """Keep the computer from sleeping during a campaign."""
        yield

    # What a subclass must supply.
    def memory_reader(self, process):
        """A function that returns dedicated, shared, working set and free host bytes."""
        raise NotImplementedError

    def sensors(self, folder):
        raise NotImplementedError

    def peak_memory(self, process):
        raise NotImplementedError

    def disturbances(self):
        """(programs that use the device, other disturbances of a timing)"""
        raise NotImplementedError

    def device(self):
        """Name and driver version of the physical adapter, without opening it."""
        raise NotImplementedError

    def source(self):
        """Revision of the checkout and whether it is clean."""
        raise NotImplementedError

    def preflight(self):
        """Further reasons why this computer cannot measure now."""
        raise NotImplementedError

    def verify_dataset(self, manifest):
        """The manifest, after every prepared file was hashed."""
        raise NotImplementedError

    def build(self, programs, folder):
        """Build once. Returns name to frozen copy."""
        raise NotImplementedError

    def alive(self, pid):
        raise NotImplementedError


class PdhMemory:
    """Device memory of processes from the Windows performance counters, about 0.2 ms for each reading.

    Opening the first query can take more than a second, so one object serves the whole campaign.
    """

    LARGE = 0x400  # PDH_FMT_LARGE

    class Item(ctypes.Structure):
        # PDH_FMT_COUNTERVALUE_ITEM_W: name, status, value. ctypes pads the status to eight bytes as the header does.
        _fields_ = [("name", ctypes.c_wchar_p), ("status", ctypes.c_ulong), ("value", ctypes.c_longlong)]

    def __init__(self):
        self.library, self.query, self.counters = ctypes.WinDLL("pdh"), ctypes.c_void_p(), []
        self._call("PdhOpenQueryW", None, None, ctypes.byref(self.query))
        for name in ("Dedicated", "Shared"):
            counter = ctypes.c_void_p()
            self._call("PdhAddEnglishCounterW", self.query, f"\\GPU Process Memory(*)\\{name} Usage", None, ctypes.byref(counter))
            self.counters.append(counter)

    def _call(self, name, *arguments):
        code = getattr(self.library, name)(*arguments) & 0xFFFFFFFF
        if code:
            raise OSError(f"{name}: {code:#x}")

    def read(self, pid):
        """Dedicated and shared bytes of one process, summed over the adapters."""
        self._call("PdhCollectQueryData", self.query)
        return [self._sum(counter, f"pid_{pid}_") for counter in self.counters]

    def _sum(self, counter, prefix):
        # The list of processes can grow between both calls, so the buffer has room for more of them.
        size, count = ctypes.c_ulong(0), ctypes.c_ulong(0)
        self.library.PdhGetFormattedCounterArrayW(counter, self.LARGE, ctypes.byref(size), ctypes.byref(count), None)
        size.value += 1 << 14
        buffer = ctypes.create_string_buffer(size.value)
        self._call("PdhGetFormattedCounterArrayW", counter, self.LARGE, ctypes.byref(size), ctypes.byref(count), buffer)
        items = ctypes.cast(buffer, ctypes.POINTER(self.Item))
        return sum(items[i].value for i in range(count.value) if items[i].status in (0, 1) and items[i].name.startswith(prefix))


class SensorLog:
    """``nvidia-smi`` once per second: used memory, load, clocks, temperature and power state."""

    def __init__(self, folder):
        from m1_scale_performance import SENSORS, sensors
        self.path, self.columns, self.read = folder / "adapter.csv", SENSORS, sensors

    def __enter__(self):
        self.stream = self.path.open("xb")
        self.process = subprocess.Popen(["nvidia-smi", f"--query-gpu={','.join(self.columns)}", "--format=csv,noheader,nounits", "-l", "1"],
                                        stdout=self.stream)
        return self

    def __exit__(self, *_):
        self.process.terminate()
        self.process.wait()
        self.stream.close()

    def summary(self):
        return self.read(self.path.read_text())


class WindowsMachine(Machine):
    """The reference computer. The existing tools need numpy, so they are imported on use."""

    def __init__(self):
        sys.path[:0] = [str(ROOT / "scripts" / name) for name in ("scale", "corpus", "benchmarks")]
        self.device_memory = PdhMemory()

    @contextmanager
    def awake(self):
        continuous, system = 0x80000000, 0x00000001  # ES_CONTINUOUS, ES_SYSTEM_REQUIRED
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(continuous | system))
        try:
            yield
        finally:
            ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(continuous))

    def memory_reader(self, process):
        from m1_scale_capacity import free_host_mib
        from m1_scale_performance import MemoryCounters
        counters = MemoryCounters(cb=ctypes.sizeof(MemoryCounters))
        query = ctypes.windll.kernel32.K32GetProcessMemoryInfo
        handle = ctypes.c_void_p(int(process._handle))

        def read():
            query(handle, ctypes.byref(counters), counters.cb)
            return [*self.device_memory.read(process.pid), counters.WorkingSetSize, int(free_host_mib() * 2**20)]
        return read

    def sensors(self, folder):
        return SensorLog(folder)

    def peak_memory(self, process):
        from m1_scale_performance import peak_memory
        return peak_memory(process)

    def disturbances(self):
        from integrated_transport_v3 import foreign
        from m1_scale_readback import on_mains
        others = set(foreign())
        return sorted(others & DEVICE_PROGRAMS), sorted(others - DEVICE_PROGRAMS) + ([] if on_mains() else ["no mains power"])

    def device(self):
        listed = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"],
                                capture_output=True, text=True, check=True).stdout.strip().splitlines()
        if len(listed) != 1:
            raise OSError(f"one NVIDIA adapter expected: {listed}")
        name, driver = (part.strip() for part in listed[0].split(","))
        return {"name": name, "driver_info": driver}

    def source(self):
        from m1_registered_run import source_state
        return source_state()

    def verify_dataset(self, manifest):
        import era5_dataset
        return era5_dataset.verify_manifest(manifest)

    def preflight(self):
        reasons = []
        if os.environ.get("CARGO_TARGET_DIR"):
            reasons.append("CARGO_TARGET_DIR is set; worktrees that share it link the library of another one")
        reasons += [f"{name} replaces the pinned ecCodes definitions" for name in ("ECCODES_DEFINITION_PATH", "ECCODES_SAMPLES_PATH")
                    if os.environ.get(name)]
        pinned = evidence.load(ROOT / "scripts/windows/eccodes-win-64.json")["libraries_sha256"]
        for library, expected in pinned.items():
            found = next((path for path in (Path(part) / library for part in os.environ["PATH"].split(os.pathsep) if part) if path.is_file()), None)
            if found is None or evidence.digest(found) != expected:
                reasons.append(f"{library} on PATH is not the pinned one; load env.ps1 of docs/windows-eccodes.md")
        gap = self.sampler_gap_ms()
        if gap > 100:
            reasons.append(f"the memory sampler had a gap of {gap:.0f} ms, 100 ms are registered")
        return reasons

    def sampler_gap_ms(self):
        times, end = [], time.perf_counter() + SAMPLER_CHECK_S
        while time.perf_counter() < end:
            times.append(time.perf_counter())
            self.device_memory.read(os.getpid())
            time.sleep(SAMPLE_PERIOD_S)
        return 1000 * max(b - a for a, b in zip(times, times[1:]))

    def build(self, programs, folder):
        import m1_registered_run
        release = ["cargo", "build", "--release", "--locked", "--features", "eccodes", "--bin", "m1-scale-run", "--message-format=json"]
        tests = ["cargo", "test", "--release", "--locked", "--no-run", "--lib", "--bin", "m1-scale-run", "--test", "cohort_plan_gpu",
                 "--message-format=json"]
        # Copies, because the build of the tests writes target/release/m1-scale-run.exe again, without ecCodes.
        wanted = [(release, False, {"runner": ("bin", "m1-scale-run")}),
                  (tests, True, {"lib-tests": ("lib", None), "runner-tests": ("bin", "m1-scale-run"), "cohort-plan-tests": ("test", "cohort_plan_gpu")}),
                  # The tool of #471 builds this one itself. Building it here makes its own call a check of freshness.
                  (list(m1_registered_run.BUILD), True, {"m1-regression": ("lib", None)})]
        frozen = {}
        for index, (command, is_test, targets) in enumerate(wanted):
            if not targets.keys() & set(programs):
                continue
            with (folder / f"cargo-{index}.log").open("xb") as log:
                result = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=log, env=self.environment({}), check=False)
            (folder / f"cargo-{index}.json").write_bytes(result.stdout)
            evidence.require(result.returncode == 0, f"the build failed, see cargo-{index}.log")
            rows = [json.loads(line) for line in result.stdout.splitlines() if line.startswith(b"{")]
            for name, (kind, target) in targets.items():
                found = [row["executable"] for row in rows if row.get("reason") == "compiler-artifact" and row.get("executable")
                         and row["profile"]["test"] == is_test and target in (None, row["target"]["name"])
                         and (kind in row["target"]["kind"] or kind == "lib" and not {"bin", "test"} & set(row["target"]["kind"]))]
                evidence.require(len(found) == 1, f"ambiguous executable of {name}: {found}")
                copy = folder / name / ("m1-scale-run.exe" if name == "runner" else f"{name}.exe")
                copy.parent.mkdir()
                shutil.copy2(found[0], copy)
                frozen[name] = copy
        return frozen

    def alive(self, pid):
        listed = subprocess.run(["tasklist", "/fi", f"pid eq {pid}", "/fo", "csv", "/nh"], capture_output=True, text=True,
                                errors="replace", check=True).stdout
        return f'"{pid}"' in listed


def tree_sha256(path):
    """One digest over names and contents of a file or folder."""
    files = [path] if path.is_file() else sorted(one for one in path.rglob("*") if one.is_file())
    lines = "".join(f"{one.relative_to(path).as_posix()} {evidence.digest(one)}\n" for one in files)
    return hashlib.sha256(lines.encode()).hexdigest()
