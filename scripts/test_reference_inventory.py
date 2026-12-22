#!/usr/bin/env python3
"""Negative controls for the reference inventory, the findings and the qualification."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import reference_inventory as inventory


class ReferenceInventoryTest(unittest.TestCase):
    """Each control changes one entry of the committed documents."""

    @classmethod
    def setUpClass(cls):
        cls.index = inventory.tracked_index()
        cls.documents = [json.loads(path.read_bytes()) for path in
                         (inventory.INVENTORY, inventory.FINDINGS, inventory.QUALIFICATION)]
        # A private copy of the qualification evidence, so that a control can change its bytes.
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.evidence = Path(directory.name)
        for path in cls.index:
            if path in inventory.RECEIPTS.values() or path.startswith(('reference/', 'docker/')):
                (cls.evidence / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(inventory.ROOT / path, cls.evidence / path)

    def setUp(self):
        self.inventory, self.findings, self.qualification = copy.deepcopy(self.documents)

    def rejects(self, message, check, *arguments):
        with self.assertRaisesRegex(ValueError, message):
            check(*arguments)

    def test_committed_documents_pass(self):
        inventory.audit_inventory(self.inventory, self.index)
        inventory.audit_retired_names(self.inventory, self.index)
        inventory.audit_findings(self.findings, self.inventory, self.index)
        inventory.audit_qualification(self.qualification, self.index)
        inventory.audit_qualification(self.qualification, self.index, self.evidence)

    def test_unclassified_changed_missing_or_shared_file_fails(self):
        path = next(name for name in self.index if name.startswith('fixtures/settling/'))
        blob = self.index[path]
        for message, index in (('without a family', {**self.index, 'fixtures/new/file.json': blob}),
                               ('files changed', {**self.index, path: '0' * 40}),
                               ('files changed', {key: value for key, value in self.index.items()
                                                  if key != 'fixtures/settling/oracle-output-v2.txt'})):
            with self.subTest(message=message), self.assertRaises(ValueError):
                inventory.audit_inventory(self.inventory, index)
        self.inventory['families'][0]['paths'].append(path)
        self.rejects('claimed twice', inventory.audit_inventory, self.inventory, self.index)

    def test_incomplete_or_ownerless_family_fails(self):
        family = {'id': 'WITHOUT-FILES', 'title': 'x', 'kind': 'source_decision', 'basis': 'no 11.2 original',
                  'paths': [], 'sha256': inventory.family_sha256([], self.index), 'comparison': 'None', 'open': []}
        self.inventory['families'].append(family)
        self.rejects('needs an open owner', inventory.audit_inventory, self.inventory, self.index)
        family['open'] = [{'owner': None, 'reason': 'x'}]
        self.rejects('without owner', inventory.audit_inventory, self.inventory, self.index)

    def test_new_name_of_the_retired_reference_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'scripts').mkdir()
            (root / 'scripts/new.py').write_text("PIN = 'c70586c2b7f5258850705325881c61f557ea9bd8'\n")
            self.rejects('names of the retired reference', inventory.audit_retired_names,
                         {'retired_reference_names': {}}, {'scripts/new.py': 'blob'}, root)

    def test_dropped_or_relabelled_finding_fails(self):
        arguments = (self.findings, self.inventory, self.index)
        finding = self.findings['findings'][0]
        removed = finding['checks'].pop()
        self.rejects('finding counts differ', inventory.audit_findings, *arguments)
        finding['checks'].append(removed)
        finding['verdict'] = 'PASS'
        self.rejects('without verdict', inventory.audit_findings, *arguments)
        finding['verdict'] = 'FAIL'
        for key, value, message in (('owner', 1, 'registered owner'), ('basis', '', 'without verdict or basis')):
            before, finding[key] = finding[key], value
            self.rejects(message, inventory.audit_findings, *arguments)
            finding[key] = before
        finding['checks'].append(dict(removed))
        self.rejects('duplicate finding', inventory.audit_findings, *arguments)
        finding['checks'][-1] = {**removed, 'consumer': 'scripts/absent.py'}
        self.rejects('missing consumer', inventory.audit_findings, *arguments)

    def test_open_family_without_finding_fails(self):
        self.inventory['families'][0]['open'] = [{'owner': 999999, 'reason': 'x'}]
        self.rejects('no finding', inventory.audit_findings, self.findings, self.inventory, self.index)

    def rejects_record(self, message, change, label=None):
        """Apply one change to the committed qualification record."""
        document = copy.deepcopy(self.qualification)
        change(document)
        with self.subTest(label or message):
            self.rejects(message, inventory.audit_qualification, document, self.index)

    def rejects_evidence(self, message, role, change):
        """Change one receipt and renew its recorded hash, as a consistent forgery would."""
        document = copy.deepcopy(self.qualification)
        path = self.evidence / inventory.RECEIPTS[role]
        committed = path.read_bytes()
        receipt = json.loads(committed)
        change(receipt)
        with self.subTest(message, role=role):
            try:
                path.write_text(json.dumps(receipt), encoding='utf-8', newline='\n')
                # The reference resolution precedes the receipts and already rejects a changed pin.
                self.rejects(f'changed receipt: {role}|{message}', inventory.audit_qualification,
                             document, self.index, self.evidence)
                document['receipts'][role]['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
                self.rejects(message, inventory.audit_qualification, document, self.index, self.evidence)
            finally:
                path.write_bytes(committed)

    def test_incomplete_unknown_or_substituted_receipt_fails(self):
        self.assertEqual(len(inventory.RECEIPTS), 9)
        for role in inventory.RECEIPTS:
            other = next(entry for name, entry in self.qualification['receipts'].items() if name != role)
            self.rejects_record('missing or unknown receipt', lambda q: q['receipts'].pop(role), f'omitted {role}')
            self.rejects_record(f'substituted receipt: {role}', lambda q: q['receipts'].update({role: dict(other)}))
            self.rejects_record(f'changed receipt: {role}', lambda q: q['receipts'][role].update(sha256='0' * 64))
            index = {path: blob for path, blob in self.index.items() if path != inventory.RECEIPTS[role]}
            with self.subTest('untracked', role=role):
                self.rejects(f'missing receipt: {role}', inventory.audit_qualification, self.qualification, index)
        self.rejects_record('missing or unknown receipt',
                            lambda q: q['receipts'].update(extra=dict(q['receipts']['build_358'])), 'unknown role')

    def test_changed_decision_or_identity_fails(self):
        self.rejects_record('decision differs', lambda q: q.update(decision='QUALIFIED'))
        self.rejects_record('decision differs', lambda q: q.update(restrictions=[]), 'no restrictions')
        for keys in (('id',), ('flexpart', 'version'), ('flexpart', 'commit'), ('flex_extract', 'version'),
                     ('flex_extract', 'commit'), ('execution_profile',),
                     ('images', 'fortran', 'reference'), ('images', 'fortran', 'config_id'),
                     ('images', 'flex_extract', 'reference'), ('images', 'flex_extract', 'config_id'),
                     ('pristine_executable_sha256',), ('seed_instrument_executable_sha256',)):
            def change(document):
                target = document['environment']
                for key in keys[:-1]:
                    target = target[key]
                target[keys[-1]] = 'other'
            self.rejects_record('another reference', change, '.'.join(keys))

    def test_forged_receipt_with_renewed_hash_fails(self):
        other = '0' * 64
        for message, role, change in (
                ('not derived from the selected pin', 'reference_pin', lambda r: r.update(role='other')),
                ('disagree on the environment manifest', 'environment_manifest', lambda r: r.update(role='other')),
                ('disagree on the fortran image', 'image_lock', lambda r: r['images']['fortran'].update(
                    reference=r['images']['fortran']['reference'][:-64] + other)),
                ('disagree on the flex_extract image', 'image_lock', lambda r: r['images']['flex_extract'].update(
                    reference=r['images']['flex_extract']['reference'][:-64] + other)),
                ('another reference', 'image_lock', lambda r: r['images']['fortran'].update(
                    config_id='sha256:' + other)),
                ('disagree on the source commit', 'build_358', lambda r: r['identity'].update(oracle_commit=other)),
                ('disagree on the pristine build', 'build_358', lambda r: r.update(oracle_executable_sha256=other)),
                ('disagree on the pristine executable', 'seed_admission_413',
                 lambda r: r.update(pristine_executable_sha256=other)),
                ('disagree on the instrument executable', 'seed_admission_413',
                 lambda r: r.update(instrument_executable_sha256=other)),
                ('disagree on the seed admission', 'seed_admission_413', lambda r: r.update(qualification_issue=1)),
                ('disagree on the environment', 'seed_runs_413', lambda r: r.update(environment='other')),
                ('disagree on the reference pin', 'impact_probes',
                 lambda r: r.update(reference_manifest_sha256=other))):
            self.rejects_evidence(message, role, change)

    def test_input_class_without_matching_evidence_fails(self):
        def undecided_admitted(matrix):
            matrix['classes_not_decided_here']['non-flex-extract-grib2']['admission_11_2'] = 'ACCEPT'

        def withdrawn(matrix):
            next(row for row in matrix['combinations'] if row['producer_class'] == 'fe712-grib1'
                 and row['reader'] == 'resolute-eccodes-2.34.1')['admission_11_2'] = 'REJECT'

        def failed_route(routes):
            next(route for route in routes['routes'] if route['id'] == inventory.EA_ROUTE)['status'] = 'BLOCKED'

        for message, role, change in (
                ('accepted input classes differ', 'grib2_matrix_357', withdrawn),
                ('undecided input class is admitted', 'grib2_matrix_357', undecided_admitted),
                ('EA producer route', 'routes_359', failed_route),
                ('EA reader evidence', 'impact_probes', lambda r: r['ea_reader']['analyses'].popitem()),
                ('EA reader evidence', 'impact_probes',
                 lambda r: r['ea_reader']['analyses']['EA18120100'].update(fields=22)),
                ('RRINT 1 block', 'impact_probes', lambda r: r['ea_reader'].update(rrint1='STORED'))):
            self.rejects_evidence(message, role, change)

    def test_changed_input_admission_fails(self):
        fictitious = {'id': 'fe712-grib2-eccodes-2.45.0', 'producer_eccodes': '2.45.0', 'reader_eccodes': '2.34.1',
                      'receipt': 'grib2_matrix_357', 'limit': 'x'}
        differ = 'accepted input classes differ'
        self.rejects_record(differ, lambda q: q['input_classes']['accepted'].append(fictitious), 'fictitious class')
        for number, entry in enumerate(self.qualification['input_classes']['accepted']):
            name = entry['id']
            self.rejects_record(differ, lambda q: q['input_classes']['accepted'].pop(number), f'removed {name}')
            self.rejects_record(differ, lambda q: q['input_classes']['accepted'].append(dict(entry)),
                                f'duplicated {name}')
            for key, value in (('id', 'other'), ('producer_eccodes', '2.45.0'), ('reader_eccodes', '2.24.2'),
                               ('receipt', 'routes_359'), ('receipt', 'none')):
                self.rejects_record(differ, lambda q: q['input_classes']['accepted'][number].update({key: value}),
                                    f'{name} {key} {value}')
            self.rejects_record('limit of an accepted', lambda q: q['input_classes']['accepted'][number].update(
                limit='All fields.'), f'widened {name}')
            self.rejects_record('unknown or missing fields', lambda q: q['input_classes']['accepted'][number].update(
                also='RRINT 1'), f'extended {name}')
        self.rejects_record('admission rule', lambda q: q['input_classes'].update(rule='Any identity.'))
        self.rejects_record('admission rule', lambda q: q['input_classes'].update(provisional=[]), 'third list')

    def test_changed_input_rejection_fails(self):
        differ = 'rejected input classes differ'
        for number, entry in enumerate(self.qualification['input_classes']['rejected']):
            name = entry['id']
            self.rejects_record(differ, lambda q: q['input_classes']['rejected'].pop(number), f'removed {name}')
            self.rejects_record(differ, lambda q: q['input_classes']['rejected'].append(dict(entry)),
                                f'duplicated {name}')
            for key, value in (('id', 'other'), ('status', 'ACCEPTED'), ('owner_issue', None), ('owner_issue', 361)):
                self.rejects_record(differ, lambda q: q['input_classes']['rejected'][number].update({key: value}),
                                    f'{name} {key} {value}')
            self.rejects_record('unknown or missing fields',
                                lambda q: q['input_classes']['rejected'][number].update(reason=''), f'{name} reason')


if __name__ == '__main__':
    unittest.main()
