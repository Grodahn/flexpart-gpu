"""Trace the unchanged eta=no executable; optional isolated W controls.

``M1_EXIT_TRACE=1`` (#446) also reads every placed predictor after ``update_xy`` with its
stop flag. A particle that leaves the domain there has no later row in its step.
"""

import json
import os

import gdb


CONTROL = os.getenv("M1_GROUND_CONTROL") == "1"
EXIT_TRACE = os.getenv("M1_EXIT_TRACE") == "1"
# First-step diagnostic lanes only. W in m/s, given at the two sampler exits.
WINDS = {1: (0.0, 0.0), 2: (-0.03125, -0.03125), 3: (0.0, -0.03125)}
PARTICLE = "part(ipart)%"
failed = False
exit_code = None


def number(expression):
    value = gdb.parse_and_eval(expression)
    if value.type.code == gdb.TYPE_CODE_INT:
        return int(value)
    return float(value)


def observe(*expressions):
    return {expression: number(expression) for expression in expressions}


def position():
    return {name: number(PARTICLE + name) for name in ("xlon", "ylat", "z")}


def wind():
    return [number(component) for component in ("u", "v", "w")]


class Tracepoint(gdb.Breakpoint):
    def __init__(self, line, stage):
        super().__init__(f"advance_mod.f90:{line}", internal=True)
        self.stage = stage

    def stop(self):
        global failed
        try:
            identity = observe("itime", "ipart")
            lane = identity["ipart"]
            if CONTROL and (identity["itime"] != 0 or lane not in WINDS):
                return False
            row = dict(identity, stage=self.stage, position=position())
            if self.stage in ("current_pbl", "current_above", "endpoint"):
                stage_index = int(self.stage == "endpoint")
                row["sampled_wind_m_s"] = wind()
                if CONTROL:
                    gdb.execute(f"set variable w = {WINDS[lane][stage_index]}")
                row["applied_wind_m_s"] = wind()
                row["levels"] = [number("windfields_mod::height(interpol_mod::indz)"), number("windfields_mod::height(interpol_mod::indzp)")]
                row["member_times_s"] = [number("memtime(1)"), number("memtime(2)")]
                row["grid"] = number("ngrid")
            if self.stage == "current_pbl":
                row["pbl"] = observe("h", "ust", "wst", "ol", "rhoa", "rhograd")
                row["hmix_corners_m"] = [
                    [number(f"windfields_mod::hmix({x},{y},1,memind({m}))")
                     for y in ("jy", "jyp") for x in ("ix", "ixp")]
                    for m in (1, 2)
                ]
            if self.stage == "current_above":
                row["pbl"] = observe("h")
            if self.stage == "endpoint":
                row["sample_time_s"] = identity["itime"] + number(PARTICLE + "idt")
            if self.stage in ("predictor_raw_pbl", "predictor_raw_above", "corrector_raw"):
                row["h_m"] = number("h")
            if self.stage in ("predictor_placed", "final"):
                row["nstop"] = bool(gdb.parse_and_eval(PARTICLE + "nstop"))
            print("M1_TRACE " + json.dumps(row, allow_nan=False, sort_keys=True))
            return False
        except Exception as error:
            failed = True
            print(f"M1_TRACE_ERROR {self.stage}: {error}")
            return True


def exited(event):
    global exit_code
    exit_code = getattr(event, "exit_code", None)


gdb.events.exited.connect(exited)
for line, stage in (
    (551, "current_pbl"), (382, "current_above"),
    (645, "predictor_raw_pbl"), (447, "predictor_raw_above"),
    (708, "endpoint"), (762, "corrector_raw"), (774, "final"),
):
    Tracepoint(line, stage)
if EXIT_TRACE:
    Tracepoint(280, "predictor_placed")
gdb.execute("run > stdout.log 2> stderr.log")
if failed or exit_code != 0:
    gdb.execute("quit 1")
