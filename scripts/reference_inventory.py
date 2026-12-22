#!/usr/bin/env python3
"""Lock the reference evidence, its qualification and the open scientific findings.

* ``docs/reference-inventory.json``: every tracked reference file belongs to exactly
  one family, and the family hash covers the index bytes of its files.
* ``docs/open-findings.json``: every known FAIL or BLOCKED result with its open owner.
* ``docs/reference-qualification.json``: the decision on the one reference environment.

``--write`` renews only the family hashes, for review. A result never becomes a
PASS here: an owner closes a finding with evidence and removes its row.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from oracle_reference import release_pin

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / 'docs/reference-inventory.json'
FINDINGS = ROOT / 'docs/open-findings.json'
QUALIFICATION = ROOT / 'docs/reference-qualification.json'
SCOPE = re.compile(r'(fixtures|reference|evaluation|tests/fixtures)/.+|docs/research/.+\.json|scripts/.+\.f90')
CODE = re.compile(r'(src|tests|benches|scripts|docker|\.github)/.+')
# First digits of the FLEXPART 11.1 commit, and the names of its toolchain.
RETIRED = re.compile(rb'c70586c2|jammy', re.I)
VERDICTS = ('FAIL', 'BLOCKED')
KINDS = {'direct_routine_oracle', 'full_executable', 'generated_fixture', 'source_decision', 'analytical',
         'independent_flex_extract', 'independent_provider', 'observational', 'benchmark',
         'paired_candidate_evidence', 'input_definition', 'infrastructure'}


def require(condition, message):
    """Reject an incomplete inventory instead of reporting success."""
    if not condition:
        raise ValueError(message)


def tracked_index(root=ROOT):
    """Map tracked paths to index blob ids, which do not depend on the checkout."""
    listing = subprocess.run(['git', 'ls-files', '-s', '-z'], cwd=root, capture_output=True, check=True).stdout
    entries = {}
    for record in listing.decode().split('\0')[:-1]:
        meta, path = record.split('\t', 1)
        entries[path] = meta.split()[1]
    return entries


def covers(declared, path):
    """A declared path is one file, or a directory with a trailing slash."""
    return path == declared or (declared.endswith('/') and path.startswith(declared))


def family_files(families, index):
    """Assign every file in scope to the one family that claims it."""
    files = {family['id']: [] for family in families}
    require(len(files) == len(families), 'duplicate family id')
    for path in sorted(index):
        claims = [family['id'] for family in families if any(covers(name, path) for name in family['paths'])]
        require(claims or not SCOPE.fullmatch(path), f'reference file without a family: {path}')
        require(len(claims) < 2, f'reference file claimed twice: {path}: {claims}')
        if claims:
            files[claims[0]].append(path)
    for family in families:
        for name in family['paths']:
            require(any(covers(name, path) for path in files[family['id']]), f"{family['id']}: missing {name}")
    return files


def family_sha256(paths, index):
    """Hash the index content of one family."""
    return hashlib.sha256(''.join(f'{index[path]} {path}\n' for path in paths).encode()).hexdigest()


def audit_inventory(inventory, index):
    """Check the partition, the bytes and the reason of each open family."""
    require(inventory['schema'] == 'flexpart-gpu.reference-inventory.v2', 'unknown inventory schema')
    files = family_files(inventory['families'], index)
    for family in inventory['families']:
        name = family['id']
        require(family['kind'] in KINDS and family['title'] and family['basis'], f'{name}: incomplete family')
        require(family['paths'] or family.get('open'), f'{name}: a family without files needs an open owner')
        require(family['sha256'] == family_sha256(files[name], index), f'{name}: reference files changed')
        for entry in family.get('open', []):
            require(type(entry['owner']) is int and entry['reason'], f'{name}: open family without owner')
    return len(files)


def audit_retired_names(inventory, index, root=ROOT):
    """Only the listed files may still name the retired reference."""
    found = {path for path in index if CODE.fullmatch(path) and (root / path).is_file()
             and RETIRED.search((root / path).read_bytes())}
    declared = inventory['retired_reference_names']
    require(all(declared.values()), 'a retained name needs a reason')
    require(found == set(declared), f'names of the retired reference differ: {sorted(found ^ set(declared))}')


def audit_findings(findings, inventory, index):
    """Every open result names its verdict, reason, open owner and checks."""
    require(findings['schema'] == 'flexpart-gpu.open-findings.v1', 'unknown findings schema')
    families = {family['id'] for family in inventory['families']}
    counts, seen = dict.fromkeys(VERDICTS, 0), set()
    for entry in findings['findings']:
        require(entry['verdict'] in VERDICTS and entry['basis'], 'finding without verdict or basis')
        require(str(entry['owner']) in findings['owners'], f"finding without a registered owner: {entry['owner']}")
        for check in entry['checks']:
            key = (check['family'], check['consumer'], check['check'])
            require(key not in seen, f'duplicate finding: {key}')
            seen.add(key)
            require(check['family'] in families, f'finding of an unknown family: {key}')
            require(check['consumer'] is None or check['consumer'] in index, f'finding with a missing consumer: {key}')
            counts[entry['verdict']] += 1
    require(counts == findings['counts'], f"finding counts differ: {counts}")
    require(set(findings['owners']) == {str(entry['owner']) for entry in findings['findings']}, 'owner without finding')
    open_owners = {entry['owner'] for family in inventory['families'] for entry in family.get('open', [])}
    require(open_owners <= {int(owner) for owner in findings['owners']}, 'open family owner has no finding')
    return counts


def audit_qualification(qualification, index, root=ROOT):
    """The decision must describe exactly the pinned release and environment."""
    require(qualification['schema'] == 'flexpart-gpu.reference-qualification.v1', 'unknown qualification schema')
    selection = release_pin(root=root)
    environment = qualification['environment']
    require((environment['flexpart']['version'], environment['flexpart']['commit'], environment['id'])
            == (selection.version, selection.pinned_commit,
                json.loads((root / 'reference/flexpart-selection.json').read_bytes())['environment']),
            'qualification of another reference')
    for name, receipt in qualification['receipts'].items():
        require(receipt['path'] in index, f'missing receipt: {name}')
        content = (root / receipt['path']).read_bytes().replace(b'\r\n', b'\n')
        require(hashlib.sha256(content).hexdigest() == receipt['sha256'], f'changed receipt: {name}')
    accepted = qualification['input_classes']['accepted']
    require(accepted and all(entry['receipt'] in qualification['receipts'] for entry in accepted),
            'accepted input class without receipt')
    require(all(entry['owner_issue'] and entry['reason'] for entry in qualification['input_classes']['rejected']),
            'rejected input class without owner')


def main():
    """Audit the three documents; any difference is a nonzero exit."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--write', action='store_true', help='renew the family hashes after a reviewed change')
    args = parser.parse_args()
    inventory, index = json.loads(INVENTORY.read_bytes()), tracked_index()
    try:
        if args.write:
            files = family_files(inventory['families'], index)
            for family in inventory['families']:
                family['sha256'] = family_sha256(files[family['id']], index)
            INVENTORY.write_text(json.dumps(inventory, indent=1) + '\n', encoding='utf-8', newline='\n')
        families = audit_inventory(inventory, index)
        audit_retired_names(inventory, index)
        counts = audit_findings(json.loads(FINDINGS.read_bytes()), inventory, index)
        audit_qualification(json.loads(QUALIFICATION.read_bytes()), index)
    except (KeyError, OSError, ValueError) as error:
        print(json.dumps({'state': 'FAIL', 'error': str(error)}))
        return 1
    print(json.dumps({'state': 'PASS', 'families': families, 'open_findings': counts}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
