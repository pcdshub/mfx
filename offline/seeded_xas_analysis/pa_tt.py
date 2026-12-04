"""PA-TT per-subscan table (04 PA-TT; 02 6.1, 6.7).

Group subscan_step windows by (point, try, sentinel). Per sub-step T = sum(HXX:DG1:BMMON) /
sum(GDET:FEE1:241:ENRC) over shots passing chain flags 1, 2, 4, 5 (no seeded cut, not the
production flag). Estimator (a): P1's subscan.log_parabola on the 3 sub-steps around the
maximum (step = request spacing); sigma by a 200-resample shot bootstrap.
Live centre: the set_center / sentinel_center row (subscan_center_eV), AMI centre from
ami_center_eV. Offsets against the DCCM setpoint (02) and the readback (04), both reported
(04 OPEN 1b). Flags: |live - sd| > 0.1 eV, |ami - live| > 0.1 eV.
Estimator (c) free width, diagnostic: Gaussian + constant, FWHM bounded 0.3-3 eV, started from a
quadratic in ln T (gives fwhm_eV for PA-D3). Estimator (b) Gaussian + constant with the D3 width fixed
is not built (deviation, report).
"""
from __future__ import annotations

from typing import Any, Dict, List

import numpy as np

from . import pa_base as B

LIVE_TOL_EV = 0.1
AMI_TOL_EV = 0.1
N_BOOT = 200


def _centre(req, t, lp):
    t = np.asarray(t, float)
    if t.size < 3 or not np.isfinite(t).all():
        return float('nan'), False, 'nan in T'
    i = int(np.argmax(t))
    if i == 0 or i == t.size - 1:
        return float(req[i]), False, 'edge'
    d, ok, why = lp(t[i - 1], t[i], t[i + 1])
    step = 0.5 * (req[i + 1] - req[i - 1])
    return float(req[i] + d * step), bool(ok), why


def log_quadratic(req, t):
    """Pedestal-free Gaussian on all sub-steps: quadratic fit of ln T against the request.
    Returns (centre, fwhm, amp) or NaNs (estimator c', free width, diagnostic)."""
    req, t = np.asarray(req, float), np.asarray(t, float)
    g = np.isfinite(req) & np.isfinite(t) & (t > 0)
    if g.sum() < 3:
        return float('nan'), float('nan'), float('nan')
    x0 = float(np.mean(req[g]))
    a2, a1, a0 = np.polyfit(req[g] - x0, np.log(t[g]), 2)
    if not a2 < 0:
        return float('nan'), float('nan'), float('nan')
    c = -a1 / (2 * a2)
    s = np.sqrt(-1.0 / (2 * a2))
    amp = float(np.exp(a0 - a1 ** 2 / (4 * a2)))
    return float(x0 + c), float(2.3548200450309493 * s), amp


def gauss_free(req, t, fwhm_lo=0.3, fwhm_hi=3.0):
    """Estimator (c): Gaussian + constant, free width bounded to FWHM 0.3-3 eV (diagnostic).
    Returns (centre, fwhm, amp); start values from the log-quadratic."""
    req, t = np.asarray(req, float), np.asarray(t, float)
    g = np.isfinite(req) & np.isfinite(t)
    if g.sum() < 5:
        return float('nan'), float('nan'), float('nan')
    x, y = req[g], t[g]
    sc = float(np.max(np.abs(y))) or 1.0
    y = y / sc
    c0, f0, _ = log_quadratic(x, y)
    i = int(np.argmax(y))
    c0 = c0 if (np.isfinite(c0) and x[0] <= c0 <= x[-1]) else float(x[i])
    f0 = float(np.clip(f0 if np.isfinite(f0) else 1.5, fwhm_lo * 1.01, fwhm_hi * 0.99))
    try:
        from scipy.optimize import curve_fit
        k = 2.3548200450309493

        def fn(xx, a, c, fw, b):
            return a * np.exp(-0.5 * ((xx - c) / (fw / k)) ** 2) + b
        p, _ = curve_fit(fn, x, y, p0=[max(y[i] - y.min(), 1e-3), c0, f0, max(y.min(), 0.0)],
                         bounds=([0, x[0], fwhm_lo, 0], [np.inf, x[-1], fwhm_hi, np.inf]), maxfev=4000)
        return float(p[1]), float(p[2]), float(p[0] * sc)
    except Exception:
        return float('nan'), float('nan'), float('nan')


