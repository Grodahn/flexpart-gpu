#!/usr/bin/env python3
"""Negative controls for the reference inventory, the findings and the qualification."""
import copy
import json
from pathlib import Path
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
        family = next(entry for entry in self.inventory['families'] if entry['id'] == 'MET-RRINT-212')
        family['open'] = []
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

    def test_qualification_of_another_reference_fails(self):
        for change, message in ((lambda q: q['environment'].update(id='other'), 'another reference'),
                                (lambda q: q['environment']['flexpart'].update(version='11.1'), 'another reference'),
                                (lambda q: q['receipts']['build_358'].update(sha256='0' * 64), 'changed receipt'),
                                (lambda q: q['input_classes']['accepted'][0].update(receipt='none'), 'without receipt'),
                                (lambda q: q['input_classes']['rejected'][0].update(owner_issue=None), 'without owner')):
            document = copy.deepcopy(self.qualification)
            change(document)
            with self.subTest(message=message):
                self.rejects(message, inventory.audit_qualification, document, self.index)


if __name__ == '__main__':
    unittest.main()
