"""Can GRIB simple packing make a negative value from a field that has none? Control for #614.

Packs humidity of level 84 of one prepared analysis again with ecCodes, with its minimum raised to a floor.
Usage: packing.py <complete.grib of 2018-12-30 06 UTC>
"""
import sys, numpy as np, eccodes as ec
with open(sys.argv[1],'rb') as f:
    while True:
        h=ec.codes_grib_new_from_file(f)
        if ec.codes_get(h,'paramId')==133 and ec.codes_get(h,'level')==84: break
        ec.codes_release(h)
v=ec.codes_get_values(h)
for name,floor in (('observed',None),('minimum 0',0.0),('minimum 1e-12',1e-12),('minimum 3.3e-9',3.3e-9)):
    w=v.copy() if floor is None else np.maximum(v,floor)
    c=ec.codes_clone(h); ec.codes_set(c,'bitsPerValue',16); ec.codes_set_values(c,w)
    d=ec.codes_get_values(c)
    print(name,'R',ec.codes_get(c,'referenceValue'),'E',ec.codes_get(c,'binaryScaleFactor'),'decoded min',d.min(),'negatives',int((d<0).sum()),'max error',abs(d-w).max())
