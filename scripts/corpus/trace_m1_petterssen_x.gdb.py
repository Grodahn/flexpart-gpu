"""Observe the eight regional update_xy calls in the pristine eta=no replay."""

import json
import re

import gdb


PARTICLE = "part(ipart)%"
active = None
rows = 0
failure = None
exit_code = None


def number(expression, frame=None):
    if frame is not None:
        frame.select()
    value = gdb.parse_and_eval(expression)
    return int(value) if value.type.code == gdb.TYPE_CODE_INT else float(value)


class Observer(gdb.Breakpoint):
    def __init__(self, location, observe):
        super().__init__(location, internal=True)
        self.observe = observe

    def stop(self):
        global failure
        try:
            self.observe()
        except Exception as error:
            failure = str(error)
            print(f"M1_X_ERROR {self.location}: {error}")
            return True
        return False


def enter():
    global active
    if number("ipart") != 1:
        return
    if active is not None:
        raise ValueError("previous update_xy observation incomplete")
    current = gdb.selected_frame()
    caller = current.older()
    routine = caller.name().split("::")[-1].removeprefix("__advance_mod_MOD_")
    stage = {"advance": "predictor", "petterssen_corr": "corrector"}[routine]
    itime = number("itime", caller)
    current.select()
    if number("ngrid") != 0 or number("ldirect") != 1:
        raise ValueError("unexpected grid or transport direction")
    active = dict(stage=stage, itime=itime, ipart=1, dt_s=number(PARTICLE + "idt"),
                  x_before=number(PARTICLE + "xlon"), y_before=number(PARTICLE + "ylat"),
                  xchange_m=number("xchange"), dxconst=number("windfields_mod::dxconst"))
    cosine.enabled = True


def observe_cosine_argument():
    cosine.enabled = False
    active["latitude_operand_radians"] = float(gdb.selected_frame().read_register("xmm0")["v4_float"][0])


def before_x_placement():
    if active is not None:
        active["cosfact"] = number("cosfact")


def after_x_placement():
    global active, rows
    if active is None:
        return
    if not {"cosfact", "latitude_operand_radians"}.issubset(active):
        raise ValueError("incomplete cosine observation")
    active["x_after"] = number(PARTICLE + "xlon")
    print("M1_X " + json.dumps(active, allow_nan=False, sort_keys=True))
    rows += 1
    active = None


def exited(event):
    global exit_code
    exit_code = getattr(event, "exit_code", None)


gdb.events.exited.connect(exited)
# The pinned O0 x86-64 build uses an indirect call. Locate the call instruction
# on the regional cosine source line and capture its SysV float argument.
symbol = "__advance_mod_MOD_update_xy"
disassembly = gdb.execute(f"disassemble /m {symbol}", to_string=True)
cosine_line = re.search(r"^792\s+cosfact=.*?\n(.*?)^793\s", disassembly, re.M | re.S)
calls = re.findall(r"<\+(\d+)>:\s+call", cosine_line[1])
if len(calls) != 1:
    raise ValueError("could not uniquely identify the regional cosine call")
cosine = Observer(f"*({symbol}+{calls[0]})", observe_cosine_argument)
cosine.enabled = False
Observer("advance_mod.f90:788", enter)
Observer("advance_mod.f90:793", before_x_placement)
Observer("advance_mod.f90:794", after_x_placement)
gdb.execute("run > stdout.log 2> stderr.log")
if failure or exit_code != 0 or rows != 8 or active is not None:
    print(f"M1_X_ERROR exit={exit_code} rows={rows} failure={failure}")
    gdb.execute("quit 1")
