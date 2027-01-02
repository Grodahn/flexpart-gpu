#!/usr/bin/env python3
"""Audit the CI obligations of docs/ci-contract.json and existing libtest evidence.

This checks coverage and logs only; it never launches tests or defines science.
"""
from __future__ import annotations

import argparse
from itertools import product
import json
from pathlib import Path
import re
import shlex
import sys

import ci_contract
from ci_contract import ROOT, require, split_jobs, step_blocks

SOFTWARE_WGPU = '.github/workflows/software-wgpu.yml'
GATE_WORKFLOW = '.github/workflows/validation-gate.yml'
WORKFLOWS = (SOFTWARE_WGPU, GATE_WORKFLOW)
DRIVERS = ('forward_timeloop', 'backward_timeloop')
CONFIGURATIONS = (('0', '0'), ('0', '1'), ('1', '0'), ('1', '1'))
SOFTWARE_ADAPTER = {'FLEXPART_GPU_SOFTWARE': '"1"', 'WGPU_BACKEND': 'vulkan', 'LIBGL_ALWAYS_SOFTWARE': '"1"',
                    'RUST_TEST_THREADS': '"1"'}
CANDIDATE = '${{ github.event.pull_request.head.sha || github.sha }}'
STATIC_ORDER = 'test_forward_timeloop_operator_call_order_is_preserved'
LIB_FILTERS = ('meteorology::field::tests', 'meteorology::snapshot::tests',
               'meteorology::vertical::', 'meteorology::vertical_sampling::tests')
DRIVER_MARKERS = ('TIMELOOP-ORDER-126', 'TIMELOOP-DEFERRED-126', 'TIMELOOP-ERROR-126',
                  'TIMELOOP-FORWARD-175', 'TIMELOOP-SORT-175', 'using software WGSL adapter')


def environment(text):
    """Keep explicit workflow and step adapter/requirement settings in the audit."""
    return dict(re.findall(r'^\s+(FLEXPART_GPU_\w+|WGPU_BACKEND|LIBGL_ALWAYS_SOFTWARE|RUST_TEST_THREADS): (.+)$', text, re.M))


def step_invocations(block, defaults):
    """Expand the finite shell configuration loops of one step into Cargo test rows."""
    rows, loops = [], []
    for line in block.splitlines():
        stripped = line.strip()
        loop = re.fullmatch(r'for (\w+) in ([01](?: [01])*); do', stripped)
        if loop:
            loops.append((loop[1], loop[2].split()))
            continue
        if stripped == 'done':
            if loops:
                loops.pop()
            continue
        if 'cargo test ' not in line or stripped.startswith('#'):
            continue
        prefixes, command = stripped.split('cargo test ', 1)
        command = re.split(r'\s+(?:2>&1|>>?|\|)', command)[0]
        inline = dict(re.findall(r'(\w+)=("[^\"]*"|\S+)', prefixes))
        for values in product(*(values for _, values in loops)):
            env = {**defaults, **environment(block), **inline}
            for (variable, _), value in zip(loops, values):
                env = {key: old.replace('${'+variable+'}', value).replace('$'+variable, value)
                       for key, old in env.items()}
            rows.append({'argv': ['cargo', 'test', *shlex.split(command)], 'env': env})
    return rows


def invocations(text):
    """Return every Cargo test command of one workflow with its environment."""
    return [row for job in split_jobs(text).values()
            for _, block in step_blocks(job)
            for row in step_invocations(block, environment(job.split('    steps:\n')[0]))]


def driver_tests(target):
    """Use current declarations so an added production regression cannot disappear."""
    source = (ROOT / f'tests/{target}.rs').read_text(encoding='utf-8')
    return set(re.findall(r'#\[test\]\s+fn (test_\w+)\(', source))


def driver_cells(rows, tests_by_target):
    """Enumerate every driver test/configuration; source-text order is flag invariant."""
    cells = set()
    for row in rows:
        argv = row['argv']
        env = row['env']
        compaction = env.get('FLEXPART_GPU_COMPACTION', '0').strip('"')
        validation = env.get('FLEXPART_GPU_VALIDATION', '0').strip('"')
        for target in DRIVERS:
            if target not in argv:
                continue
            selected = set(tests_by_target[target])
            before = argv[:argv.index('--')] if '--' in argv else argv
            position = before.index(target)
            filters = before[position+1:]
            filters = [v for v in filters if not v.startswith('-') and v not in DRIVERS]
            if filters:
                selected = {test for test in selected if any(value in test for value in filters)}
            if '--skip' in argv:
                selected = {test for test in selected if argv[argv.index('--skip')+1] not in test}
            for test in selected:
                flags = ('independent', 'independent') if test == STATIC_ORDER else (compaction, validation)
                cells.add((target, test, *flags))
    return cells


