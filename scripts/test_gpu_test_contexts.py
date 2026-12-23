#!/usr/bin/env python3
"""Every GPU context of a test target must come from tests/support/gpu_context.rs (#307).

A context opened past it can be the one whose release crashes the NVIDIA driver.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = "tests/support/gpu_context.rs"
DIRECT = re.compile(r"\bGpuContext::new\(|\bblock_on\(\s*(?:\w+::)*(?:Forward|Backward)TimeLoopDriver::"
                    r"(?!new_on_context\b)\w+")
# Every driver call here must fail before a device exists.
REJECTED_BEFORE_DEVICE = {"tests/config_contract/release_spec.rs"}


def direct_openings(source):
    """Return the calls in Rust source that open a context without the helper."""
    code = re.sub(r"//[^\n]*", "", source)
    return [match[0] for match in DIRECT.finditer(code)]


class GpuTestContexts(unittest.TestCase):
    def test_every_target_uses_the_helper(self):
        found = {}
        for path in (ROOT / "tests").rglob("*.rs"):
            name = path.relative_to(ROOT).as_posix()
            calls = direct_openings(path.read_text(encoding="utf-8"))
            if calls and name != HELPER and name not in REJECTED_BEFORE_DEVICE:
                found[name] = calls
        self.assertEqual(found, {})

    def test_direct_openings_are_recognized(self):
        for source in ("pollster::block_on(GpuContext::new())", "gpu::GpuContext::new().await",
                       "block_on(ForwardTimeLoopDriver::new(", "block_on(\n  simulation::BackwardTimeLoopDriver::new("):
            self.assertTrue(direct_openings(source), source)
        for source in ("gpu_context::open()", "// GpuContext::new()", "block_on(ForwardTimeLoopDriver::new_on_context(",
                       "GpuContext::with_options(GpuAdapterOptions::software())",
                       "open_owner(ForwardTimeLoopDriver::new("):
            self.assertFalse(direct_openings(source), source)


if __name__ == "__main__":
    unittest.main()
