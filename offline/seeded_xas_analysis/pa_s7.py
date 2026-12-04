"""PA-S7 K offset (D20; 02 5.5, 7.3; 04 PA-S7).

Per point: T = sum(HXX:DG1:BMMON) / sum(GDET:FEE1:241:ENRC) over accepted shots, against the
DCCM readback (epicsArch window mean). Points grouped by (SET2 = K request, SET1); per group a
Gaussian + constant (energy_calib.fit_peak, fwhm_max 60 eV, as live) gives the SASE centre on the
DCCM axis. k_offset_dccm = centre - K - g v, v = SET1 - K, g = vernier gain (1.0 unless the run
holds SET1 = SET1_S7 -+ 20 eV traces at one K: then g = d centre / d SET1, measured).
k_offset_real = k_offset_dccm + this shift's DCCM offset (when accepted).
Pass per K: centre inside the scanned range and FWHM 8-30 eV; gain 0.9-1.1 else flagged;
|v| > 5 eV with g not measured flagged.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import numpy as np

from . import pa_base as B

FWHM_MIN, FWHM_MAX = 8.0, 30.0
FIT_FWHM_MAX = 60.0
GAIN_LO, GAIN_HI = 0.9, 1.1
V_FLAG_EV = 5.0


def _fit_peak(x, y):
    try:
        B.p1_module('fits')
        from mfx.energy_calib import fit_peak
        y = np.asarray(y, float)
        sc = float(np.nanmax(np.abs(y))) or 1.0       # fit_peak's curve_fit fails at ~1e-7 J/mJ: scale to 1
        out = dict(fit_peak(np.asarray(x, float), y / sc, fwhm_max=FIT_FWHM_MAX))
        for k in ('amp', 'bg'):
            if k in out:
                out[k] = out[k] * sc
        return out
    except ImportError:                                           # pragma: no cover
        from scipy.optimize import curve_fit
        x, y = np.asarray(x, float), np.asarray(y, float)
        i = int(np.nanargmax(y))
        g = lambda t, a, c, s, b: a * np.exp(-0.5 * ((t - c) / s) ** 2) + b  # noqa: E731
        p, cov = curve_fit(g, x, y, p0=[y[i] - np.min(y), x[i], 8.0, np.min(y)])
        return dict(center=p[1], fwhm=abs(p[2]) * 2.3548, amp=p[0], bg=p[3],
                    err=math.sqrt(cov[1, 1]), ok=True, method='scipy', reason='')


def analyse(rd, **kw) -> Dict[str, Any]:
    hxx, gd = B.sig(rd, 'hxx'), B.sig(rd, 'gd')
    res: Dict[str, Any] = dict(analysis='PA-S7', monitor='HXX:DG1:BMMON / GDET:FEE1:241:ENRC', flags=[])
    if hxx is None or gd is None:
        res.update(verdict='fail', reason='no HXX:DG1:BMMON or gas detector')
        return res
    wins = B.dwell_windows(rd)
    idx = B.window_shots(rd, wins, 'v1')   # no jet: v1
    rows = rd.rows_by_index or {}
    groups: Dict[tuple, List[dict]] = {}
    for w in wins:
        r = rows.get(int(w['row'])) or {}
        k, s1 = B.f(r.get('set2_eV')), B.f(r.get('set1_eV'))
        t, st, n = B.ratio_of_sums(hxx, gd, idx[int(w['win'])])
        e, esrc = B.point_energy(rd, w)
        if not (B.finite(k) and B.finite(t) and B.finite(e)):
            continue
        groups.setdefault((round(k, 3), round(s1, 3)), []).append(dict(e_dccm_eV=e, e_src=esrc, e_epics_eV=B.f(w.get('e_dccm_eV')), sp=B.f(w.get('dccm_sp_eV')),
                                                                     t=t, sigma=st, n=n))
    fits_out = []
    for (k, s1), pts in sorted(groups.items()):
        pts.sort(key=lambda p: p['e_dccm_eV'])
        x = [p['e_dccm_eV'] for p in pts]
        y = [p['t'] for p in pts]
        fp = _fit_peak(x, y) if len(pts) >= 5 else dict(ok=False, reason='%d points' % len(pts))
        c, fw = B.f(fp.get('center')), B.f(fp.get('fwhm'))
        inside = bool(B.finite(c) and min(x) < c < max(x))
        fits_out.append(dict(k_req_eV=k, set1_eV=s1, vernier_offset_eV=s1 - k, centre_dccm_eV=c, fwhm_eV=fw,
                             sigma=B.f(fp.get('err')), ok=bool(fp.get('ok')), reason=fp.get('reason'), fit_method=fp.get('method'),
                             centre_inside_scan=inside, n_points=len(pts), points=pts))
    # vernier gain from SET1 traces at one K (>= 2 SET1 values with a good fit)
    gain, gain_measured, gain_detail = 1.0, False, None
    byk: Dict[float, List[dict]] = {}
    for f_ in fits_out:
        if f_['ok'] and B.finite(f_['centre_dccm_eV']):
            byk.setdefault(f_['k_req_eV'], []).append(f_)
    for k, fl in byk.items():
        if len({round(f_['set1_eV'], 1) for f_ in fl}) >= 2:
            v = np.array([f_['set1_eV'] for f_ in fl])
            c = np.array([f_['centre_dccm_eV'] for f_ in fl])
            g = float(np.polyfit(v, c, 1)[0])
            gain, gain_measured, gain_detail = g, True, dict(k_req_eV=k, set1_eV=list(v), centre_dccm_eV=list(c))
            break
    if gain_measured and not (GAIN_LO <= gain <= GAIN_HI):
        res['flags'].append('vernier gain %.3f outside %.1f-%.1f (used as measured)' % (gain, GAIN_LO, GAIN_HI))
    doff, dsrc = B.e_real_offset(rd)
    has_doff = dsrc not in ('none', 'sidecar_placement')
    windows = []
    for k, fl in sorted(byk.items()):
        # the window at the S7 SET1 (the trace with the fewest |v| if gain traces exist)
        f_ = sorted(fl, key=lambda q: abs(q['vernier_offset_eV']))[0] if gain_measured else fl[0]
        kd = float(f_['centre_dccm_eV'] - k - gain * f_['vernier_offset_eV'])
        w = dict(k_req_eV=k, approach='up', set1_eV=f_['set1_eV'], vernier_offset_eV=f_['vernier_offset_eV'],
                 centre_dccm_eV=f_['centre_dccm_eV'], k_offset_dccm_eV=kd,
                 k_offset_real_eV=(kd + doff) if has_doff else None, fwhm_eV=f_['fwhm_eV'], sigma=f_['sigma'],
                 centre_inside_scan=f_['centre_inside_scan'], run=rd.run)
        if abs(f_['vernier_offset_eV']) > V_FLAG_EV and not gain_measured:
            res['flags'].append('K %.1f: |v| = %.1f eV > %.0f eV with the gain not measured: K offset holds '
                                '(g - 1) v of model error' % (k, abs(f_['vernier_offset_eV']), V_FLAG_EV))
        windows.append(w)
    fails = []
    for w in windows:
        if not (B.finite(w['fwhm_eV']) and FWHM_MIN <= w['fwhm_eV'] <= FWHM_MAX):
            fails.append('K %.1f: FWHM %s eV outside 8-30 eV' % (w['k_req_eV'], _r(w['fwhm_eV'])))
        if not w['centre_inside_scan']:
            fails.append('K %.1f: centre outside the scan' % w['k_req_eV'])
    if not windows:
        fails.append('no SASE peak fitted')
    kd0 = windows[0]['k_offset_dccm_eV'] if windows else None
    res.update(fits=fits_out, windows=windows, vernier_gain=gain, vernier_gain_measured=gain_measured,
               vernier_gain_detail=gain_detail, k_offset_dccm_eV=kd0,
               k_offset_real_eV=windows[0]['k_offset_real_eV'] if windows else None,
               dccm_offset_eV=doff if has_doff else None, dccm_offset_source=dsrc,
               fails=fails, verdict='pass' if not fails else 'fail')
    # PA-Q: live value from the sidecar / calibration JSON pending entry
    live = ((rd.calib or {}).get('pending') or {}).get('k_offset') or {}
    if B.finite(B.f(live.get('value'))) and B.finite(kd0):
        res['live_k_offset_dccm_eV'] = B.f(live.get('value'))
        res['live_minus_sd_eV'] = B.f(live.get('value')) - kd0
        res['pa_q'] = 'pass' if abs(res['live_minus_sd_eV']) <= 1.0 else 'fail: re-issue before next consumer'
    return res


def _r(v):
    return '%.2f' % v if B.finite(v) else 'n/a'


def fragment(rd, res, **kw) -> Optional[dict]:
    if not res.get('windows'):
        return None
    from .fragments import make_entry
    ws = [{k: w[k] for k in ('k_req_eV', 'approach', 'set1_eV', 'vernier_offset_eV', 'centre_dccm_eV',
                             'k_offset_dccm_eV', 'k_offset_real_eV', 'fwhm_eV', 'sigma', 'run',
                             'centre_inside_scan')} for w in res['windows']]
    return make_entry('k_offset', res['k_offset_dccm_eV'], 'eV', rd.shift_id, rd.run, sigma=ws[0]['sigma'],
                      method={'fit_form': 'fit_peak (Gaussian + constant, fwhm_max 60 eV) on point means scaled to max 1',
                              'axis': 'DCCM readback', 'analysis': 'PA-S7'},
                      conditions={'verdict': res['verdict'], 'flags': res['flags']},
                      windows=ws, vernier_gain=res['vernier_gain'],
                      vernier_gain_measured=res['vernier_gain_measured'])


def summary(res) -> str:
    if not res.get('windows'):
        return 'K offset: no fit (%s)' % '; '.join(res.get('fails') or [res.get('reason', '')])
    w = res['windows'][0]
    s = 'K offset (DCCM axis) = %.2f +- %s eV at K %.1f, FWHM %s eV, g %.3f (%s) -> %s' % (
        w['k_offset_dccm_eV'], _r(w['sigma']), w['k_req_eV'], _r(w['fwhm_eV']), res['vernier_gain'],
        'measured' if res['vernier_gain_measured'] else 'not measured', res['verdict'])
    if B.finite(res.get('k_offset_real_eV')):
        s += '; real %.2f eV' % res['k_offset_real_eV']
    if res.get('flags'):
        s += '; FLAGS: ' + '; '.join(res['flags'])
    return s
