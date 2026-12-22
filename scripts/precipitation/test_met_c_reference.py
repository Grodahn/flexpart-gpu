"""Fail-closed controls of the MET-C reference selection (#372)."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_genuine_production_replay as replay  # noqa: E402
import met_c_reference as ref  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FILES = (ref.MAPPING_DECISION, ref.MAPPING_CONFIRMATION, *ref.MAPPING_EVIDENCE.values(),
         *ref.MANIFESTS.values())


class MetCReferenceTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        for name in FILES:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)

    def tearDown(self):
        self.directory.cleanup()

    def mutate(self, name, change):
        path = self.root / name
        document = json.loads(path.read_text())
        change(document)
        path.write_text(json.dumps(document, indent=1) + "\n", newline="\n")

    def test_met_c_selection_accepts_only_registered_releases(self):
        self.assertEqual(ref.selected({}), ref.TARGET)
        self.assertEqual(ref.selected({ref.ENV: "11.1"}), ref.HISTORICAL)
        self.assertEqual(ref.selected({ref.ENV: "11.2"}), ref.TARGET)
        for value in ("", "11", "11.3", " 11.2", "target"):
            with self.assertRaises(ref.SelectionError, msg=value):
                ref.selected({ref.ENV: value})

    def test_met_c_temporal_fixtures_are_pinned_to_their_release(self):
        for release in (ref.HISTORICAL, ref.TARGET):
            path, sha256, pin = ref.temporal(ROOT, release, replay.TEMPORAL_FIXTURES)
            self.assertEqual(ref.canonical_sha256(path), sha256)
            self.assertEqual(json.loads(path.read_text())["flexpart_revision"], pin)
        pins = {ref.temporal(ROOT, r, replay.TEMPORAL_FIXTURES)[2] for r in (ref.HISTORICAL, ref.TARGET)}
        self.assertEqual(len(pins), 2)
        with self.assertRaises(ref.SelectionError):
            ref.temporal(ROOT, ref.TARGET, {ref.TARGET: replay.TEMPORAL_FIXTURES[ref.TARGET]})

    def test_met_c_member_mapping_11_2_chain_holds(self):
        ref.verify_member_mapping_11_2(self.root)
        self.assertEqual(ref.verify_selected_member_mapping(self.root, {}), ref.TARGET)
        self.assertEqual(ref.verify_selected_member_mapping(self.root, {ref.ENV: "11.1"}), ref.HISTORICAL)
        self.assertEqual(ref.verify_selected_member_mapping(self.root, {ref.ENV: "11.2"}), ref.TARGET)
        self.assertEqual(ref.verify_reader_clip_11_2(ROOT), ref.PRECIPITATION_READER_CLIP_11_2)

    def test_met_c_member_mapping_11_2_chain_fails_closed(self):
        cases = [
            (ref.MAPPING_CONFIRMATION, lambda d: d.update(status="CHANGED"), "status"),
            (ref.MAPPING_CONFIRMATION, lambda d: d["decision"].update(remains_in_force=False), "decision"),
            (ref.MAPPING_CONFIRMATION, lambda d: d["decision"].update(sha256="0" * 64), "decision"),
            (ref.MAPPING_CONFIRMATION, lambda d: d["references"]["target"].update(
                pinned_commit=ref.pinned_commit(ROOT, ref.HISTORICAL)), "pins"),
            (ref.MAPPING_CONFIRMATION, lambda d: next(iter(d["raw_output_identity"].values())).update(
                identical=False), "raw output"),
            (ref.MAPPING_EVIDENCE[ref.TARGET], lambda d: d.update(basetime_trailing_duplicate=False),
             "decoded evidence binding"),
        ]
        for name, change, message in cases:
            self.tearDown()
            self.setUp()
            self.mutate(name, change)
            with self.assertRaisesRegex(ref.SelectionError, message):
                ref.verify_selected_member_mapping(self.root, {})
            # The historical replay never consults the 11.2 chain.
            self.assertEqual(ref.verify_selected_member_mapping(self.root, {ref.ENV: "11.1"}), ref.HISTORICAL)

    def test_met_c_member_mapping_consumed_rows_must_equal_11_1(self):
        def drift(document):
            document["prepared_members_rrint0"] = {"drift": True}

        self.mutate(ref.MAPPING_EVIDENCE[ref.TARGET], drift)
        confirmation = self.root / ref.MAPPING_CONFIRMATION
        document = json.loads(confirmation.read_text())
        document["evidence"]["decoded_sha256"] = ref.canonical_sha256(self.root / ref.MAPPING_EVIDENCE[ref.TARGET])
        confirmation.write_text(json.dumps(document), newline="\n")
        with self.assertRaisesRegex(ref.SelectionError, "prepared_members_rrint0 differs"):
            ref.verify_member_mapping_11_2(self.root)

    def test_met_c_reader_clip_crosswalk_fails_closed(self):
        self.mutate(ref.MAPPING_CONFIRMATION,
                    lambda d: d["references"]["target"]["blobs"].update({"src/windfields_mod.f90": "0" * 40}))
        with self.assertRaisesRegex(ref.SelectionError, "crosswalk"):
            ref.verify_reader_clip_11_2(self.root)


if __name__ == "__main__":
    unittest.main()
