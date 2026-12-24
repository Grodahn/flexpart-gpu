# M1 validation of the registered cases A-E (#446)

- Verdict: **PASS** (PASS, projection PASS)
- Evidence level: paired FLEXPART 11.2 oracle validation on hardware
- Registration: `1e5ed607428d37909f688a8cce4286f4ec261fd8b4926327931b1e1a70c5311f`
- Repeats identical: {'candidate': True, 'original': True}

| Case | Outcome | First failure | Largest east / north / vertical error | Share of the budget | Fate original / candidate |
| --- | --- | --- | --- | --- | --- |
| M1-ERA5-PREC-292-A | PASS | none | 0.0006 m / 0.000837 m / 6.91e-07 m | 27.7% | airborne / airborne |
| M1-ERA5-PREC-292-B | PASS | none | 0.0102 m / 0.00482 m / 0.000152 m | 17.2% | airborne / airborne |
| M1-ERA5-PREC-292-C | PASS | none | 0.00246 m / 0.00438 m / 0.00027 m | 10.5% | airborne / airborne |
| M1-ERA5-PREC-292-D | PASS | none | 0.00436 m / 0.00448 m / 0.00132 m | 42.7% | [[10, 'predictor', 'east']] / [[10, 'predictor', 'east']] |
| M1-ERA5-PREC-292-E | PASS | none | 0.0241 m / 0.0216 m / 0.00245 m | 27.5% | airborne / airborne |

A verdict covers only these cases. Not covered:

- other cases, analyses, grids, levels, sync intervals and longer durations; no extrapolation to 24 or 48 hours
- 600 s sync interval (#292-D600): no admitted original route
- ground contact: the original reflects, the GPU clamps at zero (#280)
- model top, west, south and north edges, periodic longitude and polar routes
- a corrector exit and any tube that touches an edge without a proven crossing
- turbulence, convection, settling, deposition, decay, nests, backward runs and restarts
- other GPU shader sources, another Y scale or another FLEXPART build
