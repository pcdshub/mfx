"""
Live fits that set the next step's setpoints (D37; axis values come from the
offline refit). Numpy only; scipy refines the fits when present.

    edge_inflection(e, signal=None, i0=None, mu=None, ...)   S4 / S4e (P4 reuses it)
    sase_center(e, t, fwhm_max=60.0)                         S7 (energy_calib.fit_peak)
    k_offset_dccm(centre, k_req, set1, gain=1.0)             S7, 7.3
    linear_map(px, e)                                         S6 XRT pixel-to-energy
    fit_waist(z, w, n_near=7)                                 S9
    smooth_map(e, offsets, max_deg=3) / eval_map(model, e)    D3
    neighbour_jumps(e, offsets, flag_eV=0.3)                  D3
    usable_band(e, tput, frac=0.7)                            D3
    repeatability(e, off_a, off_b, t_a, t_b, d3=None)         D15 statistics
    freeze_map(e, off_a, off_b)                               D15 frozen map + map_id

Reference edge: the first inflection of the XRT Fe foil is 7111.2 eV (D17);
DCCM offset = 7111.2 - inflection on the DCCM axis (D18).
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

REFERENCE_EDGE_EV = 7111.2          # D17, always
REPEAT_RMS_EV = 0.15                # D15
REPEAT_MAX_EV = 0.3
REPEAT_DRIFT_EV_PER_H = 0.2
D3_JUMP_FLAG_EV = 0.3
FWHM_PER_SIGMA = 2.0 * math.sqrt(2.0 * math.log(2.0))


def _arr(x):
    return np.asarray(x, dtype=float)


def _gauss_lin(x, a, c, s, b0, b1):
    return a * np.exp(-0.5 * ((x - c) / s) ** 2) + b0 + b1 * (x - c)


# ---------------------------------------------------------------------------
# S4: edge inflection


def edge_inflection(e: Sequence[float], signal: Optional[Sequence[float]] = None,
                    i0: Optional[Sequence[float]] = None, mu: Optional[Sequence[float]] = None,
                    half_window_eV: float = 3.0, search: Optional[Sequence[float]] = None,
                    reference_eV: float = REFERENCE_EDGE_EV) -> Dict[str, Any]:
    """
    First inflection of an absorption edge.

    mu = -ln(signal / i0) per point (default: XRT line through the foil / HXX:DG1,
    D72), or pass ``mu`` directly ('inout': -ln(T_in / T_out)). dmu/dE by finite
    differences on ``e`` (readbacks, any spacing); Gaussian + linear on dmu/dE over its
    maximum +- ``half_window_eV``; inflection = Gaussian centre. ``search`` = (lo, hi)
    limits where the maximum is looked for. Without scipy: parabola through the
    derivative maximum and its neighbours.

    Returns dict(inflection_eV, sigma_eV, offset_eV (= reference - inflection),
    edge_jump, ok, reason, method, n).
    """
    e = _arr(e)
    if mu is None:
        if signal is None:
            raise ValueError("edge_inflection needs signal (and i0) or mu")
        s = _arr(signal)
        n0 = np.ones_like(s) if i0 is None else _arr(i0)
        with np.errstate(divide='ignore', invalid='ignore'):
            mu = -np.log(s / n0)
    mu = _arr(mu)
    out = dict(inflection_eV=float('nan'), sigma_eV=float('nan'), offset_eV=float('nan'),
               edge_jump=float('nan'), ok=False, reason='', method='none', n=0)
    good = np.isfinite(e) & np.isfinite(mu)
    e, mu = e[good], mu[good]
    order = np.argsort(e)
    e, mu = e[order], mu[order]
    # merge duplicate energies
    if len(e) and np.any(np.diff(e) == 0):
        ue, inv = np.unique(e, return_inverse=True)
        mu = np.bincount(inv, weights=mu) / np.bincount(inv)
        e = ue
    out['n'] = int(len(e))
    if len(e) < 7:
        out['reason'] = f"{len(e)} valid points, need 7"
        return out
    d = np.gradient(mu, e)
    sel = np.ones_like(e, dtype=bool)
    if search is not None:
        sel = (e >= search[0]) & (e <= search[1])
        if sel.sum() < 3:
            out['reason'] = 'search range holds fewer than 3 points'
            return out
    idx = np.where(sel)[0]
    i = int(idx[np.argmax(d[idx])])
    if d[i] <= 0:
        out['reason'] = 'no rising edge'
        return out
    win = np.abs(e - e[i]) <= half_window_eV
    x, y = e[win], d[win]
    c, sig, method = float(e[i]), float('nan'), 'max'
    if len(x) >= 5:
        try:
            from scipy.optimize import curve_fit
            p0 = [float(d[i]), c, max(half_window_eV / 3.0, 0.3), float(np.min(y)), 0.0]
            lo = [0.0, x[0], 0.05, -np.inf, -np.inf]
            hi = [np.inf, x[-1], 3.0 * half_window_eV, np.inf, np.inf]
            p0 = list(np.clip(p0, lo, hi))
            popt, pcov = curve_fit(_gauss_lin, x, y, p0=p0, bounds=(lo, hi), maxfev=10000)
            if np.all(np.isfinite(pcov)):
                c, sig, method = float(popt[1]), float(np.sqrt(pcov[1, 1])), 'gaussian+linear'
        except ImportError:
            pass
        except Exception as ex:
            out['reason'] = f"gaussian fit failed ({type(ex).__name__}); parabola used"
    if method == 'max' and 0 < i < len(e) - 1:
        xs, ys = e[i - 1:i + 2], d[i - 1:i + 2]
        a2, a1, _ = np.polyfit(xs - e[i], ys, 2)
        if a2 < 0:
            c = float(e[i] - a1 / (2 * a2))
            method = 'parabola'
            resid = y - np.interp(x, xs, ys)
            sig = float(np.std(resid) / max(abs(d[i]), 1e-12) * np.median(np.diff(e)))
    pre = mu[e < c - 5.0]
    post = mu[e > c + 5.0]
    if len(pre) and len(post):
        out['edge_jump'] = float(np.mean(post) - np.mean(pre))
    out.update(inflection_eV=c, sigma_eV=sig, offset_eV=float(reference_eV - c), method=method)
    if not (e[0] < c < e[-1]):
        out['reason'] = 'inflection outside the scanned range'
        return out
    if i in (0, len(e) - 1):
        out['reason'] = 'derivative maximum at a scan end'
        return out
    out['ok'] = True
    return out


# ---------------------------------------------------------------------------
# S7


def sase_center(e: Sequence[float], t: Sequence[float], fwhm_max: float = 60.0) -> Dict[str, Any]:
    """SASE centre on the DCCM axis: energy_calib.fit_peak (Gaussian + constant), as S7 (5.5).
    Returns fit_peak's dict (center, fwhm, amp, bg, err, method, ok, reason, edge, n)."""
    from mfx.energy_calib import fit_peak
    return fit_peak(e, t, fwhm_max=fwhm_max)


