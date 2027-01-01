"""Evidence of the canonical route against the limitations that a revised PBL case names (#520).

The case files describe the diagnostic route and keep their bytes, because evidence of the original is bound to them.
The registration says which evidence resolves which limitation. This module applies it for ``field_evidence.py``, and
only for a record that names the registration. Requirements: docs/input-field-evidence.md.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULE = "limitation_resolutions"
FIXED_PATHS = {RULE: ROOT / "fixtures/corpus/limitation-resolutions-520-v1/registration.json"}


def reads_density_gradient(document):
    return all(sample["density_gradient_kg_m4"] != 0 for sample in document["samples"])


def reads_convective_scale(document):
    return document["surface"]["convective_velocity_scale_m_s"]["min"][0] > 0


# What the document of one step has to show. The initial velocities have no entry, because ``field_evidence.py``
# judges the #744 record itself, as soon as it is complete.
CONDITIONS = {"DENSITY_GRADIENT_DRIFT": reads_density_gradient, "CONVECTIVE_VELOCITY_SCALE": reads_convective_scale}


def check(evidence, limitations, sha256, bind, show):
    """Resolve every limitation with the record, or raise through ``bind`` (identity) or ``show`` (evidence)."""
    document = evidence.artifact(RULE)
    entry, resolutions = document["cases"].get(evidence.case_id), document["resolutions"]
    bind(entry is not None and entry["case_sha256"] == evidence.case_sha256, f"{RULE} is registered for another version of the case")
    named = set(evidence.record["artifacts"])
    missing = {code: sorted(set(resolutions[code]["artifacts"]) - named) if code in resolutions and code in entry["limitations"]
               else ["a registered resolution"] for code in limitations}
    still_open = [f"{code} (the record lacks {', '.join(names)})" for code, names in missing.items() if names]
    show(not still_open, f"the case names open limitations: {'; '.join(still_open)}")
    for code in limitations:
        for proof in resolutions[code]["proof"]:
            bind(sha256(ROOT / proof["path"]) == proof["sha256"], f"{code}: {proof['path']} is not the registered proof")
        show(code not in CONDITIONS or CONDITIONS[code](evidence.resolved("candidate")),
             f"{code} stays open: {resolutions[code]['condition']}")
    return f"the limitations {', '.join(limitations)} of the diagnostic route are resolved by this record"
