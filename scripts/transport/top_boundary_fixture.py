#!/usr/bin/env python3
"""Audit the #180/#213 top-boundary observations of FLEXPART 11.2 (#322).

``fixtures/transport/top-boundary-v3`` holds the raw rows of the original
``advance`` and ``pushpartdown`` routines. The technical gate reproduces those
raw files on every run (``gate_oracle.py``, group ``top-boundary``); this audit
decodes them again and checks coverage, observer transparency, the two recorded
independent builds and the receipt.

- direct-180: PUSH/ADVANCE observations of the unobserved link;
- flagged-213: gas-carrier stages, plus the unwrapped control link.

Usage: python scripts/transport/top_boundary_fixture.py
"""

import hashlib
import json
import math
import re
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import probe_receipt  # noqa: E402
from oracle_reference import release_pin  # noqa: E402
from probe_receipt import require, text_sha256  # noqa: E402

ROOT = HERE.parents[1]
FIXTURE = ROOT / "fixtures/transport/top-boundary-v3"
FAMILY = "PHYS-TOP-180-213"
INPUT = ROOT / "fixtures/interpolation/shared-height-v2/input.txt"
# The drivers and observers that produced the recorded rows.
DRIVERS = [
    "scripts/transport/top_boundary_oracle.f90",
    "scripts/transport/flagged_top_boundary_oracle.f90",
    "scripts/transport/flagged_top_observer.f90",
    "scripts/transport/flagged_top_link.sh",
]
EXPERIMENTS = {
    "direct-180": {"issue": 180, "outputs": ["output.txt"]},
    "flagged-213": {"issue": 213, "outputs": ["output.txt", "output-unwrapped.txt"]},
}
FIXTURE_FILES = [
    "input.txt", "direct-180/output.txt", "direct-180/report.json",
    "flagged-213/output.txt", "flagged-213/output-unwrapped.txt", "flagged-213/report.json",
    "reproducibility.json", "comparison-11.1.json", "run_manifest.json",
]
SCHEMA = {"id": "flexpart-gpu.top-boundary-fixture", "version": 3}
REPORT_SCHEMA = {"id": "flexpart-gpu.top-boundary-research", "version": 3}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def non_observation_lines(path: Path) -> list[str]:
    return [line for line in path.read_text().splitlines() if not line.startswith("OBS ")]