def k_offset_dccm(centre_dccm_eV: float, k_req_eV: float, set1_eV: float,
                  gain: float = 1.0) -> float:
    """k_offset_dccm = centre - K - g (SET1 - K) (7.3)."""
    return float(centre_dccm_eV - k_req_eV - gain * (set1_eV - k_req_eV))


# ---------------------------------------------------------------------------
# S6


def linear_map(px: Sequence[float], e: Sequence[float]) -> Dict[str, Any]:
    """E = c0 + c1 px (least squares). Returns dict(c0, c1, resid_rms_eV, resid_rms_px,
    n, ok, reason)."""
    px, e = _arr(px), _arr(e)
    good = np.isfinite(px) & np.isfinite(e)
    px, e = px[good], e[good]
    out = dict(c0=float('nan'), c1=float('nan'), resid_rms_eV=float('nan'),
               resid_rms_px=float('nan'), n=int(len(px)), ok=False, reason='')
    if len(px) < 3 or np.ptp(px) <= 0:
        out['reason'] = f"{len(px)} points, need 3 with a pixel spread"
        return out
    c1, c0 = np.polyfit(px, e, 1)
    resid = e - (c0 + c1 * px)
    rms = float(np.sqrt(np.mean(resid ** 2)))
    out.update(c0=float(c0), c1=float(c1), resid_rms_eV=rms,
               resid_rms_px=float(rms / abs(c1)) if c1 else float('nan'), ok=True)
    return out


# ---------------------------------------------------------------------------
# S9


