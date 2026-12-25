#!/usr/bin/env python3
"""Compare one ``m1-scale-run`` on ``member.f32`` with one on ``complete.grib`` (#579).

Both runs must be complete and differ in the reader only. Particles, heights and the complete mass
ledgers must be equal. The times are not compared, and the result is no performance evidence.
"""
import argparse
import hashlib
import json
from pathlib import Path

SAME = ('schema', 'mode', 'workload', 'preparation_sha256', 'executable_sha256', 'adapter', 'particles',
        'output', 'simulated_seconds')
EQUAL = ('heights_m_agl', 'mass_ledgers', 'last_checkpoint', 'checkpoint_files')


def require(condition, message):
    if not condition:
        raise SystemExit(f'FAIL: {message}')


def load(folder):
    report = json.loads((folder / 'report.json').read_text(encoding='utf-8'))
    require(report['state'] == 'COMPLETE', f'{folder} is not complete')
    checkpoint = report['last_checkpoint']
    require(checkpoint, f'{folder} has no final particles')
    actual = hashlib.sha256((folder / checkpoint['file']).read_bytes()).hexdigest()
    require(actual == checkpoint['sha256'], f'particles of {folder} differ from their report')
    return report


def compare(bundle, native):
    """Return the record of two equal runs, or stop."""
    require('native_weather' not in bundle, 'the first run must read member.f32')
    weather = native.get('native_weather')
    require(weather, 'the second run must read complete.grib')
    for key in SAME:
        require(bundle[key] == native[key], f'the runs differ in {key}')
    for key in EQUAL:
        require(bundle[key] == native[key], f'{key} is not equal')
    analyses = [[row['analysis'] for row in report['analyses']] for report in (bundle, native)]
    require(analyses[0] == analyses[1] and len(set(analyses[0])) == len(analyses[0]), 'loaded analyses differ')
    require(len(weather['records']) == weather['loaded_and_prepared'] == len(weather['provenance']) == len(analyses[0]),
            'the native run has no complete lineage')
    return {
        'schema': 'flexpart-gpu.weather-source-comparison.v1', 'state': 'PASS',
        'claim': 'equal transport with both readers; no FLEXPART parity, no performance statement',
        **{key: native[key] for key in SAME[1:]},
        'final_particles_sha256': native['last_checkpoint']['sha256'],
        'mass_ledgers_sha256': hashlib.sha256(json.dumps(native['mass_ledgers'], sort_keys=True).encode()).hexdigest(),
        'terminal_ledger': {run: ledger['terminal'] for run, ledger in native['mass_ledgers'].items()},
        'loaded_and_prepared_analyses': {'bundle': len(analyses[0]), 'native': weather['loaded_and_prepared']},
        'prepared_brackets': weather['loaded_and_prepared'] - 1,
        'analyses': [{key: row[key] for key in ('epoch_s', 'snapshot_sha256', 'native_motion_sha256', 'snapshot_value_bytes')}
                     for row in weather['records']],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('native', type=Path)
    parser.add_argument('--output', type=Path, help='new file for the record')
    args = parser.parse_args()
    text = json.dumps(compare(load(args.bundle), load(args.native)), indent=1) + '\n'
    if args.output:
        with args.output.open('x', encoding='utf-8', newline='\n') as file:
            file.write(text)
    print(text)


if __name__ == '__main__':
    main()