def decode_direct(path):
    """Retain every raw observation and reject missing/duplicate/nonfinite rows."""
    lines = path.read_text().splitlines()
    require(lines[0] == 'FLEXPART_TOP_BOUNDARY_ORACLE_V1', 'incorrect raw header')
    rows = {'GRID': [], 'PUSH': [], 'ADVANCE': []}
    for line in lines[1:]:
        fields = line.split()
        tag = fields.pop(0)
        require(tag in rows, 'unknown raw row')
        integers, reals, boolean = {'GRID': (3, 4, False), 'PUSH': (4, 1, True),
                                   'ADVANCE': (5, 8, True)}[tag]
        require(len(fields) == integers + reals + int(boolean), 'incorrect raw row width')
        row = [*map(int, fields[:integers]), *map(float, fields[integers:integers+reals])]
        require(all(math.isfinite(v) for v in row), 'nonfinite observation')
        if boolean:
            require(fields[-1] in ('T', 'F'), 'incorrect stopped flag')
            row.append(fields[-1] == 'T')
        rows[tag].append(row)
    require(len(rows['GRID']) == 8 and len(rows['PUSH']) == 24 and len(rows['ADVANCE']) == 72,
            'incomplete experiment')
    grids = {tuple(r[:3]): r[3:] for r in rows['GRID']}
    pushes = {tuple(r[:4]): r[4:] for r in rows['PUSH']}
    advances = {tuple(r[1:5]): r[5:] for r in rows['ADVANCE']}
    require(set(grids) == {(g,m,x) for g in (0,1) for m in (1,2) for x in (0,1)}, 'grid coverage')
    require(set(pushes) == {(g,d,s,z) for g in (0,1) for d in (-1,1) for s in (0,1) for z in (-1,0,1)},
            'boundary coverage')
    require(set(advances) == {(g,d,e,s) for g in (0,1) for d in (-1,1) for e in (0,1) for s in range(1,10)},
            'transport coverage')
    require([r[0] for r in rows['ADVANCE']] == list(range(1,73)), 'duplicate advance identifiers')
    top = grids[0,1,0][0]
    require(all(r[0] == top for r in grids.values()), 'run target changed')
    require(len({r[1] for key,r in grids.items() if key[0] == 0}) == 1, 'equal control differs')
    require(len({r[1] for key,r in grids.items() if key[0] == 1}) == 4, 'differing native geometry absent')
    require(grids[1,1,0][1] == top, 'initial column does not own the target')
    below = pushes[0,1,0,0][0]
    require(below < top, 'push must place strictly below shared top')
    for (g,d,s,z), (actual, stopped) in pushes.items():
        if z < 0:
            require(actual < top and not stopped, 'below-top input stopped or pushed upward')
        elif d == -1 and s == 1:
            require(stopped and actual >= top, 'backward settling must stop without top placement')
        else:
            require(actual == below and not stopped, 'inclusive boundary action changed')
    for (g,d,e,s), row in advances.items():
        start, old, end, slope, x, y, z, settling, stopped = row
        require(0.5 < x < 1 and y == 0, 'horizontal transport between column weights missing')
        require(settling < 0 if s == 9 else settling == 0, 'genuine settling route not exercised')
        if s != 9:
            require(not stopped and z < top, 'ordinary transport boundary failed')
        if s in (2,3,5,6,7):
            require(z == below, 'boundary crossing must return original placement')
        if s == 4:
            require(z < below and z != start, 'predictor placement/correction order undistinguished')
        if s == 9 and d == -1:
            require(stopped and z >= top, 'backward real settling failed to stop')
        require(row == advances[1-g,d,e,s], 'native-column/time top leaked into transport boundary')
    return {'target_top_m_agl': top, 'observed_placement_m_agl': below,
            'grid_columns': ['geometry', 'memory', 'x', 'shared_top_m', 'native_top_m', 'surface_pa', 'target_level_2_m'],
            'push_columns': ['geometry', 'direction', 'settling_enabled', 'input_top_offset_0.0001_m', 'returned_z_m', 'nstop'],
            'advance_columns': ['id', 'geometry', 'direction', 'epoch_1200_s', 'scenario', 'initial_z_m',
                                'old_w_unsigned_m_s', 'end_w_unsigned_m_s', 'x_slope_unsigned_m_s',
                                'returned_x_cells', 'returned_y_cells', 'returned_z_m', 'settling_m_s', 'nstop'],
            'rows': rows}


