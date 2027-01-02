#!/usr/bin/env python3
"""Replay the same registered controls with a common native output history context."""

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil

from observe_original_r2_630 import LOCK, observer, require
import oracle_release_build as release
import oracle_seedable_release as seedable
from write_oracle_run_manifest import tree_hashes


# Keep the original one-thread runtime. Independent programs share only the
# container hostname and minute used by totals_mod.f90:83–85,136–138.
LAUNCH = r"""
set -euo pipefail
while (( 10#$(date +%S) > 40 )); do sleep 0.3; done
date --iso-8601=seconds
hostname
pids=()
for label in "$@"; do
  executable=$label
  if [[ "$label" == repeat ]]; then executable=observed; fi
  (
    cd "/work/$label"
    "/exec-$executable/FLEXPART" 2>&1 | gzip -1 > raw.log.gz
  ) &
  pids+=("$!")
done
failed=0
for pid in "${pids[@]}"; do
  wait "$pid" || failed=1
done
date --iso-8601=seconds
exit "$failed"
"""


def verify_trace(path, seed, expected):
    """Match the original observer stream and applied seed state without rewriting output."""
    digest = hashlib.sha256()
    marker, completed = None, False
    with gzip.open(path, "rb") as stream:
        for line in stream:
            line = line.strip()
            if line.startswith(b"630:"):
                digest.update(line + b"\n")
            if seedable.INITIAL_STATE_MARKER.encode() in line:
                require(marker is None, "more than one applied identity row")
                marker = line.decode("ascii")
            completed |= b"COMPLETED A FLEXPART MODEL RUN" in line
    require(completed and marker is not None, f"{path}: FLEXPART did not complete")
    require(digest.hexdigest() == expected, f"{path}: trace differs from the original recorded run")
    return seedable.verify_applied(marker, str(seed))


def replay(observations, target):
    """Retry the auxiliary metadata control for the same identities and native options."""
    root = Path(os.environ["FLEXPART_DATA_ROOT"]).resolve(strict=True)
    require(observations.is_relative_to(root) and target.is_relative_to(root), "use FLEXPART_DATA_ROOT")
    source = observer.load(observations / "receipt.json")
    lock = observer.load(LOCK)
    require(source["input_lock_sha256"] == observer.sha(LOCK), "original input lock differs")
    target.mkdir(parents=True)
    requested = lock["requested_identities"]
    cache = release.shared_cache(Path(__file__).resolve().parents[2])
    artifacts = {}
    corpus = root / "Target/corpus"
    for name in ("observer", "trace-only"):
        require(observer.sha(observations / name / "FLEXPART") == source["builds"][name]["executable_sha256"],
                f"{name}: observer executable changed")
    result = {"schema": "flexpart-gpu.original-r2-630-full-native-byte-controls.v1",
              "observation_receipt_sha256": observer.sha(observations / "receipt.json"),
              "input_lock_sha256": source["input_lock_sha256"],
              "driver_sha256": release.text_sha256(Path(__file__)), "cases": {}}
    for case, record in source["cases"].items():
        members = record["members"]
        require(set(map(int, members)) == set(requested), "incomplete registered realization set")
        result["cases"][case] = {}
        original = lock["cases"][case]["expected_native_options_and_weather_sha256"]
        weather_root = cache / ("meteo-" + lock["reference"]["environment"])
        weather, = [file.parent for file in weather_root.glob("*/meteo.json")
                    if observer.sha(file) == original["meteo/meteo.json"]]
        require({f"meteo/{name}": sha for name, sha in tree_hashes(weather).items()}
                == {key: sha for key, sha in original.items() if key.startswith("meteo/")},
                f"{case}: registered weather changed")
        for seed in map(str, requested):
            print(f"{case} identity {seed}", flush=True)
            row = members[seed]
            member = row["control_member"]
            manifest_path = corpus / member["run_directory"] / "oracle" / case / "run_manifest.json"
            require(observer.sha(manifest_path) == member["run_manifest_sha256"], "seeded control manifest changed")
            manifest = observer.load(manifest_path)
            execution = manifest["execution_receipt"]
            build_hash = execution["instrument_build_sha256"]
            if build_hash not in artifacts:
                metadata, = [path for path in (cache / seedable.INSTRUMENTS[1].cache).glob("*/build.json")
                             if observer.sha(path) == build_hash]
                artifacts[build_hash] = metadata.parent / "artifacts"
            unobserved = artifacts[build_hash]
            require(observer.sha(unobserved / "FLEXPART") == manifest["oracle"]["executable_sha256"],
                    "instrument executable changed")
            controls = {"observed": "observed", "unobserved": "unobserved"}
            if int(seed) == lock["repeat_identity_per_case"]:
                controls |= {"repeat": "repeat", "trace-only": "trace_only"}
            working = target / case / seed
            working.mkdir(parents=True)
            for label, recorded in controls.items():
                previous = observations / case / seed / label
                current = working / label
                current.mkdir()
                shutil.copytree(previous / "options", current / "options")
                shutil.copyfile(previous / "pathnames", current / "pathnames")
                require(observer.sha(current / "options/COMMAND") == row[recorded]["command_sha256"],
                        f"{case}/{seed}/{label}: original state-control COMMAND changed")
                require({f"options/{name}": sha for name, sha in tree_hashes(current / "options").items()
                         if name != "COMMAND"} ==
                        {name: sha for name, sha in original.items()
                         if name.startswith("options/") and name != "options/COMMAND"}
                        and observer.sha(current / "pathnames") == original["pathnames"],
                        f"{case}/{seed}/{label}: state-control Fortran inputs changed")
                (current / "output").mkdir()
            runtime = dict(execution["runtime"]["runtime_environment"], **{seedable.SEED_ENV: seed})
            launch = working / "launch.log"
            observer.docker(source["image"], [
                (working, "/work", False), (weather, "/oracle-meteo", True),
                (observations / "observer", "/exec-observed", True),
                (observations / "trace-only", "/exec-trace-only", True),
                (unobserved, "/exec-unobserved", True)],
                ["bash", "-c", LAUNCH, "--", *controls], launch, runtime=runtime)
            files = {}
            for label, recorded in controls.items():
                current = working / label
                values = {file.name: observer.sha(file) for file in (current / "output").iterdir()
                          if file.is_file()}
                previous = row[recorded]["native_sha256"]
                require({k: v for k, v in values.items() if k != "totals.nc"} ==
                        {k: v for k, v in previous.items() if k != "totals.nc"},
                        f"{case}/{seed}/{label}: native files differ from original campaign")
                log = current / "raw.log.gz"
                state = verify_trace(log, seed, row[recorded]["trace_sha256"])
                files[label] = {"native_sha256": values, "log_gzip_sha256": observer.sha(log),
                                "trace_sha256": row[recorded]["trace_sha256"], "seed_state": state}
            baseline = files["observed"]["native_sha256"]
            matched = {label: item["native_sha256"] == baseline for label, item in files.items()
                       if label != "observed"}
            receipt = {"launch_log_sha256": observer.sha(launch), "full_byte_match": matched, "runs": files}
            (working / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n",
                                                  encoding="utf-8", newline="\n")
            result["cases"][case][seed] = receipt
            require(all(matched.values()), f"{case}/{seed}: native byte equality failed on common-host replay")
    (target / "receipt.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    replay(args.observations.resolve(), args.output.resolve())
