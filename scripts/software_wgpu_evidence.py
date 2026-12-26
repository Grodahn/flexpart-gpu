#!/usr/bin/env python3
"""Bind #177 domain execution to current-run artifacts and recheck scientific evidence.

docs/ci-contract.json names the artifacts of each domain; the workflow itself names the
stages and holds the inline assertions. This defines no science or cache.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import ci_contract
from ci_contract import CONTRACT, ROOT, require

WORKFLOW = '.github/workflows/software-wgpu.yml'
SCHEMA = 'flexpart-gpu.software-wgpu-domain.v1'
# Production advection runs of each domain in their order, as (validation, compaction).
RESIDENT_MODES = {
    'gpu-meteorology': {'production': ('0', '0')},
    'gpu-transport-physics': {'validation': ('1', '0'), 'compaction': ('0', '1')},
}


def driver_reports(domain):
    """Name the validators of the driver reports of every configuration that a domain runs."""
    return tuple((script, option, f'{directory}/validation-{validation}-compaction-{compaction}/report.json')
                 for validation, compaction in RESIDENT_MODES[domain].values()
                 for script, option, directory in (
                     ('transport/shared_advection_evidence.py', ('device', '--report'), 'shared-advection'),
                     ('transport/check_transport_top.py', ('--report',), 'transport-top')))


# (validator, options before the report, report below target/ci-gate)
REPORT_VALIDATORS = {
    'gpu-meteorology': (
        ('interpolation/check_shared_height_query.py', (), 'shared-height-query/report.json'),
        ('interpolation/check_shared_height_gpu.py', (), 'shared-height-gpu/comparison.json'),
        ('interpolation/check_shared_height_w_gpu.py', (), 'interior-w-gpu/comparison.json'),
        ('interpolation/check_shared_height_vector.py', (), 'shared-height-vector/report.json'),
        ('interpolation/check_surface_flux_temporal_gpu.py', (), 'surface-flux-temporal-gpu/report.json'),
        ('precipitation/check_genuine_production_replay.py', ('--temporal',),
         'precipitation-temporal/software_wgsl.json'),
        ('precipitation/check_genuine_production_replay.py', ('--resident',),
         'precipitation-resident/report-software_wgsl.json'),
        *driver_reports('gpu-meteorology'),
    ),
    'gpu-transport-physics': driver_reports('gpu-transport-physics'),
}


def artifacts():
    """Return the retained files of each evidence domain."""
    return ci_contract.load()['artifacts']


def domain_steps(domain):
    """Return the step blocks of one domain job in the checked-out workflow."""
    jobs = ci_contract.split_jobs((ROOT / WORKFLOW).read_text(encoding='utf-8'))
    return [block for _, block in ci_contract.step_blocks(jobs[domain])]


def digest(path):
    """Bind a retained file to its bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identity(env):
    """Require the candidate head, checked-out source, run and attempt identities."""
    keys = ('GITHUB_SHA', 'GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT', 'FLEXPART_GPU_CANDIDATE_REVISION')
    require(all(env.get(k) for k in keys), 'missing current-run identity')
    require(all(re.fullmatch('[0-9a-f]{40}', env[k]) for k in (keys[0], keys[3])), 'malformed revision')
    return {k: env[k] for k in keys}


def expected_stages(domain):
    """Every step with an id is required, including setup and cache integrity."""
    stages = [match[1] for block in domain_steps(domain)
              if (match := re.search(r'^        id: (.+)$', block, re.M))]
    require(stages and len(set(stages)) == len(stages), 'missing/duplicate stage ids')
    return stages


def files_for(root, domain):
    """Require every declared path/glob, with no cross-run or symlink handoff."""
    files = {}
    for pattern in artifacts()[domain]:
        matches = sorted(root.glob(pattern))
        require(matches, 'missing retained artifact: '+pattern)
        for path in matches:
            require(path.is_file() and not path.is_symlink() and path.stat().st_size > 0, 'empty/unsafe artifact: '+str(path))
            require(path.resolve().is_relative_to(root.resolve()), 'artifact escapes bundle')
            files[path.relative_to(root).as_posix()] = digest(path)
    return files


