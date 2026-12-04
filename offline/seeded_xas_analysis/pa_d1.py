"""PA-D1S / PA-D1 throughput levels (D1; 04 PA-D1S, PA-D1).

Per energy (dwell windows grouped by target real energy): per-shot T = HXX:DG1:BMMON /
GDET:FEE1:241:ENRC over chain-v1 shots (no jet cut, no seeded cut), mean T (ratio of sums),
sigma/mean, histogram, SASE gamma M = 1/(sigma/mean)^2, T normalised to AT2L0 = 1 (att_at2l0 of
the rows). Seeded: ratio to the SASE level at that energy (calibration JSON seeding.d1, else this
shift's latest d1_sase sd result), >= 1.5 else "call ACR"; fraction of shots above the SASE
mean; T_cut = midpoint of the SASE and seeded means; purity = fraction of shots above T_cut.

Units: the live D1 level and the acceptance throughput check use the points-record
tput_ratio (CA means, HXX:DG1:BMMON:SUM / gas detector mJ). The BLD ratio is in different units,
so the fragment's t_sase / t_seeded are given in the live units: offline T x k, k = median over
this run's dwells of (row tput_ratio / offline window T) (ASSUMED; the BLD-unit values and k are
in the sd file). The offline value then differs from live by the shot selection only.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np

from . import pa_base as B

RATIO_MIN = 1.5
MIN_SHOTS = 1200
N_HIST = 30


def _sase_levels(rd, out_root) -> List[tuple]:
    lv = [(B.f(r.get('e_real_eV')), B.f(r.get('t_sase'))) for r in
          (((rd.calib or {}).get('seeding') or {}).get('d1') or []) if B.finite(B.f(r.get('t_sase')))]
    if lv or out_root is None:
        return lv
    from . import fragments as FR
    prev = [r for r in FR.list_sd(out_root, rd.shift_id, 'd1_sase')
            if isinstance((r.get('analyses') or {}).get('PA-D1S'), dict)]
    if prev:
        return [(x['e_real_eV'], x['t_sase']) for x in prev[-1]['analyses']['PA-D1S']['d1']
                if B.finite(x.get('t_sase'))]
    return []


def analyse(rd, out_root=None, **kw) -> Dict[str, Any]:
    seeded = rd.kind == 'd1_seeded'
    hxx, gd = B.sig(rd, 'hxx'), B.sig(rd, 'gd')
    res: Dict[str, Any] = dict(analysis='PA-D1' if seeded else 'PA-D1S', mode='seeded' if seeded else 'sase',
                               monitor='HXX:DG1:BMMON / GDET:FEE1:241:ENRC', flags=[], d1=[])
    if hxx is None or gd is None:
        res.update(verdict='fail', reason='no throughput monitor')
        return res
    off, src = B.e_real_offset(rd)
    wins = B.dwell_windows(rd, production_only=True)
    idx = B.window_shots(rd, wins, 'v1')
    rows = rd.rows_by_index or {}
    groups: Dict[float, dict] = {}
    ks = []
    for w in wins:
        er = B.f(w.get('e_target_real_eV'))
        if not B.finite(er):
            er = B.point_energy(rd, w)[0] + off
        key = round(er, 1)
        g = groups.setdefault(key, dict(idx=[], att=[], sub=[]))
        ii = idx[int(w['win'])]
        g['idx'].append(ii)
        r = rows.get(int(w['row'])) or {}
        g['att'].append(B.f(r.get('att_at2l0'), 1.0))
        t_live = B.f(r.get('tput_ratio'))
        if ii.size and B.finite(t_live) and np.nansum(gd[ii]) > 0:
            t_off = np.nansum(hxx[ii]) / np.nansum(gd[ii])
            if t_off > 0:
                ks.append(t_live / t_off)
    k = float(np.median(ks)) if ks else None
    res['live_unit_scale'] = k
    res['units'] = 'points-record tput_ratio units (offline T x k)' if k else 'BLD J / mJ (no tput_ratio in rows)'
    kk = k or 1.0
    sase_lv = _sase_levels(rd, out_root) if seeded else []
    for e in sorted(groups):
        g = groups[e]
        ii = np.concatenate(g['idx']) if g['idx'] else np.array([], int)
        att = float(np.nanmedian(g['att'])) if g['att'] else 1.0
        att = att if (B.finite(att) and att > 0) else 1.0
        t = hxx[ii] / gd[ii] if ii.size else np.array([])
        t = t[np.isfinite(t)]
        d = dict(e_real_eV=e, n=int(t.size), att_at2l0=att)
        if t.size < 10:
            d['ok'] = False
            res['d1'].append(d)
            continue
        mean_bld = float(np.nansum(hxx[ii]) / np.nansum(gd[ii])) / att
        cv = float(np.std(t) / np.mean(t))
        h, edges = np.histogram(t / att * kk, bins=N_HIST)
        d.update(ok=True, t_bld=mean_bld, cv=cv, gamma_M=(1.0 / cv ** 2) if cv > 0 else None,
                 hist=dict(counts=h.tolist(), edges=edges.tolist()))
        if t.size < MIN_SHOTS:
            res['flags'].append('%.1f eV: %d shots < %d' % (e, t.size, MIN_SHOTS))
        tl = mean_bld * kk
        if not seeded:
            d.update(t_sase=tl, cv_sase=cv)
        else:
            d.update(t_seeded=tl, cv_seeded=cv)
            if sase_lv:
                xs = np.array([a for a, _ in sase_lv])
                ys = np.array([b for _, b in sase_lv])
                o = np.argsort(xs)
                ts = float(np.interp(e, xs[o], ys[o]))
                tt = t / att * kk
                tcut = 0.5 * (ts + tl)
                d.update(t_sase=ts, ratio=tl / ts if ts > 0 else None,
                         seeded_fraction=float(np.mean(tt > ts)), contamination_midpoint=tcut,
                         contamination_purity=float(np.mean(tt > tcut)))
                if d['ratio'] is not None and d['ratio'] < RATIO_MIN:
                    res['flags'].append('%.1f eV: seeded/SASE %.2f < %.1f: call ACR' % (e, d['ratio'], RATIO_MIN))
            else:
                res['flags'].append('no SASE D1 level this shift: ratio not computed')
        res['d1'].append(d)
    okd = [d for d in res['d1'] if d.get('ok')]
    fails = []
    if not okd:
        fails.append('no energy measured')
    if seeded and any(d.get('ratio') is not None and d['ratio'] < RATIO_MIN for d in okd):
        fails.append('seeded/SASE ratio < 1.5')
    res.update(fails=fails, verdict='pass' if not fails else 'fail', e_real_source=src)
    return res


def fragment(rd, res, **kw) -> Optional[dict]:
    okd = [d for d in res.get('d1', []) if d.get('ok')]
    if not okd:
        return None
    from .fragments import make_entry
    keys = ('e_real_eV', 't_sase', 'cv_sase', 'att_at2l0') if res['mode'] == 'sase' else \
        ('e_real_eV', 't_sase', 't_seeded', 'ratio', 'cv_sase', 'cv_seeded', 'seeded_fraction',
         'contamination_midpoint', 'contamination_purity', 'att_at2l0')
    name = 'd1_seeded' if res['mode'] == 'seeded' else 'd1_sase'
    return make_entry(name, 'see d1', '-', rd.shift_id, rd.run, sigma_reason='per-energy cv in d1',
                      method={'analysis': res['analysis'], 'units': res['units'],
                              'live_unit_scale': res.get('live_unit_scale')},
                      conditions={'verdict': res['verdict'], 'flags': res['flags']},
                      d1=[{k: d.get(k) for k in keys} for d in okd])


def summary(res) -> str:
    parts = []
    for d in res.get('d1', []):
        if not d.get('ok'):
            parts.append('%.1f eV: no data' % d['e_real_eV'])
        elif res['mode'] == 'sase':
            parts.append('%.1f eV: T %.4g cv %.2f M %.1f' % (d['e_real_eV'], d['t_sase'], d['cv'], d['gamma_M'] or 0))
        else:
            parts.append('%.1f eV: T %.4g ratio %s' % (d['e_real_eV'], d['t_seeded'],
                                                       '%.2f' % d['ratio'] if d.get('ratio') else 'n/a'))
    s = '; '.join(parts) + ' -> ' + res.get('verdict', '?')
    if res.get('flags'):
        s += '; FLAGS ' + '; '.join(res['flags'])
    return s
