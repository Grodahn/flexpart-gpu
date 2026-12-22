#!/usr/bin/env python3
"""The one reviewed CI contract, ``docs/ci-contract.json``.

``workflows`` holds the SHA-256 of every workflow block and ``gate_script_sha256``
that of ``scripts/ci-gate.sh``. An unreviewed CI edit therefore fails; after an
intended edit, ``ci_contract.py --write`` renews these hashes for review. The other
entries are obligations. The tool never writes them, and check_ci_test_coverage.py
checks them against the workflows independently of any hash.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / 'docs/ci-contract.json'
SCHEMA = 'flexpart-gpu.ci-contract.v1'
GATE = 'scripts/ci-gate.sh'


def require(condition, message):
    """Reject an incomplete or changed contract instead of reporting success."""
    if not condition:
        raise ValueError(message)


def load():
    """Read the contract; another schema is an error."""
    document = json.loads(CONTRACT.read_text(encoding='utf-8'))
    require(document.get('schema') == SCHEMA, 'unknown CI contract schema')
    return document


def text_sha256(text):
    """Hash text with LF line ends, so that a Windows checkout agrees."""
    return hashlib.sha256(text.encode()).hexdigest()


def workflow_texts(root=ROOT):
    """Read every workflow; a new file is part of the contract."""
    return {path.relative_to(root).as_posix(): path.read_text(encoding='utf-8')
            for path in sorted((root / '.github/workflows').iterdir())}


def split_jobs(text):
    """Return the job blocks of one workflow by job id."""
    parts = re.split(r'^  ([\w-]+):\n', text.split('\njobs:\n', 1)[1], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def step_blocks(job):
    """Return the ordered (title, block) steps of one job."""
    blocks = re.split(r'^      - ', job.split('    steps:\n', 1)[1], flags=re.M)[1:]
    return [(block.splitlines()[0].removeprefix('name: '), block) for block in blocks]


def workflow_blocks(text):
    """Hash each block: the part before the jobs, each job header and each step."""
    return {'preamble': text_sha256(text.split('\njobs:\n', 1)[0]),
            'jobs': {job: {'header': text_sha256(body.split('    steps:\n', 1)[0]),
                           'steps': [[title, text_sha256(block)] for title, block in step_blocks(body)]}
                     for job, body in split_jobs(text).items()}}


def gate_sha256(root=ROOT):
    """Hash the gate script."""
    return text_sha256((root / GATE).read_text(encoding='utf-8'))


def check(texts, contract, gate=None):
    """Name the first block that differs from the reviewed contract."""
    require(set(texts) == set(contract['workflows']), 'the set of workflows differs from the CI contract')
    for path, text in texts.items():
        actual, expected = workflow_blocks(text), contract['workflows'][path]
        require(actual['preamble'] == expected['preamble'], f'{path}: triggers differ from the CI contract')
        require(set(actual['jobs']) == set(expected['jobs']), f'{path}: jobs differ from the CI contract')
        for job, blocks in expected['jobs'].items():
            found = actual['jobs'][job]
            require(found['header'] == blocks['header'], f'{path}: {job}: job header differs from the CI contract')
            titles = [title for title, _ in found['steps']]
            require(titles == [title for title, _ in blocks['steps']],
                    f'{path}: {job}: steps were added, removed or reordered')
            for (title, sha), (_, reviewed) in zip(found['steps'], blocks['steps']):
                require(sha == reviewed, f'{path}: {job}: step differs from the CI contract: {title}')
    require((gate or gate_sha256()) == contract['gate_script_sha256'], f'{GATE} differs from the CI contract')


def main():
    """Check the contract or renew its hashes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true', help='renew the block hashes after a reviewed edit')
    args = parser.parse_args()
    contract = load()
    if args.write:
        contract['workflows'] = {path: workflow_blocks(text) for path, text in workflow_texts().items()}
        contract['gate_script_sha256'] = gate_sha256()
        CONTRACT.write_text(json.dumps(contract, indent=1) + '\n', encoding='utf-8', newline='\n')
    try:
        check(workflow_texts(), contract)
    except ValueError as error:
        print(json.dumps({'state': 'FAIL', 'error': str(error)}))
        return 1
    print(json.dumps({'state': 'PASS', 'workflows': len(contract['workflows'])}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
