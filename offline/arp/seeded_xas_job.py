#!/usr/bin/env python
"""ARP END_OF_RUN job for mfx102094727 seeded XAS (P4).

One job per run: P2's run_common (PA0, PA-SC 1-8, PA2, PA1), PA-V (lite), then the per-type
analyses chosen by the points-sidecar dispatch key (kind / when / mode), fragments into
<out_root>/shift_<id>/calib/fragments/, the full sd result <out_root>/shift_<id>/sd/run<NNNN>_<kind>.json,
a short text summary, and (with --post only) one eLog post. Never raises on data problems:
every analysis is wrapped; the summary lists FAIL lines.

  python seeded_xas_job.py --run 12                       # dry run: no eLog post
  python seeded_xas_job.py --run 12 --post                # on shift, from ARP

Points records are read from --points-root (hutch-python's results folder; default: the mfxopr
home folder if it holds this experiment, else the experiment results dir); fragments and sd
results go to --out-root (default /sdf/data/lcls/ds/mfx/<exp>/results).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
OFFLINE = HERE.parent
if str(OFFLINE) not in sys.path:
    sys.path.insert(0, str(OFFLINE))

from seeded_xas_analysis import fragments as FR          # noqa: E402
from seeded_xas_analysis import elog as EL               # noqa: E402

EXP = 'mfx102094727'
EXP_RESULTS = '/sdf/data/lcls/ds/mfx/{exp}/results'
HUTCH_RESULTS = '/sdf/home/m/mfxopr/seeded_xas/{exp}/results'
LATENCY_BUDGET_S = 11 * 60
HEAVY_KINDS = ('s6_spec_maps', 's5_xrt_position')          # PA-LAT: one XANES scan (04 0.1, L2)

# step label for the eLog tag, per kind
STEP = {'s7_k_offset': 'S7', 's4_dccm_foil': 'S4', 'd1_sase': 'D1S', 'd1_seeded': 'D1', 's6_spec_maps': 'S6',
        's8_lag_test': 'S8', 'd3_subscan_map': 'D3', 'acceptance': 'D4', 'xanes': 'X1', 'sase_xanes': 'X1',
        'solvent_blank': 'X8', 'e1_pink_foil': 'E1', 'rowland_align': 'RW', 'seer_check': 'S10',
        's1_crosshairs': 'S1', 's2_dccm_walk': 'S2', 'dccm_test': 'DCCM', 'lens_ab': 'LAB'}


def default_points_root(exp: str) -> Path:
    h = Path(HUTCH_RESULTS.format(exp=exp))
    if h.is_dir():
        return h
    return Path(EXP_RESULTS.format(exp=exp))


def _analysis_table():
    from seeded_xas_analysis import pa_s4, pa_d4, pa_x1, pa_s7, pa_tt, pa_d3, pa_d1, pa_s5s6
    return {'PA-S4': pa_s4, 'PA-S4e': pa_s4, 'PA-D4': pa_d4, 'PA-D4S': pa_d4, 'PA-X1': pa_x1,
            'PA-S7': pa_s7, 'PA-TT': pa_tt, 'PA-D3': pa_d3, 'PA-D1S': pa_d1, 'PA-D1': pa_d1,
            'PA-S5/S6': pa_s5s6}


def pa_v(rd) -> Dict[str, Any]:
    """PA-V lite: constants_used ids against this shift's accepted entries; forced/k_manual/k_override."""
    side = rd.sidecar or {}
    used = side.get('constants_used') or {}
    out = dict(forced=bool(side.get('forced')), k_manual=bool(side.get('k_manual')),
               k_override=side.get('k_override'), missing=[], stale=[], n_used=len(used))
    led = (rd.calib or {}).get('ledger') or {}
    ids = {}
    for name, ents in led.items():
        for e in ents or []:
            ids[e.get('id')] = e
    for name, eid in used.items():
        eid = eid.get('id') if isinstance(eid, dict) else eid
        e = ids.get(eid)
        if e is None:
            if rd.calib is not None:
                out['missing'].append('%s:%s' % (name, eid))
        elif e.get('status') != 'accepted' or e.get('shift_id') != rd.shift_id:
            out['stale'].append('%s:%s (%s)' % (name, eid, e.get('status')))
    out['ok'] = not (out['missing'] or out['stale'])
    return out


