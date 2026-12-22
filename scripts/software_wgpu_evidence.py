#!/usr/bin/env python3
"""Bind #177 domain execution to current-run artifacts and recheck scientific evidence.

This orchestrates the frozen existing CI assertions; it defines no science or cache.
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

import ci_contract_cutover

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / 'docs/software-wgpu-before.json'
SCHEMA = 'flexpart-gpu.software-wgpu-domain.v1'
QUERY_STEP = '''name: Prove shared-height U/V canonical query adoption
        id: shared-height-query-185
        run: |
          set -euo pipefail
          cargo test --test shared_height_query -- --nocapture --test-threads=1 > target/ci-gate/shared-height-query.log 2>&1
          python3 scripts/interpolation/check_shared_height_query.py target/ci-gate/shared-height-query/report.json --software
          python3 scripts/interpolation/test_check_shared_height_query.py
'''

VECTOR_STEP = '''name: Prove complete shared-height U/V/W canonical queries (#190)
        id: shared-height-vector-190
        run: |
          set -euo pipefail
          cargo test --test shared_height_vector -- --nocapture --test-threads=1 > target/ci-gate/shared-height-vector.log 2>&1
          python3 scripts/interpolation/check_shared_height_vector.py target/ci-gate/shared-height-vector/report.json --software
          python3 scripts/interpolation/test_check_shared_height_vector.py
'''


SURFACE_FLUX_STEP = '''name: Prove approved instantaneous surface-flux time sampling (#120)
        id: surface-flux-temporal-120
        run: |
          set -euo pipefail
          cargo test --test surface_flux_temporal_gpu -- --test-threads=1 --nocapture > target/ci-gate/surface-flux-temporal-gpu.log 2>&1
          python3 scripts/interpolation/check_surface_flux_temporal_gpu.py target/ci-gate/surface-flux-temporal-gpu/report.json --software
          python3 scripts/interpolation/test_check_surface_flux_temporal_gpu.py
          python3 scripts/interpolation/test_surface_flux_temporal_oracle.py
'''

SHARED_ADVECTION_STEP = '''name: Audit complete prepared-vector production drivers (#197)
        id: shared-advection-197
        run: |
          set -euo pipefail
          for mode in validation-0-compaction-0 validation-1-compaction-0 validation-0-compaction-1; do
            python3 scripts/transport/shared_advection_evidence.py device --report "target/ci-gate/shared-advection/$mode/report.json" --software
          done
          python3 scripts/transport/test_shared_advection_evidence.py
'''


TRANSPORT_TOP_STEP = 'name: Audit original transport-top action in production drivers (#198)\n        id: transport-top-198\n        run: |\n          set -euo pipefail\n          for mode in validation-0-compaction-0 validation-1-compaction-0 validation-0-compaction-1; do\n            python3 scripts/transport/check_transport_top.py --report "target/ci-gate/transport-top/$mode/report.json" --software\n            cargo run --quiet --example check_gpu_evidence -- "target/ci-gate/transport-top/$mode/fixture-comparison.json"\n          done\n          python3 scripts/transport/test_check_transport_top.py\n          cargo test --lib simulation::timeloop::settling::tests -- --test-threads=1 > target/ci-gate/transport-route.log 2>&1\n'


TRANSPORT_TOP_TECHNICAL_STEP = '      - name: Compare production transport-top action with fresh pinned advance (#198)\n        working-directory: flexpart-gpu\n        env:\n          FLEXPART_GPU_VALIDATION: "0"\n          FLEXPART_GPU_COMPACTION: "0"\n        run: |\n          set -euo pipefail\n          python3 scripts/transport/run_top_boundary_oracle.py --checkout ../flexpart --output-dir target/ci-gate/top-production\n          cargo test --lib gpu::meteorology::advection_production_tests::transport_top_tests -- --nocapture --test-threads=1 > target/ci-gate/transport-top.log 2>&1\n          python3 scripts/transport/check_transport_top.py --report target/ci-gate/transport-top/validation-0-compaction-0/report.json --oracle-run target/ci-gate/top-production --software\n          cargo run --quiet --example check_gpu_evidence -- target/ci-gate/transport-top/validation-0-compaction-0/fresh-comparison.json\n          python3 scripts/transport/test_check_transport_top.py\n\n'


PRECIPITATION_TEMPORAL_STEP = 'name: Prove reconstructed precipitation temporal sampling (#119)\n        id: precipitation-temporal-119\n        run: |\n          set -euo pipefail\n          cargo test --lib precipitation_temporal -- --test-threads=1 > target/ci-gate/precipitation-temporal-unit.log 2>&1\n          cargo test --test precipitation_temporal_gpu -- --test-threads=1 > target/ci-gate/precipitation-temporal.log 2>&1\n          python3 scripts/precipitation/check_genuine_production_replay.py --temporal target/ci-gate/precipitation-temporal/software_wgsl.json --software\n          python3 scripts/precipitation/test_check_precipitation_temporal.py\n'

# The technical gate deliberately replays its historical fresh original.
# Keep every prior command and assertion; admit exactly the explicit reference selection.
TRANSPORT_TOP_HISTORICAL_TECHNICAL_STEP = TRANSPORT_TOP_TECHNICAL_STEP.replace(
    '          FLEXPART_GPU_COMPACTION: "0"\n',
    '          FLEXPART_GPU_COMPACTION: "0"\n'
    '          FLEXPART_GPU_TRANSPORT_TOP_REFERENCE: "11.1"\n',
)


PRECIPITATION_RESIDENT_STEP = 'name: Prove pair-shared resident precipitation sampling (#227)\n        id: precipitation-resident-227\n        run: |\n          set -euo pipefail\n          cargo test --lib precipitation_resident -- --test-threads=1 > target/ci-gate/precipitation-resident-unit.log 2>&1\n          cargo test --test precipitation_resident_gpu -- --test-threads=1 > target/ci-gate/precipitation-resident.log 2>&1\n          python3 scripts/precipitation/check_genuine_production_replay.py --resident target/ci-gate/precipitation-resident/report-software_wgsl.json --software\n          python3 scripts/precipitation/test_check_precipitation_resident.py\n'

PRECIPITATION_RESIDENT_TECHNICAL_STEP = '      - name: Compare resident precipitation sampling with fresh original inputs (#227)\n        working-directory: flexpart-gpu\n        env:\n          FLEXPART_GPU_CANDIDATE_REVISION: ${{ github.event.pull_request.head.sha || github.sha }}\n        run: |\n          set -euo pipefail\n          # The #227 evidence requires a clean candidate; name any path an earlier step dirtied.\n          dirty=$(git status --porcelain)\n          if [ -n "$dirty" ]; then\n            echo "::error::candidate checkout is dirty before #227 evidence"\n            echo "$dirty"\n            exit 1\n          fi\n          cargo test --test precipitation_resident_gpu -- --test-threads=1 > target/ci-gate/precipitation-resident.log 2>&1\n          python3 scripts/precipitation/temporal_oracle.py run target/ci-gate/precipitation-resident/original-software --checkout ../flexpart --device-report target/ci-gate/precipitation-resident/report-software_wgsl.json --output target/ci-gate/precipitation-resident/matched-software.json\n          python3 scripts/precipitation/check_genuine_production_replay.py --resident target/ci-gate/precipitation-resident/report-software_wgsl.json --software --matched target/ci-gate/precipitation-resident/matched-software.json\n          python3 scripts/precipitation/test_check_precipitation_resident.py\n\n'

DEPOSITION_METEOROLOGY_STEP = 'name: Prove canonical deposition consumer boundary (#114)\n        id: deposition-meteorology-114\n        run: |\n          set -euo pipefail\n          cargo test --test deposition_meteorology_inventory > target/ci-gate/deposition-inventory.log 2>&1\n          for mode in validation-0-compaction-0 validation-1-compaction-0 validation-0-compaction-1; do\n            export FLEXPART_GPU_VALIDATION=0 FLEXPART_GPU_COMPACTION=0\n            if [ "$mode" = validation-1-compaction-0 ]; then export FLEXPART_GPU_VALIDATION=1; fi\n            if [ "$mode" = validation-0-compaction-1 ]; then export FLEXPART_GPU_COMPACTION=1; fi\n            cargo test --lib gpu::meteorology::deposition_production_tests -- --nocapture --test-threads=1 > "target/ci-gate/deposition-meteorology-$mode.log" 2>&1\n            grep -q \'DEPOSITION-METEOROLOGY-114: .* on software_wgsl\' "target/ci-gate/deposition-meteorology-$mode.log"\n            mv target/ci-gate/deposition-meteorology/report-software_wgsl.json "target/ci-gate/deposition-meteorology/$mode-report.json"\n          done\n'

PRECIPITATION_TEMPORAL_TECHNICAL_STEP = '      - name: Compare precipitation temporal sampling with fresh original inputs (#119)\n        working-directory: flexpart-gpu\n        env:\n          FLEXPART_GPU_CANDIDATE_REVISION: ${{ github.event.pull_request.head.sha || github.sha }}\n        run: |\n          set -euo pipefail\n          # The #119 evidence requires a clean candidate; name any path an earlier step dirtied.\n          dirty=$(git status --porcelain)\n          if [ -n "$dirty" ]; then\n            echo "::error::candidate checkout is dirty before #119 evidence"\n            echo "$dirty"\n            exit 1\n          fi\n          cargo test --test precipitation_temporal_gpu -- --test-threads=1 > target/ci-gate/precipitation-temporal.log 2>&1\n          python3 scripts/precipitation/temporal_oracle.py run target/ci-gate/precipitation-temporal/original-software --checkout ../flexpart --device-report target/ci-gate/precipitation-temporal/software_wgsl.json --output target/ci-gate/precipitation-temporal/matched-software.json\n          python3 scripts/precipitation/check_genuine_production_replay.py --temporal target/ci-gate/precipitation-temporal/software_wgsl.json --software --matched target/ci-gate/precipitation-temporal/matched-software.json\n          python3 scripts/precipitation/test_check_precipitation_temporal.py\n\n'

RELEASE_ALLOCATION_TECHNICAL_STEP = '      - name: Prove cohort-independent release allocation contract (#169)\n        working-directory: flexpart-gpu\n        run: cargo test --test release_allocation\n\n'

def require(condition, message):
    """Fail closed on incomplete execution or provenance."""
    if not condition:
        raise ValueError(message)


def contract():
    """Preserve the frozen #177 gates and add the finite #185 evidence obligation."""
    import check_ci_test_coverage as coverage
    result = json.loads(CONTRACT.read_text(encoding='utf-8'))
    result['steps'].append({'name': 'Prove shared-height U/V canonical query adoption',
                           'block': QUERY_STEP, 'owners': ['gpu-meteorology'],
                           'sha256': hashlib.sha256(coverage.normalized(QUERY_STEP).encode()).hexdigest()})
    result['artifacts']['gpu-meteorology'].extend([
        'target/ci-gate/shared-height-query.log', 'target/ci-gate/shared-height-query/*.json'])
    result['steps'].append({'name': 'Prove complete shared-height U/V/W canonical queries (#190)',
                           'block': VECTOR_STEP, 'owners': ['gpu-meteorology'],
                           'sha256': hashlib.sha256(coverage.normalized(VECTOR_STEP).encode()).hexdigest()})
    result['artifacts']['gpu-meteorology'].extend([
        'target/ci-gate/shared-height-vector.log', 'target/ci-gate/shared-height-vector/*.json'])
    result['steps'].append({'name': 'Prove approved instantaneous surface-flux time sampling (#120)',
                           'block': SURFACE_FLUX_STEP, 'owners': ['gpu-meteorology'],
                           'sha256': hashlib.sha256(coverage.normalized(SURFACE_FLUX_STEP).encode()).hexdigest()})
    result['artifacts']['gpu-meteorology'].extend([
        'target/ci-gate/surface-flux-temporal-gpu.log', 'target/ci-gate/surface-flux-temporal-gpu/*.json'])
    result['steps'].append({'name': 'Audit complete prepared-vector production drivers (#197)',
                           'block': SHARED_ADVECTION_STEP, 'owners': ['gpu-transport-physics'],
                           'sha256': hashlib.sha256(coverage.normalized(SHARED_ADVECTION_STEP).encode()).hexdigest()})
    result['artifacts']['gpu-transport-physics'].append('target/ci-gate/shared-advection/**/*.json')
    result['steps'].append({'name': 'Audit original transport-top action in production drivers (#198)',
                           'block': TRANSPORT_TOP_STEP, 'owners': ['gpu-transport-physics'],
                           'sha256': hashlib.sha256(coverage.normalized(TRANSPORT_TOP_STEP).encode()).hexdigest()})
    result['artifacts']['gpu-transport-physics'].extend(['target/ci-gate/transport-top/**/*.json','target/ci-gate/transport-route.log'])
    result['steps'].append({'name': 'Prove reconstructed precipitation temporal sampling (#119)',
                           'block': PRECIPITATION_TEMPORAL_STEP, 'owners': ['gpu-meteorology'],
                           'sha256': hashlib.sha256(coverage.normalized(PRECIPITATION_TEMPORAL_STEP).encode()).hexdigest()})
    result['artifacts']['gpu-meteorology'].extend([
        'target/ci-gate/precipitation-temporal-unit.log', 'target/ci-gate/precipitation-temporal.log',
        'target/ci-gate/precipitation-temporal/*.json'])
    result['steps'].append({'name': 'Prove pair-shared resident precipitation sampling (#227)',
                           'block': PRECIPITATION_RESIDENT_STEP, 'owners': ['gpu-meteorology'],
                           'sha256': hashlib.sha256(coverage.normalized(PRECIPITATION_RESIDENT_STEP).encode()).hexdigest()})
    result['artifacts']['gpu-meteorology'].extend([
        'target/ci-gate/precipitation-resident-unit.log', 'target/ci-gate/precipitation-resident.log',
        'target/ci-gate/precipitation-resident/*.json'])
    result['steps'].append({'name': 'Prove canonical deposition consumer boundary (#114)',
                           'block': DEPOSITION_METEOROLOGY_STEP, 'owners': ['gpu-transport-physics'],
                           'sha256': hashlib.sha256(coverage.normalized(DEPOSITION_METEOROLOGY_STEP).encode()).hexdigest()})
    result['artifacts']['gpu-transport-physics'].extend([
        'target/ci-gate/deposition-inventory.log', 'target/ci-gate/deposition-meteorology-*.log',
        'target/ci-gate/deposition-meteorology/*-report.json'])
    settling = next(step for step in result['steps']
                    if step['name'] == 'Prove settling against the pinned FLEXPART routines')
    target = settling['block'].replace(settling['name'], 'Prove settling against qualified FLEXPART 11.2 routines (#344)')
    target = target.replace('        env:\n', '        id: settling-11-2\n        env:\n')
    target = target.replace('          FLEXPART_GPU_REQUIRE_SETTLING: "1"\n',
                            '          FLEXPART_GPU_REQUIRE_SETTLING: "1"\n'
                            '          FLEXPART_GPU_SETTLING_REFERENCE: "11.2"\n'
                            '          FLEXPART_GPU_SETTLING_EVIDENCE: target/ci-gate/settling-gpu-11-2.json\n')
    for old, new in (('generate_settling_oracle.py --audit', 'generate_settling_oracle_v2.py --audit'),
                     ('canonical-vectors-v1.json', 'canonical-vectors-v2.json'),
                     ('oracle-v1.json', 'oracle-v2.json'),
                     ('target/settling-gpu-evidence.json', 'target/ci-gate/settling-gpu-11-2.json'),
                     ('target/ci-gate/settling-gpu.log', 'target/ci-gate/settling-gpu-11-2.log')):
        target = target.replace(old, new)
    result['steps'].append({'name': 'Prove settling against qualified FLEXPART 11.2 routines (#344)',
                            'block': target, 'owners': settling['owners'],
                            'sha256': hashlib.sha256(coverage.normalized(target).encode()).hexdigest()})
    for domain in settling['owners']:
        result['artifacts'][domain].extend(['target/ci-gate/settling-gpu-11-2.json',
                                            'target/ci-gate/settling-gpu-11-2.log'])
    # The frozen inline assertions name 11.1; #327 replaced exactly the listed lines.
    changed = ci_contract_cutover.successor_steps('.github/workflows/software-wgpu.yml', result['steps'])
    for step in result['steps']:
        if step['name'] in changed:
            step['sha256'] = hashlib.sha256(coverage.normalized(step['block']).encode()).hexdigest()
    return result


