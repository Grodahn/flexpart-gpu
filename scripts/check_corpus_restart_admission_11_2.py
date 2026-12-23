#!/usr/bin/env python3
"""Lock the #364 decision on RESTART-010 to its inputs, its source anchors and its routing.

The default check is offline. ``--checkout PATH`` also compares every anchor with a
clean checkout of the pinned release. Nothing executes the original.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

from oracle_reference import release_pin
from write_oracle_run_manifest import tree_hashes

ROOT = Path(__file__).resolve().parents[1]
DECISION = 'docs/corpus-restart-admission-11.2-v1.json'
CASE_INPUTS = 'fixtures/corpus/fortran/RESTART-010'
OUTCOME = 'OUT_OF_ADMITTED_SCOPE'
DEFERRED_FINDING = {'verdict': 'BLOCKED', 'disposition': OUTCOME, 'decision': DECISION}


def require(condition, message):
    """Reject an incomplete or contradictory decision."""
    if not condition:
        raise ValueError(message)


def load(root, name):
    return json.loads((root / name).read_bytes())


def namelist_integer(text, key, default=None):
    """Read one integer of a COMMAND namelist."""
    match = re.search(rf'^\s*{key}\s*=\s*(-?\d+)', text, re.M)
    require(match or default is not None, f'COMMAND lacks {key}')
    return int(match.group(1)) if match else default


def first_window(command, restart_s):
    """Return grid weight and divisor of the window that a restarted run continues.

    The stored grid includes the sample at the restart time. The continuation counts
    from zero and samples that time again (output_mod.f90:508-516).
    """
    step, average, sample, sync = (namelist_integer(command, key)
                                   for key in ('LOUTSTEP', 'LOUTAVER', 'LOUTSAMPLE', 'LSYNCTIME'))
    # The first window is centred on LOUTSTEP/2 (timemanager_mod.f90:161-168).
    middle = step // 2
    while middle + average // 2 <= restart_s:
        middle += step
    start, end = middle - average // 2, middle + average // 2
    require(start <= restart_s < end, 'restart time outside an averaging window')
    weights = {time: 0.5 if time in (start, end) else 1.0
               for time in range(start, end + 1, sync) if (time - start) % sample == 0}
    stored = sum(weight for time, weight in weights.items() if time <= restart_s)
    continued = sum(weight for time, weight in weights.items() if time >= restart_s)
    return stored + continued, continued


def audit_decision(decision, root=ROOT):
    """The record binds the pin, the complete case inputs and a source line for each finding."""
    selection = release_pin(root=root)
    require(decision['schema'] == 'flexpart-gpu.corpus-restart-admission.v1' and decision['issue'] == 364
            and decision['case'] == 'RESTART-010', 'unknown decision record')
    require(decision['outcome'] == OUTCOME and decision['rationale'], 'decision outcome differs')
    reference = decision['reference']
    require((reference['version'], reference['pinned_commit']) == (selection.version, selection.pinned_commit),
            'decision of another reference')
    inputs = {f'{CASE_INPUTS}/{name}': sha for name, sha in tree_hashes(root / CASE_INPUTS).items()}
    require(decision['physical_input_sha256'] == inputs, 'RESTART-010 inputs differ from the decision')
    anchors, findings = decision['anchors'], decision['findings']
    require({entry['path'] for entry in anchors.values()} == set(reference['source_blobs']), 'anchor without a blob')
    used = [name for finding in findings.values() for name in finding['anchors']]
    require(all(finding['statement'] and finding['anchors'] for finding in findings.values())
            and set(used) == set(anchors), 'finding without a source anchor')
    for entry in decision['comparison_semantics']:
        require(entry['result'] != 'ADMITTED' and set(entry['findings']) <= set(findings), 'unfounded comparison')
    require(not any(entry['needs_reference_run'] for entry in decision['consumers']),
            'a deferred reference has a waiting consumer')
    require(decision['follow_up_issues'] == [] and decision['reopen_when_all_hold'], 'deferral without its limits')
    command = (root / CASE_INPUTS / 'COMMAND').read_text(encoding='utf-8')
    require((namelist_integer(command, 'IPIN'), namelist_integer(command, 'LOUTRESTART', -1)) == (0, -1),
            'inputs are no longer the first stage only')
    for row in decision['first_window_weights']['rows']:
        require(first_window(command, row['restart_s']) == (row['grid_weight'], row['divisor']),
                'first-window weights differ from the source arithmetic')


def audit_routing(decision, handoff, inventory, findings):
    """All three registers keep the case BLOCKED under the same owner and name this record."""
    family, owner = decision['family'], decision['owner_issue']
    require(owner != decision['issue'], 'the closed decision issue cannot own the case')
    row = next(entry for entry in handoff['families'] if entry['id'] == family)
    require(row['status'] == 'BLOCKED' and row['owner_issues'] == [owner] and row['decision'] == DECISION
            and OUTCOME in row['blocker'] and row['physical_input_sha256'] == decision['physical_input_sha256']
            and handoff['completion']['blocked'].get(family) == [owner], 'handoff differs from the decision')
    entry = next(entry for entry in inventory['families'] if entry['id'] == family)
    require(DECISION in entry['paths'] and [item['owner'] for item in entry['open']] == [owner],
            'inventory differs from the decision')
    rows = [item for item in findings['findings'] if any(check['family'] == family for check in item['checks'])]
    require(rows and all(item['owner'] == owner and item['verdict'] == 'BLOCKED' for item in rows),
            'a finding of the case has another owner or verdict')
    require(any(DEFERRED_FINDING.items() <= item.items() for item in rows), 'findings lack the disposition')
    require(str(decision['issue']) not in findings['owners'], 'the closed decision issue still owns a finding')


def verify_checkout(decision, checkout):
    """Compare commit, blobs and every quoted line with a clean checkout of the pin."""
    def git(*arguments):
        # Leading blank lines count for the line numbers of a shown file.
        return subprocess.run(['git', *arguments], cwd=checkout, capture_output=True, text=True, encoding='utf-8',
                              check=True).stdout.rstrip()
    reference = decision['reference']
    require(git('rev-parse', 'HEAD') == reference['pinned_commit'] and not git('status', '--porcelain'),
            'checkout is not the clean pinned release')
    for path, blob in reference['source_blobs'].items():
        require(git('rev-parse', f'HEAD:{path}') == blob, f'source blob differs: {path}')
    for name, anchor in decision['anchors'].items():
        lines = git('show', f"HEAD:{anchor['path']}").split('\n')
        require(lines[anchor['line'] - 1].strip() == anchor['text'], f'source line differs: {name}')


def main():
    """Any difference is a nonzero exit."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--checkout', type=Path, help='clean checkout of the pinned FLEXPART release')
    args = parser.parse_args()
    try:
        decision = load(ROOT, DECISION)
        audit_decision(decision)
        audit_routing(decision, load(ROOT, 'docs/corpus-reference-11.2-v1.json'),
                      load(ROOT, 'docs/reference-inventory.json'), load(ROOT, 'docs/open-findings.json'))
        if args.checkout:
            verify_checkout(decision, args.checkout)
    except (KeyError, OSError, StopIteration, ValueError, subprocess.CalledProcessError) as error:
        print(json.dumps({'state': 'FAIL', 'error': repr(error)}))
        return 1
    print(json.dumps({'state': 'PASS', 'outcome': decision['outcome'], 'case_status': 'BLOCKED',
                      'owner_issue': decision['owner_issue'], 'source_verified': bool(args.checkout)}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