def uploaded_paths(block):
    """Read actual upload inputs, excluding log paths mentioned in run commands."""
    match = re.search(r'^          path: (.+)$', block, re.M)
    require(match is not None, 'artifact upload has no path')
    if match[1] != '|':
        return {match[1].strip()}
    paths = set()
    for line in block[match.end():].splitlines():
        if not line.strip():
            continue
        if not line.startswith('            '):
            break
        paths.add(line.strip())
    return paths


def current_driver_inventory(contract):
    """Require every registered driver test and add newly declared ones."""
    current = {target: driver_tests(target) for target in contract['driver_tests']}
    for target, names in contract['driver_tests'].items():
        require(names and set(names) <= current[target], f'registered driver test removed: {target}')
    return current


def required_cells(current):
    """Every forward test in all four configurations, every backward test in production."""
    cells = {('forward_timeloop', test, *configuration) for test in current['forward_timeloop'] - {STATIC_ORDER}
             for configuration in CONFIGURATIONS}
    return (cells | {('forward_timeloop', STATIC_ORDER, 'independent', 'independent')}
            | {('backward_timeloop', test, '0', '0') for test in current['backward_timeloop']})


def audit_uploads(texts, contract):
    """Evidence of every job must be uploaded, also after a failure."""
    jobs = split_jobs(texts[SOFTWARE_WGPU])
    expected = {domain: f'target/software-wgpu/{domain}/' for domain in contract['artifacts']}
    require(set(jobs) == {*expected, 'software-wgpu'}, 'software-wgpu jobs differ from the evidence domains')
    uploads = [(jobs[domain], path) for domain, path in expected.items()]
    uploads += [(jobs['software-wgpu'], 'target/software-wgpu-aggregate.json'),
                (split_jobs(texts[GATE_WORKFLOW])['technical-gate'], 'flexpart-gpu/target/ci-gate/')]
    for job, path in uploads:
        steps = [block for _, block in step_blocks(job)
                 if re.search(r'^        uses: actions/upload-artifact@v4$', block, re.M)]
        require(len(steps) == 1 and re.search(r'^        if: always\(\)$', steps[0], re.M),
                'artifact upload must run on failure')
        require(path in uploaded_paths(steps[0]), f'missing retained artifact: {path}')


def audit_library_split(rows):
    """A module that the library suite skips must run there completely in the normal configuration."""
    normal = {'FLEXPART_GPU_VALIDATION': '0', 'FLEXPART_GPU_COMPACTION': '0'}
    complete = {row['argv'][3] for row in rows[SOFTWARE_WGPU]
                if row['argv'][2] == '--lib' and len(row['argv']) > 3 and '--skip' not in row['argv']
                and all(row['env'].get(key) == value for key, value in normal.items())}
    for row in rows[GATE_WORKFLOW]:
        argv = row['argv']
        skipped = {argv[index + 1] for index, value in enumerate(argv[:-1]) if value == '--skip'}
        require(argv[2] != '--lib' or skipped <= complete, f'library tests run nowhere: {sorted(skipped - complete)}')


def audit_module_parts(text):
    """If a step runs a library module in parts, the last part must be exactly the rest of the others."""
    count = 0
    for job in split_jobs(text).values():
        for title, block in step_blocks(job):
            rows = [row['argv'] for row in step_invocations(block, {}) if row['argv'][2] == '--lib' and '--list' not in row['argv']]
            rests = [argv for argv in rows if '--skip' in argv]
            if not rests:
                continue
            named = []
            for argv in (argv for argv in rows if argv not in rests):
                require(argv.index('--') <= 4, f'{title}: Cargo takes one filter, the others stand behind --')
                named += [value for value in argv[3:] if not value.startswith('--')]
            skipped = [argv[index + 1] for argv in rests for index, value in enumerate(argv) if value == '--skip']
            require(len(rests) == 1 and len(rests[0][3:rests[0].index('--')]) == 1, f'{title}: one rest of one module')
            module = rests[0][3] + '::'
            require(all(value.startswith(module) and value.endswith('::') for value in named),
                    f'{title}: a part outside the module')
            require(len(set(named)) == len(named) and sorted(named) == sorted(skipped),
                    f'{title}: the parts do not cover the module: {sorted(set(named) ^ set(skipped))}')
            count += 1
    return count


