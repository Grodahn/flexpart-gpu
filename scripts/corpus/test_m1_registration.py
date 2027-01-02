"""Negative controls of the #292 registration: every change of the contract must fail."""
import copy
import itertools
import json
import math
import random
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m1_registration as registration  # noqa: E402
import m1_registration_binding as binding  # noqa: E402
import m1_registration_budget as budget  # noqa: E402

COMMITTED = registration.load(registration.FIXTURE / "registration.json")
# The text without an acceptance. Changes to it must fail on their own, not only through the acceptance hash.
DOCUMENT = registration.draft(COMMITTED)
FILE = "fixtures/etex/m1-registration-292-v1/registration.json"


def accepted(document=DOCUMENT, **changes):
    """A synthetic acceptance for the controls. It is never written to the fixture."""
    record = {"maintainer": "Grodahn", "url": "https://github.com/Grodahn/flexpart-gpu/issues/1#issuecomment-1",
              "registration_sha256": registration.registration_hash(document), "reviewed_revision": "0" * 40}
    return document | {"status": "ACCEPTED", "execution_authorized": True, "acceptance": record | changes}


def committed_as(document):
    """Let ``verify`` read another registration in place of the committed one."""
    original = registration.load
    path = registration.FIXTURE / "registration.json"
    return unittest.mock.patch.object(registration, "load", side_effect=lambda p: document if Path(p) == path else original(p))


