"""PA-C1 (validation and harvest of the shift's calibration record) and PA-B (PI shift brief).

  python -m seeded_xas_analysis.pa_b --shift 20261204N [--points-root R] [--out-root O] [--post]

PA-C1: P1 calib.validate on calib_<id>.json (else _latest, flagged), every run's sidecar
constants_used checked against the entries accepted this shift (PA-V of each sd result), fragments
and sd results listed, events set_shift / dccm_out / lag_alarm / dark listed.
PA-B: sections (1)-(9) of 04 PA-B from the calibration JSON and this shift's sd results; lines
that need analyses not built or data not yet in say "pending". Writes
<out_root>/shift_<id>/sd/brief_<id>.md and .json; posts to the eLog only with --post.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import elog as EL
from . import fragments as FR
from . import io as IO
from . import pa_base as B

CONSTANT_ORDER = ('rowland', 'k_offset', 'dccm_offset', 'd1_sase', 'trajectory_s1', 'trajectory_s2',
                  'trajectory_s1_seeded', 'lenses', 'focus', 'seer_positions', 'xrt_position', 'xrt_map',
                  'seer_map', 'lags', 'd1_seeded', 'subscan_map', 'repeatability', 'acceptance_sase', 'acceptance')
NOISE_TARGET = 0.01


def _load_calib(points_root: Path, sid: str):
    d = Path(points_root) / ('shift_%s' % sid) / 'calib'
    for nm, final in (('calib_%s.json' % sid, True), ('calib_%s_latest.json' % sid, False)):
        p = d / nm
        if p.exists():
            try:
                return json.loads(p.read_text()), p, final
            except ValueError as ex:
                return None, p, final
    return None, None, False


def _accepted(rec, name):
    out = None
    for e in ((rec or {}).get('ledger') or {}).get(name) or []:
        if e.get('status') == 'accepted' and e.get('shift_id') == (rec or {}).get('shift_id'):
            out = e
    return out


def pa_c1(sid: str, points_root, out_root) -> Dict[str, Any]:
    rec, path, final = _load_calib(points_root, sid)
    res: Dict[str, Any] = dict(analysis='PA-C1', shift_id=sid, calib_path=str(path) if path else None,
                               final=final, problems=[], runs=[], constants_violations=[], events={})
    if rec is None:
        res['problems'].append('no calibration JSON for shift %s under %s' % (sid, points_root))
    else:
        _, calib = IO.p1()
        res['problems'] = list(calib.validate(rec))
        if not final:
            res['problems'].append('final calib_%s.json not written yet (x.end_of_shift()); _latest used' % sid)
        for ev in rec.get('events') or []:
            t = ev.get('type')
            if t in ('set_shift', 'dccm_out', 'dccm_in', 'lag_alarm', 'dark', 'retune', 'k_manual', 'forced'):
                res['events'].setdefault(t, []).append(ev)
        res['env'] = rec.get('env')
    sd = FR.shift_dir(out_root, sid) / 'sd'
    for p in sorted(sd.glob('run*_*.json')):
        if p.name.endswith('_common.json'):
            continue
        try:
            r = json.loads(p.read_text())
        except ValueError:
            continue
        if 'dispatch_key' not in r and 'kind' not in r:
            continue
        pv = r.get('pa_v') or {}
        row = dict(run=r.get('run'), kind=r.get('kind'), dispatch_key=r.get('dispatch_key'),
                   fails=r.get('fails'), tags=r.get('tags'), forced=pv.get('forced'), k_manual=pv.get('k_manual'),
                   k_override=pv.get('k_override'), latency_s=(r.get('latency') or {}).get('run_end_to_post_s'),
                   fragments=[Path(f).name for f in r.get('fragments') or []])
        if pv and not pv.get('ok', True):
            res['constants_violations'].append(dict(run=r.get('run'), missing=pv.get('missing'), stale=pv.get('stale')))
        res['runs'].append(row)
    fd = FR.shift_dir(out_root, sid) / 'calib' / 'fragments'
    res['fragments'] = sorted(p.name for p in fd.glob('*.json')) if fd.is_dir() else []
    res['verdict'] = 'pass' if not [p for p in res['problems'] if 'not written yet' not in p] and \
        not res['constants_violations'] else 'fail'
    return res


def _fmt(v, nd=2, unit=''):
    if isinstance(v, (int, float)) and B.finite(v):
        return ('%.' + str(nd) + 'f%s') % (v, unit)
    return 'n/a'


def brief(sid: str, points_root, out_root) -> Dict[str, Any]:
    c1 = pa_c1(sid, points_root, out_root)
    rec, _, _ = _load_calib(points_root, sid)
    rec = rec or {}
    L: List[str] = ['# Shift brief %s (seeded DCCM XAS, mfx102094727)' % sid,
                    'generated %s by PA-B; "pending" = not yet available or not built' % FR.utc_iso(), '']
    # (1) calibration table
    L.append('## (1) Calibration table')
    steps = rec.get('steps') or {}
    for nm in CONSTANT_ORDER:
        e = _accepted(rec, nm)
        if e is None:
            L.append('- %s: not accepted' % nm)
            continue
        v = e.get('value')
        vs = _fmt(v, 3) if isinstance(v, (int, float)) else str(v)
        L.append('- %s: %s %s +- %s (%s, runs %s)' % (nm, vs, e.get('unit', ''), _fmt(e.get('sigma'), 3),
                                                    e.get('source'), [r.get('run') for r in e.get('runs') or []]))
    d = rec.get('dccm') or {}
    st, en = d.get('offset_eV'), d.get('offset_eV_end')
    L.append('- DCCM offset start %s eV, S4e end %s eV, drift %s eV' % (
        _fmt(st, 3), _fmt(en, 3), _fmt(en - st, 3) if B.finite(st) and B.finite(en) else 'pending'))
    if steps:
        L.append('- steps: ' + ', '.join('%s %s' % (k, (v or {}).get('status')) for k, v in steps.items()))
    L.append('- minutes planned/actual, change vs previous shift: pending')
    # (2) beam ledger
    L.append('')
    L.append('## (2) Beam ledger')
    bm = [ev for ev in rec.get('events') or [] if ev.get('type') == 'beam_mode']
    L.append('- beam_mode events: %d%s' % (len(bm), (' (first seeded: %s)' % next(
        (ev.get('t_utc') for ev in bm if 'seeded' in json.dumps(ev)), 'none')) if bm else ''))
    try:
        _, calib = IO.p1()
        dl = calib.seeding_deadline(sid)
        L.append('- seeding deadline: %s' % (dl.isoformat() if dl else 'n/a (test shift)'))
    except Exception:
        L.append('- seeding deadline: n/a')
    L.append('- seeded uptime (PA-U): pending')
    # (3) subscan
    L.append('')
    L.append('## (3) Subscan')
    rp = rec.get('repeatability') or {}
    L.append('- repeatability: %s (rms %s eV, max %s eV, drift %s eV/h); map mode not used on 12/4' % (
        rp.get('verdict', 'pending'), _fmt(rp.get('rms_eV'), 3), _fmt(rp.get('max_eV'), 3),
        _fmt(rp.get('drift_eV_per_h'), 3)))
    tts = []
    for kind in ('acceptance', 'xanes', 'sase_xanes', 'd3_subscan_map'):
        for r in FR.list_sd(out_root, sid, kind):
            t = (r.get('analyses') or {}).get('PA-TT')
            if isinstance(t, dict) and t.get('n'):
                tts.append((r.get('run'), t))
    if tts:
        L.append('- PA-TT: %d runs, live - sd rms per run: %s' % (len(tts), ', '.join(
            'r%s %s' % (run, _fmt(t.get('live_minus_sd_rms_eV'), 3)) for run, t in tts)))
    L.append('- s per point, contingency levels: pending')
    # (4) data
    L.append('')
    L.append('## (4) Data')
    for kind in ('xanes', 'sase_xanes'):
        rs = FR.list_sd(out_root, sid, kind)
        if not rs:
            L.append('- %s: no scans' % kind)
            continue
        last = (rs[-1].get('analyses') or {}).get('PA-X1') or {}
        mg = (last.get('merge') or {}).get('normalised') or {}
        n = mg.get('noise_rms')
        L.append('- %s: %d scans, merged noise %s of the edge jump (target <= 1%%, D54): %s' % (
            kind, len(rs), _fmt(100 * n, 2, '%') if B.finite(n) else 'n/a',
            'met' if (B.finite(n) and n <= NOISE_TARGET) else 'not met'))
    L.append('- scans/hours needed, seeded vs SASE S/N per hour: pending')
    # (5) sample and jet
    L.append('')
    L.append('## (5) Sample and jet')
    L.append('- water-ring and SEER jet indicators, blank, t2g/edge drift (PA-X4, PA-X8): pending')
    # (6) monitors
    L.append('')
    L.append('## (6) Monitors')
    for m in rec.get('monitors') or []:
        L.append('- %s: lag %s, r0 %s' % (m.get('bld_name'), m.get('lag_shots'), _fmt(m.get('r0'), 3)))
    la = c1['events'].get('lag_alarm') or []
    L.append('- lag alarms: %d' % len(la))
    darks = c1['events'].get('dark') or []
    L.append('- dark runs (D59): %s' % (', '.join('%s run %s' % ((ev.get('detail') or ev).get('detector'),
                                                                 (ev.get('detail') or ev).get('run')) for ev in darks)
                                        or 'none logged'))
    L.append('- lower-noise I0 (PA-X9), linearity: pending')
    # (7) energy checks
    L.append('')
    L.append('## (7) Energy checks')
    sm = rec.get('seer_map') or {}
    L.append('- SEER map coverage: %s-%s eV (D46 window 7085-7160 eV)' % (_fmt(sm.get('e_lo_eV'), 1),
                                                                         _fmt(sm.get('e_hi_eV'), 1)))
    acc = (rec.get('acceptance') or {})
    for mode in ('seeded', 'sase'):
        for a in acc.get(mode) or []:
            L.append('- acceptance %s %s run %s: %s, inflection %s eV (record only)' % (
                mode, a.get('when'), a.get('run'), a.get('verdict'), _fmt(a.get('inflection_real_eV'), 2)))
    L.append('- XRT and SEER delivered-energy deltas (PA-X2, PA-X2S): pending')
    # (8) next-shift inputs
    L.append('')
    L.append('## (8) Next-shift inputs')
    ub = ((rec.get('subscan') or {}).get('usable_band')) or []
    L.append('- step-D3 usable band: %s' % (', '.join('%s-%s eV' % (_fmt(b.get('lo_eV'), 1), _fmt(b.get('hi_eV'), 1))
                                                   for b in ub) or 'pending'))
    L.append('- step-S9 lens track offset: %s mm' % _fmt((rec.get('lenses_track') or {}).get('offset_mm'), 1))
    L.append('- step durations, ACR issues: pending')
    # (9) decisions
    L.append('')
    L.append('## (9) Decisions with evidence (PI)')
    L.append('- map mode as default, SASE production share, 12/6 EXAFS range, dwell law (D7): pending')
    # PA-C1
    L.append('')
    L.append('## PA-C1 validation')
    L.append('- calibration JSON: %s (%s)' % (c1['calib_path'], 'final' if c1['final'] else 'latest'))
    L.append('- validator: %s' % ('; '.join(c1['problems']) or 'clean'))
    L.append('- runs analysed: %d; constants_used violations: %d; fragments: %d' % (
        len(c1['runs']), len(c1['constants_violations']), len(c1['fragments'])))
    for r in c1['runs']:
        if r.get('forced') or r.get('k_manual') or r.get('k_override'):
            L.append('  - run %s forced=%s k_manual=%s k_override=%s' % (r['run'], r['forced'], r['k_manual'],
                                                                        r['k_override']))
    text = '\n'.join(L) + '\n'
    return dict(shift_id=sid, text=text, pa_c1=c1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--shift', required=True)
    ap.add_argument('--exp', default='mfx102094727')
    ap.add_argument('--points-root', default=None)
    ap.add_argument('--out-root', default=None)
    ap.add_argument('--post', action='store_true')
    a = ap.parse_args(argv)
    exp_res = Path('/sdf/data/lcls/ds/mfx/%s/results' % a.exp)
    pr = Path(a.points_root) if a.points_root else exp_res
    orr = Path(a.out_root) if a.out_root else exp_res
    b = brief(a.shift, pr, orr)
    d = FR.shift_dir(orr, a.shift) / 'sd'
    FR._atomic_write(d / ('brief_%s.md' % a.shift), b['text'])
    FR._atomic_write(d / ('brief_%s.json' % a.shift), json.dumps(FR.jsonable(b), indent=1, allow_nan=False))
    EL.post(a.exp, b['text'], step='brief', post=a.post)
    return 0


if __name__ == '__main__':
    sys.exit(main())