def decode_flagged(path, baseline):
    """Decode the #213 stages; ``baseline`` are the decoded #180 rows of the same build."""
    lines = path.read_text().splitlines()
    require(lines and lines[0] == 'FLEXPART_TOP_BOUNDARY_ORACLE_V2', 'incorrect raw header')
    rows = {'GRID': [], 'PUSH': [], 'ADVANCE': []}
    carriers, observations = {}, {}
    for line in lines[1:]:
        fields = line.split()
        require(bool(fields), 'empty raw row')
        tag, f = fields[0], fields[1:]
        if tag == 'OBS':
            require(len(f) == 15, 'incorrect observation width')
            row_id, stage, clock = int(f[0]), f[1], int(f[2])
            values = list(map(float, f[3:8]))
            require(all(math.isfinite(v) for v in values), 'nonfinite observation')
            require(all(v in ('T', 'F') for v in f[8:10]), 'malformed observation flags')
            for value, bits, form in zip(values, f[10:], ['d','d','d','f','f']):
                require(re.fullmatch('[0-9A-F]{' + ('16' if form=='d' else '8') + '}', bits), 'malformed raw bits')
                require(struct.pack('>' + form, value).hex().upper() == bits and
                        struct.unpack('>' + form, bytes.fromhex(bits))[0] == value,
                        'decimal/raw bit disagreement')
            table = observations.setdefault(row_id, {})
            require(stage not in table, 'duplicate observation identity')
            table[stage] = dict(zip(['x_cells','y_cells','z_m','settling_m_s','w_m_s'], values))
            table[stage].update(time_s=clock, lsettling=f[8]=='T', nstop=f[9]=='T',
                                bits=dict(zip(['x_f64','y_f64','z_f64','settling_f32','w_f32'], f[10:])))
        elif tag == 'CARRIER':
            require(len(f)==13 and f[-1] in ('T','F'), 'malformed carrier provenance')
            row_id, point, nspec, selected, shape = map(int, f[:5])
            require(row_id not in carriers, 'duplicate carrier')
            density, diameter, cunningham, estimate, mass = map(float, f[5:10])
            require(all(math.isfinite(v) for v in (density,diameter,cunningham,estimate,mass)), 'nonfinite carrier')
            carriers[row_id] = dict(release_point=point, nspec=nspec, selected_species=selected,
                shape=shape, density_kg_m3=density, dquer_original=diameter, cunningham=cunningham,
                vsetaver_m_s=estimate, release_mass=mass, mdomainfill=int(f[10]), ipin=int(f[11]), lsettling=f[12]=='T')
        else:
            require(tag in rows, 'unknown raw row')
            integers, reals, boolean = {'GRID':(3,4,False), 'PUSH':(4,1,True), 'ADVANCE':(5,8,True)}[tag]
            require(len(f)==integers+reals+int(boolean), 'incorrect raw row width')
            row = [*map(int,f[:integers]), *map(float,f[integers:integers+reals])]
            require(all(math.isfinite(v) for v in row), 'nonfinite output')
            if boolean:
                require(f[-1] in ('T','F'), 'malformed stop')
                row.append(f[-1]=='T')
            rows[tag].append(row)
    require(rows['GRID']==baseline['rows']['GRID'] and rows['PUSH']==baseline['rows']['PUSH'], 'frozen geometry/probes changed')
    require(len(rows['ADVANCE'])==64, 'missing scenario rows')
    identities = {tuple(r[1:5]) for r in rows['ADVANCE']}
    expected = {(g,d,e,s) for g in (0,1) for d in (-1,1) for e in (0,1) for s in range(1,9)}
    require(identities==expected, 'missing or duplicate direction/geometry/epoch/scenario')
    require([r[0] for r in rows['ADVANCE']]==list(range(1,65)), 'duplicate row identity')
    require(set(carriers)==set(observations)==set(range(1,65)), 'missing or unresolved carrier/observation')
    frozen = {tuple(r[1:5]):r for r in baseline['rows']['ADVANCE']}
    columns = baseline['advance_columns']
    top, placement = baseline['target_top_m_agl'], baseline['observed_placement_m_agl']
    cases = []
    mandatory = {'INPUT','CURRENT_IN','CURRENT_OUT','PREDICTOR_RAW','ADVANCED_IN',
                 'ADVANCED_OUT','CORRECTOR_RAW','FINAL'}
    for row in rows['ADVANCE']:
        case = dict(zip(columns,row))
        row_id,g,d,e,s = row[:5]
        require(row[5:9]==frozen[g,d,e,s][5:9], 'frozen #180 scientific input changed')
        carrier, stages = carriers[row_id], observations[row_id]
        require(set(stages)>=mandatory and set(stages)<=mandatory|{'PLACE_PREDICTOR','PLACE_CORRECTOR'}, 'missing/invented stage')
        expected_carrier = dict(release_point=1,nspec=1,selected_species=1,shape=0,density_kg_m3=-1.,
                dquer_original=10.,cunningham=1.,vsetaver_m_s=struct.unpack('f',struct.pack('f',-0.01))[0],
                release_mass=1.,mdomainfill=0,ipin=0,lsettling=True)
        require(carrier==expected_carrier, 'incorrect selected-carrier provenance')
        require(all(o['lsettling'] is True and o['settling_m_s']==0 and o['bits']['settling_f32']=='00000000' for o in stages.values()), 'flag disabled or nonzero settling velocity')
        require(case['settling_m_s']==0, 'nonzero returned settling')
        for name,o in stages.items():
            require(o['time_s']==(1200*e*d if name in ('INPUT','CURRENT_IN','CURRENT_OUT','PREDICTOR_RAW','PLACE_PREDICTOR') else (1200*e+600)*d), 'signed stage time changed')
        initial, current, pred, advanced, corr, final = [stages[k] for k in ('INPUT','CURRENT_IN','PREDICTOR_RAW','ADVANCED_IN','CORRECTOR_RAW','FINAL')]
        sequence = ['INPUT','CURRENT_IN','CURRENT_OUT','PREDICTOR_RAW']
        if 'PLACE_PREDICTOR' in stages:
            sequence.append('PLACE_PREDICTOR')
        sequence += ['ADVANCED_IN','ADVANCED_OUT','CORRECTOR_RAW']
        if 'PLACE_CORRECTOR' in stages:
            sequence.append('PLACE_CORRECTOR')
        sequence.append('FINAL')
        require(list(stages)==sequence, 'original observation sequence changed')
        for before,after in [('INPUT','CURRENT_IN'),('CURRENT_IN','CURRENT_OUT'),('ADVANCED_IN','ADVANCED_OUT')]:
            require(all(stages[before][k]==stages[after][k] for k in ('x_cells','y_cells','z_m','settling_m_s','nstop','lsettling')), 'sampling changed particle state')
        require(initial['z_m']==row[5] and initial['x_cells']==0.25 and initial['y_cells']==0, 'initial position changed')
        require(not current['nstop'], 'entry nstop not reset')
        pred_hit, corr_hit = pred['z_m']>=top, corr['z_m']>=top
        pred_stop, corr_stop = d==-1 and pred_hit, d==-1 and corr_hit
        require(advanced['nstop']==pred_stop, 'predictor stop branch disagrees')
        require(corr['nstop']==pred_stop and final['nstop']==(pred_stop or corr_stop), 'nstop not sticky within call')
        for name,hit,raw,after in [('PREDICTOR',pred_hit,pred,advanced), ('CORRECTOR',corr_hit,corr,final)]:
            placed = d==1 and hit
            require(('PLACE_'+name in stages)==placed, 'ordinary placement call missing/invented')
            require(after['z_m']==(placement if placed else raw['z_m']), 'stop retained height/ordinary placement disagrees')
        require(final['z_m']==case['returned_z_m'] and final['x_cells']==case['returned_x_cells'] and final['y_cells']==case['returned_y_cells'] and final['nstop']==case['nstop'], 'returned state differs from observation')
        require(0.5<final['x_cells']<1 and final['y_cells']==0, 'horizontal domain route changed')
        require(pred_hit == (s in (2,3,4,6,7)), 'frozen predictor encounter coverage changed')
        require(corr_hit == (s in (2,3,5,6,7) if d==-1 else s in (5,7)), 'frozen corrector encounter coverage changed')
        case.update(settling_enabled=True, carrier=carrier, stages=stages,
                    predictor_stop=pred_stop, corrector_stop=corr_stop,
                    predictor_encounter=pred_hit, corrector_encounter=corr_hit,
                    normal_placement=any(k.startswith('PLACE_') for k in stages),
                    original_stop_branch=pred_stop or corr_stop,
                    source_identity='pinned advance_mod.f90; original public advance',
                    target_identity='original verttransform_init; run-owned height(nz)',
                    execution='returned_public_advance', scientific_verdict='PASS_ORIGINAL_FLAGGED_ZERO_VELOCITY')
        cases.append(case)
    for c in cases:
        peer=next(p for p in cases if (p['geometry'],p['direction'],p['epoch_1200_s'],p['scenario'])==(1-c['geometry'],c['direction'],c['epoch_1200_s'],c['scenario']))
        require(c['returned_z_m']==peer['returned_z_m'] and c['nstop']==peer['nstop'], 'native top leaked into action')
    return dict(target_top_m_agl=top, observed_placement_m_agl=placement, grid_columns=baseline['grid_columns'],
                push_columns=baseline['push_columns'], advance_columns=columns, rows=rows, cases=cases)