def lags_fragment(rd) -> Optional[dict]:
    mons = [{k: m.get(k) for k in ('bld_name', 'lag_shots', 'r0', 'best_lag', 'bykik_drops', 'paired_fraction',
                                   'pedestal')} for m in (rd.lags or {}).get('monitors', [])]
    if not mons:
        return None
    return FR.make_entry('lags', 'see monitors', '-', rd.shift_id, rd.run, sigma_reason='per-monitor r0',
                         method={'analysis': 'PA2 (P2 lags.pa2)', 'reference': 'Jungfrau line ROI'},
                         monitors=mons)


def clock_fragment(rd) -> Optional[dict]:
    c = rd.clock or {}
    if c.get('delta_s') is None:
        return None
    e = FR.make_entry('clock', c.get('delta_s'), 's', rd.shift_id, rd.run, sigma=c.get('sigma_s'),
                         method={'analysis': 'PA-SC 3 (P2 clock.estimate)'},
                         delta_s=c.get('delta_s'), sigma_s=c.get('sigma_s'),
                         p_hat_s=c.get('p_hat_s'), n_writes=c.get('n_writes'))
    e['run'] = int(rd.run)
    return e


def run_job(exp: str, run: int, points_root=None, out_root=None, smd_path=None, calib_path=None,
            post: bool = False, printer=print, n_boot: int = 200, write_common: bool = True) -> Dict[str, Any]:
    from seeded_xas_analysis.common import run_common, _write
    t_job = time.time()
    points_root = Path(points_root) if points_root else default_points_root(exp)
    out_root = Path(out_root) if out_root else Path(EXP_RESULTS.format(exp=exp))
    report: Dict[str, Any] = dict(exp=exp, run=int(run), points_root=str(points_root), out_root=str(out_root),
                                  analyses={}, fragments=[], fails=[], warnings=[], dry_run=not post)
    heavy = False
    try:                                   # projections only for the map runs (S5/S6)
        from seeded_xas_analysis import io as IO
        _, sj, _ = IO.find_points(run, points_root, exp)
        heavy = bool(sj) and IO.read_sidecar(sj).get('kind') in HEAVY_KINDS
    except Exception:
        heavy = False
    try:
        rd = run_common(exp, run, smd_path=smd_path, results_root=points_root, calib_path=calib_path,
                        write=False, heavy=heavy)
    except FileNotFoundError as ex:
        report['fails'].append('smalldata missing: %s' % ex)
        printer('FAIL run %s: %s' % (run, ex))
        return report
    except Exception as ex:
        report['fails'].append('run_common crashed: %r' % ex)
        report['traceback'] = traceback.format_exc()
        printer('FAIL run %s: run_common crashed: %r' % (run, ex))
        return report
    sid = rd.shift_id
    report.update(kind=rd.kind, shift_id=sid, dispatch_key=rd.dispatch_key, tags=list(rd.tags),
                  errors=list(rd.errors), timing_common=dict(rd.timing))
    if write_common and rd.rows:
        try:
            _write(rd, FR.shift_dir(out_root, sid) / 'sd', out_root)
        except Exception as ex:
            report['warnings'].append('common outputs not written: %r' % ex)
    try:
        report['pa_v'] = pa_v(rd)
    except Exception as ex:
        report['warnings'].append('PA-V failed: %r' % ex)
    frags: List[dict] = []
    lines: List[str] = []
    accept: List[str] = []
    table = _analysis_table()
    if not rd.rows:
        lines.append('no points record: PA1 only (%s)' % ', '.join(rd.tags))
    order = sorted(rd.analyses or [], key=lambda n: 0 if n == 'PA-TT' else 1)   # PA-D3/PA-R read PA-TT
    for name in order:
        mod = table.get(name)
        if mod is None:
            report['analyses'][name] = {'status': 'not built'}
            continue
        if name in report['analyses']:
            continue
        try:
            t = time.perf_counter()
            kw = {'n_boot': n_boot} if name in ('PA-S4', 'PA-S4e', 'PA-TT') else {}
            if name in ('PA-D4', 'PA-D4S', 'PA-X1', 'PA-D1', 'PA-D1S'):
                kw['out_root'] = out_root
            if name == 'PA-D3':
                kw['analyses'] = report['analyses']
            res = mod.analyse(rd, **kw)
            res['elapsed_s'] = round(time.perf_counter() - t, 3)
            report['analyses'][name] = res
        except Exception as ex:
            report['analyses'][name] = {'status': 'crashed', 'error': repr(ex), 'traceback': traceback.format_exc()}
            report['fails'].append('%s crashed: %r' % (name, ex))
            lines.append('FAIL %s crashed: %r' % (name, ex))
            continue
        try:
            fr = mod.fragment(rd, res, **({'out_root': out_root} if name in ('PA-D4', 'PA-D4S') else {}))
            for e in ([fr] if isinstance(fr, dict) else (fr or [])):
                frags.append(e)
        except Exception as ex:
            report['fails'].append('%s fragment crashed: %r' % (name, ex))
            lines.append('FAIL %s fragment crashed: %r' % (name, ex))
        try:
            lines.append('%s: %s' % (name, mod.summary(res)))
        except Exception as ex:
            lines.append('%s: summary failed %r' % (name, ex))
    if rd.kind == 'acceptance' and isinstance(report['analyses'].get('PA-TT'), dict):
        try:
            from seeded_xas_analysis import pa_d3
            r = pa_d3.repeatability(rd, report['analyses']['PA-TT'], out_root)
            if r is not None:
                report['analyses']['PA-R'] = r
                frags.append(pa_d3.repeatability_fragment(rd, r))
                lines.append('PA-R: repeatability vs run %s: rms %.3f eV, max %.3f eV, drift %s eV/h -> %s '
                             '(record only on 12/4)' % (r['runs'][0], r['rms_eV'], r['max_eV'],
                                                       '%.3f' % r['drift_eV_per_h'] if r['drift_eV_per_h']
                                                       is not None else 'n/a', r['verdict']))
        except Exception as ex:
            report['fails'].append('PA-R crashed: %r' % ex)
    x1 = report['analyses'].get('PA-X1')
    if isinstance(x1, dict) and x1.get('merge') and sid:
        try:                                   # PA-X5 cumulative merge summary (04 0.2 path, ASSUMED)
            mp = FR.shift_dir(out_root, sid) / 'sd' / ('merge_%s.json' % sid)
            cur = json.loads(mp.read_text()) if mp.exists() else {}
            cur['%s:%s' % (rd.kind, x1.get('sample'))] = x1['merge']
            FR._atomic_write(mp, json.dumps(FR.jsonable(cur), indent=1, allow_nan=False))
            report['merge_file'] = str(mp)
        except Exception as ex:
            report['warnings'].append('merge summary not written: %r' % ex)
    if rd.kind == 's8_lag_test':
        fr = lags_fragment(rd)
        if fr:
            frags.append(fr)
    if rd.rows:
        try:
            fr = clock_fragment(rd)
            if fr:
                frags.append(fr)
        except Exception as ex:
            report['warnings'].append('clock fragment: %r' % ex)
    if not sid:
        report['fails'].append('no shift_id in the sidecar: no fragment written')
        frags = []
    for e in frags:
        try:
            p = FR.write_fragment(out_root, e, run)
            report['fragments'].append(str(p))
            if e['name'] not in ('clock',):
                accept.append(e['name'])
        except Exception as ex:
            report['fails'].append('fragment %s refused: %s' % (e.get('name'), ex))
            lines.append('FAIL fragment %s refused: %s' % (e.get('name'), ex))
    # PA-LAT
    t_end = (rd.sidecar or {}).get('t_end')
    lat = (time.time() - float(t_end)) if isinstance(t_end, (int, float)) else None
    report['latency'] = dict(run_end_utc=t_end, job_s=round(time.time() - t_job, 2), run_end_to_post_s=lat,
                             over_budget=bool(lat is not None and lat > LATENCY_BUDGET_S))
    if report['latency']['over_budget']:
        lines.append('WARNING latency %.0f s > one XANES scan (%d s): per-scan drift check moves to AMI P6'
                     % (lat, LATENCY_BUDGET_S))
    pv = report.get('pa_v') or {}
    if pv and not pv.get('ok', True):
        lines.append('PA-V: constants not accepted/stale at run start: %s' % ', '.join(pv['missing'] + pv['stale']))
    if pv.get('forced') or pv.get('k_manual') or pv.get('k_override'):
        lines.append('PA-V: forced=%s k_manual=%s k_override=%s' % (pv.get('forced'), pv.get('k_manual'),
                                                                      pv.get('k_override')))
    if 'attenuated_mono' in rd.tags:
        lines.append('FLAG attenuated_mono: MFX attenuator transmission < 1 on a mono-beam run (D70)')
    if rd.tags:
        lines.append('tags: %s' % ', '.join(rd.tags))
    step = STEP.get(rd.kind, rd.kind or 'unknown')
    head = '; '.join(l for l in lines if l.startswith('PA-')) or 'PA1 only'
    text = EL.format_post(int(run), step, '%s (%s)' % (rd.dispatch_key or rd.kind, sid), report['fragments'],
                          lat, lines=lines, accept=accept)
    text += '\nmonitors: throughput HXX:DG1:BMMON / GDET:FEE1:241:ENRC; I0 %s' % (
        'MFX:DG1:BMMON' if 'DG1' in str((rd.sidecar or {}).get('plan', {}).get('i0_mon', 'DG2')).upper()
        else 'MFX:DG2:BMMON')
    report['summary'] = text
    report['head'] = head
    try:
        report['sd_file'] = str(FR.write_sd(out_root, sid, run, rd.kind or 'unknown', report))
        report['summary_file'] = str(FR.write_text(out_root, sid, run, rd.kind or 'unknown', text))
    except Exception as ex:
        report['fails'].append('sd write failed: %r' % ex)
    report['elog'] = EL.post(exp, text, step=step, run=run, post=post, printer=printer)
    EL.counters([['kind', rd.kind], ['result', head[:60]], ['fragments', len(report['fragments'])]],
                post=post, printer=printer)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--exp', default=os.environ.get('EXPERIMENT', EXP))
    ap.add_argument('--run', type=int, default=int(os.environ.get('RUN_NUM', '0') or 0))
    ap.add_argument('--points-root', default=os.environ.get('SEEDED_XAS_POINTS_ROOT'),
                    help='hutch-python results root holding shift_<id>/points (default %s if present, else %s)'
                    % (HUTCH_RESULTS, EXP_RESULTS))
    ap.add_argument('--out-root', default=os.environ.get('SEEDED_XAS_OUT_ROOT'),
                    help='where fragments / sd results go (default %s)' % EXP_RESULTS)
    ap.add_argument('--smd', default=None, help='smalldata h5 (default hdf5/smalldata/<exp>_Run<NNNN>.h5)')
    ap.add_argument('--calib', default=None, help='calibration JSON override')
    ap.add_argument('--post', action='store_true', help='post to the eLog (default: dry run, print only)')
    ap.add_argument('--n-boot', type=int, default=200)
    ap.add_argument('--wait-smd', type=float, default=0.0,
                    help='seconds to wait for the smalldata file to appear (ARP after the producer)')
    a = ap.parse_args(argv)
    if not a.run:
        ap.error('--run (or $RUN_NUM) is required')
    if a.wait_smd > 0:
        smd = Path(a.smd) if a.smd else Path('/sdf/data/lcls/ds/mfx/%s/hdf5/smalldata/%s_Run%04d.h5'
                                             % (a.exp, a.exp, a.run))
        t0 = time.time()
        while not smd.exists() and time.time() - t0 < a.wait_smd:
            time.sleep(10)
    rep = run_job(a.exp, a.run, points_root=a.points_root, out_root=a.out_root, smd_path=a.smd,
                  calib_path=a.calib, post=a.post, n_boot=a.n_boot)
    if a.post:
        print(rep.get('summary', ''))          # dry run: EL.post already printed it
    for f in rep.get('fails', []):
        print('FAIL', f)
    return 0 if not rep.get('fails') else 1


if __name__ == '__main__':
    sys.exit(main())
