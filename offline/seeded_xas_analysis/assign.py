"""
Shots -> windows (04 PA-SC steps 4-6): assignment by host time, edge guard, label check.
"""
from __future__ import annotations

from typing import Any, Dict, List

import numpy as np

from .points import Windows

EDGE_WIDE_S = 0.5
LABEL_SP_EV = 0.01
LABEL_RBV_EV = 0.05
LABEL_REVIEW_FRAC = 0.05


def assign(t_host: np.ndarray, w: Windows, rows_time: np.ndarray = None,
           rows_index: np.ndarray = None) -> Dict[str, np.ndarray]:
    """Per shot: ``win`` (window index or -1), ``in_window`` (0/1), ``row`` (window row; a shot
    in no window keeps the preceding row index, from ``rows_time``/``rows_index`` = the start
    times and indices of all rows, else the preceding window's row; -1 before the first)."""
    t = np.asarray(t_host, float)
    n = t.size
    win = np.full(n, -1, int)
    if len(w):
        j = np.searchsorted(w.t0, t, 'right') - 1
        ok = (j >= 0) & (t < w.t1[np.clip(j, 0, None)])
        win[ok] = j[ok]
    row = np.full(n, -1, int)
    row[win >= 0] = w.row[win[win >= 0]] if len(w) else -1
    out_ = win < 0
    if out_.any():
        if rows_time is not None and len(rows_time):
            rt = np.asarray(rows_time, float)
            ri = np.asarray(rows_index, int)
            good = np.isfinite(rt)
            rt, ri = rt[good], ri[good]
            o = np.argsort(rt, kind='stable')
            rt, ri = rt[o], ri[o]
            k = np.searchsorted(rt, t[out_], 'right') - 1
            row[out_] = np.where(k >= 0, ri[np.clip(k, 0, None)], -1)
        elif len(w):
            k = np.searchsorted(w.t0, t[out_], 'right') - 1
            row[out_] = np.where(k >= 0, w.row[np.clip(k, 0, None)], -1)
    return dict(win=win, in_window=(win >= 0).astype(np.int8), row=row)


def edge_guard(t_host: np.ndarray, win: np.ndarray, w: Windows, sigma_s: float,
               shot_s: float) -> Dict[str, Any]:
    """``edge_ok`` per shot (False within the guard of a window edge). sigma > 0.2 s: 0.5 s at
    both edges (``clock_wide``); else sigma + 1 shot."""
    wide = sigma_s is None or sigma_s > 0.2
    g = EDGE_WIDE_S if wide else float(sigma_s) + float(shot_s)
    ok = np.ones(win.size, bool)
    m = win >= 0
    if m.any():
        t = t_host[m]
        j = win[m]
        ok[m] = (t >= w.t0[j] + g) & (t < w.t1[j] - g)
    return dict(edge_ok=ok, guard_s=g, clock_wide=bool(wide))


LABEL_CHECKS = (
    # alias, row column, scale, tolerance
    ('dccm_sp', 'dccm_sp_eV', 1000.0, LABEL_SP_EV),
    ('vern_set', 'set1_eV', 1.0, LABEL_SP_EV),
    ('seed_set', 'set3_eV', 1.0, LABEL_SP_EV),
    ('k_set', 'set2_eV', 1.0, LABEL_SP_EV),
    ('dccm_rbv', 'dccm_rbv_eV', 1000.0, LABEL_RBV_EV),
)


def label_check(t_host: np.ndarray, win: np.ndarray, w: Windows, rows_by_index: Dict[int, Dict],
                epics: Dict[str, np.ndarray], p_hat_s: float) -> Dict[str, Any]:
    """Per window: mismatching aliases. Returns {mismatch (bool per window), detail {win: [alias]},
    frac, review (frac > 5%), checked [aliases]}. Samples later than start + P_hat only."""
    nw = len(w)
    mism = np.zeros(nw, bool)
    detail: Dict[int, List[str]] = {}
    checked = [a for a, *_ in LABEL_CHECKS if a in epics]
    if nw == 0 or not checked:
        return dict(mismatch=mism, detail=detail, frac=0.0, review=False, checked=checked)
    ph = float(p_hat_s or 0.0)
    order = np.argsort(win, kind='stable')
    ws = win[order]
    starts = np.searchsorted(ws, np.arange(nw), 'left')
    ends = np.searchsorted(ws, np.arange(nw), 'right')
    for j in range(nw):
        idx = order[starts[j]:ends[j]]
        if idx.size == 0:
            continue
        idx = idx[t_host[idx] >= w.t0[j] + ph]
        if idx.size == 0:
            continue
        r = rows_by_index.get(int(w.row[j]), {})
        for a, col, sc, tol in LABEL_CHECKS:
            if a not in epics:
                continue
            want = r.get(col, np.nan)
            try:
                want = float(want)
            except (TypeError, ValueError):
                continue
            if not np.isfinite(want):
                continue
            v = epics[a][idx] * sc
            v = v[np.isfinite(v)]
            if v.size and np.any(np.abs(v - want) > tol):
                mism[j] = True
                detail.setdefault(j, []).append(a)
    frac = float(mism.mean()) if nw else 0.0
    return dict(mismatch=mism, detail=detail, frac=frac, review=frac > LABEL_REVIEW_FRAC,
                checked=checked)


def window_epics_mean(t_host, win, w: Windows, series: np.ndarray, scale: float = 1.0):
    """Mean of an epics series over the shots of each window (NaN if none)."""
    nw = len(w)
    out = np.full(nw, np.nan)
    m = (win >= 0) & np.isfinite(series)
    if m.any():
        s = np.bincount(win[m], weights=series[m] * scale, minlength=nw)
        c = np.bincount(win[m], minlength=nw)
        with np.errstate(invalid='ignore', divide='ignore'):
            out = np.where(c > 0, s / np.maximum(c, 1), np.nan)
    return out