def execution_summary(root, files):
    """Require positive successful execution in every retained test transcript."""
    import check_ci_test_coverage as coverage
    logs = {p: coverage.summaries((root / p).read_text(encoding='utf-8'))
            for p in files if p.endswith('.log') and not p.endswith('gpu-preflight.log')}
    require(logs and all(n > 0 for n in logs.values()), 'zero required tests')
    preflight = json.loads((root / 'target/ci-gate/gpu-preflight.json').read_text())
    adapter = preflight['report']['adapter']
    require(adapter['adapter_class'] == 'software_wgsl' and adapter['backend'].lower() == 'vulkan'
            and adapter['name'], 'missing/incompatible adapter evidence')
    require(preflight['status'] == 'passed' and preflight['report']['smoke_test']['status'] == 'passed'
            and preflight['report']['smoke_test']['actual_value'] == preflight['report']['smoke_test']['expected_value'],
            'runtime smoke failed/skipped')
    return {'tests': sum(logs.values()), 'logs': logs, 'adapter': adapter}


def reject_json_constant(value):
    """Reject non-JSON numeric literals rather than normalizing invalid evidence."""
    raise ValueError('nonstandard JSON number: '+value)


def validate_json_files(root, files):
    """Check every required JSON artifact before any validator can select a copy."""
    for path in files:
        if not path.endswith('.json'):
            continue
        try:
            json.loads((root / path).read_text(encoding='utf-8'), parse_constant=reject_json_constant)
        except ValueError as error:
            raise ValueError(f'invalid required JSON artifact {path}: {error}') from error


def run_resident_audit(root, directory, label, configuration):
    """Call the existing scientific validator with a selected report directory."""
    code = ('import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); '
            'from check_resident_advection_evidence import audit; '
            'audit(Path(sys.argv[2]), validation=sys.argv[3], compaction=sys.argv[4])')
    result = subprocess.run([sys.executable, '-c', code, str(ROOT / 'scripts'), str(directory.resolve()),
                             *configuration],
                            cwd=root, capture_output=True, text=True)
    require(result.returncode == 0, 'resident advection '+label+': '+result.stderr[-2000:])


def revalidate_resident_advection(root, domain):
    """Validate the original and each configuration without changing hashed files."""
    modes = RESIDENT_MODES[domain]
    directory = root / 'target/ci-gate/resident-advection-production'
    # The last run of the domain left the original.
    run_resident_audit(root, directory, 'original', list(modes.values())[-1])
    with tempfile.TemporaryDirectory(prefix='resident-validation-', dir=directory.parent) as name:
        selected = Path(name)
        for path in directory.glob('*.json'):
            if path.name not in ('report.json', 'interior-deferred-boundary.json'):
                shutil.copyfile(path, selected / path.name)
        for mode, configuration in modes.items():
            for report in ('report', 'interior-deferred-boundary'):
                shutil.copyfile(directory / f'{mode}-{report}.json', selected / f'{report}.json')
            run_resident_audit(root, selected, mode, configuration)


