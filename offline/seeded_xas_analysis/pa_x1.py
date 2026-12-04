"""PA-X1 XANES reduction and PA-X5-lite normalisation / merge (04 PA-X1, PA-X5; D54).

Per production dwell point: R = sum(JF line photons)/sum(I0) (ratio of sums) for MFX:DG1:BMMON
and MFX:DG2:BMMON, sigma^2 = sum((JF_i - R I0_i)^2)/(sum I0_i)^2; retake list (< 100 accepted
shots or < 50 % of assigned). E_real = e_dccm readback + this shift's DCCM offset (sd preferred).
X5-lite (Larch absent, 04 OPEN 20): pre-edge line 7085-7100 eV, post-edge line 7140-7160 eV,
normalised mu = (mu - pre(E)) / (post(E0) - pre(E0)), E0 = max dmu/dE in 7110-7130 eV.
Merge: inverse-variance per grid point over this shift's scans of the same kind and sample.
Noise: rms of the normalised sigma over 7110-7130 eV vs the 1 % target (D54, reported only).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np

from . import pa_base as B

PRE_EV = (7085.0, 7100.0)
POST_EV = (7140.0, 7160.0)
E0_SEARCH_EV = (7110.0, 7130.0)
NOISE_EV = (7110.0, 7130.0)
NOISE_TARGET = 0.01
RETAKE_MIN_SHOTS = 100
RETAKE_MIN_FRAC = 0.5
JF_KEY = 'jf_line'


def reduce(rd, version: str = None) -> Dict[str, Any]:
    version = version or B.chain_version(rd)
    jf = B.sig(rd, 'jf_line_phot')
    jf_src = 'jf_line_phot'
    if jf is None:
        jf, jf_src = B.sig(rd, JF_KEY), JF_KEY
    bkg = B.sig(rd, 'jf_bkg')
    if jf is not None and bkg is not None and jf_src == JF_KEY:
        jf = jf - np.nan_to_num(bkg)          # producer bkg ROI already area-scaled (ASSUMED)
        jf_src += '-jf_bkg'
    off, off_src = B.e_real_offset(rd)
    wins = B.dwell_windows(rd, production_only=True)
    idx = B.window_shots(rd, wins, version)
    mons = {m: B.sig(rd, m) for m in ('dg1', 'dg2')}
    pts, retakes = [], []
    for w in wins:
        ii = idx[int(w['win'])]
        e_dccm = B.f(w.get('e_dccm_eV'))
        er = B.f(w.get('e_real_eV'))
        if not B.finite(er):
            er = e_dccm + off
        d = dict(point=int(w['point']), win=int(w['win']), e_dccm_eV=e_dccm, e_real_eV=er,
                 e_target_real_eV=B.f(w.get('e_target_real_eV')), n_assigned=int(w.get('n_assigned') or 0),
                 n_accepted=int(ii.size))
        for m, a in mons.items():
            if jf is None or a is None:
                d['mu_%s' % m], d['sigma_%s' % m] = float('nan'), float('nan')
                continue
            r, s, _ = B.ratio_of_sums(jf, a, ii)
            d['mu_%s' % m], d['sigma_%s' % m] = r, s
        if d['n_accepted'] < RETAKE_MIN_SHOTS or (d['n_assigned'] and d['n_accepted'] < RETAKE_MIN_FRAC
                                                  * d['n_assigned']):
            retakes.append(d['point'])
        pts.append(d)
    return dict(points=pts, retakes=retakes, jf_signal=jf_src, e_real_offset_eV=off, e_real_source=off_src,
                version=version)


def normalise(e, mu, sigma=None) -> Dict[str, Any]:
    e = np.asarray(e, float)
    mu = np.asarray(mu, float)
    s = np.full_like(mu, np.nan) if sigma is None else np.asarray(sigma, float)
    ok = np.isfinite(e) & np.isfinite(mu)
    mp = ok & (e >= PRE_EV[0]) & (e <= PRE_EV[1])
    mq = ok & (e >= POST_EV[0]) & (e <= POST_EV[1])
    out = dict(ok=False, e0_eV=None, edge_step=None, norm=[float('nan')] * len(e), norm_sigma=[float('nan')] * len(e))
    if mp.sum() < 2 or mq.sum() < 2:
        out['reason'] = 'pre (%d) or post (%d) edge points < 2' % (mp.sum(), mq.sum())
        return out
    pre = np.polyfit(e[mp], mu[mp], 1)
    post = np.polyfit(e[mq], mu[mq], 1)
    ms = ok & (e >= E0_SEARCH_EV[0]) & (e <= E0_SEARCH_EV[1])
    if ms.sum() >= 3:
        es, ys = e[ms], mu[ms]
        o = np.argsort(es)
        d = np.gradient(ys[o], es[o])
        e0 = float(es[o][np.argmax(d)])
    else:
        e0 = 7124.0
    step = float(np.polyval(post, e0) - np.polyval(pre, e0))
    if not step > 0:
        out['reason'] = 'edge step <= 0'
        return out
    norm = (mu - np.polyval(pre, e)) / step
    out.update(ok=True, e0_eV=e0, edge_step=step, pre_line=list(pre), post_line=list(post),
               norm=list(norm), norm_sigma=list(s / step))
    nm = np.isfinite(e) & (e >= NOISE_EV[0]) & (e <= NOISE_EV[1]) & np.isfinite(s)
    out['noise_rms'] = float(np.sqrt(np.mean((s[nm] / step) ** 2))) if nm.any() else None
    out['noise_target'] = NOISE_TARGET
    out['noise_ok'] = bool(out['noise_rms'] is not None and out['noise_rms'] <= NOISE_TARGET)
    return out


def merge(scans: List[dict], mon: str = 'dg2') -> Dict[str, Any]:
    """Inverse-variance merge of reduced scans, per grid point (target energy rounded to 0.01 eV,
    else the real energy rounded to 0.1 eV). Each scan: reduce() output."""
    acc: Dict[float, dict] = {}
    for sc in scans:
        for p in sc.get('points', []):
            mu, s = B.f(p.get('mu_%s' % mon)), B.f(p.get('sigma_%s' % mon))
            if not (B.finite(mu) and B.finite(s) and s > 0):
                continue
            key = round(p['e_target_real_eV'], 2) if B.finite(p.get('e_target_real_eV')) else \
                round(B.f(p.get('e_real_eV')), 1)
            a = acc.setdefault(key, dict(w=0.0, wmu=0.0, we=0.0, n=0))
            w = 1.0 / s ** 2
            a['w'] += w
            a['wmu'] += w * mu
            a['we'] += w * B.f(p.get('e_real_eV'), key)
            a['n'] += 1
    keys = sorted(acc)
    e = np.array([acc[k]['we'] / acc[k]['w'] for k in keys])
    mu = np.array([acc[k]['wmu'] / acc[k]['w'] for k in keys])
    sg = np.array([acc[k]['w'] ** -0.5 for k in keys])
    nrm = normalise(e, mu, sg)
    return dict(monitor=mon, n_scans=len(scans), e_real_eV=list(e), mu=list(mu), sigma=list(sg),
                n_per_point=[acc[k]['n'] for k in keys], normalised=nrm)


def analyse(rd, out_root=None) -> Dict[str, Any]:
    red = reduce(rd)
    i0 = B.mon_key((rd.sidecar or {}).get('plan', {}).get('i0_mon') or 'DG2')
    res = dict(analysis='PA-X1', i0=B.BLD_FULL[i0], **red)
    e = [p['e_real_eV'] for p in red['points']]
    res['normalised'] = {m: normalise(e, [p['mu_%s' % m] for p in red['points']],
                                      [p['sigma_%s' % m] for p in red['points']]) for m in ('dg1', 'dg2')}
    if 'sidecar_placement' == red['e_real_source']:
        res.setdefault('flags', []).append('E_real from the sidecar placement offset (no accepted dccm_offset)')
    # merge with this shift's earlier scans of the same kind and sample (sd files)
    if out_root is not None and rd.shift_id:
        from . import fragments as FR
        sample = (rd.sidecar or {}).get('sample')
        prevr = [r for r in FR.list_sd(out_root, rd.shift_id, rd.kind)
                 if r.get('run') != rd.run and isinstance((r.get('analyses') or {}).get('PA-X1'), dict)
                 and r['analyses']['PA-X1'].get('sample') == sample]
        prev = [r['analyses']['PA-X1'] for r in prevr]
        res['sample'] = sample
        res['merge'] = merge(prev + [red], mon=i0)
        res['merge']['runs'] = [r.get('run') for r in prevr] + [rd.run]
    return res


def fragment(rd, res, **kw):
    return None


def summary(res) -> str:
    n = res.get('normalised', {}).get(B.mon_key(res.get('i0')), {})
    s = '%d points, retakes %s, I0 %s, noise rms %s (target 1%% of the edge jump)' % (
        len(res.get('points', [])), res.get('retakes') or 'none', res.get('i0'),
        '%.2f%%' % (100 * n['noise_rms']) if n.get('noise_rms') is not None else 'n/a')
    mg = res.get('merge')
    if mg:
        nm = mg['normalised']
        s += '; merge of %d scans: noise %s %s' % (
            mg['n_scans'], '%.2f%%' % (100 * nm['noise_rms']) if nm.get('noise_rms') is not None else 'n/a',
            'meets 1%' if nm.get('noise_ok') else 'above 1%')
    return s
