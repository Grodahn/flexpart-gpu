"""Read Scenario 8 stages from the unchanged, freshly built #180 executable."""

import json
import struct

import gdb

EXPECTED = (8, 17, 26, 35, 44, 53, 62, 71)
STAGES = ("current", "predictor_raw", "endpoint", "corrector_raw")
rows = {}
row_id = None
call_count = 0
error = None
exit_code = None


def number(expression):
    return float(gdb.parse_and_eval(expression))


def encoded(expression, encoding):
    value = number(expression)
    return {"value": value, "bits": struct.pack(">" + encoding, value).hex()}


def position(index):
    return [encoded(f"particle_mod::part({index})%{name}", "d") for name in ("xlon", "ylat", "z")]


class Tracepoint(gdb.Breakpoint):
    def __init__(self, location, stage):
        super().__init__(location, internal=True)
        self.stage = stage

    def stop(self):
        global row_id, call_count, error
        try:
            if self.stage == "enter":
                call_count += 1
                row_id = call_count if call_count in EXPECTED else None
                return False
            if row_id is None:
                return False

            stages = rows.setdefault(row_id, {})
            if self.stage in stages:
                raise ValueError(f"duplicate stage {self.stage} for row {row_id}")
            stage = {"position_f64": position("ipart")}
            if self.stage in ("current", "endpoint"):
                stage["wind_f32"] = [encoded(component, "f") for component in ("u", "v", "w")]
            stages[self.stage] = stage
            return False
        except Exception as exception:
            error = exception
            return True


def exited(event):
    global exit_code
    exit_code = getattr(event, "exit_code", None)


gdb.events.exited.connect(exited)
Tracepoint("*__advance_mod_MOD_advance", "enter")
for line, stage in ((382, "current"), (284, "predictor_raw"), (708, "endpoint"), (772, "corrector_raw")):
    Tracepoint(f"advance_mod.f90:{line}", stage)
gdb.execute("set pagination off")
gdb.execute("run")
if error is not None or exit_code != 0 or call_count != 72 or tuple(rows) != EXPECTED or any(
    tuple(stages) != STAGES for stages in rows.values()
):
    print(f"Trace failed. Error={error}, exit={exit_code}, stages={[(k, list(v)) for k, v in rows.items()]}")
    gdb.execute("quit 1")
print("TOP_204 " + json.dumps(rows, allow_nan=False, sort_keys=True))