def analyse(rd, n_boot: int = N_BOOT, seed: int = 0, **kw) -> Dict[str, Any]:
    sub = B.p1_module('subscan')
    lp = sub.log_parabola
    hxx, gd = B.sig(rd, 'hxx'), B.sig(rd, 'gd')
    res: Dict[str, Any] = dict(analysis='PA-TT', estimator='logparabola (P1 subscan.log_parabola)',
                               monitor='HXX:DG1:BMMON / GDET:FEE1:241:ENRC', table=[], flags=[])
    if hxx is None or gd is None:
        res['reason'] = 'no throughput monitor'
        return res
    st = rd.shot_table
    good = np.ones(len(st['win']), bool)
    for f_ in ('f1_complete', 'f2_point_valid', 'f4_gd', 'f5_i0'):
        if f_ in st:
            good &= np.asarray(st[f_], bool)
    winarr = np.asarray(st['win'])
    rows = rd.rows_by_index or {}
    groups: Dict[tuple, List[dict]] = {}
    for w in rd.window_table or []:
        if w.get('kind') not in ('subscan_step', 'sentinel_step'):
            continue
        key = (int(w['point']), int(w.get('subscan_try') or 0), bool(w.get('sentinel')))
        r = rows.get(int(w['row'])) or {}
        groups.setdefault(key, []).append(dict(sub=int(w.get('subscan_index') or 0), t0=B.f(w.get('t_start')),
                                               req=B.f(r.get('request_eV')),
                                               idx=np.where((winarr == int(w['win'])) & good)[0]))
    # live centres: set_center / sentinel_center rows
    live = {}
    for r in rd.rows or []:
        if r.get('kind') in ('set_center', 'sentinel_center'):
            key = (int(B.f(r.get('point'), -1)), int(B.f(r.get('subscan_try'), 0)),
                   r.get('kind') == 'sentinel_center')
            live[key] = r
    rng = np.random.default_rng(seed)
    nh, ng = np.nan_to_num(hxx), np.nan_to_num(gd)
    dwell_e = {}
    dwell_t = {}            # post-subscan throughput per point (production dwell), for the D3 usable band
    for w in rd.window_table or []:
        if w.get('kind') == 'dwell' and not w.get('sentinel'):
            dwell_e[int(w['point'])] = B.f(w.get('e_target_real_eV'))
            ii = np.where((winarr == int(w['win'])) & good)[0]
            if ii.size and ng[ii].sum() > 0:
                dwell_t[int(w['point'])] = float(nh[ii].sum() / ng[ii].sum())
    for key in sorted(groups):
        steps = sorted(groups[key], key=lambda s: s['sub'])
        req = np.array([s['req'] for s in steps])
        t = np.array([nh[s['idx']].sum() / ng[s['idx']].sum() if s['idx'].size and ng[s['idx']].sum() > 0
                      else np.nan for s in steps])
        c, ok, why = _centre(req, t, lp)
        boots = []
        if ok and n_boot:
            for _ in range(int(n_boot)):
                tb = []
                for s in steps:
                    ii = s['idx'][rng.integers(0, s['idx'].size, s['idx'].size)]
                    tb.append(nh[ii].sum() / ng[ii].sum())
                cb, okb, _ = _centre(req, tb, lp)
                if okb:
                    boots.append(cb)
        cq, fwq, ampq = gauss_free(req, t)
        lr = live.get(key) or {}
        lc = B.f(lr.get('subscan_center_eV'))
        ami = B.f(lr.get('ami_center_eV'))
        sp, rbv = B.f(lr.get('dccm_sp_eV')), B.f(lr.get('dccm_rbv_eV'))
        d = dict(point=key[0], attempt=key[1], sentinel=key[2], requests_eV=list(req), t=list(t),
                 n_shots=[int(s['idx'].size) for s in steps], centre_sd_eV=c, ok=ok, reason=why,
                 sigma_eV=float(np.std(boots, ddof=1)) if len(boots) > 10 else None,
                 offset_sp_eV=c - sp if B.finite(sp) else None, offset_rbv_eV=c - rbv if B.finite(rbv) else None,
                 centre_live_eV=lc, live_minus_sd_eV=(lc - c) if B.finite(lc) else None,
                 centre_gauss_free_eV=cq, fwhm_eV=fwq, amp=ampq,
                 e_dccm_sp_eV=sp, e_dccm_rbv_eV=rbv, e_target_real_eV=dwell_e.get(key[0], B.f(lr.get('e_real_eV'))),
                 t_start=min(s_['t0'] for s_ in steps), t_dwell=dwell_t.get(key[0]),
                 centre_ami_eV=ami, ami_minus_live_eV=(ami - lc) if (B.finite(ami) and B.finite(lc)) else None)
        d['flag_live'] = bool(d['live_minus_sd_eV'] is not None and abs(d['live_minus_sd_eV']) > LIVE_TOL_EV)
        d['flag_ami'] = bool(d['ami_minus_live_eV'] is not None and abs(d['ami_minus_live_eV']) > AMI_TOL_EV)
        res['table'].append(d)
    tab = res['table']
    dl = np.array([d['live_minus_sd_eV'] for d in tab if d['live_minus_sd_eV'] is not None and d['ok']])
    res.update(n=len(tab), n_ok=sum(d['ok'] for d in tab), n_flag_live=sum(d['flag_live'] for d in tab),
               n_flag_ami=sum(d['flag_ami'] for d in tab),
               live_minus_sd_rms_eV=float(np.sqrt(np.mean(dl ** 2))) if dl.size else None,
               live_minus_sd_median_eV=float(np.median(dl)) if dl.size else None,
               estimators_not_built=['gauss_fixed_width (b)'],
               estimator_c="Gaussian + constant, free FWHM 0.3-3 eV")
    return res


def fragment(rd, res, **kw):
    return None


def summary(res) -> str:
    if not res.get('n'):
        return 'no subscans'
    r = res.get('live_minus_sd_rms_eV')
    return '%d subscans (%d fitted), live - sd rms %s eV, %d > %.1f eV, AMI-live flags %d' % (
        res['n'], res['n_ok'], '%.3f' % r if r is not None else 'n/a', res['n_flag_live'], LIVE_TOL_EV,
        res['n_flag_ami'])