# Bound sources that changed after the accepted execution (#446), with their reviewed file state. The accepted
# evidence belongs to the executed commit and stays valid. The current code may not run a registered case: that
# needs a new binding, its acceptance by the maintainer and new evidence. This record grants none of them.
CHANGED_AFTER_EXECUTION = {
    registration.PUBLICATION_SHADER: (
        None, "#693: The retired shader is absent from the checkout. Offline verification checks its original Git blob."),
    "scripts/corpus/m1_registration.py": (
        "56184fc1e1f475fc1e887d823c753612e9e9c1a7996b18ea8e89e9abb0284c20",
        "#693: Offline verification checks the retired publication shader against its registered digest."),
    "src/coords/mod.rs": (
        "95e75d12f63e486e2485d1bf4081a16b14388f5901ec5731c2dfe10c90a502d2",
        "#565: A release fraction that rounds to 1.0 becomes the start of the next cell. Every other position keeps "
        "its bits."),
    "src/particles/mod.rs": (
        "782d35c00236950bdbbed395f0b450564f1e6d4b1777c735307310d49d178799",
        "#640: A new particle starts with the reflection sign 1 instead of 0, as in 11.2. Only the turbulence kernels "
        "read this word, and the registered route runs none. Layout, position and mass are the same. "
        "Two comments now describe `turb_w` and the sign correctly."),
    "scripts/corpus/input_equivalence.py": (
        "8b9e0c408b633c23783173a483d96300518d7658c8f30efab0fea9a82a57e5d4",
        "#457: The compact retained comparison verifies its producer inputs and validator context. "
        "The existing M1 field audit and registered execution binding are preserved. "
        "#151: It names the weather profile of the revised PBL cases. Rules and all other reports are the same. "
        "#673: It takes in an evidence record if the caller supplies one. Without a record every report has the same bytes."),
    "scripts/corpus/generate_fortran_fixtures.py": (
        "c1dc105189cf31c54c690801887e73b96493acbd4695fe541b9ce3f79677f9ba",
        "#151 added generation of the corrected PBL cases. #684 selects those cases by default and "
        "keeps the restart illustration reproducible from its pinned source. M1 rendering is preserved."),
    "src/gpu/meteorology/shared_uv.rs": (
        "fa39884a3496582530133020bdc186e120a7d7c9f5ad97db279dcfab57e1b42b",
        "#473: The adoption of U and V takes the snapshot identity from its caller instead of hashing again. "
        "#475: It keeps the validated times of the series. "
        "#476: Library reads of the prepared buffers use the read-only access. "
        "#541: Adoption keeps metadata only. The scalar route creates its level planes when it samples. "
        "#586: The adoption reuses the validation proof of an immutable snapshot and still checks its field. "
        "#599: The error scope is a guard since the wgpu upgrade. "
        "#625: The query identity names the density if it is present. The values and identities of the winds are the same."),
    "src/gpu/meteorology/shared_w.rs": (
        "ca18bf1e461aad857ab3723e74cd505c4f38eb010eca476f1c14ee138808c1f2",
        "#473: The three components of a vector share one identity for each snapshot. "
        "#541: The metadata carry no values."),
    "src/simulation/timeloop/meteorology.rs": (
        "bc71c80c9cb532aee4066fb9e3ba424b08cd0f6eb862957927b73d6d77eddad9",
        "#473: The bracket keeps each snapshot reference together with its identity. "
        "#475: Steps resolve from the times that the bracket validated once. "
        "#476: An adopted bracket owns the device verdict on its prepared vector. "
        "#586: The bracket reuses the validation proof of each immutable snapshot and still checks U and V. "
        "#625: A bracket can also hold air density and its gradient. Without them its identity and resources are the same. "
        "#113: It can also hold the surface input of the PBL diagnosis, with the same rule, "
        "and records the diagnosis for the drivers. "
        "#667: It takes finished PBL grids of its two analyses instead of deriving them from surface fields. "
        "#113 P7: Comment only. Runs with turbulence can also take canonical weather alone. "
        "#643: A bracket can also hold the tropopause height, with the same rule: without it "
        "its identity and resources are the same."),
    "src/gpu/meteorology/era5_forward_tests.rs": (
        "07a5c8802518fc76b9d46cb1a67ba69f7f22999267d12db77a17c63579625550",
        "#471: The recorded shader list names the new sampler. No input admission changed. "
        "#476: The list also names the qualification kernel. "
        "#505: The list also names the shaders of the exact mass sums. "
        "#530, #511: It names the shaders of the completion counters and of the release. The expected trace has no "
        "publication. "
        "#599: Error scopes are guards since the wgpu upgrade. No check changed. "
        "#643: The list names the file with the height rule of the two Petterssen stages. No check changed."),
    "src/shaders/forward_mass_ledger.wgsl": (
        "c4aeb6384bb3e8ab7ff01c913b0a93e250faf7333db3d12d08d19ddbc5f7d4b9",
        "#505: The closure clauses and the tolerance are the same. They compare exact sums of the stored masses "
        "instead of rounded f32 sums. No particle value passes through this shader. "
        "#509: The expected stock follows from booked transfers instead of the previous observation. "
        "Clauses and tolerance are the same. "
        "#530: It refuses a step whose passes did not all run, or whose step before has no accepted audit. "
        "#511: It checks each slot in one population, and the exits against the booked stock. Same tolerance."),
    "src/gpu/meteorology.rs": (
        "501f48d0f05b1d11d9d1e485914e4762b49342f7ec7be54b8b1d667dc72e9ae4",
        "#471: One module declaration for the sampler. "
        "#475: A field keeps its validated times and selects its sources from them. "
        "#476: The scalar route reads the target heights through the read-only access. "
        "#486: Test builds count the complete snapshot hashes. "
        "#541: A source keeps its grid instead of a snapshot copy, and a prepared one has no level planes. "
        "#542: Two error variants. "
        "#553: New snapshot identities are binary, and the sample metadata name the scheme. "
        "#625: Air density and its gradient are further fields, only on request. No wind path changed. "
        "#647: One module declaration for their sampler. "
        "#113: The surface input of the PBL diagnosis is a further user of the upload, which takes the snapshot identity "
        "from its caller. Two error variants. No wind path changed."),
    "src/gpu/meteorology/resident.rs": (
        "06c4dde5c3d8b9af0837fc1263d2f5484ec9f1fc4f6b29e50ec3c450b7eaba56",
        "#471: The sample metadata has a function of its own, which the sampler shares. No dispatch changed. "
        "#476: The same read-only access. No dispatch changed. "
        "#541: The copy targets belong to one sample. Copies and dispatches are the same. "
        "#553: The sample metadata name the identity scheme. "
        "#599: Error scopes are guards since the wgpu upgrade. No dispatch changed. "
        "#113: Two owned forms of the query batch and its kernels were added for the turbulence. No existing line "
        "changed, and deterministic runs do not use them."),
    "src/meteorology/temporal.rs": (
        "394d8f45dadbeeb858bb9ce0ba29a13756e5951af6eea6f964e5edff846a7148",
        "#475: The checks and the time arithmetic are separate functions, so steps do not read the values again. "
        "Neither changed."),
    "src/gpu/temporal.rs": (
        "f43ad51bd2da715598e4407c0502f395e5f8008c16bb053823720abe887962a6",
        "#471: The validated blend weights can be read by the sampler. No existing function changed. "
        "#599: Error scopes are guards since the wgpu upgrade. A wait names its own submission. No kernel changed. "
        "#113: Device grids of the PBL diagnosis can be blended. No existing function changed."),
    "src/gpu/advection_resident.rs": (
        "28ab88b0ce2eb58b03ca83a0bf6f0b3f80d954bfbf980094a4ea71fd6f53549c",
        "#471: Both stages use one U/V/W sampler for the two bracketing levels. Control words, order of the stages, "
        "predictor, corrector and guard are the same. "
        "#476: The prepared winds are checked once per bracket, and each stage reads the verdict. "
        "#510: The status buffer belongs to the run and is not cleared in every step. No kernel changed. "
        "#530: The passes have one completion counter each. "
        "#511: The corrector writes into the one population. The order of the passes is the same. "
        "#538: Test builds can run the two position passes alone. "
        "#548: The large intermediate buffers belong to the run. Passes and their order are the same. "
        "#599: Error scopes are guards since the wgpu upgrade. No pass changed. "
        "#644: A step lends its heights and control words to the turbulence. No pass changed. "
        "#618: A run can select another order of the slots in the sampler. No existing function changed. "
        "#643: A run with turbulence has its own variants of the two Petterssen stages. A deterministic run keeps its "
        "stages, buffers and bindings; the height rule moved into a prepended file. "
        "#630: Tests and the feature of the timestep diagnostic can record passes around the two stages. Any other build "
        "compiles none of it."),
    "src/shaders/advection_predictor_query.wgsl": (
        "045150646f520aaba781e697dda0f3aaceea4658d25f5bf511bfc644afb9ee94",
        "#530: It counts its finished workgroups. "
        "#511: It writes an empty retirement record or the record of this step. "
        "#538: A fraction that rounds to 1.0 becomes the start of the next cell. Every other position keeps its bits. "
        "#548: The owner word also names the step. No arithmetic changed. "
        "#643: The height comes from a prepended function. Without turbulence it has the same arithmetic."),
    "src/shaders/advection_corrector.wgsl": (
        "550b080f55ed6a33a97660a24316b6d97c310c3627a3784198519911c0da39df",
        "#530: The same counter. "
        "#511: It updates the particle in place and writes nothing after a failure. "
        "#538: The same carry. "
        "#548: It checks that owner word. No arithmetic changed. "
        "#643: The same for its height."),
    "src/shaders/advection_step_guard.wgsl": (
        "8697363f6e2635b10acda482a9d7cbb43d823305fb651240a4af94f87bf105af",
        "#530: The same counter. "
        "#511: It ends every trajectory of the one population after a failure."),
    "src/simulation/timeloop/forward/operators.rs": (
        "396426ec509eb0a76808bc6acf481ac9dbb3011d84dfb62bb755fe3f81e13d95",
        "#471: The scalar sampling kernels are no longer built in every step. "
        "#476: The step passes the verdict of its bracket and reports its submission. "
        "#510: It also passes the status of the run. "
        "#511: Every operator works on the one population. "
        "#546: Dry and wet deposition take their resources from the enabled operator. Deterministic runs own none. "
        "#548: The first transport step allocates the reused buffers. "
        "#599: A step returns the index of its submission and fails if the device refuses it. No pass changed. "
        "#641: The turbulence step has no minimum height any more. Deterministic runs do not execute it. "
        "#644: The model top also applies after the turbulence. Deterministic runs do not execute this pass. "
        "#113: One function records the PBL diagnosis, also from canonical surface fields. The registered route runs no PBL diagnosis. It also "
        "samples the boundary-layer values of the turbulence before the transport. Deterministic runs record none of this. "
        "#643: A step with turbulence passes its length, random address and turbulent stages. A deterministic run passes none. "
        "#630: Tests and the feature of the timestep diagnostic can replace the turbulence of a step. Any other build "
        "compiles none of it, and the order of its passes is the same."),
    "src/gpu/shared_height.rs": (
        "a0adabaeee903c08c3fed671b4aaf33505575cc769d954efd9bb40fe2a3e05ea",
        "#476: The prepared buffers record whether a raw handle was lent. Kernel, inputs and values are the same. "
        "#486: The upload takes the snapshot identity from its source instead of hashing again. "
        "#542: The native upload can be released after a proven completion. A preparation from it then fails. "
        "#571: The lanes are written plane by plane. Their order, bits and digest are the same. "
        "#586: The upload reuses the validation proof of an immutable snapshot and still checks its fields. "
        "#599: Error scopes are guards since the wgpu upgrade. Kernel, inputs and values are the same."),
    "src/gpu/shared_height_w.rs": (
        "e2d920702a1824071582136f0a85d4448dcbd328ce331d69590a2b1b28601e2f",
        "#476: The same record for W. Kernels, inputs and values are the same. "
        "#486: The same source of the snapshot identity as for U and V. "
        "#542: The release checks the U/V and W status of every column first. Passes and bindings are the same. "
        "#571: The lanes are written plane by plane, as for U and V. "
        "#599: Error scopes are guards since the wgpu upgrade. Kernels, inputs and values are the same."),
    "src/gpu/meteorology/transport_boundary.rs": (
        "84b902bba59a76ad723a7a0abbf400e195ba246a393cf10083d0f8de7dbae14d",
        "#476: The size check reads the target heights through the read-only access."),
    "src/gpu/horizontal.rs": (
        "1b18d869d50375d3214444f68f8540e217ae2aeb84996ce1a5945ff96fcecf72",
        "#599: Error scopes are guards since the wgpu upgrade. A wait names its own submission. Kernel, inputs and values are the same."),
    "src/gpu/meteorology/era5_frozen_wind_tests.rs": (
        "452936ac858e27f76ff01030890588146b1c92c0aae8a7fcfbbad538b6fde096",
        "#599: Error scopes are guards since the wgpu upgrade. No check changed."),
    "src/gpu/vertical/pipeline.rs": (
        "93634d4551193513f16aa4f9e312fabdde70be5a4f59c49e10e49f8388f29494",
        "#599: Error scopes are guards since the wgpu upgrade. No kernel changed."),
}

