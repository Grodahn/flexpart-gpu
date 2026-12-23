#!/usr/bin/env python3
"""Insert the #311 observation-only trace into a copy of verttransform_mod.f90.

The anchors and trace statements are the ones used by the 11.1 #311 recipe in
run_shared_height_attribution.sh. They only print live operands of
verttransform_ecmwf_heights at the observed column (x=44, y=0); the routine's
arithmetic and state updates stay untouched. Callers must prove that the
instrumented and the pristine objects produce byte-identical outputs.
"""

from pathlib import Path
import sys

FIRST_ANCHOR = "      prsh_tmp(ix,jy,1)=ps_tmp(ix,jy)"
FIRST_TRACE = """      if (nxlim==64 .and. ix==44 .and. jy==0) then
        write(*,'(a,i4,1x,z8.8)') 'TRACE311 ',1,transfer(tvold,0)
      endif"""
STATE_ANCHOR = "        tvold=tv\n        pold=pint"
STATE_TRACE = """        if (nxlim==64 .and. ix==44 .and. jy==0) then
          write(*,'(a,i4,9(1x,z8.8))') 'TRACE311 ',kz, &
            transfer(pold,0),transfer(pint,0),transfer(tvold,0),transfer(tv,0), &
            transfer(pold/pint,0),transfer(log(pold/pint),0),transfer(tv-tvold,0), &
            transfer(tv/tvold,0),transfer(log(tv/tvold),0)
        endif
"""


def instrument(source):
    """Return the module source with the trace added to the heights routine only."""
    start = source.index("subroutine verttransform_ecmwf_heights(")
    end = source.index("end subroutine verttransform_ecmwf_heights", start)
    routine = source[start:end]
    if routine.count(FIRST_ANCHOR) != 1:
        raise SystemExit(f"ambiguous trace anchor: {FIRST_ANCHOR}")
    routine = routine.replace(FIRST_ANCHOR, FIRST_ANCHOR + "\n" + FIRST_TRACE)
    # Trace before the state update so the operands are the routine's live values.
    if routine.count(STATE_ANCHOR) != 1:
        raise SystemExit("ambiguous integration trace anchor")
    routine = routine.replace(STATE_ANCHOR, STATE_TRACE + STATE_ANCHOR)
    return source[:start] + routine + source[end:]


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: instrument_shared_height_attribution.py <pristine.f90> <output.f90>")
    text = Path(sys.argv[1]).read_text(encoding="utf-8")
    Path(sys.argv[2]).write_text(instrument(text), encoding="utf-8", newline="\n")
