#!/usr/bin/env python3
"""Execution permit of the registered M1 cases (#446).

``m1_registered_run.py admit`` writes the permit after
``m1_registration.verify(for_execution=True)`` accepted the observed identity. A permit
grants nothing by itself: it carries the result of that check to the container of the
original and to the GPU harness, and both reject every other registration or identity.

As a script it guards the container: ``m1_execution_permit.py <run> <case>...`` exits
non-zero unless every named case may run. It uses the standard library only.
"""
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
REGISTRATION = ROOT / "fixtures/etex/m1-registration-292-v1/registration.json"
SCHEMA = "flexpart-gpu.m1-execution-permit.v1"
# The qualified #320 case. It is no registered case and needs no permit.
QUALIFICATION_CASE = "M1-ERA5-DET-320"


class Blocked(ValueError):
    """A condition is missing. No trajectory may start and no result may be scored."""


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def create(registration, identity):
    """Permit for the exact registration bytes and the identity that the verifier admitted."""
    accepted = json.loads(registration)["acceptance"] or {}
    return {"schema": SCHEMA, "state": "ADMITTED", "registration_file_sha256": sha256(registration),
            "registration_sha256": accepted.get("registration_sha256"), "identity": identity}


def check(registration, permit):
    """Reject a permit that is absent, stale or was given for another text or identity."""
    document = json.loads(registration)
    accepted = document["acceptance"]
    require(document["status"] == "ACCEPTED" and document["execution_authorized"] is True
            and isinstance(accepted, dict) and accepted.get("registration_sha256"),
            "the registration has no maintainer acceptance")
    require(isinstance(permit, dict) and permit.get("schema") == SCHEMA and permit.get("state") == "ADMITTED",
            "no admitted execution permit")
    require(permit.get("registration_file_sha256") == sha256(registration)
            and permit.get("registration_sha256") == accepted["registration_sha256"],
            "the permit belongs to another registration")
    require(permit.get("identity") == document["execution_identity"],
            "the permit was given for another execution identity")
    return document


def check_options(document, case, files):
    """The staged option files are the registered ones, without a missing or an extra file."""
    identity = document["execution_identity"]
    require(case in identity["cases"], f"unregistered case {case}")
    expected = identity["cases"][case]["options_sha256"] | identity["original"]["ancillary_options_sha256"]
    staged = {name.removeprefix("options/"): value for name, value in files.items() if name.startswith("options/")}
    require(staged == expected, f"{case}: staged options differ from the registration")


def main(run, *cases):
    require(cases, "no case")
    registered = [case for case in cases if case != QUALIFICATION_CASE]
    if not registered:
        return
    path = Path(run) / "permit.json"
    require(path.is_file(), "no execution permit")
    document = check(REGISTRATION.read_bytes(), json.loads(path.read_bytes()))
    require(registered == [row["id"] for row in document["cases"]], "the run must hold all registered cases and no other")
    execution = json.loads((Path(run) / "original/execution.json").read_bytes())
    for case in registered:
        check_options(document, case, execution["cases"][case])


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"BLOCKED: {error}")
