"""Fail-closed regressions for the committed top-boundary observations (#180, #213, #322)."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import top_boundary_fixture as top  # noqa: E402


class TopBoundaryV3Tests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixture = Path(directory.name) / "top-boundary-v3"
        shutil.copytree(top.FIXTURE, self.fixture)
        # The audit reports fixture paths relative to the repository.
        self.fixture_in_root = top.ROOT / "target" / "test-top-boundary-v3"

    def audit(self):
        if self.fixture_in_root.exists():
            shutil.rmtree(self.fixture_in_root)
        shutil.copytree(self.fixture, self.fixture_in_root)
        self.addCleanup(shutil.rmtree, self.fixture_in_root, True)
        return top.audit(self.fixture_in_root)

    def rehash(self):
        manifest = json.loads((self.fixture / "manifest.json").read_text())
        manifest["files_sha256"] = {name: top.digest(self.fixture / name) for name in manifest["files_sha256"]}
        (self.fixture / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    def test_committed_fixture_audits(self):
        self.assertEqual(self.audit()["state"], "PASS")

    def test_changed_raw_output_fails_even_when_rehashed(self):
        path = self.fixture / "direct-180/output.txt"
        lines = path.read_text().splitlines()
        lines[-1] = lines[-1].replace("T", "F") if lines[-1].endswith("T") else lines[-1][:-1] + "T"
        path.write_text("\n".join(lines) + "\n")
        self.rehash()
        with self.assertRaises((ValueError, KeyError)):
            self.audit()

    def test_changed_unwrapped_control_fails_even_when_rehashed(self):
        path = self.fixture / "flagged-213/output-unwrapped.txt"
        lines = path.read_text().splitlines()
        index = next(i for i, line in enumerate(lines) if line.startswith("ADVANCE"))
        lines[index] = lines[index][:-1] + ("F" if lines[index].endswith("T") else "T")
        path.write_text("\n".join(lines) + "\n")
        self.rehash()
        with self.assertRaises(ValueError):
            self.audit()

    def test_foreign_revision_fails(self):
        manifest = json.loads((self.fixture / "manifest.json").read_text())
        manifest["pinned_commit"] = "0" * 40
        (self.fixture / "manifest.json").write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            self.audit()

    def test_single_build_is_not_reproducibility(self):
        path = self.fixture / "reproducibility.json"
        document = json.loads(path.read_text())
        for experiment in document["experiments"].values():
            experiment["runs"] = experiment["runs"][:1] * 2
        path.write_text(json.dumps(document, indent=2) + "\n")
        self.rehash()
        with self.assertRaises(ValueError):
            self.audit()


DIRECT, FLAGGED = (top.FIXTURE / name for name in top.EXPERIMENTS)


class DirectDecoderTests(unittest.TestCase):
    def reject(self, transform):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'output.txt'
            path.write_text(transform((DIRECT / 'output.txt').read_text()))
            with self.assertRaises((ValueError, IndexError)):
                top.decode_direct(path)

    def test_missing_duplicate_nonfinite_unknown_rows(self):
        self.reject(lambda s: '\n'.join(s.splitlines()[:-1]) + '\n')
        self.reject(lambda s: s + s.splitlines()[1] + '\n')
        self.reject(lambda s: s.replace('9.52184375000000000E+003', 'NaN'))
        self.reject(lambda s: s + 'UNKNOWN 1\n')

    def test_false_stop_and_native_target_leak(self):
        def bad_stop(s):
            rows = s.splitlines()
            for i,r in enumerate(rows):
                if r.startswith('PUSH 0 -1 1 0 '):
                    rows[i] = r[:-1] + 'F'
                    break
            return '\n'.join(rows) + '\n'
        self.reject(bad_stop)
        self.reject(lambda s: s.replace('GRID 1 2 1 ', 'GRID 1 2 0 ', 1))


class FlaggedDecoderTests(unittest.TestCase):
    def reject_raw(self, mutate):
        rows = (FLAGGED / 'output.txt').read_text().splitlines()
        mutate(rows)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'output.txt'
            path.write_text('\n'.join(rows) + '\n')
            with self.assertRaises((ValueError, KeyError, IndexError)):
                top.decode_flagged(path, top.decode_direct(DIRECT / 'output.txt'))

    def test_missing_duplicate_and_unresolved_rows(self):
        for tag in ('ADVANCE', 'CARRIER', 'OBS', 'GRID'):
            with self.subTest(tag=tag, fault='missing'):
                self.reject_raw(lambda rows: rows.pop(next(i for i,r in enumerate(rows) if r.startswith(tag+' '))))
            with self.subTest(tag=tag, fault='duplicate'):
                self.reject_raw(lambda rows: rows.append(next(r for r in rows if r.startswith(tag+' '))))

    def test_missing_direction_geometry_epoch_scenario(self):
        for column in (2, 3, 4, 5):
            def mutate(rows):
                index = next(i for i,r in enumerate(rows) if r.startswith('ADVANCE '))
                fields = rows[index].split()
                fields[column] = '99'
                rows[index] = ' '.join(fields)
            with self.subTest(column=column):
                self.reject_raw(mutate)

    def test_disabled_flag_nonzero_velocity_malformed_bits_and_nonfinite(self):
        for column, value in ((9, 'F'), (7, '1.0'), (6, 'NaN'), (11, '0000000000000001')):
            def mutate(rows):
                index = next(i for i,r in enumerate(rows) if r.startswith('OBS '))
                fields = rows[index].split()
                fields[column] = value
                rows[index] = ' '.join(fields)
            with self.subTest(column=column):
                self.reject_raw(mutate)

    def test_consistent_nonzero_velocity_is_rejected(self):
        def mutate(rows):
            index = next(i for i,r in enumerate(rows) if r.startswith('OBS '))
            fields = rows[index].split()
            fields[7] = '1.0'
            fields[14] = '3F800000'
            rows[index] = ' '.join(fields)
        self.reject_raw(mutate)

    def test_decimal_f32_value_must_equal_the_observed_bits_exactly(self):
        def mutate(rows):
            index = next(i for i,r in enumerate(rows) if r.startswith('OBS 1 INPUT '))
            fields = rows[index].split()
            fields[8] = '1e-50'
            rows[index] = ' '.join(fields)
        self.reject_raw(mutate)

    def test_reordered_original_stage_sequence_is_rejected(self):
        def mutate(rows):
            first = next(i for i,r in enumerate(rows) if r.startswith('OBS 1 CURRENT_IN '))
            rows[first], rows[first+1] = rows[first+1], rows[first]
        self.reject_raw(mutate)

    def test_missing_gas_carrier_provenance(self):
        for column, value in ((4, '2'), (6, '2500.0'), (13, 'F')):
            def mutate(rows):
                index = next(i for i,r in enumerate(rows) if r.startswith('CARRIER '))
                fields = rows[index].split()
                fields[column] = value
                rows[index] = ' '.join(fields)
            with self.subTest(column=column):
                self.reject_raw(mutate)

    def test_sticky_stop_cannot_be_cleared(self):
        def mutate(rows):
            index = next(i for i,r in enumerate(rows) if r.startswith('OBS 4 FINAL '))
            fields = rows[index].split()
            fields[10] = 'F'
            rows[index] = ' '.join(fields)
        self.reject_raw(mutate)


if __name__ == "__main__":
    unittest.main()
