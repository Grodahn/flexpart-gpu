#!/usr/bin/env python3
"""Matched-input original for #119/#227 on the active reference (#327).

``temporal_oracle.py run`` recompiles FLEXPART 11.1 and is hash-bound by the
frozen 11.2 fixture, so it stays the 11.1 replay. This runner reuses its case,
input and decoding functions with the receipt-verified objects of the active
reference (a ``scripts/oracle_routine_probe.py view``). FLEXPART is not compiled
again, and the candidate only supplies the exact member bytes it consumed.
"""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'scripts/precipitation'))
import oracle_routine_probe as probe  # noqa: E402
from oracle_reference import resolve_execution  # noqa: E402
import temporal_oracle as original  # noqa: E402


def run(directory, view, output, device_report):
    """Run the unchanged direct oracle on the candidate's member bytes."""
    selection = resolve_execution(root=ROOT)
    record = probe.load_view(view, selection.environment)
    probe.require_committed_build(record, selection.environment)
    device = json.loads(device_report.read_text())
    original.prepare(directory, device)
    oracle_directory = directory / 'oracle'
    (oracle_directory / 'runs').mkdir(parents=True)
    out, source = probe.CONTAINER_OUTPUT, probe.CONTAINER_VIEW
    owner = f'{os.getuid()}:{os.getgid()}' if hasattr(os, 'getuid') else ''
    recipe = f"""set -euo pipefail
trap '[ -z "{owner}" ] || chown -R {owner} {out}' EXIT
git -C {source} rev-parse HEAD > {out}/oracle/checkout-before.txt
gfortran --version | sed -n 1p > {out}/oracle/compiler-version.txt
for input in {out}/rain-inputs/rain-*.txt; do
  bash {probe.CONTAINER_REPOSITORY}/scripts/interpolation/direct_oracle.sh {out}/oracle/build "$input" \\
    "{out}/oracle/runs/$(basename "$input" .txt)-output.txt"
done > {out}/container.log 2>&1
git -C {source} rev-parse HEAD > {out}/oracle/checkout-after.txt
test -z "$(git -C {source} status --porcelain)"
"""
    if probe.run_probe(view, directory, ['bash', '-c', recipe], selection.environment):
        raise ValueError(f'original run failed: {directory / "container.log"}')
    result = original.decode(directory, output, oracle_directory, 'reference/flexpart-11.2.json', view / 'flexpart/src')
    result.update(image_id=record['build']['docker_image_id'], environment=selection.environment,
                  build_receipt_sha256=original.digest(probe.qualified_receipt(selection.environment)),
                  device_report_sha256=original.digest(device_report), candidate=device['candidate'])
    output.write_text(json.dumps(result, indent=2, allow_nan=False) + '\n', encoding='utf-8', newline='\n')
    print(json.dumps({'state': 'PASS', 'original_output': str(output), 'log': str(directory / 'container.log')}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='new run directory')
    parser.add_argument('--view', type=Path, required=True)
    parser.add_argument('--device-report', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    run(args.directory, args.view, args.output, args.device_report)