def audit(fixture: Path = FIXTURE) -> dict:
    """Offline fail-closed audit of the committed fixture."""
    target = release_pin(root=ROOT)
    manifest = json.loads((fixture / "manifest.json").read_text())
    require(manifest["schema"] == SCHEMA and manifest["pinned_commit"] == target.pinned_commit,
            "fixture is not bound to the target reference")
    require(set(manifest["files_sha256"]) == set(FIXTURE_FILES), "incomplete v3 file inventory")
    for name, expected in manifest["files_sha256"].items():
        require(digest(fixture / name) == expected, f"changed v3 artifact: {name}")
    require(text_sha256(fixture / "input.txt") == text_sha256(INPUT), "changed #118 profile input")
    direct = decode_direct(fixture / "direct-180/output.txt")
    science = {"direct-180": direct, "flagged-213": decode_flagged(fixture / "flagged-213/output.txt", direct)}
    repro = json.loads((fixture / "reproducibility.json").read_text())
    require(repro["state"] == "PASS", "missing reproducibility record")
    for experiment, spec in EXPERIMENTS.items():
        report = json.loads((fixture / experiment / "report.json").read_text())
        require(report["schema"] == REPORT_SCHEMA and report["issue"] == spec["issue"]
                and report["state"] == "PASS", f"{experiment}: wrong report identity")
        require(report["science"] == science[experiment],
                f"{experiment}: decoded report and raw output disagree")
        provenance = report["provenance"]
        require(provenance["pinned_commit"] == target.pinned_commit, f"{experiment}: wrong revision")
        require(all(provenance["tools_sha256"][path] == text_sha256(ROOT / path) for path in DRIVERS),
                f"{experiment}: stale driver or observer identity")
        for name in spec["outputs"]:
            require(provenance["artifacts_sha256"][f"{experiment}/{name}"] == digest(fixture / experiment / name),
                    f"{experiment}: report does not bind {name}")
        if experiment == "flagged-213":
            require(provenance["unwrapped_control_exact"] is True
                    and non_observation_lines(fixture / experiment / "output.txt")
                    == non_observation_lines(fixture / experiment / "output-unwrapped.txt"),
                    "observer transparency not proved")
        runs = repro["experiments"][experiment]["runs"]
        require([run["build_origin"] for run in runs] == ["cache", "fresh"], f"{experiment}: two builds required")
        require(runs[0]["provenance"] == provenance, f"{experiment}: baseline is not the cache execution")
        require(runs[0]["provenance"]["artifacts_sha256"][f"{experiment}/output.txt"]
                == runs[1]["provenance"]["artifacts_sha256"][f"{experiment}/output.txt"],
                f"{experiment}: fresh build output differs")
    files = {name: fixture / name for name in FIXTURE_FILES if name not in ("run_manifest.json", "input.txt")}
    probe_receipt.verify(fixture / "run_manifest.json", family=FAMILY,
                         files={"case.json": fixture / "input.txt", **files})
    return {"state": "PASS", "fixture": fixture.relative_to(ROOT).as_posix(),
            "push_cases": 24, "direct_advance_cases": 72, "flagged_advance_cases": 64,
            "original_builds": 2,
            "scientific_verdict": "GENUINE_ORIGINAL_ROUTINE_ONLY_NO_GPU_PARITY"}


def main():
    try:
        print(json.dumps(audit()))
        return 0
    except (ValueError, KeyError, OSError) as error:
        print(json.dumps({"state": "FAIL", "error": str(error)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