def digest(path):
    """Bind a retained file to its bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stage_id(index, step):
    """Retain the original cache step ids used by existing expressions."""
    match = re.search(r'^        id: (.+)$', step['block'], re.M)
    return match[1] if match else f'original-{index}'


def original_block(block):
    """Remove only the newly attached Actions execution-record id."""
    block = re.sub(r'^        id: original-\d+\n', '', block, flags=re.M)
    # The pinned action defaults to github.job. Materialize the old value after
    # renaming jobs so its actual cache identity remains unchanged.
    block = block.replace('          # Preserve the original automatic job-based #176 cache namespace.\n', '')
    return re.sub(r'^          shared-key: .+\n', '', block, flags=re.M)


def original_cache_namespace():
    """Materialize the pinned action's entire former key-plus-job prefix."""
    block = next(s['block'] for s in contract()['steps'] if s['name'] == 'Restore trusted Cargo compilation cache')
    return re.search(r'^          key: (.+)$', block, re.M)[1]+'-software-wgpu'


def split_jobs(text):
    """Read fixed job blocks without requiring a third-party YAML runtime."""
    parts = re.split(r'^  ([\w-]+):\n', text.split('jobs:\n', 1)[1], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def monolithic_view(text, strict=False):
    """Expose the split workflow to #175's unchanged coverage and log auditor.

    No commands are synthesized: the view uses actual current step blocks and
    upload inputs. The frozen #175 inventory and scientific hashes stay intact.
    """
    import check_ci_test_coverage as coverage

    baseline = contract()
    jobs = split_jobs(text)
    domains = baseline['artifacts']
    require(set(jobs) == {*domains, 'software-wgpu'}, 'trigger/job/env drift: required domains')
    require(text.split('jobs:')[0] == baseline['header'].split('jobs:')[0], 'trigger/job/env drift')
    selected = {}
    for domain in domains:
        header = jobs[domain].split('    steps:')[0]
        require(coverage.environment(header) == baseline['environment'], 'trigger/job/env adapter drift')
        require('    runs-on: ubuntu-22.04\n' in header, 'adapter runner drift')
        require('    needs:' not in header and '    if:' not in header, 'independent domain conditional/dependency')
        selected[domain] = coverage.steps(jobs[domain])
        require('          shared-key: '+original_cache_namespace()+'\n' in selected[domain].get('Restore trusted Cargo compilation cache', ''),
                'original Cargo cache namespace changed')
    aggregate = jobs['software-wgpu']
    require('    name: software-wgpu\n' in aggregate and '    if: always()\n' in aggregate
            and '    needs: [gpu-meteorology, gpu-transport-physics]\n' in aggregate,
            'required aggregate identity/always/needs drift')
    require('run: python3 scripts/software_wgpu_evidence.py aggregate --root target/software-wgpu-download' in aggregate,
            'required aggregate validator absent')
    blocks = []
    for step in baseline['steps']:
        if step['name'] == 'Upload smoke logs':
            continue
        candidates = []
        for domain in step['owners']:
            require(step['name'] in selected[domain], 'protected evidence step missing: '+step['name'])
            candidates.append(original_block(selected[domain][step['name']]))
        require(len(set(candidates)) == 1, 'shared setup/device evidence drift: '+step['name'])
        if strict:
            require(hashlib.sha256(coverage.normalized(candidates[0]).encode()).hexdigest() == step['sha256'],
                    'original command/evidence changed: '+step['name'])
        blocks.append('      - '+candidates[0])
    # Keep #175's upload assertion meaningful by inspecting the new actual inputs.
    paths = set()
    for domain in domains:
        uploads = [b for b in selected[domain].values() if 'uses: actions/upload-artifact@v4' in b]
        require(len(uploads) == 1 and '        if: always()\n' in uploads[0], 'artifact upload must run on failure')
        require(coverage.uploaded_paths(uploads[0]) == {f'target/software-wgpu/{domain}/'}, 'missing retained artifact bundle')
        seal = selected[domain].get('Seal current-run domain evidence', '')
        require('run: python3 scripts/software_wgpu_evidence.py seal' in seal
                and 'DOMAIN_STEPS: ${{ toJSON(steps) }}' in seal and f'DOMAIN: {domain}' in seal,
                'required execution sealing absent')
        paths.update(baseline['artifacts'][domain])
    upload = '      - name: Upload smoke logs\n        if: always()\n        uses: actions/upload-artifact@v4\n        with:\n          path: |\n'
    upload += ''.join('            '+p+'\n' for p in sorted(paths))
    return baseline['header']+'    steps:\n'+''.join(blocks)+upload


def identity(env):
    """Require the candidate head, checked-out source, run and attempt identities."""
    keys = ('GITHUB_SHA', 'GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT', 'FLEXPART_GPU_CANDIDATE_REVISION')
    require(all(env.get(k) for k in keys), 'missing current-run identity')
    require(all(re.fullmatch('[0-9a-f]{40}', env[k]) for k in (keys[0], keys[3])), 'malformed revision')
    return {k: env[k] for k in keys}


def expected_stages(domain):
    """Enumerate all original required steps, including setup and cache integrity."""
    return [stage_id(i, s) for i, s in enumerate(contract()['steps'])
            if domain in s['owners'] and s['name'] != 'Upload smoke logs']


def files_for(root, domain):
    """Require every declared path/glob, with no cross-run or symlink handoff."""
    files = {}
    for pattern in contract()['artifacts'][domain]:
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


def run_resident_audit(root, directory, label):
    """Call the existing scientific validator with a selected report directory."""
    code = ('import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); '
            'from check_resident_advection_evidence import audit; audit(Path(sys.argv[2]))')
    result = subprocess.run([sys.executable, '-c', code, str(ROOT / 'scripts'), str(directory.resolve())],
                            cwd=root, capture_output=True, text=True)
    require(result.returncode == 0, 'resident advection '+label+': '+result.stderr[-2000:])


def revalidate_resident_advection(root):
    """Validate the original and each configuration without changing hashed files."""
    directory = root / 'target/ci-gate/resident-advection-production'
    run_resident_audit(root, directory, 'original')
    with tempfile.TemporaryDirectory(prefix='resident-validation-', dir=directory.parent) as name:
        selected = Path(name)
        for path in directory.glob('*.json'):
            if path.name not in ('report.json', 'interior-deferred-boundary.json'):
                shutil.copyfile(path, selected / path.name)
        for mode in ('production', 'validation', 'compaction'):
            for report in ('report', 'interior-deferred-boundary'):
                shutil.copyfile(directory / f'{mode}-{report}.json', selected / f'{report}.json')
            run_resident_audit(root, selected, mode)


def audit_payload(root, domain):
    """Recompute counts and execute the unchanged scientific Python assertions."""
    import check_ci_test_coverage as coverage

    files = files_for(root, domain)
    validate_json_files(root, files)
    execution = execution_summary(root, files)
    logs = execution['logs']
    # All original inline report assertions are reused, including shader/input,
    # oracle hashes, exact row sets, tolerances and checked-out source identity.
    for step in contract()['steps']:
        if domain not in step['owners']:
            continue
        for check in re.findall(r"          python3 - <<'PY'\n(.*?)          PY\n", step['block'], re.S):
            code = '\n'.join(line[10:] for line in check.splitlines())
            env = dict(os.environ)
            if 'FLEXPART_GPU_CANDIDATE_REVISION: ${{ github.sha }}' in step['block']:
                env['FLEXPART_GPU_CANDIDATE_REVISION'] = env['GITHUB_SHA']
            result = subprocess.run([sys.executable, '-c', code], cwd=root, env=env, capture_output=True, text=True)
            require(result.returncode == 0, step['name']+': '+result.stderr[-2000:])
    if domain == 'gpu-meteorology':
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/interpolation/check_shared_height_query.py'),
                                 str((root / 'target/ci-gate/shared-height-query/report.json').resolve()), '--software'],
                                cwd=root, capture_output=True, text=True)
        require(result.returncode == 0, 'shared-height U/V queries: '+result.stderr[-2000:])
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/interpolation/check_shared_height_gpu.py'),
                                 str((root / 'target/ci-gate/shared-height-gpu/comparison.json').resolve()), '--software'],
                                cwd=root, capture_output=True, text=True)
        require(result.returncode == 0, 'shared-height U/V: '+result.stderr[-2000:])
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/interpolation/check_shared_height_w_gpu.py'),
                                 str((root / 'target/ci-gate/interior-w-gpu/comparison.json').resolve()), '--software'],
                                cwd=root, capture_output=True, text=True)
        require(result.returncode == 0, 'shared-height W: '+result.stderr[-2000:])
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/interpolation/check_shared_height_vector.py'),
                                 str((root / 'target/ci-gate/shared-height-vector/report.json').resolve()), '--software'],
                                cwd=root, capture_output=True, text=True)
        require(result.returncode == 0, 'shared-height complete vector: '+result.stderr[-2000:])
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/interpolation/check_surface_flux_temporal_gpu.py'),
                                 str((root / 'target/ci-gate/surface-flux-temporal-gpu/report.json').resolve()), '--software'],
                                cwd=root, capture_output=True, text=True)
        require(result.returncode == 0, 'surface-flux time sampling: '+result.stderr[-2000:])
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/precipitation/check_genuine_production_replay.py'),
                                 '--temporal', str((root / 'target/ci-gate/precipitation-temporal/software_wgsl.json').resolve()), '--software'],
                                cwd=root, capture_output=True, text=True)
        require(result.returncode == 0, 'precipitation temporal sampling: '+result.stderr[-2000:])
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/precipitation/check_genuine_production_replay.py'),
                                 '--resident', str((root / 'target/ci-gate/precipitation-resident/report-software_wgsl.json').resolve()), '--software'],
                                cwd=root, capture_output=True, text=True)
        require(result.returncode == 0, 'resident precipitation sampling: '+result.stderr[-2000:])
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
        revalidate_resident_advection(root)
        for mode in ('validation-0-compaction-0', 'validation-1-compaction-0', 'validation-0-compaction-1'):
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/transport/shared_advection_evidence.py'),
                                     'device', '--report', str((root / 'target/ci-gate/shared-advection' / mode / 'report.json').resolve()), '--software'],
                                    cwd=root, capture_output=True, text=True)
            require(result.returncode == 0, 'shared production drivers: '+result.stderr[-2000:])
            top = subprocess.run([sys.executable, str(ROOT / 'scripts/transport/check_transport_top.py'),
                                  '--report', str((root / 'target/ci-gate/transport-top' / mode / 'report.json').resolve()), '--software'],
                                 cwd=root, capture_output=True, text=True)
            require(top.returncode == 0, 'transport top drivers: '+top.stderr[-2000:])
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
    require(domain in contract()['artifacts'], 'unknown required domain')
    destination = ROOT / 'target/software-wgpu' / domain
    destination.mkdir(parents=True, exist_ok=False)
    for pattern in contract()['artifacts'][domain]:
        for source in ROOT.glob(pattern):
            if source.is_file() and not source.is_symlink():
                target = destination / source.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
    record = {'schema': SCHEMA, 'domain': domain, 'status': 'failed'}
    try:
        monolithic_view((ROOT / '.github/workflows/software-wgpu.yml').read_text(), strict=True)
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
    domains = contract()['artifacts']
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


