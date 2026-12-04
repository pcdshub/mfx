"""PA-S5/S6 XRT and SEER pixel-to-energy maps (D19, D46; 02 5.6, 8b; 04 PA-S5/S6).

Only beam_mode = sase dwell points enter the fits (seeded points are dropped and listed; a run
without SASE points writes no fragment and posts "no SASE points").
XRT: per point the summed Zyla projection (xrt_proj) over chain-v1 shots, median background,
sub-pixel centroid (P1 seer.centroid: pixels above half maximum, the same rule as the fee_calib
find_peak_position port); linear px against the DCCM readback (P1 fits.linear_map): c1, c0_dccm,
c0_real = c0_dccm + this shift's DCCM offset. Pass: residual rms < 2 px, |c1| 0.015-0.07 eV/px,
line inside the ROI (centroid > 5 px from either end), unsaturated (xrt_max below ZYLA_SAT_ADU,
ASSUMED).
SEER: per point the summed seer_proj, median background, centroid; quadratic
E_real(px) = a0 + a1 px + a2 px^2 (fit_form 'quadratic', p0 = 0); coverage of 7085-7160 eV with
02's 5 % margin (P1 seer.coverage). Verdicts against both 04 (resid < 2 px, c1 0.08-0.32 eV/px)
and 03 Q18 (resid < 0.15 eV, c1 0.12-0.20 eV/px) are reported (04 OPEN 11); the fragment's
coverage verdict uses 02's margin. Transmission reference (seer_sum - seer_bkg) / MFX:DG2:BMMON
against E_real -> seer_transmission_ref fragment. Flags (ASSUMED): "SEER not aligned this shift"
without an accepted seer_positions entry; XRT warning without xrt_position.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np

from . import pa_base as B

XRT_RESID_PX = 2.0
XRT_C1 = (0.015, 0.07)
XRT_EDGE_PX = 5
ZYLA_SAT_ADU = 65000.0          # ASSUMED (16-bit Zyla)
SEER_C1_04 = (0.08, 0.32)
SEER_RESID_PX_04 = 2.0
SEER_C1_03 = (0.12, 0.20)
SEER_RESID_EV_03 = 0.15


def _accepted(calib, name) -> bool:
    for e in ((calib or {}).get('ledger') or {}).get(name) or []:
        if e.get('status') == 'accepted':
            return True
    return False


def _per_point(rd, key, wins, idx):
    a = (rd.shots or {}).get(key)
    if a is None:
        return None
    a = np.asarray(a)
    out = []
    for w in wins:
        ii = idx[int(w['win'])]
        out.append(np.nansum(a[ii], axis=0) if ii.size else None)
    return out


def analyse(rd, **kw) -> Dict[str, Any]:
    fits = B.p1_module('fits')
    seer = B.p1_module('seer')
    wins_all = B.dwell_windows(rd)
    sase = [w for w in wins_all if str(w.get('beam_mode') or 'sase') == 'sase']
    dropped = [int(w['point']) for w in wins_all if w not in sase]
    off, src = B.e_real_offset(rd)
    has_off = src not in ('none', 'sidecar_placement')
    res: Dict[str, Any] = dict(analysis='PA-S5/S6', kind=rd.kind, n_sase_points=len(sase), dropped_seeded=dropped,
                               flags=[], dccm_offset_eV=off, dccm_offset_source=src)
    if not sase:
        res.update(verdict='no_sase', reason='no SASE points')
        return res
    idx = B.window_shots(rd, sase, 'v1')
    e_dccm = np.array([B.point_energy(rd, w)[0] for w in sase])
    e_real = e_dccm + (off if B.finite(off) else 0.0)
    if not has_off:
        res['flags'].append('no accepted DCCM offset this shift: SEER map on E_dccm + %s offset (%s)' % (
            '%.2f eV' % off if B.finite(off) else 'no', src))
    # ---------------- XRT
    xp = _per_point(rd, 'xrt_proj', sase, idx)
    if xp is not None:
        cs = []
        for p in xp:
            c = seer.centroid(p) if p is not None else {'ok': False}
            cs.append(c)
        px = np.array([c['px'] if c.get('ok') else np.nan for c in cs])
        n_px = int(len(next(p for p in xp if p is not None)))
        lm = fits.linear_map(px, e_dccm)
        xmax = B.sig(rd, 'xrt_max')
        sat = bool(xmax is not None and np.nanmax(xmax) >= ZYLA_SAT_ADU)
        in_roi = bool(np.all((px[np.isfinite(px)] > XRT_EDGE_PX) & (px[np.isfinite(px)] < n_px - 1 - XRT_EDGE_PX)))
        fails = []
        if not lm.get('ok'):
            fails.append('fit: %s' % lm.get('reason'))
        else:
            if not lm['resid_rms_px'] < XRT_RESID_PX:
                fails.append('residual %.2f px >= %.0f px' % (lm['resid_rms_px'], XRT_RESID_PX))
            if not XRT_C1[0] <= abs(lm['c1']) <= XRT_C1[1]:
                fails.append('|c1| %.4f eV/px outside %.3f-%.2f' % (abs(lm['c1']), XRT_C1[0], XRT_C1[1]))
        if not in_roi:
            fails.append('line at the ROI edge')
        if sat:
            fails.append('Zyla saturated (xrt_max >= %.0f ADU)' % ZYLA_SAT_ADU)
        c0r = lm['c0'] + off if (lm.get('ok') and has_off) else None
        xr = dict(px=px.tolist(), e_dccm_eV=e_dccm.tolist(), c0_dccm_eV=lm.get('c0'), c1_eV_per_px=lm.get('c1'),
                  c0_real_eV=c0r, resid_rms_px=lm.get('resid_rms_px'), resid_rms_eV=lm.get('resid_rms_eV'),
                  px_at_7111p2=((7111.2 - c0r) / lm['c1']) if (c0r is not None and lm['c1']) else None,
                  n_points_used=int(np.isfinite(px).sum()), n_px=n_px, saturated=sat, line_in_roi=in_roi,
                  fails=fails, verdict='pass' if not fails else 'fail')
        if not _accepted(rd.calib, 'xrt_position'):
            res['flags'].append('XRT map without an xrt_position entry this shift (warning)')
        res['xrt'] = xr
    else:
        res['xrt'] = dict(verdict='n/a', reason='no xrt_proj in the smalldata')
    # ---------------- SEER
    sp = _per_point(rd, 'seer_proj', sase, idx)
    if sp is not None:
        cs = [seer.centroid(p) if p is not None else {'ok': False} for p in sp]
        px = np.array([c['px'] if c.get('ok') else np.nan for c in cs])
        fw = np.array([c['fwhm_px'] if c.get('ok') else np.nan for c in cs])
        n_px = int(len(next(p for p in sp if p is not None)))
        g = np.isfinite(px) & np.isfinite(e_real)
        sr: Dict[str, Any] = dict(px=px.tolist(), e_real_eV=e_real.tolist(), n_px=n_px, fit_form='quadratic',
                                  crystal='Ge(620)', radius_mm=250.0)
        if g.sum() >= 4:
            a2, a1, a0 = np.polyfit(px[g], e_real[g], 2)
            resid = e_real[g] - np.polyval([a2, a1, a0], px[g])
            slope = np.abs(a1 + 2 * a2 * px[g])
            rms_ev = float(np.sqrt(np.mean(resid ** 2)))
            rms_px = float(rms_ev / np.median(slope))
            lin = fits.linear_map(px[g], e_real[g])
            cov = seer.coverage(coef=(a0, a1, a2), n_px=n_px, p0_px=0.0)
            c1m = float(np.median(slope))
            v04 = rms_px < SEER_RESID_PX_04 and SEER_C1_04[0] <= c1m <= SEER_C1_04[1]
            v03 = rms_ev < SEER_RESID_EV_03 and SEER_C1_03[0] <= c1m <= SEER_C1_03[1]
            sr.update(coef=[float(a0), float(a1), float(a2)], resid_rms_px=rms_px, resid_rms_eV=rms_ev,
                      lin_resid_rms_eV=lin.get('resid_rms_eV'), c1_median_eV_per_px=c1m,
                      line_fwhm_eV=float(np.nanmedian(fw[g]) * c1m), e_lo_eV=cov['lo_eV'], e_hi_eV=cov['hi_eV'],
                      coverage=cov, verdict_04='pass' if v04 else 'fail', verdict_03='pass' if v03 else 'fail',
                      verdict='pass' if (cov['ok'] and v04) else 'fail')
        else:
            sr.update(verdict='fail', reason='%d SEER centroids' % int(g.sum()))
        dg2 = B.sig(rd, 'dg2')
        ss, sb = B.sig(rd, 'seer_sum'), B.sig(rd, 'seer_bkg')
        if dg2 is not None and ss is not None:
            num = ss - (np.nan_to_num(sb) if sb is not None else 0.0)
            tr = [B.ratio_of_sums(num, dg2, idx[int(w['win'])])[0] for w in sase]
            sr['transmission_ref'] = dict(e_real_eV=e_real.tolist(), t_ref=tr)
        sample = str((rd.sidecar or {}).get('sample') or '')
        sr['ip_empty'] = True if sample == 'none' else None
        x2 = {m: B.sig(rd, 'dg2_' + m) for m in ('x', 'y')}
        if all(v is not None for v in x2.values()):
            allidx = np.concatenate([idx[int(w['win'])] for w in sase])
            sr['dg2_ref_xy_mm'] = [float(np.nanmean(x2['x'][allidx]) * 1e3), float(np.nanmean(x2['y'][allidx]) * 1e3)]
        if not _accepted(rd.calib, 'seer_positions'):
            res['flags'].append('SEER not aligned this shift')
        res['seer'] = sr
    else:
        res['seer'] = dict(verdict='n/a', reason='no seer_proj in the smalldata')
    vs = [res[k].get('verdict') for k in ('xrt', 'seer')]
    res['verdict'] = 'fail' if 'fail' in vs else 'pass'
    return res


def fragment(rd, res, **kw) -> List[dict]:
    from .fragments import make_entry
    out = []
    if res.get('verdict') == 'no_sase':
        return out
    bm = 'sase'
    x = res.get('xrt') or {}
    if B.finite(x.get('c1_eV_per_px')):
        out.append(make_entry('xrt_map', x['c1_eV_per_px'], 'eV/px', rd.shift_id, rd.run,
                              sigma_reason='resid_rms_px', method={'analysis': 'PA-S5/S6 XRT', 'fit': 'linear on DCCM rbv'},
                              conditions={'verdict': x['verdict'], 'fails': x['fails'], 'flags': res['flags']},
                              c0_dccm_eV=x['c0_dccm_eV'], c1_eV_per_px=x['c1_eV_per_px'],
                              c0_real_eV=x['c0_real_eV'], resid_rms_px=x['resid_rms_px'],
                              resid_rms_eV=x['resid_rms_eV'], px_at_7111p2=x['px_at_7111p2'], beam_mode=bm,
                              n_points_used=x['n_points_used'], run=rd.run))
    s = res.get('seer') or {}
    if s.get('coef'):
        out.append(make_entry('seer_map', 'see coef', 'eV', rd.shift_id, rd.run, sigma_reason='resid_rms_px',
                              method={'analysis': 'PA-S5/S6 SEER', 'fit': 'quadratic E_real(px), p0 = 0'},
                              conditions={'verdict': s['verdict'], 'verdict_04': s['verdict_04'],
                                          'verdict_03': s['verdict_03'], 'flags': res['flags'],
                                          'coverage': s['coverage']['text']},
                              crystal='Ge(620)', radius_mm=250.0, roi=None, fit_form='quadratic', coef=s['coef'],
                              resid_rms_px=s['resid_rms_px'], e_lo_eV=s['e_lo_eV'], e_hi_eV=s['e_hi_eV'],
                              lin_resid_rms_eV=s['lin_resid_rms_eV'], line_fwhm_eV=s['line_fwhm_eV'],
                              dg2_ref_xy_mm=s.get('dg2_ref_xy_mm'), beam_mode=bm, run=rd.run))
    if s.get('transmission_ref'):
        out.append(make_entry('seer_transmission_ref', 'see transmission_ref', '-', rd.shift_id, rd.run,
                              sigma_reason='record only', method={'analysis': 'PA-S5/S6 SEER',
                                                                  'signal': '(seer_sum - seer_bkg) / MFX:DG2:BMMON'},
                              transmission_ref=s['transmission_ref'], ip_empty=s.get('ip_empty')))
    return out


def summary(res) -> str:
    if res.get('verdict') == 'no_sase':
        return 'no SASE points (seeded points dropped: %d): no map' % len(res.get('dropped_seeded') or [])
    x, s = res.get('xrt') or {}, res.get('seer') or {}
    t = []
    if B.finite(x.get('c1_eV_per_px')):
        t.append('XRT c1 %.5f eV/px, c0_dccm %.2f eV, resid %.2f px -> %s' % (
            x['c1_eV_per_px'], x['c0_dccm_eV'], x['resid_rms_px'], x['verdict']))
    if s.get('coef'):
        t.append('SEER quadratic, %.3f eV/px, resid %.2f px / %.3f eV, covers %.1f-%.1f eV -> %s (04 %s, 03 %s)' % (
            s['c1_median_eV_per_px'], s['resid_rms_px'], s['resid_rms_eV'], s['e_lo_eV'], s['e_hi_eV'],
            s['verdict'], s['verdict_04'], s['verdict_03']))
    if res.get('dropped_seeded'):
        t.append('%d seeded points dropped' % len(res['dropped_seeded']))
    if res.get('flags'):
        t.append('FLAGS ' + '; '.join(res['flags']))
    return '; '.join(t) or 'no XRT/SEER projections'