def audit_payload(root, domain):
    """Recompute counts and execute the scientific Python assertions."""
    import check_ci_test_coverage as coverage

    files = files_for(root, domain)
    validate_json_files(root, files)
    execution = execution_summary(root, files)
    logs = execution['logs']
    # The inline report assertions of the workflow are reused, including shader/input,
    # oracle hashes, exact row sets, tolerances and checked-out source identity.
    for block in domain_steps(domain):
        for check in re.findall(r"          python3 - <<'PY'\n(.*?)          PY\n", block, re.S):
            code = '\n'.join(line[10:] for line in check.splitlines())
            env = dict(os.environ)
            if 'FLEXPART_GPU_CANDIDATE_REVISION: ${{ github.sha }}' in block:
                env['FLEXPART_GPU_CANDIDATE_REVISION'] = env['GITHUB_SHA']
            result = subprocess.run([sys.executable, '-c', code], cwd=root, env=env, capture_output=True, text=True)
            require(result.returncode == 0, block.splitlines()[0]+': '+result.stderr[-2000:])
    for script, option, report in REPORT_VALIDATORS[domain]:
        command = [sys.executable, str(ROOT / 'scripts' / script), *option,
                   str((root / 'target/ci-gate' / report).resolve()), '--software']
        result = subprocess.run(command, cwd=root, capture_output=True, text=True)
        require(result.returncode == 0, f'{script} {report}: '+result.stderr[-2000:])
    if domain == 'gpu-meteorology':
        paths = [p for p in files if p.startswith('target/ci-gate/accumulation-gpu/') and p.endswith('.json')]
        for prefix in ('large_scale_precipitation', 'convective_precipitation'):
            require(sum(Path(p).name.startswith(prefix+'-cell-') for p in paths) == 12, 'accumulation cell count')
        for path in paths:
            report = json.loads((root / path).read_text())
            require(report['schema_id'] == 'flexpart-gpu.accumulation-gpu-evidence'
                    and report['schema_version'] == 1 and report['verdict'] == 'passed', 'accumulation report failed')
            for key in ('amount_evidence', 'rate_evidence'):
                evidence = report[key]
                require(evidence['execution']['status'] == 'passed'
                        and evidence['execution']['calculation_path'] == 'wgsl_device'
                        and evidence['execution']['adapter']['adapter_class'] == 'software_wgsl'
                        and evidence['comparison']['verdict'] == 'passed', 'accumulation comparison failed')
    else:
        for path, count in logs.items():
            text = (root / path).read_text(encoding='utf-8')
            if path.endswith('timeloop-production.log'):
                coverage.check_driver_log(text, '0', '0', True)
            if path.endswith('timeloop-validation.log'):
                coverage.check_driver_log(text, '0', '1')
            match = re.search(r'hanna-forward-1-([01]).log$', path)
            if match:
                coverage.check_driver_log(text, '1', match[1])
        markers = {'sw-wgpu-advection.log': ['SW-WGPU-ADVECTION-001', 'software_adapter=true'],
                   'pbl-options.log': ['PBL-OPTIONS-147:', 'software_adapter=true public_paths=3 device_results=identical'],
                   'dry-prefix.log': ['DRY-PREFIX-135', 'DRY-BOUNDS-135'],
                   'wet-prefix.log': ['WET-BOUNDS-138', *[f'capacity=8 active={n}' for n in (1, 3, 8)]],
                   'hanna-prefix.log': ['HANNA-BOUNDS-139', *[f'capacity=8 active={n} substeps={s}' for n in (1, 3, 8) for s in (0, 4)]]}
        for filename, required in markers.items():
            text = (root / 'target/ci-gate' / filename).read_text()
            require(all(m in text for m in required), 'required completion marker absent: '+filename)
        require(logs['target/ci-gate/sw-wgpu-advection.log'] == 1, 'advection executed count')
    revalidate_resident_advection(root, domain)
    require(files == files_for(root, domain), 'required evidence changed during validation')
    return execution


def validate_bundle(root, domain, expected_identity):
    """Reject false status strings by checking bytes, outcomes and scientific reports."""
    record = json.loads((root / 'manifest.json').read_text())
    require(record['schema'] == SCHEMA and record['domain'] == domain, 'malformed domain manifest')
    require(record['identity'] == expected_identity, 'different candidate/source/run/attempt')
    require(record['contract_sha256'] == digest(CONTRACT), 'different required contract')
    require(record['status'] == 'passed', 'incomplete domain execution')
    stages = record['stages']
    require(set(stages) == set(expected_stages(domain)), 'required stage absent')
    require(all(s == {'outcome': 'success', 'conclusion': 'success'} for s in stages.values()), 'upstream command failure/cancel/skip')
    require(record['files'] == files_for(root, domain), 'missing/corrupt artifact bytes')
    actual = audit_payload(root, domain)
    require(record['execution'] == actual, 'adapter/test execution summary mismatch')
    return actual


