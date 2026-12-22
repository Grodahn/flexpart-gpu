#!/usr/bin/env python3
"""Insert the #312 observation-only traces into a copy of verttransform_mod.f90.

The trace prints live binary32 operands and re-evaluates the routine's own
subexpressions for the four observed columns. Arithmetic and state updates stay
untouched. The caller must prove that the instrumented and the pristine objects
produce byte-identical output streams.
"""

from pathlib import Path
import sys

COLUMN = "nxlim==64 .and. (ix==24 .or. ix==25) .and. (jy==20 .or. jy==21)"
HEIGHT_ANCHOR = "        tvold=tv\n        pold=pint"
HEIGHT_TRACE = f"""        if ({COLUMN}) then
          write(*,'(a,3i4,11(1x,z8.8))') 'HEIGHT312 ',ix,jy,kz, &
            transfer(pold,0),transfer(pint,0),transfer(tvold,0),transfer(tv,0), &
            transfer(pold/pint,0),transfer(log(pold/pint),0),transfer(tv-tvold,0), &
            transfer(tv/tvold,0),transfer(log(tv/tvold),0), &
            transfer(uvzlev(ix,jy,kz-1),0),transfer(uvzlev(ix,jy,kz),0)
        endif
"""
REMAP_ANCHOR = "          vv(ix,jy,iz,n)=(vvh(ix,jy,kz-1)*dz2+vvh(ix,jy,kz)*dz1)/dz\n"
REMAP_TRACE = "".join(f"""          if ({COLUMN}) then
            write(*,'(a,5i4,13(1x,z8.8))') 'REMAP312 ',{component},ix,jy,iz,kz, &
              transfer(height(iz),0),transfer(etauvheight(ix,jy,kz-1,n),0),transfer(etauvheight(ix,jy,kz,n),0), &
              transfer({native}(ix,jy,kz-1),0),transfer({native}(ix,jy,kz),0), &
              transfer(dz1,0),transfer(dz2,0),transfer(dz,0), &
              transfer({native}(ix,jy,kz-1)*dz2,0),transfer({native}(ix,jy,kz)*dz1,0), &
              transfer({native}(ix,jy,kz-1)*dz2+{native}(ix,jy,kz)*dz1,0), &
              transfer({prepared}(ix,jy,iz,n),0),0
          endif
""" for component, native, prepared in ((0, "uuh", "uu"), (1, "vvh", "vv")))


def instrument(source):
    """Return the module source with one trace per observed routine."""
    source = source.replace("\r\n", "\n")
    for routine, anchor, replacement in (
            ("verttransform_ecmwf_heights", HEIGHT_ANCHOR, HEIGHT_TRACE + HEIGHT_ANCHOR),
            ("verttransform_ecmwf_windfields", REMAP_ANCHOR, REMAP_ANCHOR + REMAP_TRACE)):
        start = source.index(f"subroutine {routine}(")
        end = source.index(f"end subroutine {routine}", start)
        body = source[start:end]
        if body.count(anchor) != 1:
            raise SystemExit(f"ambiguous trace anchor in {routine}")
        source = source[:start] + body.replace(anchor, replacement) + source[end:]
    return source


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: instrument.py <pristine.f90> <output.f90>")
    Path(sys.argv[2]).write_text(instrument(Path(sys.argv[1]).read_text(encoding="utf-8")),
                                 encoding="utf-8", newline="\n")
