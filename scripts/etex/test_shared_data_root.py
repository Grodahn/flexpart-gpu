#!/usr/bin/env python3
"""Offline tests of the ETEX shell dispatch and shared ERA5 publication."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import numpy as np


ROOT = Path(__file__).resolve().parents[2]
DOWNLOADER = "scripts/etex/download_era5_gcs.py"
LAUNCHER = r"""
etex_test_python() { "$ETEX_TEST_PYTHON" "$ETEX_TEST_DRIVER" --host "$@"; }
docker() { MSYS2_ARG_CONV_EXCL='*' "$ETEX_TEST_PYTHON" "$ETEX_TEST_DRIVER" --docker "$@"; }
export -f etex_test_python docker
exec bash "$@"
"""


ORACLE_STUB = """prepare_active_oracle() {
  ORACLE_EXECUTABLE_DIR=/stub
  export FLEXPART_ORACLE_IMAGE_ID=selected-toolchain
}
"""


def record(event, **details):
    with Path(os.environ["ETEX_TEST_EVENTS"]).open("a", encoding="utf-8") as log:
        log.write(json.dumps({"event": event, **details}) + "\n")


def fake_acquisition(module, args, destination):
    record("acquire", destination=str(destination))
    destination.mkdir(parents=True, exist_ok=True)
    if os.environ.get("ETEX_TEST_ACQUISITION") == "hold":
        pending = destination / "pending"
        pending.write_bytes(b"unfinished acquisition")
        resume = Path(os.environ["ETEX_TEST_RESUME"])
        deadline = time.monotonic() + 40
        while not resume.exists():
            if time.monotonic() >= deadline:
                raise ValueError("timed out waiting for the test to resume")
            time.sleep(0.05)
        pending.unlink()
    if os.environ.get("ETEX_TEST_ACQUISITION") == "partial":
        return

    times = np.array(["1994-10-23T00:00:00", "1994-10-23T01:00:00"])
    lats = np.array([65, 64.75, 64.50])
    lons = np.array([-15, -14.75, -14.50, -14.25])
    for name, array in (("times", times), ("latitudes", lats), ("longitudes", lons)):
        np.save(destination / f"{name}.npy", array)
    metadata = {
        **module.request_identity(args),
        "timesteps": times.tolist() + ["..."],
        "latitudes_range": [64.5, 65], "longitudes_range": [-15, -14.25],
        "n_timesteps": 2, "n_lat": 3, "n_lon": 4,
        "variables": [],
    }
    for name in module.VARS_3D + module.VARS_SFC:
        dims = ["time", "latitude", "longitude"]
        shape = [2, 3, 4]
        if name in module.VARS_3D:
            dims.insert(1, "level")
            shape.insert(1, len(module.PRESSURE_LEVELS))
        filename = f"{name}.npy"
        np.save(destination / filename, np.zeros(shape, dtype=np.float32))
        metadata["variables"].append(
            {"name": name, "file": filename, "dims": dims, "shape": shape, "dtype": "float32"}
        )
    (destination / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")


def mock_command(kind, args):
    if kind == "--docker":
        record("docker", argv=args, image=os.environ.get("FLEXPART_ORACLE_IMAGE_ID"))
        return
    script, *options = args
    if script == "-c":
        return
    if Path(script).name == "original_reference.py":
        record("original_reference.py", argv=options)
        return
    if Path(script).name == Path(DOWNLOADER).name:
        spec = importlib.util.spec_from_file_location("downloader", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # Bound fixture size while retaining every requested field and validator.
        module.TIME_END = "1994-10-23T01:00"
        module.LAT_RANGE = slice(65, 64.5)
        module.LON_RANGE = slice(-15, -14.25)
        module.download = lambda parsed, destination: fake_acquisition(module, parsed, destination)
        record("download", destination=options[options.index("--output-dir") + 1], options=options)
        sys.argv = [script, *options]
        module.main()
    else:
        record(Path(script).name, raw=options[options.index("--era5-dir") + 1],
               output=options[options.index("--output-dir") + 1])


def hashes(directory):
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in directory.iterdir() if path.is_file()
    }


class SharedDataRootTests(unittest.TestCase):
    def setUp(self):
        configured_bash = os.environ.get("ETEX_TEST_BASH")
        git_bash = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
        self.bash = configured_bash or (
            str(git_bash) if os.name == "nt" and git_bash.is_file() else shutil.which("bash")
        )
        self.assertIsNotNone(self.bash, "Bash is required to exercise the real ETEX dispatch")
        temporary = tempfile.TemporaryDirectory(prefix="etex worktrees ")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.shared = self.base / "shared meteorology"
        self.dataset = self.shared / "ERA5/ETEX-1994/arco-era5"
        self.lock = self.dataset.with_name(".arco-era5.lock")
        self.events = self.base / "events.jsonl"
        self.resume = self.base / "resume"
        self.checkouts = [self.base / name for name in ("checkout one", "checkout two")]
        for checkout in self.checkouts:
            for name in ("scripts/run-etex.sh", DOWNLOADER):
                copy = checkout / name
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, copy)
            # The toolchain itself is covered by scripts/test_gate_oracle.py.
            (checkout / "scripts/active_oracle.sh").write_text(ORACLE_STUB, encoding="utf-8", newline="\n")
        unrelated = self.shared / "Target"
        unrelated.mkdir(parents=True)
        self.sentinel = unrelated / "kept.txt"
        self.sentinel.write_text("unchanged", encoding="utf-8")

    def command(self, step, checkout=0, root=True, profile="full", acquisition="complete"):
        environment = os.environ.copy()
        environment.pop("FLEXPART_DATA_ROOT", None)
        if root is not None:
            environment["FLEXPART_DATA_ROOT"] = str(self.shared if root is True else root)
        environment.update(
            ETEX_PROFILE=profile,
            ETEX_PYTHON="etex_test_python",
            ETEX_TEST_PYTHON=Path(sys.executable).as_posix(),
            ETEX_TEST_DRIVER=Path(__file__).resolve().as_posix(),
            ETEX_TEST_ACQUISITION=acquisition,
            ETEX_TEST_EVENTS=str(self.events),
            ETEX_TEST_RESUME=str(self.resume),
        )
        command = [self.bash, "-c", LAUNCHER, "etex-test", "scripts/run-etex.sh", step]
        return command, {"cwd": self.checkouts[checkout], "env": environment,
                         "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "text": True}

    def dispatch(self, step, *, error=None, **options):
        command, kwargs = self.command(step, **options)
        result = subprocess.run(command, timeout=30, **kwargs)
        if error is None:
            self.assertEqual(result.returncode, 0, result.stdout)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(error, result.stdout)
        return result.stdout

    def records(self, event):
        if not self.events.exists():
            return []
        rows = [json.loads(line) for line in self.events.read_text(encoding="utf-8").splitlines()]
        return [row for row in rows if row["event"] == event]

    def test_two_checkouts_share_download_and_prepare_but_keep_local_outputs(self):
        posix_root = self.shared.as_posix()
        if os.name == "nt":
            posix_root = f"/{self.shared.drive[0].lower()}{posix_root[2:]}"
        self.dispatch("download", root=posix_root)
        original = hashes(self.dataset)
        self.assertIn("Verified shared ERA5 dataset", self.dispatch("download", checkout=1))
        for index, checkout in enumerate(self.checkouts):
            self.dispatch("prepare", checkout=index)
            for script, folder in (("prepare_flexpart_input_from_npy.py", "meteo"),
                                   ("prepare_gpu_meteo.py", "gpu_meteo")):
                row = self.records(script)[index]
                self.assertEqual(Path(row["raw"]).resolve(), self.dataset)
                self.assertEqual(Path(row["output"]).resolve(), checkout / "target/etex" / folder)
            self.assertFalse((checkout / "target/etex/era5_raw").exists())
        self.assertEqual(len(self.records("acquire")), 1)
        self.assertEqual({Path(row["destination"]).resolve() for row in self.records("download")},
                         {self.dataset})
        self.assertEqual(hashes(self.dataset), original)
        self.assertEqual(self.sentinel.read_text(encoding="utf-8"), "unchanged")

    def test_invalid_cached_inputs_are_rejected_without_writes_or_reacquisition(self):
        self.dispatch("download")
        for filename, mutate, diagnostic in (
            ("temperature.npy", lambda path: path.unlink(), "temperature.npy"),
            ("metadata.json", lambda path: path.write_text(
                path.read_text(encoding="utf-8").replace("1994-10-23T01:00", "1994-10-23T02:00"),
                encoding="utf-8"),
             "request mismatch"),
            ("surface_pressure.npy", lambda path: np.save(path, np.zeros(2, dtype=np.float32)),
             "surface_pressure.npy"),
            ("longitudes.npy", lambda path: np.save(path, np.array([-15, -14.75, -14.5, -14])),
             "longitudes.npy differs"),
            ("specific_humidity.npy", lambda path: path.write_bytes(path.read_bytes()[:-1]),
             "specific_humidity.npy"),
        ):
            with self.subTest(filename=filename):
                path = self.dataset / filename
                original = path.read_bytes()
                mutate(path)
                invalid = hashes(self.dataset)
                self.dispatch("download", checkout=1, error=diagnostic)
                self.dispatch("prepare", checkout=1, error=diagnostic)
                self.assertEqual(hashes(self.dataset), invalid)
                path.write_bytes(original)
        self.assertEqual(len(self.records("acquire")), 1)
        self.assertFalse(self.records("prepare_gpu_meteo.py"))

    def test_writer_collision_cannot_expose_or_overwrite_staging(self):
        command, kwargs = self.command("download", acquisition="hold")
        with subprocess.Popen(command, **kwargs) as writer:
            try:
                deadline = time.monotonic() + 20
                while not (pending := list(self.lock.glob("*/arco-era5/pending"))):
                    self.assertIsNone(writer.poll(), "acquisition exited before staging")
                    self.assertLess(time.monotonic(), deadline, "acquisition did not start")
                    time.sleep(0.05)
                original = hashes(pending[0].parent)
                self.assertFalse(self.dataset.exists())
                for step in ("download", "prepare"):
                    self.dispatch(step, checkout=1, error="acquisition in progress")
                self.assertEqual(hashes(pending[0].parent), original)
                self.assertFalse(self.dataset.exists())
            finally:
                self.resume.touch()
                output, _ = writer.communicate(timeout=30)
            self.assertEqual(writer.returncode, 0, output)
        self.assertFalse(self.lock.exists())
        self.dispatch("prepare", checkout=1)
        self.assertEqual(len(self.records("acquire")), 1)

    def test_failed_acquisition_is_not_published_and_can_be_retried(self):
        self.dispatch("download", acquisition="partial", error="metadata.json")
        self.assertFalse(self.dataset.exists())
        self.assertFalse(self.lock.exists())
        self.dispatch("prepare", error="dataset missing")
        self.dispatch("download")
        self.assertEqual(len(self.records("acquire")), 2)

    def test_unset_root_retains_local_full_and_mini_uses_pinned_paths(self):
        self.dispatch("download", root=None)
        self.dispatch("prepare", root=None)
        local = self.checkouts[0] / "target/etex/era5_raw"
        self.assertEqual(Path(self.records("acquire")[0]["destination"]).resolve(), local)
        self.assertEqual(Path(self.records("prepare_gpu_meteo.py")[0]["raw"]).resolve(), local)
        self.dispatch("download", profile="mini")
        self.dispatch("prepare", profile="mini")
        # Inputs must come from the toolchain that later runs the original (#327).
        self.assertEqual([row["image"] for row in self.records("docker")], ["selected-toolchain"] * 2)
        verify, prepare = [row["argv"] for row in self.records("docker")]
        self.assertIn("/workspace/flexpart-gpu/scripts/etex/verify_native_model_levels.py", verify)
        self.assertIn("/workspace/flexpart-gpu/fixtures/etex/native-mini", prepare)
        self.assertIn("/workspace/target/etex/mini/meteo", prepare)
        self.assertIn("/workspace/target/etex/mini/gpu_meteo", prepare)
        self.assertFalse(self.dataset.exists())
        self.assertEqual(len(self.records("acquire")), 1)

    def test_original_only_step_runs_no_candidate_or_comparison(self):
        self.dispatch("oracle", profile="mini")
        self.dispatch("oracle", profile="full", error="ETEX_PROFILE=mini only")
        row, = self.records("original_reference.py")
        self.assertEqual(row["argv"][0], "run")
        self.assertIn("--build-status", row["argv"])
        for event in ("prepare_gpu_meteo.py", "acquire", "docker"):
            self.assertFalse(self.records(event), event)
        self.assertFalse((self.checkouts[0] / "target/etex/mini").exists())

    def test_relative_root_is_rejected(self):
        self.dispatch("download", root="relative data", error="must be an absolute path")
        self.assertFalse(self.records("download"))
        self.dispatch("download", root=self.checkouts[0], error="outside the checkout")
        self.assertFalse(self.records("acquire"))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in {"--host", "--docker"}:
        mock_command(sys.argv[1], sys.argv[2:])
    else:
        unittest.main()