def seal(domain, env):
    """Retain available logs even on failure; seal only complete fresh execution."""
    require(domain in artifacts(), 'unknown required domain')
    destination = ROOT / 'target/software-wgpu' / domain
    destination.mkdir(parents=True, exist_ok=False)
    for pattern in artifacts()[domain]:
        for source in ROOT.glob(pattern):
            if source.is_file() and not source.is_symlink():
                target = destination / source.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
    record = {'schema': SCHEMA, 'domain': domain, 'status': 'failed'}
    try:
        ci_contract.check(ci_contract.workflow_texts(ROOT), ci_contract.load())
        record['identity'] = identity(env)
        require(subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip() == env['GITHUB_SHA'], 'source checkout mismatch')
        steps = json.loads(env['DOMAIN_STEPS'])
        record['stages'] = {key: {field: steps[key][field] for field in ('outcome', 'conclusion')}
                            for key in expected_stages(domain)}
        require(all(s == {'outcome': 'success', 'conclusion': 'success'} for s in record['stages'].values()), 'required upstream step did not succeed')
        record['contract_sha256'] = digest(CONTRACT)
        record['files'] = files_for(ROOT, domain)
        record['execution'] = audit_payload(ROOT, domain)
        require(record['files'] == files_for(destination, domain), 'uploaded evidence differs from validated source')
        record['status'] = 'passed'
    finally:
        (destination / 'manifest.json').write_text(json.dumps(record, indent=2)+'\n')
    print(json.dumps({'domain': domain, 'tests': record['execution']['tests'], 'files': len(record['files']), 'state': 'PASS'}))


def aggregate(root, results, env):
    """Require every domain result and validate current-run downloaded evidence."""
    domains = artifacts()
    require(set(results) == set(domains), 'missing/unexpected required domain result')
    require(all(results[d]['result'] == 'success' for d in domains), 'required domain failed/cancelled/skipped')
    expected = identity(env)
    require(subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip() == expected['GITHUB_SHA'],
            'aggregate source checkout mismatch')
    execution = {}
    for domain in domains:
        name = f'software-wgpu-{domain.removeprefix("gpu-")}-{env["GITHUB_RUN_ID"]}-{env["GITHUB_RUN_ATTEMPT"]}'
        bundle = root / name
        require(bundle.is_dir(), 'required evidence artifact absent: '+name)
        # Assertions use the actual checked-out current source and pinned fixtures.
        prepare_sources(bundle)
        execution[domain] = validate_bundle(bundle, domain, expected)
    return {'state': 'PASS', 'identity': expected, 'domains': execution}


def prepare_sources(bundle):
    """Expose current source, frozen fixtures and shared validators to the original checks."""
    for directory in ('src', 'tests', 'fixtures', 'scripts'):
        destination = bundle / directory
        require(not destination.exists(), 'unexpected source in downloaded artifact')
        if os.name == 'nt':
            shutil.copytree(ROOT / directory, destination)
        else:
            destination.symlink_to(ROOT / directory, target_is_directory=True)


def main():
    """Write a machine-readable aggregate result on both success and failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('seal', 'aggregate'))
    parser.add_argument('--root', type=Path)
    args = parser.parse_args()
    report = {'state': 'FAIL'}
    try:
        if args.action == 'seal':
            seal(os.environ['DOMAIN'], os.environ)
            return 0
        else:
            report = aggregate(args.root, json.loads(os.environ['REQUIRED_RESULTS']), os.environ)
        print(json.dumps(report))
        return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        report['error'] = str(error)
        print(json.dumps(report), file=sys.stderr)
        return 1
    finally:
        if args.action == 'aggregate':
            path = ROOT / 'target/software-wgpu-aggregate.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(report, indent=2)+'\n')


if __name__ == '__main__':
    sys.exit(main())
