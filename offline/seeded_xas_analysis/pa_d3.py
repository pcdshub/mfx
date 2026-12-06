"""PA-D3 subscan map (D3; 04 PA-D3) and PA-R repeatability (D15; 02 5.8; 04 PA-R).

PA-D3 (kind d3_subscan_map), from the PA-TT table of the run: per point the log-parabola
offset against the DCCM setpoint (02 convention), width = median free FWHM (PA-TT estimator c),
smooth model = P1 fits.smooth_map (degree 1-3 by residual rms), usable band = P1
fits.usable_band on the post-subscan dwell T (>= 70 % of the maximum). Flags: neighbour jump
> 0.3 eV, FWHM outside 0.8-3 eV.

PA-R: after a start acceptance run (seeded) when an earlier start acceptance of this shift has a
PA-TT table: P1 fits.repeatability on common target energies (times from the subscans, plus
the D3 point when this shift has a D3 sd result). On 12/4 the verdict is a record only.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np

from . import pa_base as B

FWHM_LO, FWHM_HI = 0.8, 3.0
JUMP_FLAG_EV = 0.3
BAND_FRAC = 0.7


def _tt(rd, report_analyses):
    tt = (report_analyses or {}).get('PA-TT')
    if not isinstance(tt, dict) or not tt.get('table'):
        from . import pa_tt
        tt = pa_tt.analyse(rd, n_boot=0)
    return tt


def analyse(rd, analyses=None, **kw) -> Dict[str, Any]:
    fits = B.p1_module('fits')
    tt = _tt(rd, analyses)
    tab = [d for d in tt.get('table', []) if not d['sentinel']]
    # last attempt per point
    last = {}
    for d in tab:
        if d['point'] not in last or d['attempt'] >= last[d['point']]['attempt']:
            last[d['point']] = d
    pts = [last[p] for p in sorted(last)]
    off, src = B.e_real_offset(rd)
    d3 = []
    for d in pts:
        e_sp = B.f(d.get('e_dccm_sp_eV'))
        er = B.f(d.get('e_target_real_eV'))
        if not B.finite(er):
            er = e_sp + off
        d3.append(dict(e_dccm_eV=e_sp, e_real_eV=er, offset_eV=d.get('offset_sp_eV'),
                       offset_rbv_eV=d.get('offset_rbv_eV'), sigma=d.get('sigma_eV'), fwhm_eV=d.get('fwhm_eV'),
                       amp=d.get('amp'), ok=bool(d.get('ok')), t_dwell=d.get('t_dwell'), t_start=d.get('t_start')))
    good = [x for x in d3 if x['ok'] and B.finite(x['offset_eV'])]
    e = [x['e_real_eV'] for x in good]
    o = [x['offset_eV'] for x in good]
    model = fits.smooth_map(e, o) if len(good) >= 3 else None
    fw = np.array([x['fwhm_eV'] for x in good if B.finite(x['fwhm_eV'])])
    width = float(np.median(fw)) if fw.size else None
    band = fits.usable_band([x['e_real_eV'] for x in d3], [B.f(x['t_dwell']) for x in d3], frac=BAND_FRAC)
    jumps = fits.neighbour_jumps(e, o, flag_eV=JUMP_FLAG_EV) if good else []
    flags = []
    if jumps:
        flags.append('%d neighbour jumps > %.1f eV' % (len(jumps), JUMP_FLAG_EV))
    if width is not None and not (FWHM_LO <= width <= FWHM_HI):
        flags.append('median FWHM %.2f eV outside %.1f-%.1f eV' % (width, FWHM_LO, FWHM_HI))
    nbad_fw = int(sum(1 for x in good if B.finite(x['fwhm_eV']) and not (FWHM_LO <= x['fwhm_eV'] <= FWHM_HI)))
    ok = model is not None and len(good) >= max(3, int(0.9 * len(d3)))
    return dict(analysis='PA-D3', d3=d3, n=len(d3), n_ok=len(good), smooth_model=model, fixed_fwhm_eV=width,
                usable_band=[dict(k_window=0, lo_eV=band.get('lo_eV'), hi_eV=band.get('hi_eV'), frac=BAND_FRAC)],
                jumps=jumps, n_fwhm_outside=nbad_fw, flags=flags, e_real_offset_eV=off, e_real_source=src,
                offset_convention='subscan centre minus DCCM setpoint (02 6.1); readback offsets in offset_rbv_eV',
                verdict='pass' if ok else 'fail')


def fragment(rd, res, **kw) -> Optional[dict]:
    if res.get('smooth_model') is None:
        return None
    from .fragments import make_entry
    return make_entry('subscan_map', 'see d3', 'eV', rd.shift_id, rd.run, sigma_reason='per-point sigma in d3',
                      method={'analysis': 'PA-D3', 'estimator': 'logparabola (sd)', 'width': 'median free FWHM (c)'},
                      conditions={'verdict': res['verdict'], 'flags': res['flags']},
                      d3=[{k: x[k] for k in ('e_dccm_eV', 'e_real_eV', 'offset_eV', 'sigma', 'fwhm_eV', 'amp', 'ok')}
                          for x in res['d3']],
                      smooth_model=res['smooth_model'], fixed_fwhm_eV=res['fixed_fwhm_eV'],
                      usable_band=res['usable_band'])


def summary(res) -> str:
    m = res.get('smooth_model') or {}
    return 'subscan map: %d/%d points, model deg %s rms %s eV, width %s eV, band %s-%s eV%s -> %s' % (
        res['n_ok'], res['n'], m.get('deg'), _r(m.get('rms'), 3), _r(res.get('fixed_fwhm_eV')),
        _r(res['usable_band'][0]['lo_eV'], 1), _r(res['usable_band'][0]['hi_eV'], 1),
        ('; FLAGS ' + '; '.join(res['flags'])) if res['flags'] else '', res['verdict'])


def _r(v, nd=2):
    return ('%.' + str(nd) + 'f') % v if B.finite(v) else 'n/a'


# ---------------------------------------------------------------------------- PA-R

def repeatability(rd, tt_b: dict, out_root) -> Optional[Dict[str, Any]]:
    """PA-R for a seeded start acceptance run against the previous start acceptance of the shift."""
    from . import fragments as FR
    fits = B.p1_module('fits')
    side = rd.sidecar or {}
    if str(side.get('mode') or 'seeded') != 'seeded' or str(side.get('when') or 'start') != 'start':
        return None
    prev = [r for r in FR.list_sd(out_root, rd.shift_id, 'acceptance')
            if r.get('run') != rd.run and (r.get('dispatch_key') or '').startswith('acceptance:seeded')
            and not (r.get('dispatch_key') or '').endswith(':end')
            and isinstance((r.get('analyses') or {}).get('PA-TT'), dict) and (r.get('run') or 0) < rd.run]
    if not prev:
        return None
    a_rep = prev[-1]
    ta = {round(B.f(d.get('e_target_real_eV')), 2): d for d in a_rep['analyses']['PA-TT']['table']
          if not d.get('sentinel') and d.get('ok')}
    tb = {round(B.f(d.get('e_target_real_eV')), 2): d for d in tt_b.get('table', [])
          if not d.get('sentinel') and d.get('ok')}
    common = sorted(k for k in ta if k in tb and B.finite(k))
    d3 = {}
    d3r = FR.list_sd(out_root, rd.shift_id, 'd3_subscan_map')
    if d3r and isinstance((d3r[-1].get('analyses') or {}).get('PA-D3'), dict):
        for x in d3r[-1]['analyses']['PA-D3']['d3']:
            if x.get('ok') and B.finite(B.f(x.get('t_start'))):
                d3[round(B.f(x['e_real_eV']), 2)] = (x['t_start'], x['offset_eV'])
    r = fits.repeatability(common, [ta[k]['offset_sp_eV'] for k in common], [tb[k]['offset_sp_eV'] for k in common],
                           t_a=[ta[k]['t_start'] for k in common], t_b=[tb[k]['t_start'] for k in common],
                           d3=d3 or None, sigma_a=[B.f(ta[k].get('sigma_eV')) for k in common],
                           sigma_b=[B.f(tb[k].get('sigma_eV')) for k in common])
    r.update(scan_ids=[(a_rep.get('analyses', {}).get('PA-D4') or {}).get('scan_id'), side.get('scan_id')],
             runs=[a_rep.get('run'), rd.run], n_common=len(common), d3_used=bool(d3),
             map_mode_allowed=False, note='12/4: record only, every scan runs full subscan')
    return r


def repeatability_fragment(rd, r) -> Optional[dict]:
    from .fragments import make_entry
    return make_entry('repeatability', r['verdict'], '-', rd.shift_id, rd.run, sigma_reason='verdict',
                      method={'analysis': 'PA-R (P1 fits.repeatability)', 'runs': r['runs']},
                      scan_ids=r['scan_ids'], rms_eV=r['rms_eV'], max_eV=r['max_eV'],
                      rms_expected_eV=r['rms_expected_eV'], drift_eV_per_h=r['drift_eV_per_h'],
                      verdict=r['verdict'], map_mode_allowed=False, sentinels=[])
