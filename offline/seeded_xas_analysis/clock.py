"""
Host-clock offset Delta = DAQ time - host time (04 PA-SC step 3), lower-envelope estimator.

For each write (points.writes) the first event whose epicsArch value equals the written value
(within 1e-3 eV after unit conversion) gives d_i = t_daq(event) - t_cmd. Delta = min d_i,
P_hat = max d_i - min d_i, sigma = max(P_hat / (n + 1), 0.05 s). The search for a write runs from
``t_cmd + search[0]`` to ``t_cmd + search[1]`` (host frame, DAQ clock assumed within that); a
value already equal at the search start (ambiguous) or never seen is skipped.
Cross-check: first event with |dccm_rbv - dccm_sp| < 0.05 eV after each dccm_move, minus
(t_settled + Delta); expected in [-0.2 s, P_hat + 0.2 s]; median reported.
"""
from __future__ import annotations

from typing import Any, Dict, List

import numpy as np

MATCH_EV = 1e-3
SIGMA_MIN_S = 0.05
CLOCK_WIDE_S = 0.2
CLOCK_FAULT_S = 1.0
SEARCH_S = (-3.0, 8.0)


def _first_match(t, v, target, t_lo, t_hi, tol):
    i0 = int(np.searchsorted(t, t_lo, 'left'))
    i1 = int(np.searchsorted(t, t_hi, 'right'))
    if i1 <= i0:
        return None, 'no_events'
    seg = v[i0:i1]
    ok = np.abs(seg - target) < tol
    if not ok.any():
        return None, 'not_seen'
    j = int(np.argmax(ok))
    if j == 0:
        # equal already at the search start: only usable if the previous event differed
        if i0 == 0 or not np.isfinite(v[i0 - 1]) or abs(v[i0 - 1] - target) < tol:
            return None, 'ambiguous'
    return i0 + j, ''


def estimate(writes: List[Dict[str, Any]], t_daq: np.ndarray, epics: Dict[str, np.ndarray],
             search=SEARCH_S) -> Dict[str, Any]:
    """Returns {delta_s, sigma_s, p_hat_s, n_writes, n_tried, n_skipped {reason: n}, d_s [...],
    settle_median_s, settle_n, settle_out_of_range, fault, wide, aliases_used}. delta_s is None
    when no write was usable (the caller then assumes 0 with sigma 1 s and tags ``clock_unknown``)."""
    t = np.asarray(t_daq, float)
    d, used, skipped = [], [], {}
    aliases = set()
    for w in writes:
        a = w['alias']
        if a not in epics:
            skipped['alias_missing'] = skipped.get('alias_missing', 0) + 1
            continue
        v = np.asarray(epics[a], float) * w['scale']
        idx, why = _first_match(t, v, w['value_eV'], w['t_cmd'] + search[0],
                                w['t_cmd'] + search[1], MATCH_EV)
        if idx is None:
            skipped[why] = skipped.get(why, 0) + 1
            continue
        d.append(t[idx] - w['t_cmd'])
        used.append(w)
        aliases.add(a)
    out: Dict[str, Any] = dict(n_tried=len(writes), n_writes=len(d), n_skipped=skipped,
                               d_s=[round(x, 4) for x in d], aliases_used=sorted(aliases))
    if not d:
        out.update(delta_s=None, sigma_s=None, p_hat_s=None, settle_median_s=None, settle_n=0,
                   settle_out_of_range=0, fault=False, wide=True)
        return out
    d = np.array(d)
    delta = float(d.min())
    p_hat = float(d.max() - d.min())
    sigma = max(p_hat / (d.size + 1), SIGMA_MIN_S)
    # cross-check with the DCCM readback settling
    st = []
    if 'dccm_rbv' in epics:
        rbv = np.asarray(epics['dccm_rbv'], float) * 1000.0
        for w in writes:
            if w['kind'] != 'dccm_move' or not np.isfinite(w.get('t_settled', np.nan)):
                continue
            lo = w['t_cmd'] + delta
            i0 = int(np.searchsorted(t, lo))
            i1 = int(np.searchsorted(t, lo + 10.0))
            ok = np.abs(rbv[i0:i1] - w['value_eV']) < 0.05
            if ok.any():
                st.append(t[i0 + int(np.argmax(ok))] - delta - w['t_settled'])
    st = np.array(st)
    out.update(delta_s=delta, sigma_s=float(sigma), p_hat_s=p_hat,
               settle_median_s=float(np.median(st)) if st.size else None, settle_n=int(st.size),
               settle_out_of_range=int(np.sum((st < -0.2) | (st > p_hat + 0.2))) if st.size else 0,
               fault=abs(delta) > CLOCK_FAULT_S, wide=sigma > CLOCK_WIDE_S)
    return out
