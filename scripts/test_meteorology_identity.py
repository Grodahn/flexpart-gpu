#!/usr/bin/env python3
"""Controls of the independent content identity encoder (#553)."""
import copy
import json
from pathlib import Path
import struct
import unittest

import meteorology_identity as identity

VECTORS = json.loads((Path(__file__).resolve().parents[1] / "fixtures/meteorology/content-identity-v1.json")
                     .read_text(encoding="utf-8"))["cases"]


def compact(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def leaves(value, path=()):
    if isinstance(value, dict):
        return [leaf for key, item in value.items() for leaf in leaves(item, (*path, key))]
    if isinstance(value, list) and value:
        return [leaf for index in {0, len(value) - 1} for leaf in leaves(value[index], (*path, index))]
    return [path]


class ContentIdentityTest(unittest.TestCase):
    def test_vectors_of_the_rust_encoder(self):
        self.assertEqual(len(VECTORS), 5)
        for case in VECTORS:
            self.assertEqual(set(case["sha256"]), {identity.JSON_V1, identity.BINARY_V1})
            for scheme, digest in case["sha256"].items():
                self.assertEqual(identity.sha256(case["kind"], case["text"], scheme), digest, case["name"])

    def test_documented_bytes_of_a_small_value(self):
        """The worked example of the format description."""
        tag, payload = identity.encode(identity.layout(a=identity.seq("f32"), b=identity.option("signed")),
                                       {"a": [1.0, -0.0], "b": None})
        self.assertEqual((tag + payload).hex(" ", 1), " ".join((
            "0b 02 00 00 00 00 00 00 00", "01 00 00 00 00 00 00 00 61", "0a 02 00 00 00 00 00 00 00 04",
            "00 00 80 3f 00 00 00 80", "01 00 00 00 00 00 00 00 62", "08")))

    def test_every_leaf_changes_the_identity(self):
        case = VECTORS[1]
        original = json.loads(case["text"])
        paths = leaves(original)
        self.assertGreater(len(paths), 80)
        for path in paths:
            changed = copy.deepcopy(original)
            parent = changed
            for key in path[:-1]:
                parent = parent[key]
            value = parent[path[-1]]
            if value is None or value == []:
                continue  # An absent value has no leaf. The Rust tests replace it by a present one.
            parent[path[-1]] = (not value if isinstance(value, bool) else value + 1 if isinstance(value, int)
                                else -value - 1.5 if isinstance(value, float) else value + "x")
            self.assertNotEqual(identity.snapshot_sha256(compact(changed)), case["sha256"][identity.BINARY_V1], path)

    def test_ambiguous_or_unknown_content_is_rejected(self):
        original = json.loads(VECTORS[2]["text"])

        def reordered(value):
            value["fields"][0] = dict(reversed(value["fields"][0].items()))

        for change in (lambda v: v.update(extra=1), lambda v: v.pop("schema"), reordered,
                       lambda v: v["horizontal_grid"].update(nx=2.0), lambda v: v["horizontal_grid"].update(nx=True),
                       lambda v: v["horizontal_grid"].update(nx=None),
                       lambda v: v["fields"][0]["values"].__setitem__(0, None),
                       lambda v: v["fields"][0]["values"].__setitem__(0, float("nan"))):
            changed = copy.deepcopy(original)
            change(changed)
            with self.assertRaises((ValueError, struct.error)):
                identity.snapshot_sha256(compact(changed))
        with self.assertRaises(struct.error):
            identity.scalar("unsigned", -1)

    def test_schemes_are_never_guessed(self):
        text, digests = VECTORS[2]["text"], VECTORS[2]["sha256"]
        for scheme in (None, "", "sha256", "canonical-binary-v2"):
            with self.assertRaisesRegex(ValueError, "unknown identity scheme"):
                identity.sha256("snapshot", text, scheme)
        with self.assertRaisesRegex(ValueError, "unknown content"):
            identity.sha256("grid", text, identity.CURRENT)
        record = {"source_identity_scheme": identity.BINARY_V1, "source_snapshot_sha256": digests[identity.BINARY_V1]}
        self.assertEqual(identity.recorded(record), identity.snapshot_sha256(text))
        for scheme in (None, identity.JSON_V1, "canonical-binary-v2"):
            with self.assertRaisesRegex(ValueError, "identity scheme"):
                identity.recorded(record | {"source_identity_scheme": scheme})
        historical = {"source_snapshot_sha256": digests[identity.JSON_V1]}
        with self.assertRaisesRegex(ValueError, "identity scheme None"):
            identity.recorded(historical)
        self.assertNotEqual(identity.snapshot_sha256(text), historical["source_snapshot_sha256"])


if __name__ == "__main__":
    unittest.main()