def fit_waist(z: Sequence[float], w: Sequence[float], n_near: int = 7) -> Dict[str, Any]:
    """Parabola in w^2 over the ``n_near`` points nearest the minimum (template fit_waist).
    Returns dict(best_z, w_min, ok, edge (-1/0/+1), reason)."""
    z, w = _arr(z), _arr(w)
    good = np.isfinite(z) & np.isfinite(w)
    z, w = z[good], w[good]
    order = np.argsort(z)
    z, w = z[order], w[order]
    out = dict(best_z=float('nan'), w_min=float('nan'), ok=False, edge=0, reason='')
    if len(z) < 3:
        out['reason'] = 'fewer than 3 points'
        return out
    i = int(np.argmin(w))
    if i == 0 or i == len(z) - 1:
        out.update(best_z=float(z[i]), w_min=float(w[i]), edge=-1 if i == 0 else 1,
                   reason=f"waist at the {'low' if i == 0 else 'high'} end of the scan")
        return out
    near = np.argsort(np.abs(np.arange(len(z)) - i))[:max(3, min(n_near, len(z)))]
    zz, ww = z[near], w[near] ** 2
    a, b, c = np.polyfit(zz - z[i], ww, 2)
    if a <= 0:
        out.update(best_z=float(z[i]), w_min=float(w[i]), reason='no curvature; minimum kept')
        out['ok'] = True
        return out
    zb = float(z[i] - b / (2 * a))
    wmin2 = c - b * b / (4 * a)
    out.update(best_z=zb, w_min=float(math.sqrt(max(wmin2, 0.0))), ok=bool(z[0] < zb < z[-1]))
    if not out['ok']:
        out['reason'] = 'vertex outside the scanned range'
    return out


# ---------------------------------------------------------------------------
# D3


def smooth_map(e: Sequence[float], offsets: Sequence[float], max_deg: int = 3,
               min_deg: int = 1) -> Optional[Dict[str, Any]]:
    """Polynomial offset model about the mean energy, degree min_deg..max_deg with the
    smallest dof-corrected residual rms (ASSUMED rule). Returns the model dict
    (coef, ref, deg, lo, hi, n, rms, max_abs) or None."""
    from mfx.energy_calib import _polyfit
    e, o = _arr(e), _arr(offsets)
    good = np.isfinite(e) & np.isfinite(o)
    e, o = e[good], o[good]
    if len(e) == 0:
        return None
    best = None
    for deg in range(min_deg, max_deg + 1):
        if deg > len(e) - 2 and deg > min_deg:
            break
        m = _polyfit(e, o, deg)
        rms = m['rms'] if m['rms'] == m['rms'] else float('inf')
        if best is None or rms < best[0] - 1e-12:
            best = (rms, m)
    return best[1]


def eval_map(model: Dict[str, Any], e: float, extrap_eV: float = 10.0) -> float:
    from mfx.energy_calib import _peval
    return _peval(model, e, extrap_eV)


def neighbour_jumps(e: Sequence[float], offsets: Sequence[float],
                    flag_eV: float = D3_JUMP_FLAG_EV) -> List[Dict[str, float]]:
    """Neighbour-to-neighbour offset changes above ``flag_eV`` (sorted by energy)."""
    e, o = _arr(e), _arr(offsets)
    order = np.argsort(e)
    e, o = e[order], o[order]
    out = []
    for i in range(1, len(e)):
        dj = o[i] - o[i - 1]
        if abs(dj) > flag_eV:
            out.append(dict(e_lo=float(e[i - 1]), e_hi=float(e[i]), jump_eV=float(dj)))
    return out


def usable_band(e: Sequence[float], tput: Sequence[float], frac: float = 0.7) -> Dict[str, Any]:
    """Contiguous energy band around the throughput maximum where tput >= frac x max."""
    e, t = _arr(e), _arr(tput)
    order = np.argsort(e)
    e, t = e[order], t[order]
    good = np.isfinite(t)
    if not good.any():
        return dict(lo_eV=None, hi_eV=None, frac=frac)
    tmax = float(np.nanmax(t))
    i = int(np.nanargmax(np.where(good, t, -np.inf)))
    lo = hi = i
    while lo > 0 and good[lo - 1] and t[lo - 1] >= frac * tmax:
        lo -= 1
    while hi < len(e) - 1 and good[hi + 1] and t[hi + 1] >= frac * tmax:
        hi += 1
    return dict(lo_eV=float(e[lo]), hi_eV=float(e[hi]), frac=frac)


# ---------------------------------------------------------------------------
# D15 repeatability