# Counted kernels in the list above. Their operation order enters the registered bounds. The position arithmetic
# and its order are the same, and the five device observations of #446 are bit-identical (#511). This record admits
# nothing: a new binding still needs a new ``collect`` of the evidence.
COUNTED_KERNELS_CHANGED_AFTER_EXECUTION = {
    "src/shaders/advection_predictor_query.wgsl", "src/shaders/advection_corrector.wgsl"}

# Recorded shaders that the registration cannot bind, because they are younger. A registered run rejects their report.
SHADERS_AFTER_EXECUTION = {"src/shaders/shared_height_wind_sample.wgsl",  # #471
                           "src/shaders/shared_height_wind_qualification.wgsl",  # #476
                           "src/shaders/exact_mass_sum.wgsl",  # #505
                           "src/shaders/forward_mass_partial.wgsl",  # #505
                           "src/shaders/forward_mass_combine.wgsl",  # #505
                           "src/shaders/pass_completion.wgsl",  # #530
                           "src/shaders/transport_particle_query.wgsl",  # #530
                           "src/shaders/forward_release.wgsl",  # #511
                           "src/shaders/mean_wind_height.wgsl"}  # #643

# The #270 route stopped running this shader in #511. Its binding remains in Git after #693.
SHADERS_RETIRED_AFTER_EXECUTION = {registration.PUBLICATION_SHADER}


def registered_sources():
    """A checkout that still holds every bound source, to test the later conditions of an execution."""
    return unittest.mock.patch.object(registration, "source_hash", side_effect=lambda path: DOCUMENT["bound_sources"][path])


