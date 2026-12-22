#!/usr/bin/env python3
"""FLEXPART 11.2 seedable instrument, derived from a verified pristine build."""
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

import oracle_release_build as release

CONTRACT = "reference/oracle-stochastic-identity-11.2-v1.json"
KIND = "seedable-validation-oracle"
SEED_ENV = "FLEXPART_VALIDATION_SEED"
INITIAL_STATE_MARKER = "VALIDATION_RNG_INITIAL_STATE"
PATCH_FILES = {"src/random_mod.f90", "src/FLEXPART.f90"}
MAX_IDENTITY = 80


def contract(project, selection):
    path = project / CONTRACT
    data = json.loads(path.read_bytes())
    patch = project / data["validation_patch"]["file"]
    if (selection.version != "11.2" or data["version"] != 1
            or data["strategy"] != "flexpart-11.2-validation-seed-offset"
            or data["validation_patch"]["target_commit"] != selection.pinned_commit
            or release.sha256(patch) != data["validation_patch"]["sha256"]
            or data["execution_profile"] != {"id": "flexpart-11.2-single-thread", "version": 1,
                "manifest": "reference/flexpart-11.2.json"}
            or data["canonical_identity"]["minimum"] != 1
            or data["canonical_identity"]["maximum"] != MAX_IDENTITY
            or set(data["validation_patch"]["touched_files"]) != PATCH_FILES):
        raise ValueError("unqualified stochastic contract or patch")
    case = project / "fixtures/corpus/cases/WIND-UNI-002.json"
    fixture = project / "fixtures/corpus/fortran/WIND-UNI-002"
    inputs = {path.relative_to(fixture).as_posix(): release.sha256(path)
              for path in sorted(fixture.rglob("*")) if path.is_file()}
    if (release.sha256(case) != data["qualified_case_manifest_sha256"]
            or inputs != data["qualified_fixture_sha256"]):
        raise ValueError("the seedable instrument case inputs differ from qualification")
    return data, patch


def requested_state(value):
    """Map a requested identity to the state `validation_seed_offset()` applies.

    ``None`` is the pristine default. Only canonical decimal spellings in the
    qualified range are accepted, so no ambiguous request becomes a run.
    """
    offset = 0
    if value is not None:
        spelled = isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value)
        if not spelled and (type(value) is not int or value < 1):
            raise ValueError(f"unsupported stochastic identity: {value!r}")
        offset = int(value)
        if offset > MAX_IDENTITY:
            raise ValueError("11.2 stochastic identity outside qualified range")
    return {"requested_identity": offset or None, "offset": offset,
            "iseed1": [-(7 + offset)], "iseed2": [-(88 + offset)],
            "rannumb_table_idummy": -(320 + offset)}


# Integer replica of the ran3 initialization in random_mod.f90.
RAN3_MBIG = 1000000000
RAN3_MSEED = 161803398


def ran3_initial_table(idum: int) -> list:
    """Replicate the ran3 ma(55) table after initialization for seed ``idum``."""
    if not isinstance(idum, int) or isinstance(idum, bool) or idum >= 0:
        raise ValueError(
            f"ran3 initialization requires a negative integer seed, got {idum!r}")
    table = [0] * 55
    mj = (RAN3_MSEED - abs(idum)) % RAN3_MBIG
    table[54] = mj
    mk = 1
    for i in range(1, 55):
        # Fortran ii=mod(21*i,55) is in 1..54 here (21 and 55 are coprime and
        # i never reaches 55), so the 0-based index ii-1 is always in range.
        ii = (21 * i) % 55
        table[ii - 1] = mk
        mk = mj - mk
        if mk < 0:
            mk += RAN3_MBIG
        mj = table[ii - 1]
    for _ in range(4):
        for i in range(1, 56):
            value = table[i - 1] - table[(i + 30) % 55]
            if value < 0:
                value += RAN3_MBIG
            table[i - 1] = value
    return table


