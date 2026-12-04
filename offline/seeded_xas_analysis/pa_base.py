"""P4: shared helpers for the per-type analyses (per-window sums over accepted shots)."""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence

import numpy as np

from . import io as IO

BLD_FULL = {'hxx': 'HXX:DG1:BMMON', 'dg1': 'MFX:DG1:BMMON', 'dg2': 'MFX:DG2:BMMON',
            'gd': 'GDET:FEE1:241:ENRC'}
BLD_NAME = {'hxx': 'HxxDg1BmMon', 'dg1': 'MfxDg1BmMon', 'dg2': 'MfxDg2BmMon'}


def p1_module(name: str):
    IO.p1()
    import importlib
    return importlib.import_module('mfx.seeded_xas.' + name)


def f(x, default=float('nan')) -> float:
    try:
        v = float(x)
        return v
    except (TypeError, ValueError):
        return default


def finite(x) -> bool:
    return isinstance(x, (int, float, np.floating, np.integer)) and math.isfinite(float(x))


def sig(rd, key) -> Optional[np.ndarray]:
    """Lag-corrected per-shot array (shots_corr, falling back to shots)."""
    for src in (rd.shots_corr or {}, rd.shots or {}):
        a = src.get(key)
        if a is not None:
            return np.asarray(a, dtype=float)
    return None


def dwell_windows(rd, production_only: bool = False) -> List[dict]:
    """Window-table rows of kind dwell (production dwells if asked), in time order."""
    out = [w for w in (rd.window_table or []) if w.get('kind') == 'dwell']
    if production_only:
        out = [w for w in out if not w.get('sentinel')]
    return out


def shot_index(rd, win: int, version: str = 'v2') -> np.ndarray:
    st = rd.shot_table
    m = (np.asarray(st['win']) == win)
    if version:
        m &= np.asarray(st[version], dtype=bool)
    return np.where(m)[0]


def window_shots(rd, windows: Sequence[dict], version: str = 'v2') -> Dict[int, np.ndarray]:
    st = rd.shot_table
    winarr = np.asarray(st['win'])
    ok = np.asarray(st[version], dtype=bool) if version else np.ones(winarr.size, bool)
    out = {}
    for w in windows:
        out[int(w['win'])] = np.where((winarr == int(w['win'])) & ok)[0]
    return out


def ratio_of_sums(num: np.ndarray, den: np.ndarray, idx: np.ndarray):
    """(R, sigma_R, n) with R = sum(num)/sum(den), sigma^2 = sum((num - R den)^2)/(sum den)^2."""
    if idx.size == 0:
        return float('nan'), float('nan'), 0
    a, b = num[idx], den[idx]
    g = np.isfinite(a) & np.isfinite(b)
    a, b = a[g], b[g]
    sb = b.sum()
    if a.size == 0 or not sb > 0:
        return float('nan'), float('nan'), int(a.size)
    r = a.sum() / sb
    s = math.sqrt(float(np.sum((a - r * b) ** 2))) / sb
    return float(r), float(s), int(a.size)


def e_real_offset(rd):
    """(offset_eV, source) for the real axis: this shift's accepted DCCM offset (sd preferred,
    P2's rd.dccm_offset), else the sidecar placement value labelled 'sidecar_placement'."""
    d = rd.dccm_offset or {}
    v = d.get('value_eV')
    if finite(v):
        return float(v), str(d.get('source') or 'calib')
    v = f((rd.sidecar or {}).get('plan', {}).get('dccm_offset_eV'))
    if finite(v):
        return v, 'sidecar_placement'
    return float('nan'), 'none'


def mon_key(name: Optional[str], default: Optional[str] = 'dg2') -> Optional[str]:
    """'MFX:DG2:BMMON:SUM' / 'MfxDg2BmMon' / 'DG2' -> 'dg2'; unknown -> default."""
    s = str(name or '').upper()
    if 'HXX' in s:
        return 'hxx'
    if 'DG1' in s:
        return 'dg1'
    if 'DG2' in s:
        return 'dg2'
    return default


def chain_version(rd) -> str:
    """'v2' (jet-hit cut) for jet samples, 'v1' otherwise (foil, none, kapton: no water ring)."""
    sample = str((rd.sidecar or {}).get('sample') or '')
    try:
        calib = p1_module('calib')
        return 'v2' if calib.sample_is_jet(sample) else 'v1'
    except Exception:
        return 'v2' if sample in ('ferricyanide', 'solvent', 'water') else 'v1'


def point_energy(rd, w):
    """DCCM readback for one dwell window: the points-record dwell row's CA readback
    (dccm_rbv_eV), else P2's epicsArch window mean. The epicsArch mean can hold samples from
    before the move (1 Hz archiver, event carries the latest sample), which biases ascending
    scans low (seen on synthetic data: up to 0.3 eV at 2 eV steps); reported to P2."""
    r = (rd.rows_by_index or {}).get(int(w['row'])) or {}
    e = f(r.get('dccm_rbv_eV'))
    if finite(e):
        return e, 'points_row_rbv'
    return f(w.get('e_dccm_eV')), 'epicsArch_mean'
