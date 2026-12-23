"""Negative controls of the #364 decision record and its routing."""
import copy
import unittest

from check_corpus_restart_admission_11_2 import (CASE_INPUTS, DECISION, ROOT, audit_decision, audit_routing,
                                                 first_window, load)

FAMILY = 'CORPUS-RESTART-010'
REGISTERS = ('docs/corpus-reference-11.2-v1.json', 'docs/reference-inventory.json', 'docs/open-findings.json')


class RestartAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.decision = copy.deepcopy(load(ROOT, DECISION))
        self.handoff, self.inventory, self.findings = (load(ROOT, name) for name in REGISTERS)
        self.row = next(row for row in self.handoff['families'] if row['id'] == FAMILY)
        self.entry = next(row for row in self.inventory['families'] if row['id'] == FAMILY)
        self.finding = next(row for row in self.findings['findings'] if row.get('decision') == DECISION)

    def rejected(self, message):
        with self.assertRaisesRegex(ValueError, message):
            audit_decision(self.decision)

    def misrouted(self, message):
        with self.assertRaisesRegex(ValueError, message):
            audit_routing(self.decision, self.handoff, self.inventory, self.findings)

    def test_retained_decision_and_routing(self):
        audit_decision(self.decision)
        audit_routing(self.decision, self.handoff, self.inventory, self.findings)

    def test_other_outcome_rejected(self):
        self.decision['outcome'] = 'ADMIT_ORIGINAL_ONLY'
        self.rejected('outcome')

    def test_other_reference_rejected(self):
        self.decision['reference']['pinned_commit'] = '0' * 40
        self.rejected('another reference')

    def test_changed_or_missing_input_rejected(self):
        self.decision['physical_input_sha256'][f'{CASE_INPUTS}/COMMAND'] = '0' * 64
        self.rejected('inputs differ')
        del self.decision['physical_input_sha256'][f'{CASE_INPUTS}/COMMAND']
        self.rejected('inputs differ')

    def test_finding_without_anchor_rejected(self):
        self.decision['findings']['icbt_not_stored']['anchors'] = []
        self.rejected('without a source anchor')

    def test_waiting_consumer_rejected(self):
        self.decision['consumers'][0]['needs_reference_run'] = True
        self.rejected('waiting consumer')

    def test_wrong_window_weight_rejected(self):
        self.decision['first_window_weights']['rows'][0]['divisor'] = 6.0
        self.rejected('first-window weights')

    def test_no_restart_time_avoids_the_window_bias(self):
        command = (ROOT / CASE_INPUTS / 'COMMAND').read_text(encoding='utf-8')
        for restart_s in range(300, 3600, 300):
            weight, divisor = first_window(command, restart_s)
            self.assertGreater(weight, divisor, restart_s)

    def test_short_averaging_window_is_centred_on_the_output_step(self):
        command = 'LOUTSTEP=3600\nLOUTAVER=1800\nLOUTSAMPLE=300\nLSYNCTIME=300\n'
        self.assertEqual(first_window(command, 900), (6.5, 6.0))
        with self.assertRaisesRegex(ValueError, 'outside an averaging window'):
            first_window(command, 300)

    def test_closed_owner_rejected(self):
        self.decision['owner_issue'] = 364
        self.misrouted('cannot own')

    def test_upgraded_handoff_rejected(self):
        self.row['status'] = 'GENERATED'
        self.misrouted('handoff differs')

    def test_other_inventory_owner_rejected(self):
        self.entry['open'][0]['owner'] = 364
        self.misrouted('inventory differs')

    def test_passing_or_missing_finding_rejected(self):
        self.finding['verdict'] = 'PASS'
        self.misrouted('another owner or verdict')
        self.finding['verdict'] = 'BLOCKED'
        del self.finding['disposition']
        self.misrouted('lack the disposition')


if __name__ == '__main__':
    unittest.main()