def audit(texts=None, contract=None):
    """Check the obligations of the contract, then the reviewed bytes of every workflow."""
    contract = contract or ci_contract.load()
    texts = texts or ci_contract.workflow_texts()
    gate = (ROOT / ci_contract.GATE).read_text(encoding='utf-8')
    rows = {path: invocations(texts[path]) for path in WORKFLOWS}
    current = current_driver_inventory(contract)
    drivers = [row for path in WORKFLOWS for row in rows[path] if set(DRIVERS) & set(row['argv'])]
    for path in WORKFLOWS:
        for row in rows[path]:
            changed = [key for key, value in SOFTWARE_ADAPTER.items() if row['env'].get(key) != value]
            require(not changed, f'{path}: software adapter environment changed: {changed}')
            threads = [value for value in row['argv'] if value.startswith('--test-threads')]
            require(set(threads) <= {'--test-threads=1'}, f'{path}: concurrent contexts on the CI loader (#307): {threads}')
    for row in drivers:
        require(row['env'].get('FLEXPART_GPU_PBL_CPU', '0') != '1', 'CPU replacement invalidates driver device evidence')
        require(row['env'].get('FLEXPART_GPU_CANDIDATE_REVISION') == CANDIDATE, 'driver provenance environment changed')
    missing = required_cells(current) - driver_cells(drivers, current)
    require(not missing, f'missing driver/configuration cell: {sorted(missing)[:3]}')
    executed = {path: {' '.join(row['argv']) for row in rows[path]} for path in WORKFLOWS}
    executed[ci_contract.GATE] = {' '.join(row['argv']) for row in
                                  step_invocations(gate.replace('\\\n', ' '), {})}
    for path, commands in contract['required_tests'].items():
        for command in commands:
            require(command in executed[path], f'{path}: required test command missing: {command}')
    active_lines = [line.strip() for path in WORKFLOWS for line in texts[path].splitlines()
                    if not line.lstrip().startswith('#')]
    for requirement in contract['required_checks']:
        require(any(line == requirement or line.startswith(requirement + ' ') for line in active_lines),
                f'missing required check: {requirement}')
    audit_library_split(rows)
    audit_module_parts(texts[SOFTWARE_WGPU])
    audit_uploads(texts, contract)
    ci_contract.check(texts, contract)
    return {'state': 'PASS', 'test_commands': sum(map(len, rows.values())),
            'required_test_commands': sum(map(len, contract['required_tests'].values())),
            'driver_configuration_cells': len(required_cells(current))}


def local_commands(texts=None):
    """Return the Cargo test commands for everything that no CI job runs completely."""
    texts = texts or ci_contract.workflow_texts()
    complete = set()
    for path in WORKFLOWS:
        for argv in (row['argv'] for row in invocations(texts[path])):
            before = argv[2:argv.index('--')] if '--' in argv else argv[2:]
            names = {name for flag, name in zip(before, before[1:]) if flag == '--test'}
            if '--skip' not in argv and set(before) == names | {'--test'}:
                complete |= names
    targets = {path.stem for path in (ROOT / 'tests').glob('*.rs')}
    targets |= {path.parent.name for path in (ROOT / 'tests').glob('*/main.rs')}
    remaining = ' '.join(f'--test {name}' for name in sorted(targets - complete))
    return [f'cargo test --bins --examples {remaining}', 'cargo test --doc']


def summaries(output):
    """Require real successful tests with no ignored execution or missing summary."""
    values = re.findall(r'test result: ok\. (\d+) passed; (\d+) failed; (\d+) ignored', output)
    require(values, 'missing successful test summary')
    require('FAILED' not in output and not re.search(r'(?im)^(?!test )[^\n]*(?:skipp(?:ed|ing)|NoAdapter|no adapter)', output), 'failure/skip/missing adapter')
    rows = [tuple(map(int, row)) for row in values]
    require(all(p > 0 and f == 0 and i == 0 for p, f, i in rows), 'zero/failed/ignored tests')
    return sum(row[0] for row in rows)


