#!/usr/bin/env python3
"""Fail-closed checks of the #188/#190 auditors' release-bound #186 oracle (#377).

Needs neither a device nor a FLEXPART checkout.
"""
import copy
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from check_shared_height_w_gpu import HISTORICAL_ORACLE, TARGET_ORACLE
import check_shared_height_vector
import interior_w_reference as reference
import met_b_reference

ROOT = met_b_reference.ROOT
DESCRIPTION = 'genuine #186 four-control SHARED'
RELEASES = {'11.1': HISTORICAL_ORACLE, '11.2': TARGET_ORACLE}


def selection(release, override=None):
    """Environment of one explicit selection, with or without an oracle override."""
    values = {met_b_reference.ENVIRONMENT: release}
    if override is not None:
        values[reference.OVERRIDE] = str(override)
    context = patch.dict(os.environ, values)
    context.start()
    if override is None:
        os.environ.pop(reference.OVERRIDE, None)
    return context


def identity(release):
    """The evidence identity the Rust device tests record for one release."""
    report = json.loads((ROOT / RELEASES[release]).read_text(encoding='utf-8'))
    provenance = report['provenance']
    return provenance, {
        'implementation_id': f'FLEXPART-{release} {DESCRIPTION}',
        'revision': provenance['pinned_commit'],
        'executable_sha256': met_b_reference.executable_sha256(report, 'build/w-production-oracle', release),
        'output_sha256': provenance['artifacts_sha256']['output.txt'],
    }


class InteriorWReferenceTests(unittest.TestCase):
    def select(self, release, override=None):
        self.addCleanup(selection(release, override).stop)

    def copied(self, release):
        """Copy a frozen family; callers prove that the unmodified copy passes."""
        base = ROOT / 'target'
        base.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(temporary.cleanup)
        source = (ROOT / RELEASES[release]).parent
        return Path(shutil.copytree(source, Path(temporary.name) / source.name))

    def oracle(self):
        return reference.verified_oracle(HISTORICAL_ORACLE, TARGET_ORACLE)

    def test_both_auditors_bind_the_same_fixtures(self):
        self.assertEqual((check_shared_height_vector.HISTORICAL_ORACLE, check_shared_height_vector.TARGET_ORACLE),
                         (HISTORICAL_ORACLE, TARGET_ORACLE))

    def test_each_selection_returns_its_own_release(self):
        for release in RELEASES:
            self.select(release)
            self.assertEqual(self.oracle()['provenance']['pinned_commit'],
                             met_b_reference.pinned_commit(release))

    def test_unset_selection_binds_the_active_release(self):
        self.select('11.1')
        del os.environ[met_b_reference.ENVIRONMENT]
        self.assertEqual(self.oracle()['provenance']['pinned_commit'], met_b_reference.pinned_commit('11.2'))

    def test_every_single_foreign_release_identity_is_rejected(self):
        for release, other in (('11.1', '11.2'), ('11.2', '11.1')):
            self.select(release)
            oracle = self.oracle()
            provenance, evidence = identity(release)
            foreign_provenance, foreign = identity(other)
            reference.require_release_identity(provenance, evidence, oracle, DESCRIPTION)
            with self.subTest(release=release, mixed='provenance'), self.assertRaisesRegex(ValueError, 'provenance'):
                reference.require_release_identity(foreign_provenance, evidence, oracle, DESCRIPTION)
            # The raw output is byte-identical in both releases, so its hash cannot tell them apart.
            self.assertEqual(evidence['output_sha256'], foreign['output_sha256'])
            for key in ('implementation_id', 'revision', 'executable_sha256'):
                with self.subTest(release=release, mixed=key), self.assertRaisesRegex(ValueError, 'release identity'):
                    reference.require_release_identity(provenance, {**evidence, key: foreign[key]}, oracle, DESCRIPTION)

    def test_fixture_paths_of_the_other_release_are_rejected(self):
        for release in RELEASES:
            self.select(release)
            with self.subTest(release=release), self.assertRaises((ValueError, KeyError, OSError)):
                reference.verified_oracle(TARGET_ORACLE, HISTORICAL_ORACLE)

    def test_override_of_the_other_release_is_rejected(self):
        for release, other in (('11.1', '11.2'), ('11.2', '11.1')):
            self.select(release, ROOT / RELEASES[other])
            with self.subTest(release=release), self.assertRaises((ValueError, KeyError, OSError)):
                self.oracle()

    def test_target_override_must_pass_the_family_check(self):
        directory = self.copied('11.2')
        self.select('11.2', directory / 'report.json')
        self.oracle()
        (directory / 'run_manifest.json').unlink()
        with self.assertRaises(OSError):
            self.oracle()

    def test_corrupted_target_evidence_is_rejected(self):
        def manifest_executable(directory):
            path = directory / 'run_manifest.json'
            manifest = json.loads(path.read_text(encoding='utf-8'))
            manifest['oracle']['executable_sha256'] = '0' * 64
            path.write_text(json.dumps(manifest), encoding='utf-8')

        def report_pin(directory):
            path = directory / 'report.json'
            report = json.loads(path.read_text(encoding='utf-8'))
            report['provenance'] = copy.deepcopy(identity('11.1')[0])
            path.write_text(json.dumps(report), encoding='utf-8')

        def raw_output(directory):
            path = directory / 'output.txt'
            path.write_bytes(path.read_bytes().replace(b'E+000', b'E+001', 1))

        def fresh_build(directory):
            path = directory / 'fresh-build-2/output.txt'
            path.write_bytes(path.read_bytes() + b'\n')

        for corrupt in (manifest_executable, report_pin, raw_output, fresh_build):
            directory = self.copied('11.2')
            self.select('11.2')
            reference.verified_oracle(HISTORICAL_ORACLE, directory / 'report.json')
            corrupt(directory)
            with self.subTest(corrupt=corrupt.__name__), self.assertRaises((ValueError, KeyError)):
                reference.verified_oracle(HISTORICAL_ORACLE, directory / 'report.json')


if __name__ == '__main__':
    unittest.main()
