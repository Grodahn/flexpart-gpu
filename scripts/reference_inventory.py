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

from oracle_ci_images import load_lock
from oracle_reference import resolve_reference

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
# The evidence of the #361 decision: every role and its canonical artifact.
RECEIPTS = {
    'environment_manifest': 'reference/environments/resolute-eccodes-2.34.1.json',
    'image_lock': 'docker/oracle-ci-images.resolute-eccodes-2.34.1.json',
    'reference_pin': 'reference/flexpart-11.2.json',
    'grib2_matrix_357': 'fixtures/accumulation/grib2-compatibility-matrix-v1.json',
    'build_358': 'fixtures/corpus/proofs/flexpart-11.2-resolute-eccodes-2.34.1-v1/build.json',
    'routes_359': 'fixtures/corpus/proofs/flex-extract-7.1.2-resolute-eccodes-2.34.1-v1/routes.json',
    'seed_admission_413': 'docs/corpus-stochastic-environment-admission-11.2-v1.json',
    'seed_runs_413': 'fixtures/corpus/proofs/corpus-environment-413-v1/report.json',
    'impact_probes': 'fixtures/corpus/proofs/environment-probes-360-v1.json',
}
EA_CLASS = 'fe712-grib2-eccodes-2.34.1-ea-rrint0'
EA_ROUTE = 'prepare_flexpart.ea-grib2-cwc1-rrint0'
EA_ANALYSES, EA_FIELDS = 8, 21
RRINT1_CLASS = 'fe712-grib2-rrint1-numpf3'
# #212 decided the member times: MISALIGNED. #32 owns the admission of its input.
GRIB2_OWNER, RRINT1_OWNER, RRINT1_DECISION = 32, 32, 212
# The scope that #361 decided. A wider text is a new admission and needs its own evidence.
ADMISSION_RULE = ('Exact producer and reader identity. A missing, unknown or mixed identity is rejected. '
                  'No conversion makes a rejected class admissible.')
ADMISSION_LIMITS = {
    'fe712-grib1': 'The #211 classes. #359 reproduces the #202/#207 and #266 prepared GRIB1 files '
                   'byte for byte in the modern producer.',
    'fe712-grib2-eccodes-2.34.1': 'LSP, CP, SD and TCC of class od.',
    EA_CLASS: f'The {EA_FIELDS} observed fields of eight analyses on 6x6 points. Cloud water is not verified. '
              'Parts of the input are controlled values (#359).',
}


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


def load_receipts(qualification, index, root):
    """Read the complete receipt set; each role is bound to its one canonical artifact."""
    recorded, receipts = qualification['receipts'], {}
    require(set(recorded) == set(RECEIPTS), f'missing or unknown receipt: {sorted(set(recorded) ^ set(RECEIPTS))}')
    for name, path in RECEIPTS.items():
        require(recorded[name]['path'] == path, f'substituted receipt: {name}')
        require(path in index, f'missing receipt: {name}')
        content = (root / path).read_bytes().replace(b'\r\n', b'\n')
        require(hashlib.sha256(content).hexdigest() == recorded[name]['sha256'], f'changed receipt: {name}')
        receipts[name] = json.loads(content)
    return receipts


def audit_receipt_chain(receipts, recorded, selection, images):
    """The receipts name each other, so one replaced receipt disagrees with the rest."""
    build, probes = receipts['build_358'], receipts['impact_probes']
    admission, seed_runs = receipts['seed_admission_413'], receipts['seed_runs_413']
    instrument = probes['corpus']['instrument']
    bindings = {
        'environment': (selection.environment, probes['environment'], admission['environment'],
                        seed_runs['environment']),
        'source commit': (selection.pinned_commit, build['identity']['oracle_commit']),
        'reference pin': (recorded['reference_pin']['sha256'], probes['reference_manifest_sha256']),
        'environment manifest': (recorded['environment_manifest']['sha256'], admission['environment_manifest_sha256'],
                                 build['identity']['reference_manifest_sha256']),
        'fortran image': (images['fortran']['reference'], build['identity']['docker_image_reference']),
        'flex_extract image': (images['flex_extract']['reference'], probes['flex_extract_image']),
        'pristine build': (recorded['build_358']['sha256'], admission['pristine_build_sha256'],
                           probes['build']['receipt_sha256']),
        'pristine executable': (build['oracle_executable_sha256'], admission['pristine_executable_sha256'],
                                probes['build']['oracle_executable_sha256'], instrument['pristine_executable_sha256']),
        'instrument executable': (admission['instrument_executable_sha256'], instrument['oracle_executable_sha256']),
        'seed admission': (recorded['seed_admission_413']['sha256'], seed_runs['admission_sha256']),
    }
    for name, values in bindings.items():
        require(len(set(values)) == 1, f'receipts disagree on the {name}')


