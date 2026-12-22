#!/usr/bin/env python3
"""Focused tests of the #333 (321-B) FLEXPART 11.2 references and their negative controls.

Offline: needs neither Docker nor a FLEXPART checkout. The successors are
``fixtures/interpolation/shared-height-v2``, ``interior-w-v2`` and
``surface-flux-temporal-v2``; their 11.1 predecessors stay immutable.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "interpolation"))

import check_met_b_11_2 as check  # noqa: E402
import oracle_routine_probe as probe  # noqa: E402
from oracle_reference import ReferenceSelectionError, require_run_reference, resolve_reference  # noqa: E402

KINDS = tuple(check.FAMILY_ID)


def family(kind: str) -> tuple[dict, Path, dict, dict]:
    directory = check.v2_dir(kind)
    return (check.load(directory / "report.json"), directory,
            check.load(directory / "recipe.json"), check.load(directory / "view.json"))


class MetB112References(unittest.TestCase):
    def test_met_b_references_pass_the_complete_check(self):
        check.check_all()

    def test_met_b_raw_evidence_and_science_are_unchanged_from_11_1(self):
        for kind in KINDS:
            report = family(kind)[0]
            self.assertEqual(report["delta_from_v1"]["changed_keys"], [], kind)
            self.assertTrue(report["delta_from_v1"]["raw_output_identical"], kind)
            self.assertTrue(report["delta_from_v1"]["raw_input_identical"], kind)
            v1 = check.load(check.v1_dir(kind) / "report.json")
            self.assertNotEqual(v1["provenance"]["pinned_commit"], report["provenance"]["pinned_commit"])

    def test_met_b_every_changed_linked_routine_has_an_owner(self):
        for kind in KINDS:
            report = family(kind)[0]
            changed = {r["routine"] for r in report["routine_crosswalk"] if r["status_vs_11_1"] == "changed"}
            self.assertTrue(changed, kind)
            self.assertEqual(changed, {c["routine"] for c in report["semantic_changes"]}, kind)
            self.assertTrue(all(c["owner"] for c in report["semantic_changes"]), kind)
        flux = family("surface-flux-temporal")[0]
        clamp = [c for c in flux["semantic_changes"] if c["routine"] == "interpol_mod::find_grid_indices"][0]
        self.assertTrue(clamp["active_for_this_case"])
        self.assertEqual(clamp["queries_with_clamped_neighbour"], 36)

    def test_met_b_interior_w_reproduces_on_two_independent_builds(self):
        receipt = check.check_reproducibility()
        fresh = receipt["builds"][1:]
        self.assertEqual(len(fresh), 2)
        self.assertNotEqual(fresh[0]["object_origin"], fresh[1]["object_origin"])
        self.assertTrue(all(b["objects_identical_to_qualified_receipt"] for b in fresh))


class MetB112NegativeControls(unittest.TestCase):
    def setUp(self):
        base = ROOT / "target"
        base.mkdir(exist_ok=True)
        self.temporary = Path(tempfile.mkdtemp(dir=base))

    def tearDown(self):
        shutil.rmtree(self.temporary, ignore_errors=True)

    def _report_fails(self, kind: str, mutate) -> None:
        report, directory, recipe, view = family(kind)
        changed = copy.deepcopy(report)
        mutate(changed)
        with self.assertRaises((probe.ProbeError, KeyError, TypeError)):
            check.check_report(kind, changed, directory, recipe, view)

    def _copy(self, source: Path) -> Path:
        """Copy a family; the unmodified copy must pass, so a control cannot fail vacuously."""
        destination = self.temporary / source.name
        shutil.copytree(source, destination)
        probe.verify_family(destination)
        return destination

    # Wrong reference revision -------------------------------------------------
    def test_met_b_wrong_revision_in_report_is_rejected(self):
        legacy = resolve_reference("historical", version="11.1", root=ROOT).pinned_commit
        for kind in KINDS:
            self._report_fails(kind, lambda r: r["provenance"].update(pinned_commit=legacy))
            self._report_fails(kind, lambda r: r["provenance"].update(reference_version="11.1"))

    def test_met_b_wrong_revision_in_recipe_or_manifest_is_rejected(self):
        legacy = resolve_reference("historical", version="11.1", root=ROOT)
        manifest = check.load(check.v2_dir("shared-height") / "run_manifest.json")
        with self.assertRaises(ReferenceSelectionError):
            require_run_reference(legacy, manifest)
        copied = self._copy(check.v2_dir("surface-flux-temporal"))
        recipe = check.load(copied / "recipe.json")
        recipe["reference"]["pinned_commit"] = legacy.pinned_commit
        (copied / "recipe.json").write_text(json.dumps(recipe), encoding="utf-8")
        with self.assertRaises(probe.ProbeError):
            probe.verify_family(copied)

    def test_met_b_unqualified_object_is_rejected(self):
        copied = self._copy(check.v2_dir("interior-w"))
        view = check.load(copied / "view.json")
        view["objects_sha256"]["verttransform_mod.o"] = "0" * 64
        (copied / "view.json").write_text(json.dumps(view), encoding="utf-8")
        with self.assertRaises(probe.ProbeError):
            probe.verify_family(copied)

    # Stale artifacts -----------------------------------------------------------
    def test_met_b_output_changed_after_the_manifest_is_rejected(self):
        relative = Path(check.SUCCESSOR["shared-height"])
        mirror = self.temporary / relative
        shutil.copytree(ROOT / relative, mirror)
        manifest = mirror / "run_manifest.json"
        self.assertEqual(probe.verify_manifest(manifest, self.temporary)["state"], "PARTIAL")
        report, _, recipe, view = family("shared-height")
        check.check_report("shared-height", report, mirror, recipe, view)
        output = mirror / "output.txt"
        output.write_bytes(output.read_bytes().replace(b"E+000", b"E+001", 1))
        with self.assertRaises(ValueError):
            probe.verify_manifest(manifest, self.temporary)
        with self.assertRaises(ValueError):
            check.check_report("shared-height", report, mirror, recipe, view)

    def test_met_b_driver_changed_after_the_run_is_stale(self):
        recipe = check.load(check.v2_dir("interior-w") / "recipe.json")
        recipe["sources"]["scripts/interpolation/interior_w_oracle.f90"] = "0" * 40
        with self.assertRaisesRegex(probe.ProbeError, "stale reference"):
            check.check_recipe_current(recipe)

    def test_met_b_stale_report_values_are_rejected(self):
        def shift_record(report):
            report["records"][0]["flexpart_value"] += 1.0e-3
        self._report_fails("surface-flux-temporal", shift_record)

        def flip_sign(report):
            report["records"][0]["canonical_value"] *= -1.0
        self._report_fails("surface-flux-temporal", flip_sign)

        def swap_index(report):
            rows = report["native_rows"]
            rows[0]["level"], rows[1]["level"] = rows[1]["level"], rows[0]["level"]
        self._report_fails("shared-height", swap_index)

        def change_target(report):
            report["scientific"]["target_height_m_agl"][1] += 1.0
        self._report_fails("interior-w", change_target)

    def test_met_b_false_delta_to_11_1_is_rejected(self):
        self._report_fails("shared-height", lambda r: r["delta_from_v1"].update(changed_keys=["comparisons"]))
        self._report_fails("interior-w", lambda r: r["delta_from_v1"].update(raw_output_identical=False))

    # Missing provenance --------------------------------------------------------
    def test_met_b_missing_provenance_is_rejected(self):
        for kind in KINDS:
            self._report_fails(kind, lambda r: r.pop("provenance"))
            self._report_fails(kind, lambda r: r["provenance"].pop("verified_call_edges"))
            self._report_fails(kind, lambda r: r["provenance"].update(run_manifest="missing.json"))
            self._report_fails(kind, lambda r: r.pop("routine_crosswalk"))
        self._report_fails("shared-height", lambda r: r["provenance"].pop("initializer_binding_verified"))
        copied = self._copy(check.v2_dir("shared-height"))
        (copied / "run_manifest.json").unlink()
        with self.assertRaises(OSError):
            probe.verify_family(copied)

    def test_met_b_unrouted_semantic_change_is_rejected(self):
        for kind in KINDS:
            self._report_fails(kind, lambda r: r["semantic_changes"].pop(0))
            self._report_fails(kind, lambda r: r["semantic_changes"][0].update(owner=""))

    # Interior-W reproducibility ------------------------------------------------
    def test_met_b_non_independent_or_non_reproducing_builds_are_rejected(self):
        source = check.v2_dir("interior-w")

        def receipt_fails(mutate_files=None, mutate_receipt=None):
            copied = self.temporary / f"case-{len(list(self.temporary.iterdir()))}"
            shutil.copytree(source, copied)
            check.check_reproducibility(copied)  # positive control: the unmodified copy passes
            if mutate_files:
                mutate_files(copied)
            if mutate_receipt:
                receipt = check.load(copied / "reproducibility.json")
                mutate_receipt(receipt)
                (copied / "reproducibility.json").write_text(json.dumps(receipt), encoding="utf-8")
            with self.assertRaises((probe.ProbeError, ValueError, KeyError)):
                check.check_reproducibility(copied)

        receipt_fails(mutate_receipt=lambda r: r["builds"].pop())
        receipt_fails(mutate_receipt=lambda r: r["builds"][2].update(
            object_origin=r["builds"][1]["object_origin"]))
        receipt_fails(mutate_receipt=lambda r: r["builds"][1].update(object_origin="/workspace/flexpart/src"))

        def stale_object(copied):
            path = copied / "fresh-build-1/objects.sha256"
            lines = path.read_text(encoding="utf-8").splitlines()
            lines[0] = "0" * 64 + "  " + lines[0].split()[1]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        receipt_fails(mutate_files=stale_object)

        def different_output(copied):
            path = copied / "fresh-build-2/output.txt"
            path.write_bytes(path.read_bytes() + b"\n")
        receipt_fails(mutate_files=different_output)

    def test_met_b_changed_v1_evidence_is_detected(self):
        original = check.committed_blob
        try:
            check.committed_blob = lambda path: "0" * 40 if path.endswith("shared-height-v1/output.txt") \
                else original(path)
            with self.assertRaisesRegex(probe.ProbeError, "historical artifact changed"):
                check.check_historical()
        finally:
            check.committed_blob = original

    def test_met_b_pinned_v1_blobs_are_the_scan_base_blobs(self):
        base = check.load(ROOT / "docs/reference-inventory-v1.json")["scan"]["base_commit"]
        self.assertTrue(check.HISTORICAL["fixtures/interpolation/shared-height-v1/output.txt"])
        present = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{base}^{{commit}}"],
                                 capture_output=True, check=False).returncode == 0
        if not present:
            self.skipTest(f"scan base {base} absent from this (shallow) checkout; pinned blobs still checked")
        for path, blob in check.HISTORICAL.items():
            at_base = subprocess.run(["git", "-C", str(ROOT), "rev-parse", f"{base}:{path}"],
                                     check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual(at_base, blob, path)


if __name__ == "__main__":
    unittest.main()