def state_proof():
    # The three disjoint seed families all initialize the same per-thread
    # ran3 table when a negative idum is used. Prove the finite domain.
    tables = {}
    for value in [None, *range(1, MAX_IDENTITY + 1)]:
        state = requested_state(value)
        for key, seed in (("iseed1", state["iseed1"][0]),
                          ("iseed2", state["iseed2"][0]),
                          ("rannumb", state["rannumb_table_idummy"])):
            table = tuple(ran3_initial_table(seed))
            if table in tables:
                raise ValueError("colliding initialization table")
            tables[table] = f"{key}:{value}"
    return {label: hashlib.sha256(json.dumps(table).encode()).hexdigest()
            for table, label in tables.items()}


def verify_applied(log, value):
    state = requested_state(value)
    expected = [state["iseed1"][0], state["iseed2"][0], state["rannumb_table_idummy"]]
    rows = re.findall(r"^VALIDATION_RNG_INITIAL_STATE\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s*$",
                      log, flags=re.MULTILINE)
    if len(rows) != 1 or list(map(int, rows[0])) != expected:
        raise ValueError("instrument did not report the requested initial state")
    return state


def instrument_identity(project, selection, pristine_metadata, pristine):
    _, patch = contract(project, selection)
    parent = pristine_metadata.parent
    parent_identity = pristine["identity"]
    if not release.valid_release(parent, parent_identity):
        raise ValueError("instrument requires intact pristine parent build")
    build_log = (parent / "build.log").read_text(encoding="utf-8")
    commands = [shlex.split(line) for line in build_log.splitlines()
                if line.startswith("gfortran ") and
                (line.endswith("random_mod.f90") or line.endswith("FLEXPART_build.f90")
                 or line.startswith("gfortran -o FLEXPART "))]
    if len(commands) != 3:
        raise ValueError("cannot identify qualified pristine compile/link commands")
    identity = {
        "oracle_kind": KIND,
        "pristine_build_sha256": release.sha256(pristine_metadata),
        "pristine_executable_sha256": pristine["oracle_executable_sha256"],
        "patch_sha256": release.sha256(patch),
        "contract_sha256": release.sha256(project / CONTRACT),
        "builder_sha256": release.text_sha256(Path(__file__)),
        "reference_version": selection.version,
        "oracle_commit": selection.pinned_commit,
        "docker_image_id": parent_identity["docker_image_id"],
        "compile_and_link_commands": commands,
    }
    return identity


