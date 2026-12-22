#!/usr/bin/env python3
"""Reviewed #327 successor blocks of the frozen CI contracts.

``docs/ci-test-coverage-before.json`` and ``docs/software-wgpu-before.json``
freeze workflows that still ran FLEXPART 11.1. They stay unchanged.
``docs/reference-cutover-327/ci-contract.json`` lists every block the cutover
replaced. Both audits map the current workflow back through that list before
they compare it, so an edit that is not listed fails exactly as before.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / 'docs/reference-cutover-327/ci-contract.json'
SCHEMA = 'flexpart-gpu.ci-contract-cutover.v1'


def load():
    """Read the reviewed list; an unknown shape is an error."""
    document = json.loads(OVERLAY.read_text(encoding='utf-8'))
    if document.get('schema') != SCHEMA:
        raise ValueError('unknown CI contract cutover schema')
    return document


def replacements(path):
    """Return the (before, after) blocks of one workflow in file order."""
    rows = load()['workflows'].get(path, [])
    return [(''.join(row['before']), ''.join(row['after'])) for row in rows]


def predecessor(path, text):
    """Restore the frozen wording; every reviewed block must be present exactly once."""
    for before, after in replacements(path):
        if text.count(after) != 1:
            raise ValueError(f'{path}: missing/changed #327 block: {after.strip().splitlines()[0].strip()}')
        text = text.replace(after, before, 1)
    return text


def successor_steps(path, steps):
    """Apply the reviewed blocks to frozen step records; return the changed names."""
    changed = set()
    for before, after in replacements(path):
        owners = [step for step in steps if before in step['block']]
        if len(owners) != 1 or owners[0]['block'].count(before) != 1:
            raise ValueError(f'{path}: a #327 block does not match exactly one frozen step')
        owners[0]['block'] = owners[0]['block'].replace(before, after, 1)
        changed.add(owners[0]['name'])
    return changed
