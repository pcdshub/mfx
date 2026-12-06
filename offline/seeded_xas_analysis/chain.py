"""
Shot chain (04 0.6): flags 1-6, v1 (AMI A3 parity) and v2 (production).

Thresholds come from the calibration JSON ``thresholds`` block of the run's shift, defaults below
(ASSUMED where the JSON has none; same numbers as the P3 graphs). Flags are computed from sums,
never from fit outputs.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np

from . import FILTER_VERSION

DEFAULTS = dict(
    gd_min_mJ=0.02,            # flag 4
    gd_bypass_frac=0.5,        # flag 4 auto-bypass per window
    i0_min_frac=0.05,          # flag 5: I0 > 5% of the run median
    pk_full_scale=16383.0,     # wave8 ADC full scale (14 bit, ASSUMED)
    pk_max_frac=0.9,           # flag 5
    hxx_min_frac=0.05,         # flag 2 DCCM-state proxy (D64)
    rbv_sp_eV=0.05,            # flag 2
    jet_hit_min_frac=0.5,      # v2: water ring / I0 >= 50% of run median
    jf_mad_cut=5.0,            # v2 outlier mask
    drop_first_n={'dccm': 0, 'set1': 0, 'set3': 0, 'k': 0},   # v2 settle drop, shots (02 names)
)

FLAG_NAMES = ('f1_complete', 'f2_point_valid', 'f3_production', 'f4_gd', 'f5_i0', 'f6_seeded')


def thresholds(calib: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    th = dict(DEFAULTS)
    th['drop_first_n'] = dict(DEFAULTS['drop_first_n'])
    blk = (calib or {}).get('thresholds') or {}
    for k, v in blk.items():
        if k == 'drop_first_n' and isinstance(v, dict):
            th['drop_first_n'].update({kk: int(vv) for kk, vv in v.items() if vv is not None})
        elif k == 'chain_v1' and isinstance(v, dict):
            th.update({kk: vv for kk, vv in v.items() if vv is not None})
        elif v is not None:
            th[k] = v
    return th


def t_cut_model(calib: Optional[Dict[str, Any]], accepted: bool = True):
    """(fn(E_real) -> T_cut, reason). Midpoint of the step-D1 SASE and seeded T means, linear in
    E_real. None with reason 'no_d1_levels' when no seeded D1 levels exist this shift or the
    d1_seeded constant is stale."""
    if not calib:
        return None, 'no_d1_levels'
    d1 = ((calib.get('seeding') or {}).get('d1')) or []
    pts = []
    for e in d1:
        try:
            pts.append((float(e['e_real_eV']), 0.5 * (float(e['t_sase']) + float(e['t_seeded']))))
        except (KeyError, TypeError, ValueError):
            continue
    if not pts:
        return None, 'no_d1_levels'
    led = (calib.get('ledger') or {}).get('d1_seeded') or []
    if accepted and led and not any(x.get('status') == 'accepted' for x in led):
        return None, 'no_d1_levels'
    if accepted and not led:
        # views without a ledger: trust the seeding block if a d1_seeded step passed
        st = ((calib.get('steps') or {}).get('d1_seeded') or {}).get('status')
        if st not in (None, 'pass'):
            return None, 'no_d1_levels'
    pts.sort()
    e = np.array([p[0] for p in pts])
    t = np.array([p[1] for p in pts])
    return (lambda x: np.interp(x, e, t)), ''


def compute(s: Dict[str, np.ndarray], ctx: Dict[str, Any], th: Dict[str, Any]) -> Dict[str, Any]:
    """Flags per shot. ``s``: canonical arrays (lag-corrected for v2 use; v1 uses ``s_raw``).
    ``ctx``: win, in_window, edge_ok, label_ok_shot, production, e_real (per shot),
    beam_mode (per shot, object), dccm_sp_eV / dccm_rbv_eV / k_done per shot (from epics or the
    row), dccm_state (per shot str or None), t_cut (fn or None), i0_key ('dg2'|'dg1'),
    settle_drop (bool per shot), s_raw (unshifted arrays).
    Returns dict of bool arrays + 'v1', 'v2', 'bypass_gd' (per window), 'tags', 'filter_version'."""
    n = ctx['win'].size
    tags = []
    raw = ctx.get('s_raw', s)

    def g(d, k):
        v = d.get(k)
        return np.full(n, np.nan) if v is None else np.asarray(v, float)

    def med(x):
        x = x[np.isfinite(x)]
        return float(np.median(x)) if x.size else np.nan

    out = {}
    # 1 complete
    jf = g(raw, 'jf_line') if 'jf_line' in raw else g(raw, 'jf_total')
    need = [jf] + [g(raw, k) for k in ('dg1', 'dg2', 'hxx', 'gd')]
    f1 = np.logical_and.reduce([np.isfinite(x) for x in need])
    out['f1_complete'] = f1
    out['xrt_present'] = np.isfinite(g(raw, 'xrt_int'))
    out['seer_present'] = np.isfinite(g(raw, 'seer_sum'))
    # 2 point valid
    hxx = g(raw, 'hxx')
    st = ctx.get('dccm_state')
    if st is not None:
        state_ok = np.array([str(x).strip().upper() == 'IN' for x in st])
        out['state_source'] = 'dccm_state'
    else:
        state_ok = hxx > th['hxx_min_frac'] * med(hxx)
        out['state_source'] = 'hxx_proxy'
    kd = ctx.get('k_done')
    k_ok = np.ones(n, bool) if kd is None else (np.asarray(kd, float) == 1)
    sp, rbv = ctx.get('dccm_sp_eV'), ctx.get('dccm_rbv_eV')
    if sp is not None and rbv is not None:
        d = np.abs(np.asarray(rbv, float) - np.asarray(sp, float))
        rbv_ok = ~(d >= th['rbv_sp_eV'])          # NaN (not recorded) passes
    else:
        rbv_ok = np.ones(n, bool)
    inw = ctx['in_window'].astype(bool) & ctx['edge_ok'] & ctx['label_ok_shot']
    out['f2_point_valid'] = state_ok & k_ok & rbv_ok & inw
    # 3 production
    out['f3_production'] = ctx['production'].astype(bool)
    # 4 GD, auto-bypass per window if it rejects > 50%
    gd = g(raw, 'gd')
    f4 = gd > th['gd_min_mJ']
    win = ctx['win']
    nw = int(win.max()) + 1 if (win >= 0).any() else 0
    bypass = np.zeros(nw, bool)
    if nw:
        m = win >= 0
        tot = np.bincount(win[m], minlength=nw)
        rej = np.bincount(win[m], weights=(~f4[m]).astype(float), minlength=nw)
        bypass = (tot > 0) & (rej > th['gd_bypass_frac'] * tot)
        f4 = f4 | (m & bypass[np.clip(win, 0, None)])
        if bypass.any():
            tags.append('gd_bypass')
    out['f4_gd'] = f4
    out['bypass_gd'] = bypass
    # 5 I0 window
    ik = ctx.get('i0_key', 'dg2')
    i0 = g(s, ik)
    pk = g(raw, f'{ik}_pkmax')
    pk_ok = ~(pk >= th['pk_max_frac'] * th['pk_full_scale'])
    out['f5_i0'] = (i0 > th['i0_min_frac'] * med(i0)) & pk_ok
    # 6 seeded shot
    bm = ctx.get('beam_mode')
    sase = np.array([str(x) == 'sase' for x in bm]) if bm is not None else np.zeros(n, bool)
    tcut = ctx.get('t_cut')
    if tcut is None:
        f6 = np.ones(n, bool)
        if not sase.all():
            tags.append('no_d1_levels')
    else:
        T = g(s, 'hxx') / g(s, 'gd')
        f6 = sase | (T > tcut(np.asarray(ctx['e_real'], float)))
    out['f6_seeded'] = f6
    v1 = f1 & out['f2_point_valid'] & f4 & out['f5_i0'] & f6
    out['v1'] = v1
    # v2 = v1 (on lag-corrected arrays) + settle drop + jet-hit + JF outlier
    v2 = v1.copy()
    for k in ('dg1', 'dg2', 'hxx', 'gd'):
        v2 &= np.isfinite(g(s, k))
    sd = ctx.get('settle_drop')
    if sd is not None:
        v2 &= ~np.asarray(sd, bool)
    water = g(s, 'jf_water')
    if np.isfinite(water).any():
        with np.errstate(invalid='ignore', divide='ignore'):
            r = water / i0
        out['jet_hit'] = r >= th['jet_hit_min_frac'] * med(r[v1]) if v1.any() else np.ones(n, bool)
        v2 &= out['jet_hit']
    else:
        out['jet_hit'] = np.ones(n, bool)
    jfs = g(s, 'jf_line') if 'jf_line' in s else g(s, 'jf_total')
    out['jf_inlier'] = _mad_mask(jfs, i0, win, v2, th['jf_mad_cut'])
    v2 &= out['jf_inlier']
    out['v2'] = v2
    out['tags'] = tags
    out['filter_version'] = FILTER_VERSION
    return out


def _mad_mask(jf, i0, win, base, cut):
    """|JF - mu I0| <= cut * MAD within each window, mu = median(JF / I0) of the window."""
    ok = np.ones(jf.size, bool)
    m = base & (win >= 0) & np.isfinite(jf) & np.isfinite(i0) & (i0 > 0)
    if not m.any():
        return ok
    idx = np.nonzero(m)[0]
    o = idx[np.argsort(win[idx], kind='stable')]
    ws = win[o]
    cuts = np.nonzero(np.diff(ws))[0] + 1
    for grp in np.split(o, cuts):
        if grp.size < 5:
            continue
        mu = np.median(jf[grp] / i0[grp])
        res = jf[grp] - mu * i0[grp]
        mad = 1.4826 * np.median(np.abs(res - np.median(res)))
        if mad > 0:
            ok[grp] = np.abs(res - np.median(res)) <= cut * mad
    return ok


def window_counts(flags: Dict[str, Any], win: np.ndarray, nw: int) -> Dict[str, np.ndarray]:
    """Per-window counts per cut (cumulative as AMI A3 counts them) + per-flag counts."""
    m = win >= 0
    out = {'assigned': np.bincount(win[m], minlength=nw)}
    cum = np.ones(win.size, bool)
    for k in ('f1_complete', 'f2_point_valid', 'f4_gd', 'f5_i0', 'f6_seeded'):
        cum &= flags[k]
        out[f'cum_{k}'] = np.bincount(win[m], weights=cum[m].astype(float), minlength=nw).astype(int)
        out[k] = np.bincount(win[m], weights=flags[k][m].astype(float), minlength=nw).astype(int)
    for k in ('v1', 'v2'):
        out[k] = np.bincount(win[m], weights=flags[k][m].astype(float), minlength=nw).astype(int)
    return out
