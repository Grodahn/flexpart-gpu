#!/usr/bin/env python3
"""Run one original executable and record its wall time and its memory (#466, container side)."""
import json
import resource
import subprocess
import sys
import time

executable, receipt = sys.argv[1:]
with open("stdout.log", "wb") as out, open("stderr.log", "wb") as err:
    begin = time.perf_counter()
    code = subprocess.run([executable], stdout=out, stderr=err, check=False).returncode
    wall = time.perf_counter() - begin
usage = resource.getrusage(resource.RUSAGE_CHILDREN)
with open(receipt, "x", encoding="utf-8") as stream:
    json.dump({"exit_code": code, "wall_s": wall, "user_s": usage.ru_utime, "system_s": usage.ru_stime,
               "peak_rss_kib": usage.ru_maxrss}, stream)
sys.exit(code)