class RegistrationTest(unittest.TestCase):
    def rejected(self, change, reason):
        document = copy.deepcopy(DOCUMENT)
        change(document)
        with self.assertRaisesRegex(ValueError, reason):
            registration.validate(document)

    def test_committed_registration_is_derived_from_its_evidence(self):
        self.assertEqual(registration.verify(), COMMITTED)
        registration.validate(DOCUMENT)

    def test_archived_publication_shader_rejects_missing_object_and_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*args):
                return subprocess.run(
                    ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
                    cwd=root, check=True, capture_output=True,
                ).stdout

            git("init", "-q")
            shader = root / registration.PUBLICATION_SHADER
            shader.parent.mkdir(parents=True)
            source = f"{registration.PUBLICATION_REVISION}:{registration.PUBLICATION_SHADER}"
            shader.write_bytes(registration.git_bytes("cat-file", "blob", source))
            with unittest.mock.patch.object(registration, "ROOT", root):
                with self.assertRaisesRegex(ValueError, "cannot read historical M1 shader"):
                    registration.verify()
                git("add", registration.PUBLICATION_SHADER)
                tree = git("write-tree").decode().strip()
                replacement = git("commit-tree", tree, "-m", "Untrusted replacement").decode().strip()
                git("update-ref", f"refs/replace/{registration.PUBLICATION_REVISION}", replacement)
                self.assertEqual(git("cat-file", "blob", source), shader.read_bytes())
                with self.assertRaisesRegex(ValueError, "cannot read historical M1 shader"):
                    registration.verify()

    def test_archived_publication_shader_rejects_changed_git_bytes(self):
        source = f"{registration.PUBLICATION_REVISION}:{registration.PUBLICATION_SHADER}"
        contents = registration.git_bytes("cat-file", "blob", source)
        with unittest.mock.patch.object(registration, "git_bytes", return_value=contents + b"\n") as read:
            with self.assertRaisesRegex(ValueError, "historical M1 shader hash mismatch"):
                registration.verify()
        read.assert_called_once_with("--no-replace-objects", "--no-lazy-fetch", "cat-file", "blob", source)

    def test_archived_publication_shader_rejects_another_digest(self):
        document = copy.deepcopy(COMMITTED)
        document["bound_sources"][registration.PUBLICATION_SHADER] = "0" * 64
        with self.assertRaisesRegex(ValueError, "historical M1 shader hash mismatch"):
            registration.check_archived_publication_shader(document)

    def test_execution_rejects_missing_checkout_shader_even_with_historical_object(self):
        def live_hash(path):
            if path == registration.PUBLICATION_SHADER:
                raise FileNotFoundError(path)
            return DOCUMENT["bound_sources"][path]

        with unittest.mock.patch.object(registration, "source_hash", side_effect=live_hash):
            with self.assertRaisesRegex(ValueError, "changed bound sources: .*forward_mass_commit"):
                registration.verify(for_execution=True)

    def test_execution_needs_maintainer_acceptance(self):
        with registered_sources(), committed_as(DOCUMENT), self.assertRaisesRegex(ValueError, "BLOCKED: no maintainer acceptance"):
            registration.verify(for_execution=True, identity=DOCUMENT["execution_identity"])
        changed = accepted()
        changed["cases"] = copy.deepcopy(changed["cases"])
        changed["cases"][0]["stages"][1]["corrector"]["budget"]["east_m"] *= 1.01
        with self.assertRaisesRegex(ValueError, "acceptance of another registration"):
            registration.validate(changed)
        self.rejected(lambda d: d.update(execution_authorized=True), "without maintainer acceptance")
        with self.assertRaisesRegex(ValueError, "acceptance of another registration"):
            registration.validate(accepted(registration_sha256="0" * 64))

    def test_acceptance_names_a_maintainer_record(self):
        registration.validate(accepted())
        for change in ({"maintainer": "x"}, {"url": "https://github.com/Grodahn/flexpart-gpu/pull/297"},
                       {"url": "https://example.org/#issuecomment-1"}, {"reviewed_revision": "main"}):
            with self.assertRaisesRegex(ValueError, "without a maintainer record"):
                registration.validate(accepted(**change))
        # The acceptance of #297 names no revision, and its hash belongs to the replaced text.
        old = registration.load(registration.FIXTURE / registration.SUPERSEDED["path"])["acceptance"]
        with self.assertRaisesRegex(ValueError, "incomplete maintainer acceptance"):
            registration.validate(DOCUMENT | {"status": "ACCEPTED", "execution_authorized": True, "acceptance": old})

    def test_acceptance_needs_an_earlier_reviewed_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*arguments):
                return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-C", folder, *arguments],
                                      check=True, capture_output=True, text=True).stdout.strip()

            def commit(document, message="state"):
                (root / FILE).parent.mkdir(parents=True, exist_ok=True)
                (root / FILE).write_bytes(registration.encode(document))
                git("add", "-A")
                git("commit", "-q", "-m", message)
                return git("rev-parse", "HEAD")
            git("init", "-q")
            other = commit(DOCUMENT | {"issue": 1})
            reviewed = commit(DOCUMENT)
            self_accepted = commit(accepted(reviewed_revision=reviewed))
            git("checkout", "-q", "-b", "side", other)
            # Another message: an equal commit in the same second would have the reviewed hash.
            side = commit(DOCUMENT, "side")
            git("checkout", "-q", "--detach", self_accepted)
            with unittest.mock.patch.multiple(registration, ROOT=root, FIXTURE=(root / FILE).parent):
                registration.check_reviewed_revision(accepted(reviewed_revision=reviewed))
                for revision, reason in ((other, "holds another registration"), (self_accepted, "holds another registration"),
                                         (side, "not an ancestor"), ("0" * 40, "not an ancestor")):
                    with self.assertRaisesRegex(ValueError, reason):
                        registration.check_reviewed_revision(accepted(reviewed_revision=revision))

    def test_bound_sources(self):
        with unittest.mock.patch.object(registration, "source_hash", return_value="0" * 64):
            with self.assertRaisesRegex(ValueError, "changed bound sources"):
                registration.verify(for_execution=True)
        current = DOCUMENT["bound_sources"].__getitem__
        for paths in binding.SOURCES.values():
            with unittest.mock.patch.object(registration, "source_hash",
                                            side_effect=lambda p, one=paths[0]: "0" * 64 if p == one else current(p)):
                with self.assertRaisesRegex(ValueError, re.escape(f"changed bound sources: ['{paths[0]}']")):
                    registration.verify(for_execution=True)
        self.assertEqual(len(set(binding.BOUND_SOURCES)), len(binding.BOUND_SOURCES))
        # The evidence and the binding must name the same probe sources.
        files = registration.fixture_files()
        bound = json.loads(files["binding.json"])
        bound["sources"][binding.PROBE_SOURCES[0]] = "0" * 64
        with self.assertRaisesRegex(ValueError, "did not produce the evidence"):
            registration.derive(files | {"binding.json": registration.encode(bound)})
        bound["sources"].popitem()
        with self.assertRaisesRegex(ValueError, "incomplete source binding"):
            registration.derive(files | {"binding.json": registration.encode(bound)})

    def test_changed_bound_sources_are_recorded_and_block_a_new_execution(self):
        current = {path: registration.source_hash(path) if (registration.ROOT / path).is_file() else None
                   for path in binding.BOUND_SOURCES}
        changed = {path: sha for path, sha in current.items() if sha != DOCUMENT["bound_sources"][path]}
        self.assertEqual(changed, {path: sha for path, (sha, _) in CHANGED_AFTER_EXECUTION.items()})
        self.assertEqual(set(changed) & set(binding.PROBE_SOURCES), COUNTED_KERNELS_CHANGED_AFTER_EXECUTION)
        registration.verify()
        if changed:
            with self.assertRaisesRegex(ValueError, re.escape(f"changed bound sources: {list(changed)}")):
                registration.verify(for_execution=True, identity=copy.deepcopy(DOCUMENT["execution_identity"]))

    def test_only_reviewed_source_changes_are_admitted(self):
        reviewed = binding.REVIEWED_CHANGES
        old, new = (lambda p: reviewed[p]["evidence_sha256"]), (lambda p: reviewed[p]["bound_sha256"])
        binding.check_reviewed_changes(list(reviewed), old, new)
        path = next(iter(reviewed))
        for changed in ([*reviewed, "src/gpu/vertical/encode.rs"], [p for p in reviewed if p != path]):
            with self.assertRaisesRegex(ValueError, "changed after its run"):
                binding.check_reviewed_changes(changed, old, new)
        with self.assertRaisesRegex(ValueError, f"unreviewed change of {path}"):
            binding.check_reviewed_changes(list(reviewed), old, lambda p: "0" * 64 if p == path else new(p))
        probe = binding.PROBE_SOURCES[0]
        with unittest.mock.patch.dict(reviewed, {probe: reviewed[path]}):
            with self.assertRaisesRegex(ValueError, "a probe source needs new evidence"):
                binding.check_reviewed_changes(list(reviewed), old, new)
        files = registration.fixture_files()
        bound = json.loads(files["binding.json"])
        bound["sources"][path] = "0" * 64
        with self.assertRaisesRegex(ValueError, "not in its reviewed state"):
            registration.derive(files | {"binding.json": registration.encode(bound)})
        self.assertEqual(DOCUMENT["reviewed_source_changes"], reviewed)

    def test_every_recorded_shader_is_bound(self):
        text = (registration.ROOT / "src/gpu/meteorology/era5_forward_tests.rs").read_text(encoding="utf-8")
        names = re.findall(r'"(\w+)"', text.split("hash_shaders!(\n")[1].split(")")[0])
        self.assertEqual(len(names), 17 + len(SHADERS_AFTER_EXECUTION) - len(SHADERS_RETIRED_AFTER_EXECUTION))
        self.assertEqual({f"src/shaders/{name}.wgsl" for name in names} - SHADERS_AFTER_EXECUTION,
                         {path for path in binding.BOUND_SOURCES if path.endswith(".wgsl")} - SHADERS_RETIRED_AFTER_EXECUTION)

    def test_execution_identity(self):
        expected = DOCUMENT["execution_identity"]
        with registered_sources(), committed_as(accepted()), unittest.mock.patch.object(registration, "check_reviewed_revision"):
            registration.verify(for_execution=True, identity=copy.deepcopy(expected))
            with self.assertRaisesRegex(ValueError, "BLOCKED: no observed execution identity"):
                registration.verify(for_execution=True)
        case = "M1-ERA5-PREC-292-D"
        changes = {
            "original.oracle_executable_sha256": "0" * 64, "original.revision": "0" * 40,
            "original.build_profile.effective_fortran_flags": "-O2", "original.build_profile.make_arguments": ["eta=yes"],
            "original.execution_profile.runtime_environment.OMP_NUM_THREADS": "2",
            "candidate.adapter_class": "software_gpu", "candidate.x_scaling": "FixedRunScale",
            "candidate.control_words.y_scale": "0x3816b62c", "candidate.control_words.dt": "0x44160000",
            "candidate.control_words.forward_exits": 0, "candidate.control_words.nx": 66,
            "prepared.heights_sha256": "0" * 64, "prepared.candidate_sha256": ["0" * 64] * 3,
            "prepared.envelope_sha256": expected["prepared"]["envelope_sha256"][::-1],
            f"cases.{case}.support_sha256": "0" * 64, f"cases.{case}.steps": 10, f"cases.{case}.dt_s": 600,
            f"cases.{case}.options_sha256.COMMAND": "0" * 64, f"cases.{case}.release_words.pos_x": "0x3f000001",
            f"cases.{case}.start_epoch_s": float(expected["cases"][case]["start_epoch_s"])}
        for path, value in changes.items():
            observed = copy.deepcopy(expected)
            *parents, key = path.split(".")
            target = observed
            for name in parents:
                target = target[name]
            self.assertIn(key, target)
            target[key] = value
            with self.assertRaisesRegex(ValueError, re.escape(f"another execution identity: ['identity.{path}']")):
                binding.admit(expected, observed)
            del target[key]
            with self.assertRaisesRegex(ValueError, "another execution identity"):
                binding.admit(expected, observed)
        with self.assertRaisesRegex(ValueError, "identity.note"):
            binding.admit(expected, expected | {"note": "x"})

    def test_run_options_reproduce_the_qualified_run(self):
        """The same derivation gives the #320 files byte for byte, apart from the older case name."""
        files = registration.run_options("template", registration.load(registration.TEMPLATE))
        files["RELEASES"] = files["RELEASES"].replace("M1-ERA5-DET-320", "M1-ERA5-DET-277")
        qualified = registration.load(registration.REFERENCE / "preflight-11.2.json")["staged_options_sha256"]
        self.assertEqual({key: registration.sha256(text.encode()) for key, text in files.items()}, qualified)

    def test_superseded_registration(self):
        """The accepted #297 text stays, and none of its cases or limits changed."""
        registration.check_superseded(DOCUMENT)
        self.assertNotEqual(registration.registration_hash(DOCUMENT), registration.SUPERSEDED["registration_sha256"])
        for change in (lambda d: d["cases"][0]["maximum_budget"]["corrector"].update(east_m=1.0),
                       lambda d: d["cases"][3]["stages"][9]["exit"].update(margin_grid=0.2),
                       lambda d: d["arithmetic"].update(tube_margin_per_step=[1e-4, 5e-5, 0.02])):
            document = copy.deepcopy(DOCUMENT)
            change(document)
            with self.assertRaisesRegex(ValueError, "superseded.*changed value"):
                registration.check_superseded(document)

    def test_report_offers_the_committed_text(self):
        report = (registration.ROOT / "docs/research/m1-trajectory-registration-292.md").read_text(encoding="utf-8")
        for value in (registration.registration_hash(DOCUMENT), registration.SUPERSEDED["registration_sha256"]):
            self.assertIn(f"`{value}`", report)

    def test_exit_stage(self):
        """D leaves with a proven pad. E, the same release two cells farther west, stays."""
        step = DOCUMENT["cases"][3]["stages"][9]
        self.assertGreater(step["exit"]["margin_grid"], 0.128)
        for defect, pad in zip(step["exit"]["local_defect_native"], step["exit"]["tube_margin_native"]):
            self.assertTrue(0.0 < defect < pad / 10)
        self.assertGreater(min(step["exit"]["clearance_of_other_boundaries"].values()), 10.0)
        self.assertIsNone(DOCUMENT["cases"][4]["fate"]["exit"])
        self.rejected(lambda d: d["cases"][3]["stages"][9]["exit"].update(local_defect_native=[0.0] * 3), "changed value")
        self.rejected(lambda d: d["cases"][3]["stages"][9]["exit"].pop("clearance_of_other_boundaries"), "missing, extra")

    def test_case_inventory(self):
        self.rejected(lambda d: d["cases"].append(copy.deepcopy(d["cases"][0])), "duplicate case id")
        self.rejected(lambda d: d["cases"].pop(0), "wrong length")
        self.rejected(lambda d: d["cases"].pop(3), "crossing and noncrossing controls")
        self.rejected(lambda d: d["scope"].update(lanes=17), "wrong lane inventory")
        self.rejected(lambda d: d["cases"][0]["release"].update(lon_deg=-1.5), "release.lon_deg: changed value")
        self.rejected(lambda d: d["cases"][0]["manifest"].update(sha256="0" * 64), "manifest.sha256: changed value")

    def test_inputs(self):
        self.rejected(lambda d: d["cases"][1]["input_equivalence"].update(verdict="INPUT_EQUIVALENCE_NOT_DEMONSTRATED"),
                      "inputs are not equivalent")
        self.rejected(lambda d: d["cases"][1]["stages"][0].update(members=["1994102321", "1994102403"]), "changed value")
        self.rejected(lambda d: d["cases"][1]["support"].update(sha256="0" * 64), "support.sha256: changed value")
        self.rejected(lambda d: d["evidence"].pop("samples/candidate.f32"), "missing, extra or reordered fields")

    def test_stages(self):
        self.rejected(lambda d: d["cases"][2]["stages"].pop(3), "missing or duplicate step")
        self.rejected(lambda d: d["cases"][2]["stages"].pop(), "missing step")
        self.rejected(lambda d: d["cases"][2]["stages"][3].pop("predictor"), "missing predictor")
        self.rejected(lambda d: d["cases"][2]["stages"][3].update(epoch_s=0), "changed value")

    def test_budgets(self):
        def corrector(document):
            return document["cases"][0]["stages"][1]["corrector"]
        for value in (math.nan, math.inf, 0.0, -1.0, None):
            self.rejected(lambda d, v=value: corrector(d)["budget"].update(east_m=v), "not finite and positive")
        self.rejected(lambda d: corrector(d)["budget"].pop("east_m"), "wrong budget units")
        self.rejected(lambda d: corrector(d)["budget"].update(east_km=corrector(d)["budget"].pop("east_m")), "wrong budget units")
        self.rejected(lambda d: corrector(d)["budget"].update(east_m=100.0), "exceeds the scientific ceiling")
        self.rejected(lambda d: corrector(d)["budget"].update(east_m=corrector(d)["budget"]["east_m"] * 1.001),
                      "budget.east_m: changed value")
        self.rejected(lambda d: d["cases"][0]["scientific_ceiling"].update(east_m=1e9), "scientific_ceiling.east_m: changed value")

    def test_fate(self):
        self.rejected(lambda d: d["cases"][3]["fate"].update(exit=None), "crossing and noncrossing controls")
        self.rejected(lambda d: d["cases"][3]["fate"]["exit"].update(step=9), "unproven fate")
        self.rejected(lambda d: d["cases"][4]["fate"].update(exit={"step": 12, "stage": "corrector", "edge": "east"}),
                      "unproven fate")
        self.rejected(lambda d: d["cases"][3]["fate"]["final_mass_kg"].update(airborne=16), "changed value")

    def test_handoff_and_exclusions(self):
        self.rejected(lambda d: d["handoff"]["candidate"].pop("backend"), "missing, extra or reordered fields")
        self.rejected(lambda d: d["excluded_envelope"].pop(), "wrong length")
        self.rejected(lambda d: d["scope"]["grid_scales_per_m"].update(y_binary32="0x3816b62c"), "changed value")
        self.rejected(lambda d: d["bound_sources"].update({registration.BOUND_SOURCES[0]: "0" * 64}), "changed value")

    def test_missing_or_changed_evidence(self):
        files = registration.fixture_files()
        with self.assertRaisesRegex(ValueError, "missing evidence"):
            registration.fixture_files(registration.FIXTURE / "absent")
        short = files | {"fields/A.f32": files["fields/A.f32"][:-4]}
        with self.assertRaisesRegex(ValueError, "incomplete field extract"):
            registration.derive(short)
        values = registration.floats(files["samples/candidate.f32"])
        values[0] += 1.0
        with self.assertRaisesRegex(ValueError, "exceeds its rounding bound"):
            registration.derive(files | {"samples/candidate.f32": values.tobytes()})
        points = files["samples/points.bin"]
        with self.assertRaisesRegex(ValueError, "incomplete point list"):
            registration.derive(files | {"samples/points.bin": points[:-32]})