def build_instrument(project, selection, checkout, pristine_metadata, pristine):
    _, patch = contract(project, selection)
    identity = instrument_identity(project, selection, pristine_metadata, pristine)
    parent = pristine_metadata.parent
    parent_identity = pristine["identity"]
    commands = identity["compile_and_link_commands"]
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    root = release.shared_cache(project) / "flexpart-11.2-seedable"
    directory = root / key
    with release.publication_lock(root / (key + ".lock")):
        if not directory.exists():
            stage = Path(tempfile.mkdtemp(dir=root, prefix=".build-"))
            recipe = r"""
git -c safe.directory=/source -C /source archive "$1" src | tar -xf -
find src -type f -print0 | sort -z | xargs -0 sha256sum > /published/source-before.sha256
git apply --check /patch
git apply /patch
find src -type f -print0 | sort -z | xargs -0 sha256sum > /published/source-after.sha256
cd src
cp /pristine/*.o /pristine/*.mod .
commit="$1"
shift
make -f makefile "GIT_VERSION=$commit" FLEXPART_build.f90
bash -eux /recipe
mkdir /published/artifacts
cp FLEXPART *.o *.mod /published/artifacts/
ldd FLEXPART | awk '/=> \// {print $3} /^[[:space:]]*\// {print $1}' |
    sort -u | xargs -r sha256sum > /published/libraries.sha256
"""
            recipe_path = stage / "compile.sh"
            recipe_path.write_bytes(("\n".join(shlex.join(c) for c in commands) + "\n").encode())
            command = ["docker", "run", "--rm", "--network", "none", "--workdir", "/tmp",
                       "--mount", release.bind(checkout, "/source"),
                       "--mount", release.bind(parent / "artifacts", "/pristine"),
                       "--mount", release.bind(patch, "/patch"),
                       "--mount", release.bind(recipe_path, "/recipe"),
                       "--mount", release.bind(stage, "/published", readonly=False),
                       identity["docker_image_id"], "bash", "-euo", "pipefail", "-c",
                       recipe, "--", selection.pinned_commit]
            with (stage / "build.log").open("wb") as stream:
                subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, check=True)
            artifacts = release.build_artifacts(stage / "artifacts/FLEXPART")
            original = pristine["artifacts_sha256"]
            changed = {name for name in artifacts if artifacts[name] != original.get(name)}
            if (set(artifacts) != set(original)
                    or not {"random_mod.o", "FLEXPART.o"} <= changed
                    or changed - {"random_mod.o", "FLEXPART.o", "random_mod.mod"}):
                raise ValueError(f"instrument changed unexpected build products: {changed}")
            source_changes = verify_source_changes(stage)
            record = {"identity": identity, "cache_key": key, "artifacts_sha256": artifacts,
                      "changed_products": sorted(changed),
                      "oracle_executable_sha256": release.sha256(stage / "artifacts/FLEXPART"),
                      "build_log_sha256": release.sha256(stage / "build.log"),
                      "source_changes": source_changes,
                      "source_before_sha256": release.sha256(stage / "source-before.sha256"),
                      "source_after_sha256": release.sha256(stage / "source-after.sha256"),
                      "linked_libraries": release.linked_libraries(stage)}
            if record["linked_libraries"] != pristine["linked_libraries"]:
                raise ValueError("instrument runtime libraries differ from pristine")
            (stage / "build.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            stage.rename(directory)
        record = validate_instrument(directory, identity, pristine)
    if release.verify_release(selection, checkout) != parent_identity["source"]:
        raise ValueError("pristine source changed during instrument build")
    return directory, record


def verify_source_changes(directory):
    before, after = ({name: sha for sha, name in (line.split(maxsplit=1) for line in
                      (directory / f"source-{phase}.sha256").read_text().splitlines())}
                     for phase in ("before", "after"))
    if set(before) != set(after) or {name for name in before if before[name] != after[name]} != PATCH_FILES:
        raise ValueError("unexpected source changes in seedable instrument")
    return {name: {"before": before[name], "after": after[name]} for name in sorted(PATCH_FILES)}


def validate_instrument(directory, identity, pristine):
    record = json.loads((directory / "build.json").read_bytes())
    executable = directory / "artifacts/FLEXPART"
    expected_key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    if (record["identity"] != identity or record["cache_key"] != directory.name
            or directory.name != expected_key
            or record["oracle_executable_sha256"] != release.sha256(executable)
            or record["oracle_executable_sha256"] == pristine["oracle_executable_sha256"]
            or record["artifacts_sha256"] != release.build_artifacts(executable)
            or record["build_log_sha256"] != release.sha256(directory / "build.log")
            or record["source_before_sha256"] != release.sha256(directory / "source-before.sha256")
            or record["source_after_sha256"] != release.sha256(directory / "source-after.sha256")
            or record["source_changes"] != verify_source_changes(directory)
            or record["linked_libraries"] != release.linked_libraries(directory)
            or record["linked_libraries"] != pristine["linked_libraries"]):
        raise ValueError("unknown or modified seedable instrument build")
    original = pristine["artifacts_sha256"]
    artifacts = record["artifacts_sha256"]
    changed = {name for name in artifacts if artifacts[name] != original.get(name)}
    if (set(original) != set(artifacts) or changed != set(record["changed_products"])
            or not {"random_mod.o", "FLEXPART.o"} <= changed
            or changed - {"random_mod.o", "FLEXPART.o", "random_mod.mod"}):
        raise ValueError("instrument changed unapproved object/module bytes")
    return record
