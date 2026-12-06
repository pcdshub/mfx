"""PA-S4 / PA-S4e: DCCM offset from the XRT Fe foil (D17, D18, D72; 02 5.5, 04 PA-S4).

mu per point from the sidecar normalization_option:
  'xrt_line_over_hxx' (default): mu = -ln( sum(XRT line) / sum(HXX:DG1:BMMON) ), foil in throughout
  'inout' (fallback): mu = -ln( R_in / R_out ), R = sum(XRT line)/sum(HXX:DG1:BMMON) per foil state
Fit: P1's fits.edge_inflection (one estimator live and offline). Offset = 7111.2 - inflection
(on the DCCM readback axis). Sigma: shot bootstrap (resample shots within each point).
Decimation test at 0.5 and 1 eV. when='end' (S4e): result + drift to the sd file only.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import numpy as np

from . import pa_base as B

REFERENCE_EDGE_EV = 7111.2
OFFSET_MAX_EV = 5.0
SIGMA_MAX_EV = 0.1
DMU_T_FLAG = 2.5
N_BOOT = 200


def _points(rd, option: str):
    """Per point: (e_dccm_rbv, e_dccm_sp, shot idx in, shot idx out or None)."""
    wins = B.dwell_windows(rd)
    idx = B.window_shots(rd, wins, 'v1')   # no jet on a foil run: v1 (no jet-hit cut)
    rows = rd.rows_by_index or {}
    pts: Dict[int, dict] = {}
    for w in wins:
        p = int(w['point'])
        foil = str((rows.get(int(w['row'])) or {}).get('xrt_foil') or '').strip().lower()
        d = pts.setdefault(p, dict(point=p, e=[], sp=w.get('dccm_sp_eV'), idx_in=[], idx_out=[]))
        d['e'].append(B.point_energy(rd, w)[0])
        d.setdefault('e_epics', []).append(B.f(w.get('e_dccm_eV')))
        if foil == 'out':
            d['idx_out'].append(idx[int(w['win'])])
        else:
            d['idx_in'].append(idx[int(w['win'])])
    out = []
    for p in sorted(pts):
        d = pts[p]
        d['e'] = float(np.nanmean(d['e'])) if d['e'] else float('nan')
        d['idx_in'] = np.concatenate(d['idx_in']) if d['idx_in'] else np.array([], int)
        d['idx_out'] = np.concatenate(d['idx_out']) if d['idx_out'] else np.array([], int)
        out.append(d)
    return out


def _mu(pts, s, i0, option, pick=None):
    mu = np.full(len(pts), np.nan)
    for k, d in enumerate(pts):
        ii = d['idx_in'] if pick is None else pick[k][0]
        r_in = np.nansum(s[ii]) / np.nansum(i0[ii]) if ii.size else np.nan
        if option == 'inout':
            io_ = d['idx_out'] if pick is None else pick[k][1]
            r_out = np.nansum(s[io_]) / np.nansum(i0[io_]) if io_.size else np.nan
            r = r_in / r_out
        else:
            r = r_in
        mu[k] = -math.log(r) if (np.isfinite(r) and r > 0) else np.nan
    return mu


def analyse(rd, n_boot: int = N_BOOT, seed: int = 0) -> Dict[str, Any]:
    fits = B.p1_module('fits')
    side = rd.sidecar or {}
    when = str(side.get('when') or 'start')
    option = str(side.get('normalization_option') or (side.get('plan') or {}).get('normalization_option')
                 or 'xrt_line_over_hxx')
    res: Dict[str, Any] = dict(analysis='PA-S4e' if when == 'end' else 'PA-S4', when=when,
                               normalization_option=option, signal='XRT line (xrt_int) / HXX:DG1:BMMON',
                               reference_edge_eV=REFERENCE_EDGE_EV, flags=[])
    s, i0 = B.sig(rd, 'xrt_int'), B.sig(rd, 'hxx')
    if s is None or i0 is None:
        res.update(ok=False, verdict='fail', reason='no XRT line or HXX:DG1:BMMON in the smalldata')
        return res
    pts = _points(rd, option)
    e = np.array([d['e'] for d in pts])
    sp = np.array([B.f(d['sp']) for d in pts])
    if option == 'inout' and not any(d['idx_out'].size for d in pts):
        res['flags'].append('inout_without_out_rows: fell back to xrt_line_over_hxx')
        option = 'xrt_line_over_hxx'
        res['normalization_option_used'] = option
    mu = _mu(pts, s, i0, option)
    fit = fits.edge_inflection(e, mu=mu)
    res.update(points=[dict(point=d['point'], e_dccm_rbv_eV=d['e'], e_dccm_sp_eV=sp[k], mu=mu[k],
                            e_epics_eV=float(np.nanmean(d['e_epics'])), n_in=int(d['idx_in'].size), n_out=int(d['idx_out'].size))
                       for k, d in enumerate(pts)],
               fit={k: fit.get(k) for k in ('inflection_eV', 'sigma_eV', 'offset_eV', 'edge_jump', 'ok',
                                            'reason', 'method', 'n')})
    # the other option too when its rows exist (an 'inout' run holds both foil states)
    if option == 'inout':
        mu2 = _mu(pts, s, i0, 'xrt_line_over_hxx')
        f2 = fits.edge_inflection(e, mu=mu2)
        res['other_option'] = dict(option='xrt_line_over_hxx', inflection_eV=f2.get('inflection_eV'),
                                   offset_eV=f2.get('offset_eV'), ok=f2.get('ok'))
    if not fit.get('ok'):
        res.update(ok=False, verdict='fail', reason='edge fit: %s' % fit.get('reason'),
                   offset_eV=fit.get('offset_eV'), inflection_dccm_eV=fit.get('inflection_eV'))
        return res
    # shot bootstrap
    rng = np.random.default_rng(seed)
    boots = []
    for _ in range(int(n_boot)):
        pick = []
        for d in pts:
            a, b = d['idx_in'], d['idx_out']
            pick.append((a[rng.integers(0, a.size, a.size)] if a.size else a,
                         b[rng.integers(0, b.size, b.size)] if b.size else b))
        fb = fits.edge_inflection(e, mu=_mu(pts, s, i0, option, pick))
        if fb.get('ok') and np.isfinite(fb.get('inflection_eV', np.nan)):
            boots.append(fb['inflection_eV'])
    boots = np.array(boots)
    sigma = float(np.std(boots, ddof=1)) if boots.size > 10 else float('nan')
    # decimation test (0.5 and 1 eV grids on the setpoint axis)
    dec = {}
    for step in (0.5, 1.0):
        m = np.isfinite(sp) & (np.abs(sp / step - np.round(sp / step)) < 1e-3)
        if m.sum() >= 7:
            fd = fits.edge_inflection(e[m], mu=mu[m])
            dec['%g' % step] = dict(n=int(m.sum()), inflection_eV=fd.get('inflection_eV'),
                                    bias_eV=(fd.get('inflection_eV') - fit['inflection_eV'])
                                    if fd.get('ok') else None, ok=fd.get('ok'))
    biases = [abs(v['bias_eV']) for v in dec.values() if v.get('bias_eV') is not None]
    offset = float(REFERENCE_EDGE_EV - fit['inflection_eV'])
    flags = res['flags']
    if B.finite(fit.get('edge_jump')) and fit['edge_jump'] > DMU_T_FLAG:
        flags.append('delta_mu_t %.2f > %.1f' % (fit['edge_jump'], DMU_T_FLAG))
    fails = []
    if abs(offset) > OFFSET_MAX_EV:
        fails.append('|offset| %.2f eV > %.0f eV (ALARM: PCDS controls, x.dccm_test(move=False))'
                     % (offset, OFFSET_MAX_EV))
    if not (B.finite(sigma) and sigma <= SIGMA_MAX_EV):
        fails.append('bootstrap sigma %s eV > %.2f eV' % ('%.3f' % sigma if B.finite(sigma) else 'n/a',
                                                         SIGMA_MAX_EV))
    res.update(ok=not fails, verdict='pass' if not fails else 'fail', fails=fails,
               offset_eV=offset, sigma_eV=sigma, sigma_pcov_eV=fit.get('sigma_eV'), n_boot=int(boots.size),
               inflection_dccm_eV=float(fit['inflection_eV']), edge_jump=fit.get('edge_jump'),
               decimation=dec, decimation_bias_eV=max(biases) if biases else None,
               harmonic_f=None, harmonic_note='not computed offline (no harmonic run on 12/4, D55)')
    # PA-Q: live value (pending or accepted live entry of this shift) vs sd, limit 0.05 eV
    live = ((rd.calib or {}).get('pending') or {}).get('dccm_offset') or {}
    if not live:
        blk = (rd.calib or {}).get('dccm') or {}
        live = blk if blk.get('source') == 'live' else {}
    lv = B.f(live.get('value', live.get('offset_eV')))
    if when != 'end' and B.finite(lv):
        res['pa_q'] = dict(live_eV=lv, sd_eV=offset, live_minus_sd_eV=lv - offset, limit_eV=0.05,
                           verdict='pass' if abs(lv - offset) <= 0.05 else 'fail: re-issue before next consumer')
    if when == 'end':
        start = (rd.dccm_offset or {}).get('value_eV')
        res['offset_start_eV'] = start
        res['offset_start_source'] = (rd.dccm_offset or {}).get('source')
        res['drift_eV'] = (offset - float(start)) if B.finite(start) else None
        res['beam_mode'] = (side.get('plan') or {}).get('beam_mode')
    return res


def fragment(rd, res) -> Optional[dict]:
    """dccm_offset fragment for when='start' only; S4e never writes one (D56)."""
    if res.get('when') == 'end' or not B.finite(res.get('offset_eV')):
        return None
    from .fragments import make_entry
    return make_entry('dccm_offset', res['offset_eV'], 'eV', rd.shift_id, rd.run,
                      sigma=res.get('sigma_eV'),
                      sigma_reason=None if B.finite(res.get('sigma_eV')) else 'bootstrap failed',
                      n=len(res.get('points') or []),
                      method={'fit_form': 'gauss+lin on dmu/dE, +-3 eV (fits.edge_inflection)',
                              'sigma': 'shot bootstrap x%d' % res.get('n_boot', 0),
                              'axis': 'DCCM readback (points-record CA rbv per dwell)', 'analysis': 'PA-S4'},
                      conditions={'normalization_option': res['normalization_option'],
                                  'verdict': res['verdict']},
                      offset_eV=res['offset_eV'], inflection_dccm_eV=res['inflection_dccm_eV'],
                      edge_jump=res.get('edge_jump'), decimation_bias_eV=res.get('decimation_bias_eV'),
                      harmonic_f=None, normalization_option=res['normalization_option'])


def summary(res) -> str:
    if res.get('when') == 'end':
        dr = res.get('drift_eV')
        return 'S4e: DCCM offset end = %s eV +- %s, drift %s eV (record only, no fragment)' % (
            _fmt(res.get('offset_eV')), _fmt(res.get('sigma_eV'), 3), _fmt(dr))
    q = res.get('pa_q')
    qs = ('; PA-Q live %.3f, sd %.3f, diff %+.3f eV (%s)' % (q['live_eV'], q['sd_eV'], q['live_minus_sd_eV'],
                                                         q['verdict'])) if q else ''
    return 'DCCM offset = 7111.2 eV minus the DCCM readback at the inflection = %s +- %s eV (%s)%s' % (
        _fmt(res.get('offset_eV')), _fmt(res.get('sigma_eV'), 3), res.get('verdict'),
        ('; ' + '; '.join(res.get('fails') or [res.get('reason', '')])) if res.get('verdict') != 'pass' else '') + qs


def _fmt(v, nd=2):
    return ('%.' + str(nd) + 'f') % v if B.finite(v) else 'n/a'
