"""Collect the run records of crash_probe.py into one evidence file (#307)."""
import json
import pathlib
import re
import sys

BINARIES = {
    "fa44776d9334d362902c37d917fe272bc202eb3e52e58a5c1b83e1a341846bea": "integration, unchanged tests at 2ad8f16",
    "2237003bd7ccfcd60c720c76d32b5afe0fe23e4aaf23601dd1f72c9331aed06a": "integration, first guard at a88fdf7: every GPU test serialized",
    "bf62ffa7c75bf2fafced6d91ec3d1412b1c964617950ca99722c0bc61380a1de": "integration at a88fdf7, committed guard",
    "6a09cd78bb85305a0b2e5c31bf3071240a0cf5dfcc08d7a44a7564828b8ae339": "integration at a88fdf7, guard with the lock disabled",
    "b3f6099931ac801369c66b590b83f12adab494809f28ef5964244ce43daa2199": "integration, committed guard, after merging main a91023c",
    "f78dfa568b58e7f6e28562fb9807254447999ea67dbf4d8ded56e11f8dbf1768": "library tests at 2ad8f16",
}


def main(source, target):
    arms = []
    for path in sorted(pathlib.Path(source).glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        faults = [stack.read_text(encoding="utf-8").splitlines()[0]
                  for stack in sorted(path.parent.glob(f"{record['label']}-[0-9]*.stack.txt"))]
        timeouts = sum(run["exit"] == "0x0000dead" for run in record["runs"])
        arms.append({
            "label": record["label"],
            "binary": BINARIES[record["exe_sha256"]],
            "exe_sha256": record["exe_sha256"],
            "args": record["args"], "env": record["env"],
            "processes_at_once": record["jobs"], "runs": len(record["runs"]),
            "clean": record["clean"], "access_violations": record["access_violations"],
            "stopped_by_probe_timeout": timeouts,
            "failed_assertions": sum(run["failed"] for run in record["runs"]),
            "exit_codes": [run["exit"] for run in record["runs"]],
            "tests_ok": [run["ok"] for run in record["runs"]],
            "seconds": [run["seconds"] for run in record["runs"]],
            "faults": [re.sub(r"^exception ", "", fault) for fault in faults],
        })
    pathlib.Path(target).write_text(json.dumps({
        "issue": 307, "date": "2026-12-23",
        "host": {"os": "Windows 11 Pro 10.0.26300",
                 "hardware_adapter": "NVIDIA GeForce MX150, driver 582.42",
                 "second_adapter": "Intel UHD Graphics 630, driver 31.0.101.2137",
                 "software_adapter": "Microsoft Basic Render Driver (WARP), Dx12, d3d10warp.dll 10.0.26100.10248",
                 "wgpu": "24.0.5",
                 "other_load": "Other arms and other local work ran at the same time and were not controlled."},
        "windows_event_log": {
            "query": "Application Error events of integration-*.exe, 2026-11-15 to 2026-12-22, before this work",
            "events": 25, "module": "d3d10warp.dll 10.0.26100.10248 in all 25",
            "offsets": {"0xc8c13": 22, "0xa4bc4": 1, "0xa4cdb": 1, "0xa89b3": 1}},
        "batches_without_record": {
            "reason": "First guard, hardware. The batches were interrupted from outside, so the probe wrote "
                      "no record; only completed runs are counted.",
            "fixed-default-full": {"completed": 5, "clean": 4, "access_violations": ["execute of 0x0"]},
            "fixed-hardware-short": {"completed": 9, "clean": 9, "access_violations": []}},
        "arms": arms}, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