class BudgetTest(unittest.TestCase):
    """The recurrence on analytical fields with known behaviour."""

    HEIGHTS = [0.0, 100.0, 200.0, 300.0]
    SCALE = [180.0 / (0.25 * budget.EARTH_RADIUS_M * math.pi)] * 2
    COSINE = {"candidate_relative": 6e-7, "original_relative": 1e-7}
    PAD = (5e-5, 5e-5, 0.02)

    def fields(self, wind, shift=0.0, east=0, north=10):
        shape, origin = (8, 8, 4), (east, north, 0)
        nodes = [(i, j, k) for k in range(4) for j in range(8) for i in range(8)]
        def table(offset):
            return {(m, c): [wind(*node)[c] + offset for node in nodes] for m in range(3) for c in range(3)}
        return budget.Fields(self.HEIGHTS, origin, shape, table(0.0), table(shift), self.SCALE)

    def rows(self, fields, release=(3.5, 13.5, 150.0), steps=3, pad=PAD):
        return budget.case_budget(fields, release, steps, 900, 0, pad, self.COSINE)

    def test_uniform_wind_accumulates_only_local_defects(self):
        rows = self.rows(self.fields(lambda i, j, k: (0.0, 5.0, 0.0)))
        last = rows[-1]["corrector"][1]
        self.assertAlmostEqual(last, sum(row["local_corrector"][1] for row in rows), delta=1e-6 * last)
        middle = sum(rows[-1]["corrector_box"][1]) / 2
        self.assertAlmostEqual(middle, 13.5 + 3 * 900 * 5.0 * self.SCALE[1], places=9)

    def test_error_grows_with_the_wind_gradient(self):
        calm = self.rows(self.fields(lambda i, j, k: (0.0, 5.0, 0.0)))
        shear = self.rows(self.fields(lambda i, j, k: (0.0, 5.0 + 0.8 * (j - 3), 0.0)))
        self.assertEqual([round(v, 9) for v in shear[0]["current_sampling"][1]["gradient"]], [0.0, 0.8, 0.0])
        self.assertGreater(shear[-1]["corrector"][1], calm[-1]["corrector"][1])

    def test_bound_contains_a_perturbed_candidate(self):
        """Integrate both fields in real arithmetic: the budget must contain their distance."""
        shift = 1e-3
        fields = self.fields(lambda i, j, k: (4.0 + 0.3 * j, 5.0 + 0.2 * i - 0.1 * j, 0.01 * k), shift)
        pad = (1e-3, 1e-3, 1.0)
        rows = budget.case_budget(fields, (3.5, 13.5, 150.0), 3, 900, 0, pad, self.COSINE)

        def step(table, q):
            def wind(p):
                return [budget.ideal(fields, table, 0, 0, p, c) for c in range(3)]
            def scale(y):
                return self.SCALE[0] / math.cos((y * 0.25 + 43.0) * budget.PI180)
            w0 = wind(q)
            p = [q[0] + 900 * w0[0] * scale(q[1]), q[1] + 900 * w0[1] * self.SCALE[1], q[2] + 900 * w0[2]]
            w1 = wind(p)
            return [p[0] + 450 * (w1[0] - w0[0]) * scale(p[1]), p[1] + 450 * (w1[1] - w0[1]) * self.SCALE[1],
                    p[2] + 450 * (w1[2] - w0[2])]
        a = b = (3.5, 13.5, 150.0)
        for row in rows:
            a, b = step(fields.original, a), step(fields.candidate, b)
            for axis in range(3):
                self.assertLessEqual(abs(a[axis] - b[axis]), row["corrector"][axis])
                self.assertGreater(abs(a[axis] - b[axis]), 0.2 * row["corrector"][axis])

    def test_boundaries_fail_closed(self):
        still = self.fields(lambda i, j, k: (0.0, 0.0, 0.0), east=57)
        with self.assertRaisesRegex(ValueError, "leaves the horizontal grid"):
            self.rows(still, (63.99998, 13.5, 150.0))
        with self.assertRaisesRegex(ValueError, "ground"):
            self.rows(self.fields(lambda i, j, k: (0.0, 0.0, -0.2)))
        with self.assertRaisesRegex(ValueError, "outside the support"):
            self.rows(self.fields(lambda i, j, k: (0.0, 60.0, 0.0)))
        fast = self.fields(lambda i, j, k: (20.0, 0.0, 0.0), east=57)
        self.assertEqual(self.rows(fast, (63.5, 13.5, 150.0))[-1]["exit"], "east_predictor")

    def test_exit_needs_a_sufficient_pad(self):
        """The box beyond the edge proves nothing while the pad is below the local defect."""
        fast = self.fields(lambda i, j, k: (20.0, 0.0, 0.0), east=57)
        release = (63.5, 13.5, 150.0)
        [row] = self.rows(fast, release)
        self.assertEqual(row["exit"], "east_predictor")
        self.assertGreater(row["exit_margin"], 0.1)
        for axis, defect in enumerate(row["local_predictor"]):
            for factor, admitted in ((1.01, True), (0.99, False)):
                pad = tuple(defect * factor if n == axis else value for n, value in enumerate(self.PAD))
                if admitted:
                    self.assertEqual(self.rows(fast, release, pad=pad)[0]["exit"], "east_predictor")
                    continue
                with self.assertRaisesRegex(ValueError, "local predictor defect exceeds the tube pad"):
                    self.rows(fast, release, pad=pad)

    def test_registered_exit_needs_a_sufficient_pad(self):
        """Step 10 of D alone, with the committed winds: only the terminal defect can fail here."""
        files = registration.fixture_files()
        receipt = json.loads(files["receipt.json"])
        evidence = registration.Evidence(receipt, registration.floats(files["geometry.f32"]))
        block = receipt["support"]["D"]
        fields = registration.fields_for(evidence, block["origin"], block["shape"], files["fields/D.f32"])
        last = registration.budget_rows("D", fields, evidence.cosine)[-1]

        def terminal(pad):
            return budget.step_budget(fields, last["current_box"], [0.0] * 3, last["bracket"], last["offset_s"], 900,
                                      pad, evidence.cosine)
        self.assertEqual(terminal(registration.PAD)["exit_margin"], last["exit_margin"])
        with self.assertRaisesRegex(ValueError, "local predictor defect exceeds the tube pad"):
            terminal((1e-6, 5e-5, 0.02))

    def test_exit_reads_no_endpoint_wind(self):
        fast = self.fields(lambda i, j, k: (20.0, 0.0, 0.0), east=57)
        with unittest.mock.patch.object(fast, "view", wraps=fast.view) as view:
            self.rows(fast, (63.5, 13.5, 150.0))
        self.assertEqual([call.args[2] for call in view.call_args_list], [0])

    def test_competing_boundaries_block_the_exit(self):
        def rows(wind, release=(63.5, 13.5, 150.0), north=10):
            return self.rows(self.fields(lambda i, j, k: wind, east=57, north=north), release)
        for wind in ((20.0, 0.0, -0.2), (20.0, 0.0, 0.2)):
            with self.assertRaisesRegex(ValueError, "ground or the model top"):
                rows(wind)
        with self.assertRaisesRegex(ValueError, "another edge competes"):
            rows((20.0, 60.0, 0.0), (63.5, 39.5, 150.0), north=33)
        with self.assertRaisesRegex(ValueError, "another edge competes"):
            rows((20.0, -60.0, 0.0), (63.5, 0.5, 150.0), north=0)
        # The box must lie completely beyond the inclusive edge, not only touch it.
        fields = self.fields(lambda i, j, k: (0.0, 0.0, 0.0), east=57)
        inside = ((13.0, 13.0), (100.0, 110.0))
        self.assertEqual(budget.horizontal_fate(fields, [(64.0, 64.1), *inside]), "east")
        self.assertIsNone(budget.horizontal_fate(fields, [(63.0, math.nextafter(64.0, 0.0)), *inside]))
        for box in ((63.9, 64.0), (math.nextafter(64.0, 0.0), 64.1), (-0.1, 0.1)):
            with self.assertRaisesRegex(ValueError, "leaves the horizontal grid"):
                budget.horizontal_fate(fields, [box, *inside])

    def test_ceiling_bounds_fractions_and_combined_weights(self):
        """0.001 per axis moves one trilinear weight by up to 0.003 and all eight by up to 0.006."""
        limit = registration.CEILING_FRACTION
        rule = DOCUMENT["scientific_ceiling_rule"]["largest_change"]

        def weights(point):
            """Hat functions on the 27 nodes around one cell, so a cell change is included."""
            return [math.prod(max(0.0, 1.0 - abs(v - n)) for v, n in zip(point, node))
                    for node in itertools.product((-1, 0, 1), repeat=3)]
        source = random.Random(445)
        worst = [0.0, 0.0]
        pairs = [([0.0] * 3, [limit] * 3), ([-limit / 2] * 3, [limit / 2] * 3)]
        for _ in range(2000):
            start = [source.uniform(-1.0 + limit, 1.0 - limit) for _ in range(3)]
            pairs.append((start, [v + source.uniform(-limit, limit) for v in start]))
        for start, end in pairs:
            change = [abs(a - b) for a, b in zip(weights(start), weights(end))]
            worst = [max(worst[0], max(change)), max(worst[1], sum(change))]
        self.assertTrue(limit < 2.99 * limit < worst[0] <= rule["one_combined_weight"])
        self.assertTrue(5.9 * limit < worst[1] <= rule["sum_of_all_weight_changes"])

    def test_analysis_time_ends_the_pair(self):
        with self.assertRaisesRegex(ValueError, "across a member time"):
            budget.case_budget(self.fields(lambda i, j, k: (0.0, 0.0, 0.0)), (3.5, 13.5, 150.0), 1, 900, 10200, self.PAD, self.COSINE)


if __name__ == "__main__":
    unittest.main()
