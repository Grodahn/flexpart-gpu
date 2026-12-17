#!/usr/bin/env python3
"""Reject incomplete, invented or inconsistent #203 contract matrices."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import check_settling_stop_contract as contract


class SettlingStopContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matrix = json.loads(contract.MATRIX.read_text(encoding='utf-8'))

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='settling-stop-contract-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'matrix.json'

    def write(self, matrix):
        self.path.write_text(json.dumps(matrix), encoding='utf-8')
        return self.path

    def mutate(self, callback):
        matrix = copy.deepcopy(self.matrix)
        callback(matrix)
        with self.assertRaises((ValueError, KeyError, TypeError)):
            contract.check(self.write(matrix))

    def case(self, matrix, case_id):
        return next(case for case in matrix['cases'] if case['id'] == case_id)

    def test_frozen_matrix_is_consistent_without_claiming_sources(self):
        result = contract.check(self.write(self.matrix))
        self.assertEqual(result['state'], 'PASS_SOURCE_ANCHORS_NOT_CHECKED')
        self.assertEqual(result['required_cases'], 19)
        self.assertIn('NO_SETTLING_OR_TRANSPORT_PARITY', result['scientific_verdict'])

    def test_missing_required_case(self):
        self.mutate(lambda m: m['cases'].remove(self.case(m, 'C18')))

    def test_duplicate_case(self):
        self.mutate(lambda m: m['cases'].append(copy.deepcopy(self.case(m, 'C03'))))

    def test_parity_claim(self):
        self.mutate(lambda m: m['claims'].update(numerical_settling_parity=True))

    def test_invented_oracle_value(self):
        self.mutate(lambda m: self.case(m, 'C04')['evidence']['oracle_rows'][0]['expect'].update(returned_z_m=9526.0))

    def test_wrong_row_count(self):
        self.mutate(lambda m: self.case(m, 'C04')['evidence']['oracle_rows'][0]['expect'].update(count=3))

    def test_wrong_stop_classification(self):
        self.mutate(lambda m: self.case(m, 'C04')['evidence']['oracle_rows'][0]['expect'].update(nstop=False))

    def test_wrong_representability(self):
        self.mutate(lambda m: self.case(m, 'C25')['evidence']['oracle_rows'][0]['expect'].update(f32_representable=True))

    def test_forward_stop(self):
        self.mutate(lambda m: self.case(m, 'C01')['nstop'].update(final=True))

    def test_stop_without_downstream_exclusion(self):
        self.mutate(lambda m: self.case(m, 'C13').update(downstream='eligible'))

    def test_fatal_step_publishing_stop(self):
        self.mutate(lambda m: self.case(m, 'C18')['nstop'].update(final=True))

    def test_oracle_blocked_without_gap(self):
        self.mutate(lambda m: self.case(m, 'C07').update(status='oracle_blocked'))

    def test_unresolved_flagged_selector(self):
        self.mutate(lambda m: self.case(m, 'C07')['evidence']['oracle_rows'][0]['where'].update(scenario=99))

    def test_resolved_selector_must_prove_the_named_encounter(self):
        for case_id, scenario in (('C03', [1, 2, 3, 4, 5, 6]), ('C05', 3),
                                  ('C06', [2, 4]), ('C07', 6), ('C08', 6), ('C09', 4)):
            with self.subTest(case_id=case_id):
                self.mutate(lambda m: self.case(m, case_id)['evidence']['oracle_rows'][0]['where'].update(scenario=scenario))

    def test_required_flagged_case_cannot_drop_its_original_rows(self):
        self.mutate(lambda m: self.case(m, 'C08')['evidence'].update(oracle_rows=[]))

    def test_flagged_selector_must_match_the_case_direction(self):
        def mutate(matrix):
            reference = self.case(matrix, 'C07')['evidence']['oracle_rows'][0]
            reference['where']['direction'] = 1
            reference['expect']['nstop'] = False
        self.mutate(mutate)

    def test_mixed_case_requires_stopped_and_continuing_rows(self):
        def mutate(matrix):
            reference = self.case(matrix, 'C11')['evidence']['oracle_rows'][0]
            reference['where']['scenario'] = 6
            reference['expect']['count'] = 4
        self.mutate(mutate)

    def test_invented_flagged_selector(self):
        self.mutate(lambda m: self.case(m, 'C07')['evidence']['oracle_rows'][0].update(table='INVENTED_ADVANCE'))

    def test_empty_selector_cannot_claim_evidence(self):
        self.mutate(lambda m: self.case(m, 'C07')['evidence']['oracle_rows'][0]['expect'].update(count=0))

    def test_flagged_rows_cannot_claim_no_stop(self):
        self.mutate(lambda m: self.case(m, 'C07')['evidence']['oracle_rows'][0]['expect'].update(nstop=False))

    def test_unknown_status(self):
        self.mutate(lambda m: self.case(m, 'C12').update(status='done'))

    def test_unknown_anchor(self):
        self.mutate(lambda m: self.case(m, 'C10')['original']['anchors'].append('advance.invented'))

    def test_stale_owner_symbol(self):
        self.mutate(lambda m: m['owners'][0].update(symbol='pub struct RemovedSpecies'))

    def test_changed_frozen_raw_output_hash(self):
        self.mutate(lambda m: m['authority'].update(frozen_raw_output_sha256='0' * 64))

    def test_cli_requires_checkout_or_explicit_skip(self):
        with patch('sys.argv', ['check_settling_stop_contract.py']), self.assertRaises(SystemExit) as stop:
            contract.main()
        self.assertEqual(stop.exception.code, 2)

    def test_source_anchor_token_mismatch(self):
        matrix = copy.deepcopy(self.matrix)
        checkout = self.root / 'flexpart'
        (checkout / 'src').mkdir(parents=True)
        for anchor in matrix['source_anchors']:
            path = checkout / anchor['file']
            if not path.exists():
                path.write_bytes(b'\n' * 4000)
        advance = (checkout / 'src/advance_mod.f90').read_bytes()
        matrix['authority']['advance_mod_sha256'] = contract.digest(advance)
        pinned = matrix['authority']['pinned_commit']
        with patch.object(contract, 'git', side_effect=lambda _, *args: pinned if args[0] == 'rev-parse' else ''):
            with self.assertRaisesRegex(ValueError, 'not in'):
                contract.check(self.write(matrix), checkout)



class SettlingStopContractSuccessor(unittest.TestCase):
    """The #322 v2 matrix re-points sources to 11.2 without changing the #203 contract."""

    @classmethod
    def setUpClass(cls):
        cls.matrix = json.loads(contract.MATRIX_V2.read_text(encoding='utf-8'))

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='settling-stop-contract-v2-')
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'matrix.json'

    def mutate(self, callback, message):
        matrix = copy.deepcopy(self.matrix)
        callback(matrix)
        self.path.write_text(json.dumps(matrix), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, message):
            contract.check(self.path)

    def test_successor_is_consistent_with_the_11_2_evidence(self):
        self.path.write_text(json.dumps(self.matrix), encoding='utf-8')
        result = contract.check(self.path)
        self.assertEqual((result['state'], result['schema_version']), ('PASS_SOURCE_ANCHORS_NOT_CHECKED', 2))
        self.assertEqual(result['required_cases'], 19)

    def test_successor_bound_to_the_legacy_pin_fails(self):
        legacy = json.loads(contract.MATRIX.read_text(encoding='utf-8'))['authority']['pinned_commit']
        self.mutate(lambda m: m['authority'].update(pinned_commit=legacy), 'wrong reference pin')

    def test_legacy_matrix_relabelled_as_successor_fails(self):
        self.mutate(lambda m: m['schema'].update(version=1), 'wrong reference pin')

    def test_successor_cannot_change_the_contract_cases(self):
        self.mutate(lambda m: m['cases'][0].update(id='RENAMED'), 'changed the contract field cases')

    def test_successor_cannot_change_claims(self):
        self.mutate(lambda m: m['claims'].update(parity=True), 'changed the contract field claims')

    def test_successor_cannot_drop_a_source_anchor(self):
        self.mutate(lambda m: m['source_anchors'].pop(), 'changed the source anchor identities')

    def test_successor_requires_its_regeneration_record(self):
        self.mutate(lambda m: m.update(regeneration_record='docs/research/missing.md'),
                    'lacks its re-trace report or regeneration record')

    def test_successor_rejects_the_11_1_raw_output(self):
        self.mutate(lambda m: m['authority'].update(frozen_raw_output_sha256='0' * 64), 'raw output changed')

if __name__ == '__main__':
    unittest.main()
