#!/usr/bin/env python3
"""Run the registered M2 hardware qualifications one after the other (#154, phase F).

The registry (``fixtures/benchmarks/m2-hardware-campaign-v1.json``) transcribes the protocols of #573, #618, #662 and
#663. Phase F freezes one candidate in a freeze file: revision, driver, series and every decision that a protocol
leaves open. This tool executes exactly that and decides nothing itself. The measured programs are the existing ones:
``m1-scale-run``, the device tests and ``m1_regression.py``.

    check                                 compare the registry with the frozen workloads (offline)
    template <new freeze.json>            skeleton; every ``null`` in it is a decision of phase F
    preflight <freeze.json>               can this computer measure now? Starts no GPU program and takes no lock
    run <freeze.json> <campaign folder>   start or continue a campaign. Uses the physical GPU
    report <campaign folder>              write report.json and report.md again

Rules of a continuation: a complete or failed series is never run again. A series that was blocked before its first
timed process continues. An interrupted series starts again only with ``--restart-series``, and after its first timed
process only if its protocol allows this. Every earlier attempt stays in the folder and in the report.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import socket
import sys

import m2_campaign_evidence as evidence
from m2_campaign_evidence import Failed, digest, load, require
from m2_campaign_machine import ROOT, WindowsMachine, tree_sha256

REGISTRY = "fixtures/benchmarks/m2-hardware-campaign-v1.json"
REGISTRY_SCHEMA = "flexpart-gpu.m2-hardware-registry.v1"
FREEZE_SCHEMA = "flexpart-gpu.m2-hardware-freeze.v1"
STATUS_SCHEMA = "flexpart-gpu.m2-hardware-status.v1"
LOCK = "Target/gpu-measurement.lock"
EXIT_CODES = {"COMPLETE": 0, "BLOCKED": 2}  # everything else is 1
OPEN_STATES = ("NOT_RUN", "BLOCKED")
INTERRUPTION_RULES = ("restart_series", "never")
FREEZE_KEYS = {"schema", "campaign", "authorization", "registry", "registry_sha256", "revision", "driver", "series", "inputs", "decisions"}


class Blocked(Exception):
    """A prerequisite is missing. Nothing was measured, so nothing failed."""


class Disturbed(Exception):
    """A measurement was cut or disturbed from outside. It is neither a result nor a failure of the candidate."""


def timed(attempt):
    """Whether the timed part of an attempt has begun. From here on its alternation cannot be continued."""
    return any(step["kind"] == "simulate" and step["state"] != "NOT_RUN" for step in attempt["steps"])


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def replace_json(path, value):
    """Replace a file in one step, so that a reader never sees half of it."""
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(value, indent=1, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    os.replace(partial, path)


def write_new(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=1, allow_nan=False)
        stream.write("\n")


# ---------------------------------------------------------------- registry and freeze


def check_registry(registry, root):
    """The registry must agree with the committed workloads of the protocols."""
    if registry["schema"] != REGISTRY_SCHEMA:
        raise ValueError("unknown registry schema")
    for name, series in registry["series"].items():
        simulations = []
        for arm, rule in series["arms"].items():
            path = root / rule["workload"]
            if digest(path) != rule["sha256"]:
                raise ValueError(f"#{name} {arm}: {rule['workload']} is not the registered workload")
            simulations.append(load(path)["simulation"])
        if any(one != simulations[0] for one in simulations):
            raise ValueError(f"#{name}: the arms simulate different things")
        if series["order"] is not None:
            check_order(name, series, series["order"])
        if not set(series.get("observed_arms", [])) <= series["arms"].keys():
            raise ValueError(f"#{name}: unknown observed arms")
        missing = set(series["gates"]) - registry["gates"].keys()
        if missing:
            raise ValueError(f"#{name}: unknown gates {sorted(missing)}")
        if not (root / series["protocol"].split("#")[0]).is_file():
            raise ValueError(f"#{name}: the protocol document is missing")


def check_order(name, series, order):
    counts = {order.count(arm) for arm in series["arms"]} if isinstance(order, list) else set()
    if len(counts) != 1 or 0 in counts or set(order) != series["arms"].keys():
        raise ValueError(f"#{name}: the order must contain every arm equally often")


def open_decisions(name, series):
    """Decisions that the protocol of a series leaves to phase F, with what it says about them."""
    decisions = {}
    if series["order"] is None:
        decisions["order"] = f"the protocol only gives the example {' '.join(series['order_example'])}"
    if series["criterion"].get("statistic", "") is None:
        decisions["statistic"] = "the threshold names no statistic over the repetitions; supported is median"
    if series["interruption"] is None:
        decisions["interruption"] = f"may an interrupted series start again? {' or '.join(INTERRUPTION_RULES)}"
    return decisions


def template(registry, registry_sha256):
    return {"schema": FREEZE_SCHEMA, "campaign": None, "authorization": None, "registry": REGISTRY, "registry_sha256": registry_sha256,
            "revision": None, "driver": None, "series": None,
            "inputs": {name: rule["usual_path"] for name, rule in registry["inputs"].items()},
            "decisions": {name: dict.fromkeys(open_decisions(name, series)) | {"additional_gates": []}
                          for name, series in registry["series"].items()}}


def admit(freeze, registry):
    """The series of the campaign with all decisions filled in. A registered value cannot be changed."""
    if freeze.get("schema") != FREEZE_SCHEMA or freeze.keys() != FREEZE_KEYS:
        raise ValueError("not a freeze file, or unknown or missing keys")
    missing = [key for key in ("campaign", "authorization", "revision", "driver", "series") if not freeze[key]]
    if missing:
        raise ValueError(f"phase F has not fixed: {', '.join(missing)}")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", freeze["campaign"]) or not re.fullmatch(r"[0-9a-f]{40}", freeze["revision"]):
        raise ValueError("the campaign needs a plain name and a complete revision")
    if len(set(freeze["series"])) != len(freeze["series"]) or not set(freeze["series"]) <= registry["series"].keys():
        raise ValueError("unknown or repeated series")
    if freeze["inputs"].keys() != registry["inputs"].keys():
        raise ValueError("unknown or missing inputs")
    admitted = {}
    for name in freeze["series"]:
        series, given = registry["series"][name], dict(freeze["decisions"].get(name, {}))
        gates = given.pop("additional_gates", [])
        expected = open_decisions(name, series)
        if given.keys() != expected.keys():
            raise ValueError(f"#{name}: decisions {sorted(given)} given, open are {sorted(expected)}")
        undecided = [key for key, value in given.items() if value is None]
        if undecided:
            raise ValueError(f"#{name}: phase F has not decided {', '.join(undecided)}")
        if not set(gates) <= registry["gates"].keys():
            raise ValueError(f"#{name}: unknown additional gates")
        series = series | {key: given[key] for key in ("order", "interruption") if key in given}
        series["gates"] = list(dict.fromkeys(series["gates"] + gates))
        check_order(name, series, series["order"])
        if series["interruption"] not in INTERRUPTION_RULES:
            raise ValueError(f"#{name}: unknown interruption rule")
        if "statistic" in given:
            if given["statistic"] != "median":
                raise ValueError(f"#{name}: only the median is supported")
            series["criterion"] = series["criterion"] | {"statistic": given["statistic"]}
        admitted[name] = series
    return admitted


# ---------------------------------------------------------------- campaign


class Campaign:
    """One folder with one frozen candidate. ``status.json`` is its current state, ``events.jsonl`` its history."""

    def __init__(self, freeze_path, folder, machine, data_root):
        self.freeze_path, self.folder, self.machine, self.data_root = Path(freeze_path), Path(folder), machine, Path(data_root)
        self.root = machine.root
        self.freeze = load(freeze_path)
        registry_path = (self.root / str(self.freeze.get("registry"))).resolve()
        if not registry_path.is_relative_to(self.root.resolve()) or digest(registry_path) != self.freeze.get("registry_sha256"):
            raise ValueError("the registry is not the frozen one")
        self.registry = load(registry_path)
        check_registry(self.registry, self.root)
        self.series = admit(self.freeze, self.registry)
        self.gates = dict.fromkeys(gate for series in self.series.values() for gate in series["gates"])
        self.programs = dict.fromkeys(["runner", *(self.registry["gates"][gate]["program"] for gate in self.gates)])
        self.status = None

    def input(self, name):
        return self.data_root / self.freeze["inputs"][name]

    # ------------------------------------------------ preflight

    def identity_reasons(self):
        """Why the checkout or the adapter is not the frozen one."""
        reasons, source, device = [], self.machine.source(), self.machine.device()
        if source["revision"] != self.freeze["revision"] or source["dirty"]:
            reasons.append(f"the checkout is {source}, frozen is a clean {self.freeze['revision']}")
        wanted = {"name": self.registry["adapter"]["name"], "driver_info": self.freeze["driver"]}
        if device != wanted:
            reasons.append(f"the physical adapter is {device}, frozen is {wanted}")
        return reasons

    def condition_reasons(self):
        device, other = self.machine.disturbances()
        return [f"another program uses the device: {name}" for name in device] + [f"disturbance: {name}" for name in other]

    def input_reasons(self):
        reasons = []
        for name in dict.fromkeys(["dataset", *self.gate_inputs()]):
            rule, path = self.registry["inputs"][name], self.input(name)
            files = rule.get("files", {})
            if not path.exists():
                reasons.append(f"input {name} is missing: {path}")
                continue
            if "sha256" in rule and digest(path) != rule["sha256"]:
                reasons.append(f"input {name} has another content")
            reasons += [f"input {name}: {file} is missing or has another content" for file, wanted in files.items()
                        if not (path / file).is_file() or digest(path / file) != wanted]
            if "dataset_sha256" in rule:
                try:
                    manifest = self.machine.verify_dataset(path)
                    found = manifest["id"], manifest["dataset_sha256"]
                    if found != (rule["dataset_id"], rule["dataset_sha256"]):
                        reasons.append(f"input {name} is the dataset {found}")
                except (ValueError, KeyError, OSError) as error:
                    reasons.append(f"input {name} is not a verified dataset: {error}")
        return reasons

    def gate_inputs(self, gates=None):
        rules = [self.registry["gates"][gate] for gate in (self.gates if gates is None else gates)]
        return [name for rule in rules for name in [*rule.get("inputs", []), *rule.get("input_environment", {}).values()]]

    def preflight(self):
        """All reasons at once, so that one look at the result is enough."""
        return self.identity_reasons() + self.condition_reasons() + self.input_reasons() + self.machine.preflight()

    # ------------------------------------------------ lock and state

    @contextmanager
    def lock(self):
        """The shared directory lock of all campaigns. A lock that exists is never taken over, also not an own stale one."""
        path = self.data_root / LOCK
        owner = path / "owner.json"
        try:
            path.mkdir()
        except FileExistsError:
            known = load(owner) if owner.is_file() else None
            alive = known and known.get("host") == socket.gethostname() and self.machine.alive(known["pid"])
            raise Blocked(f"{path} is held by {known or 'an owner without a name'}"
                          + ("" if alive is None else f"; its process {'is alive' if alive else 'is not running on this computer'}")) from None
        try:
            write_new(owner, {"campaign": self.freeze["campaign"], "folder": str(self.folder), "pid": os.getpid(),
                              "host": socket.gethostname(), "since_utc": now()})
            yield
        finally:
            owner.unlink(missing_ok=True)
            path.rmdir()

    def event(self, what, **details):
        with (self.folder / "events.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps({"utc": now(), "event": what} | details) + "\n")

    def save(self):
        steps = [step for state in self.status["series"].values() for step in (
            state["attempts"][-1]["steps"] if state["attempts"] else [])]
        self.status["progress"] = {"steps": len(steps)} | {name.lower(): sum(step["state"] == name for step in steps) for name in (
            "COMPLETE", "REUSED", "RUNNING", "FAILED", "INTERRUPTED", "NOT_RUN")}
        self.status["running"] = [step["folder"] for step in steps if step["state"] == "RUNNING"]
        self.status["updated_utc"] = now()
        replace_json(self.folder / "status.json", self.status)

    def open(self):
        """Create the folder, or read it and mark what a killed process left."""
        frozen = digest(self.freeze_path)
        if self.folder.exists():
            if not (self.folder / "status.json").is_file():
                raise Blocked(f"{self.folder} exists and is no campaign")
            self.status = load(self.folder / "status.json")
            if self.status["freeze_sha256"] != frozen or digest(self.folder / "freeze.json") != frozen:
                raise Blocked("the folder belongs to another freeze; a changed candidate needs a new campaign")
            for state in self.status["series"].values():
                if state["state"] == "RUNNING":
                    self.close_attempt(state, "INTERRUPTED", "the campaign process ended without control")
            self.event("continued")
        else:
            self.folder.mkdir(parents=True)
            (self.folder / "freeze.json").write_bytes(self.freeze_path.read_bytes())
            write_new(self.folder / "registry.json", self.registry)
            self.status = {"schema": STATUS_SCHEMA, "campaign": self.freeze["campaign"], "state": "NOT_RUN", "causes": [],
                           "authorization": self.freeze["authorization"], "revision": self.freeze["revision"], "freeze_sha256": frozen,
                           "registry_sha256": self.freeze["registry_sha256"], "programs": None,
                           "series": {name: {"state": "NOT_RUN", "attempts": []} for name in self.series}}
            self.event("created")
        # The steps of every series are listed from the start, so that a missing measurement is visible.
        for name, state in self.status["series"].items():
            if not state["attempts"]:
                state["attempts"].append(self.new_attempt(name))
        self.save()

    def new_attempt(self, name):
        series = self.series[name]
        steps = [(gate, "gate", None) for gate in series["gates"]] + [(f"plan-{arm}", "plan", arm) for arm in series["arms"]]
        # Reading the allocator costs time, so these runs are no part of the timed alternation.
        steps += [(f"observe-{arm}", "observe", arm) for arm in series.get("observed_arms", [])]
        counts = {}
        for arm in series["order"]:
            counts[arm] = counts.get(arm, 0) + 1
            steps.append((f"{arm}-{counts[arm]}", "simulate", arm))
        return {"state": "NOT_RUN", "cause": None, "steps": [
            {"id": one, "kind": kind, "arm": arm, "state": "NOT_RUN", "folder": None, "cause": None} for one, kind, arm in steps]}

    def close_attempt(self, state, result, cause):
        attempt = state["attempts"][-1]
        state["state"] = attempt["state"] = result
        attempt["cause"] = cause
        for step in attempt["steps"]:
            if step["state"] == "RUNNING":
                step |= {"state": result, "cause": cause}
        self.event("series", state=result, cause=cause)
        self.save()

    # ------------------------------------------------ execution

    def run(self, restart=()):
        """Execute everything that may run now and return the state of the campaign."""
        with self.lock(), self.machine.awake():
            self.open()
            self.restart(restart)
            if not any(state["state"] in OPEN_STATES for state in self.status["series"].values()):
                self.finish(*self.verdict())
                return self.status["state"]
            self.status |= {"state": "RUNNING", "causes": []}
            self.save()
            try:
                reasons = self.preflight()
                self.event("preflight", reasons=reasons)
                if reasons:
                    raise Blocked("; ".join(reasons))
                self.build()
                for name in self.series:
                    if self.status["series"][name]["state"] in OPEN_STATES and not self.run_series(name):
                        break
                self.finish(*self.verdict())
            except Blocked as error:
                self.finish("BLOCKED", [str(error)])
            except Failed as error:  # the build; a series handles its own failures
                self.finish("INCOMPLETE", [str(error)])
        return self.status["state"]

    def verdict(self):
        """State of the campaign from the states of its series. Complete means measured, not accepted."""
        states = {name: state["state"] for name, state in self.status["series"].items()}
        causes = [f"#{name} {states[name]}: {self.status['series'][name]['attempts'][-1]['cause']}" for name in states
                  if states[name] in ("BLOCKED", "FAILED", "INTERRUPTED")]
        state = "COMPLETE" if set(states.values()) == {"COMPLETE"} else "BLOCKED" if "BLOCKED" in states.values() else "INCOMPLETE"
        return state, causes

    def finish(self, state, causes):
        self.status |= {"state": state, "causes": causes}
        self.event("finished", state=state, causes=causes)
        self.save()
        write_report(self.folder)

    def restart(self, names):
        for name in names:
            state = self.status["series"].get(name)
            if state is None or state["state"] != "INTERRUPTED":
                raise Blocked(f"#{name} was not interrupted; a complete or failed series is never repeated")
            if timed(state["attempts"][-1]) and self.series[name]["interruption"] != "restart_series":
                raise Blocked(f"#{name}: the protocol allows no second attempt")
        for name in names:
            state = self.status["series"][name]
            state["attempts"].append(self.new_attempt(name))
            state["state"] = "NOT_RUN"
            self.event("restart", series=name)
        self.save()

    def build(self):
        """One build for the frozen revision. Later calls only prove that the copies are the same."""
        if self.status["programs"] is None:
            folder = self.folder / f"build-{1 + len(list(self.folder.glob('build-*')))}"
            folder.mkdir()
            self.event("build", folder=folder.name)
            frozen = self.machine.build(self.programs, folder)
            self.status["programs"] = {name: {"path": path.relative_to(self.folder).as_posix(), "sha256": digest(path)}
                                       for name, path in frozen.items()}
            self.save()
        for name, program in self.status["programs"].items():
            path = self.folder / program["path"]
            if not path.is_file() or digest(path) != program["sha256"]:
                raise Blocked(f"the frozen program {name} is missing or was changed")

    def run_series(self, name):
        """Run the open steps of one series. Returns whether the campaign may go on with the next one."""
        state = self.status["series"][name]
        attempt = state["attempts"][-1]
        state["state"] = attempt["state"] = "RUNNING"
        attempt["cause"] = None
        self.event("start", series=name, attempt=len(state["attempts"]))
        self.save()
        try:
            for step in attempt["steps"]:
                if step["state"] == "NOT_RUN":
                    if step["kind"] == "observe" or step["kind"] == "simulate" and step["id"].endswith("-1"):
                        evidence.check_plans(self.series[name], self.plans(attempt, "plan"))
                    self.run_step(name, attempt, step)
        except Failed as error:
            self.close_attempt(state, "FAILED", str(error))
            return not error.halt
        except Blocked as error:
            # Before the first timed process a series can continue later. Afterwards its alternation is broken.
            self.close_attempt(state, "INTERRUPTED" if timed(attempt) else "BLOCKED", str(error))
            return False
        except Disturbed as error:
            self.close_attempt(state, "INTERRUPTED", str(error))
            return False
        except BaseException as error:  # the user, or a defect of this tool: the measurement was cut
            self.close_attempt(state, "INTERRUPTED", f"{type(error).__name__}: {error}")
            self.finish("INCOMPLETE", [f"{type(error).__name__}: {error}"])
            raise
        state["state"] = attempt["state"] = "COMPLETE"
        self.event("series", series=name, state="COMPLETE")
        self.save()
        return True

    def run_step(self, name, attempt, step):
        """One process between two checks of the conditions."""
        reasons = self.identity_reasons() + self.condition_reasons()
        if reasons:
            raise Blocked("; ".join(reasons))
        number = len(self.status["series"][name]["attempts"])
        folder = self.folder / "series" / name / f"attempt-{number}" / f"{attempt['steps'].index(step):02}-{step['id']}"
        if step["kind"] == "gate" and self.reuse(step):
            return
        folder.mkdir(parents=True)
        step |= {"state": "RUNNING", "folder": folder.relative_to(self.folder).as_posix(), "started_utc": now()}
        self.event("step", series=name, step=step["id"], folder=step["folder"])
        self.save()
        try:
            {"gate": self.gate, "plan": self.plan, "observe": self.simulate, "simulate": self.simulate}[step["kind"]](name, attempt, step, folder)
        finally:
            step["finished_utc"] = now()
        device, other = self.machine.disturbances()
        require(not device, f"another program used the device: {', '.join(device)}", halt=True)
        if other and step["kind"] == "simulate":  # The results of a gate or a plan do not depend on time.
            raise Disturbed(f"disturbed measurement: {', '.join(other)}")
        step["state"] = "COMPLETE"
        self.save()

    def process(self, program, arguments, folder, kind, extra=None, required_gap_ms=None):
        path = self.folder / self.status["programs"][program]["path"]
        environment = self.machine.environment(self.registry["environment"] | (extra or {}))
        return self.machine.observe(self.machine.command(path, arguments), folder, environment, self.registry["limits_s"][kind], required_gap_ms)

    # ------------------------------------------------ gates

    def gate_identity(self, gate):
        """Everything that the result of a gate depends on. Two equal identities need one execution."""
        rule = self.registry["gates"][gate]
        return {"gate": gate, "rule": rule, "revision": self.freeze["revision"], "environment": self.registry["environment"],
                "program_sha256": self.status["programs"][rule["program"]]["sha256"],
                "adapter": self.registry["adapter"] | {"driver_info": self.freeze["driver"]},
                "inputs": {name: {"path": str(self.input(name)), "tree_sha256": tree_sha256(self.input(name))} for name in self.gate_inputs([gate])}}

    def reuse(self, step):
        """Take over an earlier gate of this campaign, but only if its complete identity is proven equal."""
        identity = self.gate_identity(step["id"])
        for series, state in self.status["series"].items():
            for number, attempt in enumerate(state["attempts"], 1):
                for earlier in attempt["steps"]:
                    if earlier["id"] != step["id"] or earlier["kind"] != "gate" or earlier["state"] != "COMPLETE":
                        continue
                    if load(self.folder / earlier["folder"] / "identity.json") == identity:
                        step |= {"state": "REUSED", "reused_from": f"#{series} attempt {number}", "folder": earlier["folder"]}
                        self.event("reused", step=step["id"], source=step["reused_from"])
                        self.save()
                        return True
        return False

    def gate(self, _name, _attempt, step, folder):
        gate, rule = step["id"], self.registry["gates"][step["id"]]
        write_new(folder / "identity.json", self.gate_identity(gate))
        if rule["program"] == "m1-regression":
            self.m1_regression(folder)
            return
        extra = {key: str(self.input(name)) for key, name in rule.get("input_environment", {}).items()}
        listed = self.process(rule["program"], [*rule["arguments"], "--list"], self.sub(folder, "list"), "plan", extra)
        names = re.findall(r"^(\S+): test$", (folder / "list/run.log").read_text(encoding="utf-8", errors="replace"), re.MULTILINE)
        require(listed["exit_code"] == 0 and names, "the test program lists no test")
        record = self.process(rule["program"], rule["arguments"], folder, "gate", extra)
        log = (folder / "run.log").read_text(encoding="utf-8", errors="replace")
        found = re.findall(r"^test result: (\w+)\. (\d+) passed; (\d+) failed; (\d+) ignored;", log, re.MULTILINE)
        write_new(folder / "record.json", record | {"tests": names, "result": found})
        require(not record["timed_out"], "the time limit of the gate", halt=True)
        # Cargo and the test harness also succeed when a filter matches nothing.
        require(record["exit_code"] == 0 and len(found) == 1 and found[0][0] == "ok", f"the gate {gate} failed; read its run.log",
                halt=not found)
        passed, failed, ignored = map(int, found[0][1:])
        require(passed == len(names) and failed == ignored == 0, f"the gate {gate} ran {passed} of {len(names)} tests")
        for pattern in rule["output"]:
            require(re.search(pattern, log), f"the gate {gate} did not print: {pattern}")

    @staticmethod
    def sub(folder, name):
        (folder / name).mkdir()
        return folder / name

    def m1_regression(self, folder):
        """The tool of #471 with its own build, which must find the frozen program unchanged."""
        command = [sys.executable, str(self.root / "scripts/corpus/m1_regression.py"), str(self.input("accepted_446")), str(folder / "result")]
        record = self.machine.observe(command, folder, self.machine.environment({}), self.registry["limits_s"]["gate"])
        write_new(folder / "record.json", record)
        require(not record["timed_out"], "the time limit of the gate", halt=True)
        path = folder / "result/comparison.json"
        require(path.is_file(), "the regression gave no comparison; read its run.log", halt=True)
        result = load(path)
        require(result["candidate_executable_sha256"] == self.status["programs"]["m1-regression"]["sha256"], "the regression built another program")
        require(result["candidate_source"] == {"revision": self.freeze["revision"], "dirty": False}, "the regression used another source")
        for key, value in (self.registry["adapter"] | {"driver_info": self.freeze["driver"]}).items():
            require(result["adapter"].get(key) == value, f"the regression used another adapter: {key}", halt=True)
        require(record["exit_code"] == 0 and result["bit_identical"] is True, f"{result['differing_values']} values differ from the accepted run")

    # ------------------------------------------------ plans and runs

    def frozen(self):
        dataset = self.registry["inputs"]["dataset"]
        return {"executable_sha256": self.status["programs"]["runner"]["sha256"],
                "adapter": self.registry["adapter"] | {"driver_info": self.freeze["driver"]},
                "dataset": {"id": dataset["dataset_id"], "dataset_sha256": dataset["dataset_sha256"]}}

    def runner(self, mode, series, arm, folder, confirmed, options=()):
        """Start the runner of #612 and return its confirmed report. The record stays, whatever happened."""
        workload = self.root / series["arms"][arm]["workload"]
        record = self.process("runner", [*options, mode, str(workload), str(self.input("dataset")), str(folder / "result")], folder, mode,
                              required_gap_ms=series["sample_gap_ms"])
        try:
            return evidence.require_confirmed(record, folder / "result", confirmed), record
        finally:
            write_new(folder / "record.json", record)

    def plan(self, name, _attempt, step, folder):
        series = self.series[name]
        report, _ = self.runner("plan", series, step["arm"], folder, "plan.json")
        step["report_sha256"] = digest(folder / "result/plan.json")
        evidence.check_plan(report, series["arms"][step["arm"]], series["expected"], self.frozen())

    def plans(self, attempt, key=None):
        plans = {}
        for step in attempt["steps"]:
            if step["kind"] == "plan":
                path = self.folder / step["folder"] / "result/plan.json"
                require(digest(path) == step["report_sha256"], f"the plan of {step['arm']} was changed")
                plans[step["arm"]] = load(path)[key] if key else load(path)
        return plans

    def simulate(self, name, attempt, step, folder):
        series, arm = self.series[name], step["arm"]
        observed = step["kind"] == "observe"
        report, record = self.runner("simulate", series, arm, folder, "receipt.json", ["--observe-allocator"] if observed else [])
        step["report_sha256"] = digest(folder / "result/receipt.json")
        evidence.check_run(report, folder / "result", series["arms"][arm], series["expected"], self.frozen(), self.plans(attempt)[arm])
        evidence.check_phases(report, observed)
        peak = record["samples"].get("peak_bytes", {}).get("dedicated", 0)
        require(peak > 0, "the sampler saw no device memory")
        if series.get("dedicated_within_budget"):
            budget = report["workload"]["resources"]["gpu_budget_bytes"]
            require(peak <= budget, f"the process used {peak} dedicated bytes, the budget is {budget}")