def check_driver_log(output, compaction, validation, backward=False):
    """Check every selected test and existing device/capacity marker in a fresh log."""
    current = current_driver_inventory(ci_contract.load())
    expected = set(current['forward_timeloop'])
    if compaction == '1':
        expected.remove(STATIC_ORDER)
    if backward:
        expected |= current['backward_timeloop']
    require(summaries(output) == len(expected), 'driver executed-test count mismatch')
    names = set(re.findall(r'\b(test_\w+)\s+\.\.\.', output))
    require(names == expected, 'missing/unexpected driver test names')
    for marker in DRIVER_MARKERS:
        require(marker in output, f'missing device marker: {marker}')
    if backward:
        require('TIMELOOP-BACKWARD-175' in output, 'backward device execution missing')
    for active in (1, 3, 8):
        for marker in ('DRY-FORWARD-135', 'WET-FORWARD-138'):
            require(f'{marker}: capacity=8 active={active} compaction={compaction}' in output,
                    f'missing capacity/configuration marker: {marker}/{active}/{compaction}')
    require(compaction in ('0', '1') and validation in ('0', '1'), 'invalid configuration')
    return {'state': 'PASS', 'tests': len(expected), 'compaction': compaction, 'validation': validation}


def check_library_log(output):
    """Prove the removed canonical subsets executed in the complete library suite."""
    count = summaries(output)
    contract = ci_contract.load()
    passed = set(re.findall(r'^test ([\w:]+) \.\.\. ok\r?$', output, re.M))
    canonical = set()
    for prefix in LIB_FILTERS:
        required = set(contract['library_tests'][prefix])
        require(required and required <= passed, f'library subset incomplete: {prefix}')
        canonical |= required
    return {'state': 'PASS', 'library_tests': count, 'canonical_subsets': len(LIB_FILTERS),
            'canonical_tests': len(canonical)}


def check_test_parts(listing, logs):
    """Prove that the parts of a module ran every listed test exactly once."""
    listed = re.findall(r'^(\S+): test\r?$', listing, re.M)
    require(listed and len(logs) > 1, 'no listed tests or a single part')
    executed = []
    for log in logs:
        names = re.findall(r'^test ([\w:]+) \.\.\. ', log, re.M)
        # The last summary is that of the part itself. A test may start another test program.
        summary = re.findall(r'^test result: (\w+)\. (\d+) passed; (\d+) failed; (\d+) ignored', log, re.M)
        require(names and summary and summary[-1] == ('ok', str(len(names)), '0', '0'), 'a part failed or is incomplete')
        executed += names
    require(sorted(executed) == sorted(listed),
            f'tests missing or repeated: {sorted(set(listed) ^ set(executed))[:3]}')
    return {'state': 'PASS', 'tests': len(listed), 'parts': len(logs)}


def main():
    """Emit one audit result; evidence failures always return nonzero."""
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--log', type=Path)
    group.add_argument('--library-log', type=Path)
    group.add_argument('--test-parts', type=Path, nargs='+', metavar='LOG', help='logs of the parts of a module')
    group.add_argument('--local-commands', action='store_true', help='print the tests that CI does not run')
    parser.add_argument('--compaction', choices=('0', '1'))
    parser.add_argument('--validation', choices=('0', '1'))
    parser.add_argument('--backward', action='store_true')
    parser.add_argument('--listing', type=Path, help='output of the test program with --list, for --test-parts')
    args = parser.parse_args()
    try:
        if args.local_commands:
            print('\n'.join(local_commands()))
            return 0
        if args.log:
            require(args.compaction is not None and args.validation is not None, 'driver configuration required')
            result = check_driver_log(args.log.read_text(encoding='utf-8'), args.compaction, args.validation, args.backward)
        elif args.test_parts:
            require(args.listing is not None, 'listing of the module required')
            read = [path.read_text(encoding='utf-8', errors='replace') for path in (args.listing, *args.test_parts)]
            result = check_test_parts(read[0], read[1:])
        elif args.library_log:
            result = check_library_log(args.library_log.read_text(encoding='utf-8'))
        else:
            result = audit()
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({'state': 'FAIL', 'error': str(error)}))
        return 1


if __name__ == '__main__':
    sys.exit(main())