def qualified_environment(receipts, selection, images, root):
    """Derive the only acceptable identity block from the pins, the lock and the receipts."""
    producer = json.loads((root / 'reference/flex-extract.json').read_bytes())
    return {
        'id': selection.environment,
        'flexpart': {'version': selection.version, 'commit': selection.pinned_commit},
        'flex_extract': {'version': producer['version'], 'commit': producer['pinned_commit']},
        'execution_profile': receipts['environment_manifest']['execution_profile']['id'],
        'images': {name: {key: image[key] for key in ('reference', 'config_id')} for name, image in images.items()},
        'pristine_executable_sha256': receipts['build_358']['oracle_executable_sha256'],
        'seed_instrument_executable_sha256': receipts['seed_admission_413']['instrument_executable_sha256'],
    }


def accepted_classes(receipts, environment):
    """Admit what #357 accepts for the active reader, plus the EA fields that #360 observed."""
    accepted = [(row['producer_class'], row['producer_eccodes'], row['reader_eccodes'], 'grib2_matrix_357')
                for row in receipts['grib2_matrix_357']['combinations']
                if row['reader'] == environment and row['admission_11_2'] == 'ACCEPT']
    analyses = receipts['impact_probes']['ea_reader']['analyses'].values()
    require([entry['fields'] for entry in analyses] == [EA_FIELDS] * EA_ANALYSES
            and all(set(entry['input_sha256']) == {'grib1-rrint0', 'grib2-rrint0'} for entry in analyses),
            'EA reader evidence differs from its limit')
    routes = {route['id']: route for route in receipts['routes_359']['routes']}
    require(routes[EA_ROUTE]['status'] == 'QUALIFIED' and not routes[EA_ROUTE]['failed_checks'],
            'EA producer route is not qualified')
    eccodes = receipts['environment_manifest']['execution_profile']['build']['eccodes']
    return accepted + [(EA_CLASS, eccodes, eccodes, 'impact_probes')]


def rejected_classes(receipts, environment):
    """Refuse what #357 rejects or leaves open; #360 shows that the reader stops on RRINT 1."""
    matrix = receipts['grib2_matrix_357']
    usable = {row['producer_class'] for row in matrix['combinations']
              if row['reader'] == environment and row['admission_11_2'] == 'ACCEPT'}
    rejected = {}
    for row in matrix['combinations']:
        if row['admission_11_2'] == 'ACCEPT':
            continue
        if row['reader'] == environment:
            rejected[row['producer_class']] = ('REJECTED', GRIB2_OWNER)
        elif row['producer_class'] in usable:
            rejected[f"{row['producer_class']}-reader-{row['reader_eccodes']}"] = ('REJECTED', GRIB2_OWNER)
    for name, entry in matrix['classes_not_decided_here'].items():
        require(entry['admission_11_2'] == 'REJECT', f'undecided input class is admitted: {name}')
        rejected[name] = (entry['verdict'], GRIB2_OWNER)
    stop = receipts['impact_probes']['ea_reader']['rrint1']
    require(RRINT1_CLASS in rejected and stop.startswith('ERROR STOP') and stop.endswith(f'(#{RRINT1_DECISION})'),
            'RRINT 1 block without evidence')
    rejected[RRINT1_CLASS] = ('BLOCKED', RRINT1_OWNER)
    return [(name, *decision) for name, decision in rejected.items()]


def audit_input_classes(classes, receipts, environment):
    """The admissions follow from the receipts: none is added, lost, repeated or widened."""
    require(set(classes) == {'rule', 'related_issues', 'accepted', 'rejected'} and classes['rule'] == ADMISSION_RULE,
            'admission rule differs')
    for entry in classes['accepted']:
        require(set(entry) == {'id', 'producer_eccodes', 'reader_eccodes', 'receipt', 'limit'},
                'accepted input class with unknown or missing fields')
    accepted = [(entry['id'], entry['producer_eccodes'], entry['reader_eccodes'], entry['receipt'])
                for entry in classes['accepted']]
    require(sorted(accepted, key=repr) == sorted(accepted_classes(receipts, environment), key=repr),
            'accepted input classes differ from the receipts')
    require({entry['id']: entry['limit'] for entry in classes['accepted']} == ADMISSION_LIMITS,
            'limit of an accepted input class differs')
    for entry in classes['rejected']:
        require(set(entry) == {'id', 'status', 'owner_issue', 'reason'} and entry['reason'],
                'rejected input class with unknown or missing fields')
    rejected = [(entry['id'], entry['status'], entry['owner_issue']) for entry in classes['rejected']]
    require(sorted(rejected, key=repr) == sorted(rejected_classes(receipts, environment), key=repr),
            'rejected input classes differ from the receipts')


def audit_qualification(qualification, index, root=ROOT):
    """The decision must state exactly what the pins and the complete receipts prove."""
    require(qualification['schema'] == 'flexpart-gpu.reference-qualification.v1', 'unknown qualification schema')
    require(qualification['decision'] == 'QUALIFIED_WITH_RESTRICTIONS' and qualification['restrictions'],
            'qualification decision differs')
    selection = resolve_reference(root=root)
    receipts = load_receipts(qualification, index, root)
    images = load_lock(root, selection.environment)['images']
    audit_receipt_chain(receipts, qualification['receipts'], selection, images)
    require(qualification['environment'] == qualified_environment(receipts, selection, images, root),
            'qualification of another reference')
    audit_input_classes(qualification['input_classes'], receipts, selection.environment)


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