ORACLE_CI_PERMISSIONS = '    permissions:\n      contents: read\n      packages: read\n'
ORACLE_CI_LOAD_STEP = """      - name: Load digest-pinned Oracle toolchains
        if: inputs.cache_audit != true
        working-directory: flexpart-gpu
        env:
          GHCR_TOKEN: ${{ secrets.GITHUB_TOKEN }}
        run: |
          set -euo pipefail
          mkdir -p target/ci-gate
          printf '%s' "$GHCR_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
          trap 'docker logout ghcr.io' EXIT
          python3 scripts/oracle_ci_images.py all --checkout ../flexpart > target/ci-gate/oracle-ci-images.json

"""


def audit_independent_workflow(path, text, expected):
    """Allow bounded additions while preserving every frozen pre-existing byte."""
    text = ci_contract_cutover.predecessor(path, text)
    if path == '.github/workflows/validation-gate.yml':
        permissions = '    timeout-minutes: 60\n' + ORACLE_CI_PERMISSIONS + '    env:'
        test = '          python3 scripts/test_oracle_build_cache.py\n          python3 scripts/test_oracle_ci_images.py\n'
        gate = '      - name: Run small deterministic technical gate\n'
        additions = (
            (permissions, '    timeout-minutes: 60\n    env:'),
            (test, '          python3 scripts/test_oracle_build_cache.py\n'),
            (ORACLE_CI_LOAD_STEP + gate, gate),
        )
        for current, frozen in additions:
            require(text.count(current) == 1, 'missing/changed Oracle CI image setup')
            text = text.replace(current, frozen, 1)
        require(text.count(TRANSPORT_TOP_HISTORICAL_TECHNICAL_STEP) == 1, 'missing/changed transport-top technical gate')
        text = text.replace(TRANSPORT_TOP_HISTORICAL_TECHNICAL_STEP, '', 1)
        require(text.count(PRECIPITATION_TEMPORAL_TECHNICAL_STEP) == 1, 'missing/changed precipitation temporal gate')
        text = text.replace(PRECIPITATION_TEMPORAL_TECHNICAL_STEP, '', 1)
        require(text.count(PRECIPITATION_RESIDENT_TECHNICAL_STEP) == 1, 'missing/changed resident precipitation gate')
        text = text.replace(PRECIPITATION_RESIDENT_TECHNICAL_STEP, '', 1)
        require(text.count(RELEASE_ALLOCATION_TECHNICAL_STEP) == 1, 'missing/changed release allocation gate')
        text = text.replace(RELEASE_ALLOCATION_TECHNICAL_STEP, '', 1)
    require(hashlib.sha256(text.encode()).hexdigest() == expected, 'independent workflow changed: '+path)


def prepare_sources(bundle):
    """Expose current source and frozen fixtures to the original validators."""
    for directory in ('src', 'tests', 'fixtures'):
        destination = bundle / directory
        require(not destination.exists(), 'unexpected source in downloaded artifact')
        if os.name == 'nt':
            shutil.copytree(ROOT / directory, destination)
        else:
            destination.symlink_to(ROOT / directory, target_is_directory=True)


def main():
    """Write a machine-readable aggregate result on both success and failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('audit', 'seal', 'aggregate'))
    parser.add_argument('--root', type=Path)
    args = parser.parse_args()
    report = {'state': 'FAIL'}
    try:
        if args.action == 'audit':
            monolithic_view((ROOT / '.github/workflows/software-wgpu.yml').read_text(), strict=True)
            for path, expected in contract()['independent_workflow_sha256'].items():
                audit_independent_workflow(path, (ROOT / path).read_text(), expected)
            report = {'state': 'PASS', 'domains': list(contract()['artifacts'])}
        elif args.action == 'seal':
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