def write_report(folder):
    """Build the report from the copies in the folder, so that it needs neither the checkout nor the device."""
    status = load(folder / "status.json")
    if digest(folder / "freeze.json") != status["freeze_sha256"]:
        raise ValueError("the freeze file of the campaign was changed")
    report = evidence.build(folder, status, admit(load(folder / "freeze.json"), load(folder / "registry.json")))
    replace_json(folder / "report.json", report)
    (folder / "report.md").write_text(evidence.text(report), encoding="utf-8", newline="\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    commands.add_parser("template").add_argument("freeze", type=Path)
    commands.add_parser("preflight").add_argument("freeze", type=Path)
    run = commands.add_parser("run")
    run.add_argument("freeze", type=Path)
    run.add_argument("folder", type=Path)
    run.add_argument("--restart-series", nargs="+", default=[], metavar="ISSUE")
    commands.add_parser("report").add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    if args.command in ("check", "template"):
        registry = load(ROOT / REGISTRY)
        check_registry(registry, ROOT)
        if args.command == "template":
            write_new(args.freeze, template(registry, digest(ROOT / REGISTRY)))
        print(json.dumps({"open_decisions": {name: open_decisions(name, series) for name, series in registry["series"].items()}}, indent=1))
        return 0
    if args.command == "report":
        print(json.dumps({name: series["criterion"]["verdict"] for name, series in write_report(args.folder)["series"].items()}))
        return 0
    campaign = Campaign(args.freeze, getattr(args, "folder", "."), WindowsMachine(), os.environ["FLEXPART_DATA_ROOT"])
    if args.command == "preflight":
        reasons = campaign.preflight()
        lock = campaign.data_root / LOCK
        reasons += [f"{lock} exists"] if lock.exists() else []
        print(json.dumps({"ready": not reasons, "reasons": reasons}, indent=1))
        return 2 if reasons else 0
    try:
        state = campaign.run(args.restart_series)
    except Blocked as error:  # before the folder was opened
        print(f"BLOCKED: {error}", file=sys.stderr)
        return EXIT_CODES["BLOCKED"]
    print(json.dumps({"state": state, "causes": campaign.status["causes"], "progress": campaign.status["progress"]}, indent=1))
    return EXIT_CODES.get(state, 1)


if __name__ == "__main__":
    sys.exit(main())