def repeatability(e: Sequence[float], off_a: Sequence[float], off_b: Sequence[float],
                  t_a: Optional[Sequence[float]] = None, t_b: Optional[Sequence[float]] = None,
                  d3: Optional[Dict[float, tuple]] = None, sigma_a=None, sigma_b=None,
                  rms_max: float = REPEAT_RMS_EV, max_max: float = REPEAT_MAX_EV,
                  drift_max: float = REPEAT_DRIFT_EV_PER_H) -> Dict[str, Any]:
    """
    Point-by-point comparison of two full-subscan scans (D15).

    rms = sqrt(mean((b - a)^2)), max = max |b - a| over common finite points.
    drift (eV/h) = median over energies of the least-squares slope of offset against
    time, using scan a, scan b and, where given, the D3 point at that energy
    (``d3 = {e: (t, offset)}``). Without times, drift is not computed (None) and does
    not fail. Pass: rms <= 0.15, max <= 0.3, |drift| < 0.2 eV/h.
    Returns dict(rms_eV, max_eV, drift_eV_per_h, rms_expected_eV, n, verdict, passed,
    reasons).
    """
    e, a, b = _arr(e), _arr(off_a), _arr(off_b)
    good = np.isfinite(e) & np.isfinite(a) & np.isfinite(b)
    d = (b - a)[good]
    out: Dict[str, Any] = dict(n=int(good.sum()), rms_eV=float('nan'), max_eV=float('nan'),
                               drift_eV_per_h=None, rms_expected_eV=None, passed=False,
                               verdict='fail', reasons=[])
    if out['n'] == 0:
        out['reasons'].append('no common points')
        return out
    out['rms_eV'] = float(np.sqrt(np.mean(d ** 2)))
    out['max_eV'] = float(np.max(np.abs(d)))
    if sigma_a is not None and sigma_b is not None:
        sa, sb = _arr(sigma_a)[good], _arr(sigma_b)[good]
        out['rms_expected_eV'] = float(np.sqrt(np.nanmean(sa ** 2 + sb ** 2)))
    if t_a is not None and t_b is not None:
        ta, tb = _arr(t_a)[good], _arr(t_b)[good]
        ee = e[good]
        slopes = []
        for i in range(len(ee)):
            ts = [ta[i], tb[i]]
            os_ = [a[good][i], b[good][i]]
            if d3:
                for ed, (td, od) in d3.items():
                    if abs(float(ed) - ee[i]) < 1e-6 and td is not None and od is not None:
                        ts.append(float(td))
                        os_.append(float(od))
            ts_h = (np.asarray(ts) - ts[0]) / 3600.0
            if np.ptp(ts_h) > 0:
                slopes.append(np.polyfit(ts_h, os_, 1)[0])
        if slopes:
            out['drift_eV_per_h'] = float(np.median(slopes))
    reasons = out['reasons']
    if not out['rms_eV'] <= rms_max + 1e-12:
        reasons.append(f"rms {out['rms_eV']:.3f} eV > {rms_max} eV")
    if not out['max_eV'] <= max_max + 1e-12:
        reasons.append(f"max {out['max_eV']:.3f} eV > {max_max} eV")
    if out['drift_eV_per_h'] is not None and not abs(out['drift_eV_per_h']) < drift_max:
        reasons.append(f"drift {out['drift_eV_per_h']:+.3f} eV/h, |drift| >= {drift_max} eV/h")
    out['passed'] = not reasons
    out['verdict'] = 'pass' if out['passed'] else 'fail'
    return out


def freeze_map(e: Sequence[float], off_a: Sequence[float], off_b: Sequence[float]) -> Dict[str, Any]:
    """Frozen subscan map: mean offsets of the two scans per energy; map_id = first 12 hex
    digits of the sha256 of the table JSON. Returns dict(table, map_id)."""
    e, a, b = _arr(e), _arr(off_a), _arr(off_b)
    table = []
    for ei, ai, bi in zip(e, a, b):
        vals = [v for v in (ai, bi) if np.isfinite(v)]
        if not vals:
            continue
        table.append(dict(e_real_eV=round(float(ei), 3), offset_eV=round(float(np.mean(vals)), 4)))
    text = json.dumps(table, sort_keys=True)
    return dict(table=table, map_id=hashlib.sha256(text.encode()).hexdigest()[:12])


def map_lookup(table: Sequence[Dict[str, float]], e_real: float) -> float:
    """Offset of a frozen map at ``e_real`` (exact grid energy, else linear interpolation)."""
    es = np.array([r['e_real_eV'] for r in table], float)
    os_ = np.array([r['offset_eV'] for r in table], float)
    order = np.argsort(es)
    return float(np.interp(e_real, es[order], os_[order]))
