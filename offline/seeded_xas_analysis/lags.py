"""
PA2 (D25): off-by-one test per monitor, rolling lag, BYKIK test and pedestals.

Convention: lag L means the monitor value belonging to shot i sits at index i + L; r(L) =
corr(jf[i], mon[i + L]) on per-window mean-subtracted data; the correction is
``mon_corr[i] = mon[i + L]`` (``shift``). A lag alarm only tags the run (D55).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np

LAGS = (-2, -1, 0, 1, 2)
ALARM_R0 = 0.3
ALARM_GAIN = 0.1
WARN_R0 = 0.5
MIN_SHOTS = 1200
ROLL_SHOTS = 2000
BYKIK_DECIDES_R0 = 0.5


def shift(a: np.ndarray, lag: int) -> np.ndarray:
    """out[i] = a[i + lag]; NaN where out of range."""
    a = np.asarray(a, float)
    out = np.full(a.shape, np.nan)
    if lag == 0:
        return a.copy()
    if lag > 0:
        out[:-lag] = a[lag:]
    else:
        out[-lag:] = a[:lag]
    return out


def demean_by_group(x: np.ndarray, grp: np.ndarray) -> np.ndarray:
    """x minus its group mean (groups >= 0); NaN outside groups or for NaN x."""
    x = np.asarray(x, float)
    out = np.full(x.shape, np.nan)
    m = (grp >= 0) & np.isfinite(x)
    if not m.any():
        return out
    g = grp[m]
    n = int(g.max()) + 1
    s = np.bincount(g, weights=x[m], minlength=n)
    c = np.bincount(g, minlength=n)
    out[m] = x[m] - (s / np.maximum(c, 1))[g]
    return out


def _r(a, b):
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 10:
        return np.nan, int(m.sum())
    a, b = a[m] - a[m].mean(), b[m] - b[m].mean()
    den = np.sqrt((a * a).sum() * (b * b).sum())
    return (float((a * b).sum() / den) if den > 0 else np.nan), int(m.sum())


def lag_scan(ref: np.ndarray, mon: np.ndarray, grp: np.ndarray, lags=LAGS) -> Dict[str, Any]:
    """r at each lag of mon against ref, both demeaned per group (window)."""
    rd = demean_by_group(ref, grp)
    rs, ns = {}, {}
    for L in lags:
        # shift the raw monitor, then demean in the ref's groups so the jump between points cancels
        md = demean_by_group(shift(mon, L), grp)
        rs[L], ns[L] = _r(rd, md)
    finite = {L: v for L, v in rs.items() if np.isfinite(v)}
    best = max(finite, key=lambda L: finite[L]) if finite else 0
    r0 = rs.get(0, np.nan)
    nz = {L: v for L, v in finite.items() if L != 0}
    rbest_nz = max(nz.values()) if nz else np.nan
    n = ns.get(0, 0)
    alarm = bool(n >= MIN_SHOTS and (not np.isfinite(r0) or r0 < ALARM_R0 or
                                     (np.isfinite(rbest_nz) and rbest_nz - r0 > ALARM_GAIN)))
    warn = bool(n >= MIN_SHOTS and np.isfinite(r0) and r0 < WARN_R0)
    return dict(r={int(k): (None if not np.isfinite(v) else round(v, 4)) for k, v in rs.items()},
                r0=None if not np.isfinite(r0) else round(float(r0), 4), best_lag=int(best),
                n=int(n), alarm=alarm, warn=warn, enough=n >= MIN_SHOTS)


def rolling(ref, mon, grp, block=ROLL_SHOTS) -> List[Dict[str, Any]]:
    out = []
    n = len(ref)
    for s in range(0, n, block):
        e = min(n, s + block)
        if e - s < block // 2:
            break
        res = lag_scan(ref[s:e], mon[s:e], grp[s:e])
        out.append(dict(start=s, end=e, best_lag=res['best_lag'], r0=res['r0']))
    return out


def bykik(mon: np.ndarray, drops: np.ndarray, offsets=LAGS) -> Dict[str, Any]:
    """Signal / run median at offsets from each code-162 drop. The offset with the lowest ratio
    is the BYKIK lag; pedestal = mean at drop + that offset."""
    mon = np.asarray(mon, float)
    idx = np.nonzero(np.asarray(drops, bool))[0]
    med = np.nanmedian(mon) if np.isfinite(mon).any() else np.nan
    res = dict(bykik_drops=int(idx.size), ratio={}, lag=None, pedestal=None, pedestal_sigma=None,
               decisive=False)
    if idx.size == 0 or not np.isfinite(med) or med == 0:
        return res
    for k in offsets:
        j = idx + k
        j = j[(j >= 0) & (j < mon.size)]
        v = mon[j]
        res['ratio'][int(k)] = round(float(np.nanmedian(v) / med), 4) if np.isfinite(v).any() else None
    good = {k: v for k, v in res['ratio'].items() if v is not None}
    if good:
        k = min(good, key=lambda q: good[q])
        others = [v for q, v in good.items() if q != k]
        res['lag'] = int(k)
        res['decisive'] = bool(good[k] < 0.2 and (not others or min(others) > 0.5))
        j = idx + k
        j = j[(j >= 0) & (j < mon.size)]
        res['pedestal'] = float(np.nanmean(mon[j]))
        res['pedestal_sigma'] = float(np.nanstd(mon[j]))
    return res


def pa2(shots: Dict[str, np.ndarray], grp: np.ndarray, drops: Optional[np.ndarray],
        names: Dict[str, tuple], jf_key: str = 'jf_line',
        shift_default: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """Full PA2. ``shots`` canonical arrays; ``grp`` window index per shot (-1 outside);
    ``names`` canonical -> (bld_name, pv). Returns {monitors [{monitor, bld_name, pv, r0, best_lag,
    lag_shots, lag_source, bykik_drops, paired_fraction, pedestal, alarm, warn, rolling, ...}],
    pairs [...], jf_off (bool), tags [...]}. ``lag_shots`` is the lag applied downstream."""
    tags = []
    jf = shots.get(jf_key)
    if jf is None:
        jf = shots.get('jf_total')
    mons = [m for m in ('dg1', 'dg2', 'hxx', 'gd', 'xrt_int', 'seer_sum') if m in shots]
    res_m = []
    shift_default = shift_default or {}
    drops = np.zeros(len(grp), bool) if drops is None else np.asarray(drops, bool)
    for m in mons:
        mon = np.asarray(shots[m], float)
        bld, pv = names.get(m, (m, m))
        d = dict(monitor=m, bld_name=bld, pv=pv)
        if jf is not None:
            ls = lag_scan(jf, mon, grp)
            d.update(ls)
            roll = rolling(jf, mon, grp)
            d['rolling'] = roll
            lags_seen = {b['best_lag'] for b in roll if b['r0'] is not None}
            d['lag_unstable'] = len(lags_seen) > 1
        else:
            d.update(r={}, r0=None, best_lag=0, n=0, alarm=False, warn=False, enough=False,
                     rolling=[], lag_unstable=False)
        bk = bykik(mon, drops)
        d['bykik_drops'] = bk['bykik_drops']
        d['bykik'] = bk
        paired = np.isfinite(mon) & (np.isfinite(jf) if jf is not None else True)
        d['paired_fraction'] = round(float(paired.mean()), 4) if paired.size else 0.0
        # lag applied: measured when it is decisive, BYKIK when r0 is weak and BYKIK decisive,
        # else the shift default (s8 monitors[]), else 0
        if d['enough'] and d['alarm'] and d['best_lag'] != 0 and (d['r'].get(d['best_lag']) or 0) >= WARN_R0:
            d['lag_shots'], d['lag_source'] = d['best_lag'], 'measured'
        elif (d['r0'] is None or abs(d['r0']) < BYKIK_DECIDES_R0) and bk['decisive']:
            d['lag_shots'], d['lag_source'] = bk['lag'], 'bykik'
        elif m in shift_default:
            d['lag_shots'], d['lag_source'] = int(shift_default[m]), 'shift_default'
        else:
            d['lag_shots'], d['lag_source'] = 0, 'none'
        d['pedestal'] = bk['pedestal']
        if d['alarm']:
            tags.append(f'lag_alarm:{bld}')
        if d.get('lag_unstable'):
            tags.append(f'lag_unstable:{bld}')
        res_m.append(d)
    by = {d['monitor']: d for d in res_m}
    # DG1 and DG2 at the same nonzero lag: the Jungfrau is off
    jf_off = False
    if 'dg1' in by and 'dg2' in by:
        a, b = by['dg1'], by['dg2']
        if a['enough'] and b['enough'] and a['best_lag'] == b['best_lag'] != 0 and a['alarm'] and b['alarm']:
            jf_off = True
            tags.append('jungfrau_off')
            for d in res_m:          # the monitors are fine relative to each other: shift JF instead
                d['jf_lag_shots'] = -a['best_lag']
                if d['best_lag'] == a['best_lag'] and d['lag_source'] == 'measured':
                    d['lag_shots'], d['lag_source'] = 0, 'jf_off'
    pairs = []
    for a, b in (('hxx', 'gd'), ('dg1', 'gd'), ('dg2', 'gd'), ('xrt_int', 'hxx'), ('seer_sum', 'dg2')):
        if a in shots and b in shots:
            ls = lag_scan(np.asarray(shots[b], float), np.asarray(shots[a], float), grp)
            pairs.append(dict(pair=f"{names.get(a, (a,))[0]} vs {names.get(b, (b,))[0]}", **ls))
            if ls['alarm']:
                tags.append(f'pair_lag:{a}-{b}')
    # JF line on drops ~ 0
    jf_drop = None
    if jf is not None and drops.any():
        v = np.asarray(jf, float)[drops]
        jf_drop = dict(mean=float(np.nanmean(v)), sigma=float(np.nanstd(v)), n=int(drops.sum()),
                       zero_within_sigma=bool(abs(np.nanmean(v)) <= np.nanstd(v) + 1e-12))
    unstable = any(d.get('lag_unstable') for d in res_m)
    if unstable:
        tags.append('lag_unstable')
    return dict(monitors=res_m, pairs=pairs, jf_off=jf_off, jf_on_drops=jf_drop, tags=tags)


def apply(shots: Dict[str, np.ndarray], res: Dict[str, Any]) -> Dict[str, np.ndarray]:
    """Copy of the shot arrays with each monitor shifted by its applied lag; when the Jungfrau is
    off (``jf_off``) the JF arrays are shifted instead."""
    out = dict(shots)
    for d in res.get('monitors', []):
        L = int(d.get('lag_shots') or 0)
        if L and d['monitor'] in out:
            out[d['monitor']] = shift(out[d['monitor']], L)
    if res.get('jf_off'):
        L = int(res['monitors'][0].get('jf_lag_shots', 0))
        for k in [k for k in out if k.startswith('jf_')]:
            if isinstance(out[k], np.ndarray) and out[k].ndim == 1:
                out[k] = shift(out[k], L)
    return out
