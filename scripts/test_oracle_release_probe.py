"""Fail-closed controls for the shared FLEXPART 11.2 direct-probe runner (#322)."""

import copy
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oracle_release_probe as probe  # noqa: E402
from oracle_reference import ReferenceSelectionError, resolve_reference  # noqa: E402

ROOT = probe.PROJECT
SETTLING = ROOT / "fixtures/settling"


def fake_build(root: Path) -> probe.QualifiedBuild:
    selection = resolve_reference("target", root=ROOT)
    metadata = root / "build.json"
    metadata.write_text("{}\n")
    (root / "artifacts").mkdir()
    return probe.QualifiedBuild(
        selection=selection, checkout=root, identity={"cache_key": "0" * 64, "source": {"commit": selection.pinned_commit},
                                                      "build_profile": {}},
        metadata=metadata, artifacts=root / "artifacts", image_id="sha256:" + "1" * 64, origin="cache",
        artifacts_sha256={}, flexpart_executable_sha256="2" * 64)


class ProbeRunnerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_probe_container_is_offline_with_read_only_inputs_and_qualified_runtime(self):
        build = fake_build(self.root)
        command = probe.probe_command(build, self.root / "probe", "true")
        self.assertIn("--network", command)
        self.assertEqual(command[command.index("--network") + 1], "none")
        mounts = [command[i + 1] for i, item in enumerate(command) if item == "--mount"]
        self.assertTrue(mounts[0].endswith(f"target={probe.BUILD_MOUNT},readonly"))
        self.assertTrue(mounts[1].endswith(f"target={probe.REPOSITORY_MOUNT},readonly"))
        self.assertFalse(mounts[2].endswith("readonly"))
        environment = {command[i + 1] for i, item in enumerate(command) if item == "--env"}
        for key, value in build.profile["runtime_environment"].items():
            self.assertIn(f"{key}={value}", environment)
        self.assertEqual(command[command.index(build.image_id) + 1], "bash")

    def test_fresh_build_refuses_an_existing_directory(self):
        build = fake_build(self.root)
        (self.root / "fresh").mkdir()
        with self.assertRaises(probe.ProbeError):
            probe.fresh_build(build, self.root / "fresh")

    def test_receipt_round_trip_binds_outputs_and_rejects_changes(self):
        build = fake_build(self.root)
        case, output, executable = self.root / "case.json", self.root / "out.txt", self.root / "probe"
        case.write_text('{"case": 1}\n')
        output.write_text("A -1\n")
        executable.write_bytes(b"\x7fELF")
        receipt = self.root / "receipt" / "run_manifest.json"
        receipt.parent.mkdir()
        manifest = probe.write_receipt(build, family="FAM-X", case_document=case, inputs={},
                                       outputs={"out.txt": output}, probe_executable=executable,
                                       destination=receipt, notes=[], project=self.root)
        self.assertEqual(manifest["attribution"]["state"], "PARTIAL")
        self.assertEqual(manifest["executions"][0]["oracle_revision"], build.selection.pinned_commit)
        probe.verify_receipt(receipt, family="FAM-X", files={"out.txt": output, "case.json": case})
        output.write_text("A -2\n")
        with self.assertRaises(probe.ProbeError):
            probe.verify_receipt(receipt, family="FAM-X", files={"out.txt": output})
        with self.assertRaises(probe.ProbeError):
            probe.verify_receipt(receipt, family="FAM-X", files={"missing.txt": case})

    def test_committed_receipt_rejects_a_legacy_revision(self):
        receipt = self.root / "run_manifest.json"
        document = json.loads((SETTLING / "oracle-v2-run-manifest.json").read_text())
        legacy = resolve_reference("historical", version="11.1", root=ROOT).pinned_commit
        for mutate in (lambda d: d["oracle"].update(pinned_commit=legacy),
                       lambda d: d["executions"][0].update(oracle_revision=legacy)):
            changed = copy.deepcopy(document)
            mutate(changed)
            receipt.write_text(json.dumps(changed))
            with self.subTest(), self.assertRaises((ReferenceSelectionError, ValueError)):
                probe.verify_receipt(receipt, family="PHYS-SETTLING-035", files={})

    def test_text_identity_ignores_line_endings_only(self):
        lf, crlf, other = self.root / "a.txt", self.root / "b.txt", self.root / "c.txt"
        lf.write_bytes(b"x\ny\n")
        crlf.write_bytes(b"x\r\ny\r\n")
        other.write_bytes(b"x\ny \n")
        self.assertEqual(probe.content_sha256(lf), probe.content_sha256(crlf))
        self.assertNotEqual(probe.content_sha256(lf), probe.content_sha256(other))
        binary = self.root / "a.o"
        shutil.copy(crlf, binary)
        self.assertNotEqual(probe.content_sha256(binary), probe.content_sha256(lf))


if __name__ == "__main__":
    unittest.main()
