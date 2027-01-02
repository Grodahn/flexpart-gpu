#!/usr/bin/env python3
"""Negative fixtures for the CI contract, its obligations and fail-closed shell steps."""
from __future__ import annotations

import os
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import check_ci_test_coverage as coverage
import ci_contract

SHELL_STEPS = {
    'Preserve simulation timestep order and output boundaries (#126)',
    'Prove dry-deposition capacity/prefix handoff (#135)',
    'Prove wet-deposition capacity/prefix handoff (#138)',
    'Prove separated Hanna-Langevin capacity/prefix handoff (#139)',
    'Run corpus deterministic subset (Issue #6, point 2)',
    'Run full Rust library test suite',
}


class CoverageTests(unittest.TestCase):
    """Every baseline configuration and protected evidence assertion must survive."""

    def workflows(self):
        return ci_contract.workflow_texts()

    def assert_unreviewed(self, texts, message):
        """The obligations still hold, so only the reviewed bytes can reject the edit."""
        with self.assertRaisesRegex(ValueError, message):
            coverage.audit(texts)

    def test_current_workflows_meet_the_contract(self):
        result = coverage.audit()
        self.assertEqual((result['state'], result['driver_configuration_cells']), ('PASS', 47))

    def test_unreviewed_workflow_edits_fail(self):
        gate = coverage.GATE_WORKFLOW
        for before, after, message in (
                ('  pull_request:\n', '  pull_request_target:\n', 'triggers differ'),
                ('packages: read', 'packages: write', 'job header differs'),
                ('          python3 scripts/check_original_fixtures.py\n', '', 'step differs'),
                ('--expect REBUILT', '', 'step differs'),
                ('      - name: Install Lavapipe (software Vulkan)\n', '      - name: Other\n', 'added, removed or reordered')):
            texts = self.workflows()
            self.assertIn(before, texts[gate])
            texts[gate] = texts[gate].replace(before, after)
            with self.subTest(before=before):
                self.assert_unreviewed(texts, message)
        self.assert_unreviewed({**self.workflows(), '.github/workflows/new.yml': 'on:\njobs:\n'}, 'set of workflows')
        with patch.object(ci_contract, 'gate_sha256', return_value='0' * 64):
            self.assert_unreviewed(self.workflows(), 'ci-gate.sh differs')

    def test_removed_test_command_fails(self):
        for path, command in ((coverage.SOFTWARE_WGPU, 'cargo test --test settling_gpu'),
                              (coverage.GATE_WORKFLOW, 'cargo test --test release_allocation')):
            texts = self.workflows()
            texts[path] = texts[path].replace(command, 'true')
            with self.subTest(command=command):
                self.assert_unreviewed(texts, 'required test command missing')

    def test_skipped_library_module_must_run_elsewhere(self):
        module = 'gpu::meteorology::advection_production_tests'
        contract = coverage.ci_contract.load()
        for path, old, new in (
                (coverage.SOFTWARE_WGPU, f'cargo test --lib {module} --', f'cargo test --lib {module}::test_shared_vector --'),
                (coverage.SOFTWARE_WGPU, f'cargo test --lib {module} --', f'cargo test --lib {module} -- --skip atomicity'),
                (coverage.SOFTWARE_WGPU, f'FLEXPART_GPU_COMPACTION=0 cargo test --lib {module}',
                 f'FLEXPART_GPU_COMPACTION=1 cargo test --lib {module}'),
                (coverage.GATE_WORKFLOW, f'--skip {module}', '--skip gpu::meteorology')):
            texts = self.workflows()
            self.assertIn(old, texts[path])
            texts[path] = texts[path].replace(old, new)
            contract['required_tests'] = {}
            with self.subTest(new=new), self.assertRaisesRegex(ValueError, 'run nowhere'):
                coverage.audit(texts, contract)

    def test_only_the_forward_driver_reads_the_configuration(self):
        # The regular scope omits backward scenarios under validation and compaction for this reason.
        source = coverage.ROOT / 'src'
        readers = {path.relative_to(source).as_posix() for path in source.rglob('*.rs')
                   if not path.name.endswith('_tests.rs') and 'bin' not in path.relative_to(source).parts
                   and re.search(r'is_validation_mode|is_compaction_enabled|var\("FLEXPART_GPU_(?:VALIDATION|COMPACTION)"',
                                 path.read_text(encoding='utf-8'))}
        self.assertEqual(readers, {'simulation/timeloop/options.rs', 'simulation/timeloop/forward.rs',
                                   'simulation/timeloop/cohort_plan.rs'})

    def test_local_commands_name_every_target_that_ci_runs_partly_or_not(self):
        command = coverage.local_commands()[0]
        # CI filters `integration` and `temporal_gpu` and does not run `mass_ledger`.
        for target in ('integration', 'temporal_gpu', 'mass_ledger'):
            self.assertIn(f'--test {target}', command)
        self.assertNotIn('--test settling_gpu', command)
        texts = self.workflows()
        path = coverage.SOFTWARE_WGPU
        texts[path] = texts[path].replace('cargo test --test settling_gpu --', 'cargo test --test settling_gpu one_case --')
        self.assertIn('--test settling_gpu', coverage.local_commands(texts)[0])

    def test_missing_secondary_validation_cell_fails(self):
        texts = self.workflows()
        p = coverage.WORKFLOWS[0]
        texts[p] = texts[p].replace('for validation in 0 1; do', 'for validation in 0; do')
        with self.assertRaisesRegex(ValueError, 'configuration cell'):
            coverage.audit(texts)

    def test_missing_capacity_test_fails(self):
        texts = self.workflows()
        p = coverage.WORKFLOWS[0]
        texts[p] = texts[p].replace('--skip '+coverage.STATIC_ORDER,
                                   '--skip test_forward_timeloop_dry_deposition_multiple_active_and_full_capacity')
        with self.assertRaisesRegex(ValueError, 'configuration cell'):
            coverage.audit(texts)

    def test_removed_scientific_assertion_fails(self):
        texts = self.workflows()
        p = coverage.WORKFLOWS[0]
        texts[p] = texts[p].replace('assert report["status"] == "pass"', 'assert True')
        with self.assertRaisesRegex(ValueError, 'step differs'):
            coverage.audit(texts)

    def test_removed_device_requirement_fails(self):
        texts = self.workflows()
        p = coverage.WORKFLOWS[0]
        texts[p] = texts[p].replace('FLEXPART_GPU_SOFTWARE: "1"', 'FLEXPART_GPU_SOFTWARE: "0"')
        with self.assertRaisesRegex(ValueError, 'software adapter environment'):
            coverage.audit(texts)

    def test_removed_library_audit_fails(self):
        texts = self.workflows()
        p = coverage.WORKFLOWS[1]
        texts[p] = texts[p].replace('python3 scripts/check_ci_test_coverage.py --library-log', 'echo')
        with self.assertRaisesRegex(ValueError, 'required check'):
            coverage.audit(texts)

    def test_driver_cpu_replacement_fails(self):
        texts = self.workflows()
        p = coverage.WORKFLOWS[0]
        texts[p] = texts[p].replace('FLEXPART_GPU_COMPACTION=1 FLEXPART_GPU_VALIDATION=',
                                   'FLEXPART_GPU_PBL_CPU=1 FLEXPART_GPU_COMPACTION=1 FLEXPART_GPU_VALIDATION=')
        with self.assertRaisesRegex(ValueError, 'CPU replacement'):
            coverage.audit(texts)

    def test_removed_baseline_driver_declaration_fails(self):
        current = {target: coverage.driver_tests(target) for target in ('forward_timeloop', 'backward_timeloop')}
        current['forward_timeloop'].remove('test_forward_timeloop_dry_deposition_multiple_active_and_full_capacity')
        with patch.object(coverage, 'driver_tests', side_effect=lambda target: current[target]):
            with self.assertRaisesRegex(ValueError, 'registered driver test removed'):
                coverage.audit()

    def test_inline_adapter_override_fails(self):
        for key, value in [('FLEXPART_GPU_SOFTWARE', '0'), ('WGPU_BACKEND', 'dx12'),
                           ('LIBGL_ALWAYS_SOFTWARE', '0'), ('RUST_TEST_THREADS', '4'),
                           ('FLEXPART_GPU_CANDIDATE_REVISION', 'wrong')]:
            texts = self.workflows()
            p = coverage.WORKFLOWS[0]
            texts[p] = texts[p].replace('FLEXPART_GPU_COMPACTION=1 FLEXPART_GPU_VALIDATION=',
                                       f'{key}={value} FLEXPART_GPU_COMPACTION=1 FLEXPART_GPU_VALIDATION=')
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'adapter environment|provenance environment'):
                coverage.audit(texts)

    def test_concurrent_software_contexts_fail(self):
        for path in coverage.WORKFLOWS:
            for old, new in (('      RUST_TEST_THREADS: "1"\n', ''), ('--test-threads=1', '--test-threads=2')):
                texts = self.workflows()
                self.assertIn(old, texts[path])
                texts[path] = texts[path].replace(old, new)
                with self.subTest(path=path, new=new), self.assertRaisesRegex(ValueError, 'adapter environment|concurrent'):
                    coverage.audit(texts)

    def test_commented_required_audit_fails(self):
        texts = self.workflows()
        p = coverage.WORKFLOWS[1]
        texts[p] = texts[p].replace('          python3 scripts/check_ci_test_coverage.py --library-log',
                                   '          # python3 scripts/check_ci_test_coverage.py --library-log')
        with self.assertRaisesRegex(ValueError, 'required check'):
            coverage.audit(texts)

    def test_log_path_in_command_does_not_replace_upload(self):
        texts = self.workflows()
        p = coverage.WORKFLOWS[0]
        texts[p] = texts[p].replace('          path: target/software-wgpu/gpu-transport-physics/\n',
                                   '          path: target/ci-gate/unrelated.log\n')
        with self.assertRaisesRegex(ValueError, 'missing retained artifact'):
            coverage.audit(texts)

    def test_artifact_upload_must_run_on_failure(self):
        texts = self.workflows()
        p = coverage.WORKFLOWS[0]
        texts[p] = texts[p].replace('        if: always()', '        if: success()')
        with self.assertRaisesRegex(ValueError, 'upload must run on failure'):
            coverage.audit(texts)

    def library_fixture(self):
        baseline = ci_contract.load()
        names = sorted({name for subset in baseline['library_tests'].values() for name in subset})
        return '\n'.join([*(f'test {name} ... ok' for name in names),
                          f'test result: ok. {len(names)} passed; 0 failed; 0 ignored'])

    def test_partial_library_subset_fails(self):
        output = self.library_fixture()
        name = ci_contract.load()['library_tests'][coverage.LIB_FILTERS[0]][0]
        with self.assertRaisesRegex(ValueError, 'library subset incomplete'):
            coverage.check_library_log(output.replace(f'test {name} ... ok', ''))

    def fixture(self, compaction='0', backward=False):
        names = coverage.driver_tests('forward_timeloop')
        if compaction == '1':
            names.remove(coverage.STATIC_ORDER)
        if backward:
            names |= coverage.driver_tests('backward_timeloop')
        parts = [f'test {n} ... ok' for n in sorted(names)]
        parts += [f'test result: ok. {len(names)} passed; 0 failed; 0 ignored']
        parts += list(coverage.DRIVER_MARKERS)
        if backward:
            parts += ['TIMELOOP-BACKWARD-175']
        parts += [f'{m}: capacity=8 active={a} compaction={compaction}'
                  for m in ('DRY-FORWARD-135', 'WET-FORWARD-138') for a in (1, 3, 8)]
        return '\n'.join(parts)

    def test_all_four_driver_log_cells(self):
        for compaction in ('0', '1'):
            for validation in ('0', '1'):
                with self.subTest(compaction=compaction, validation=validation):
                    coverage.check_driver_log(self.fixture(compaction), compaction, validation)
        coverage.check_driver_log(self.fixture(backward=True), '0', '0', True)

    def test_missing_marker_adapter_capacity_and_skips_fail(self):
        fixture = self.fixture(backward=True)
        missing = [*coverage.DRIVER_MARKERS, 'TIMELOOP-BACKWARD-175',
                   'WET-FORWARD-138: capacity=8 active=3 compaction=0']
        for marker in missing:
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                coverage.check_driver_log(fixture.replace(marker, ''), '0', '0', True)
        for suffix in ('NoAdapter', 'skipped', 'FAILED', 'test result: ok. 0 passed; 0 failed; 0 ignored',
                       'test result: ok. 1 passed; 0 failed; 1 ignored'):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                coverage.check_driver_log(fixture+'\n'+suffix, '0', '0', True)

    def test_library_subset_and_zero_test_fail_closed(self):
        output = self.library_fixture()
        coverage.check_library_log(output)
        for prefix in coverage.LIB_FILTERS:
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                coverage.check_library_log(output.replace(prefix, 'other'))
        with self.assertRaises(ValueError):
            coverage.check_library_log('test result: ok. 0 passed; 0 failed; 0 ignored')

    def test_module_parts_must_cover_the_module(self):
        text = self.workflows()[coverage.SOFTWARE_WGPU]
        self.assertEqual(coverage.audit_module_parts(text), 1)
        module = 'gpu::meteorology::advection_production_tests::'
        for old, new in ((f' --skip {module}pbl_surface_tests::', ''),
                         (f'{module}deterministic_forward_tests:: {module}pbl_surface_tests:: >',
                          f'{module}deterministic_forward_tests:: >'),
                         (f'--skip {module}pbl_surface_tests::', f'--skip {module}mass_ledger_scale_tests::')):
            with self.subTest(old=old, new=new), self.assertRaisesRegex(ValueError, 'do not cover the module'):
                self.assertIn(old, text)
                coverage.audit_module_parts(text.replace(old, new))

    def test_second_filter_before_the_separator_fails(self):
        text = self.workflows()[coverage.SOFTWARE_WGPU]
        module = 'gpu::meteorology::advection_production_tests::'
        part = f'{module}transport_top_tests:: -- --nocapture'
        self.assertIn(part, text)
        changed = text.replace(part, f'{module}transport_top_tests:: {module}cohort_run_tests:: -- --nocapture')
        with self.assertRaisesRegex(ValueError, 'Cargo takes one filter'):
            coverage.audit_module_parts(changed)

    def test_parts_must_run_every_test_once(self):
        listing = 'm::a::x: test\nm::b::y: test\nm::b::z: test\n\n3 tests, 0 benchmarks\n'

        def log(*names, state='ok'):
            return ''.join(f'test {name} ... evidence\nok\n' for name in names) + (
                f'\ntest result: {state}. {len(names)} passed; 0 failed; 0 ignored; 0 measured\n')

        self.assertEqual(coverage.check_test_parts(listing, [log('m::a::x'), log('m::b::y', 'm::b::z')])['tests'], 3)
        for logs in ([log('m::a::x'), log('m::b::y')],
                     [log('m::a::x', 'm::b::y'), log('m::b::y', 'm::b::z')],
                     [log('m::a::x'), log('m::b::y', 'm::b::z', state='FAILED')],
                     [log('m::a::x'), log('m::b::y', 'm::b::z').split('\ntest result')[0]],
                     [log('m::a::x', 'm::b::y', 'm::b::z')]):
            with self.subTest(logs=logs), self.assertRaises(ValueError):
                coverage.check_test_parts(listing, logs)

    def test_workflow_shell_preserves_exit_and_rejects_missing_evidence(self):
        # Exercise actual changed step bodies, with Cargo failures before any
        # compiler/device work. This is a shell fixture, not another test runner.
        bash = 'C:/Program Files/Git/bin/bash.exe' if os.name == 'nt' else shutil.which('bash')
        self.assertTrue(bash and Path(bash).exists(), 'Bash required for workflow shell negative fixtures')
        blocks = {title: block for path in coverage.WORKFLOWS
                  for job in ci_contract.split_jobs(self.workflows()[path]).values()
                  for title, block in ci_contract.step_blocks(job)}
        for name in SHELL_STEPS:
            body = blocks[name].split('        run: |\n', 1)[1]
            body = '\n'.join(line[10:] for line in body.splitlines())
            body = body.replace('python3 scripts/check_ci_test_coverage.py',
                '"'+sys.executable.replace('\\', '/')+'" "'+str(coverage.ROOT / 'scripts/check_ci_test_coverage.py').replace('\\', '/')+'"')
            for status in (37, 127, 0):
                with self.subTest(step=name, status=status), tempfile.TemporaryDirectory() as directory:
                    work = Path(directory)
                    (work/'target/ci-gate').mkdir(parents=True)
                    # Exported Bash function avoids executable-extension/PATH differences.
                    stub = f'cargo() {{ echo "test result: ok. 0 passed; 0 failed; 0 ignored"; return {status}; }}\n'
                    result = subprocess.run([bash, '-c', stub+body], cwd=work, capture_output=True, text=True)
                    if status:
                        self.assertEqual(result.returncode, status, result.stderr)
                    else:
                        self.assertNotEqual(result.returncode, 0, 'zero tests/missing evidence passed')


if __name__ == '__main__':
    unittest.main()
