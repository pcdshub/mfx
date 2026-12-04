"""
points-1.0 table: measurement windows, write list for the clock estimator, dispatch key.

Windows (PA-SC step 4): ``subscan_step`` and ``sentinel_step`` rows give [t_step_start, t_step_end),
``dwell`` rows give [t_dwell_start, t_dwell_end). Overlapping windows refuse the record.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np

from .io import SchemaError, kind_by_method

WINDOW_KINDS = ('subscan_step', 'sentinel_step', 'dwell')
STOP_KINDS = ('daq_lost', 'dccm_not_in', 'dccm_timeout', 'aborted')
# 04 1.1a working names for the points columns that differ (inside the library only)
WORKING_NAMES = {'t_move_start': 't_cmd', 'e_real_eV': 'e_target_real_eV', 'gd_mean_mJ': 'gd_mean',
                 'tput_ratio': 'ratio', 'tput_n': 'n_tput', 'gd_n': 'n_gd',
                 'subscan_index': 'sub', 'subscan_try': 'attempt'}

# PA-SC dispatch table keys (04 PA-SC); 'legacy_1116' is the 11-16 adapter
DISPATCH = {
    'e1_pink_foil': ['PA-E1'], 'rowland_align': ['PA-RW'], 's7_k_offset': ['PA-S7'],
    's4_dccm_foil:start': ['PA-S4'], 's4_dccm_foil:end': ['PA-S4e'],
    'd1_sase': ['PA-D1S', 'PA-TT'], 'd1_seeded': ['PA-D1', 'PA-TT'],
    's1_crosshairs': ['PA-TR'], 's2_dccm_walk': ['PA-TR'], 'seer_check': ['PA-S10'],
    's6_spec_maps': ['PA-S5/S6'], 's8_lag_test': ['PA-S8'], 'd3_subscan_map': ['PA-D3', 'PA-TT'],
    'acceptance:seeded': ['PA-D4', 'PA-TT', 'PA-X2', 'PA-X2S', 'PA-TX'],
    'acceptance:sase': ['PA-D4S', 'PA-TT', 'PA-X2', 'PA-X2S', 'PA-TX'],
    'xanes': ['PA-X1', 'PA-TT', 'PA-X2', 'PA-X2S', 'PA-TX', 'PA-X4', 'PA-X5', 'PA-X9'],
    'sase_xanes': ['PA-X1', 'PA-TT', 'PA-X2', 'PA-X2S', 'PA-TX', 'PA-X4', 'PA-X5', 'PA-X9'],
    'solvent_blank': ['PA-X8', 'PA-TX'], 'dccm_test': [], 'lens_ab': ['PA-LAB'],
}


@dataclass
class Windows:
    """Measurement windows, one per window row, sorted by start (host time)."""
    row: np.ndarray            # points-record row index
    kind: np.ndarray           # object array of row kinds
    t0: np.ndarray
    t1: np.ndarray
    point: np.ndarray
    sub: np.ndarray            # subscan_index (0 dwell, 1-5 steps)
    attempt: np.ndarray        # subscan_try
    sentinel: np.ndarray       # bool
    production: np.ndarray     # bool: dwell rows (flag 3)

    def __len__(self):
        return int(self.row.size)

    def as_dict(self) -> Dict[str, np.ndarray]:
        return {k: getattr(self, k) for k in ('row', 'kind', 't0', 't1', 'point', 'sub',
                                              'attempt', 'sentinel', 'production')}


def _f(r, c, default=np.nan):
    v = r.get(c, default)
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def windows(rows: List[Dict[str, Any]], check_overlap: bool = True) -> Windows:
    rec = []
    for r in rows:
        k = r['kind']
        if k not in WINDOW_KINDS:
            continue
        if k == 'dwell':
            t0, t1 = _f(r, 't_dwell_start'), _f(r, 't_dwell_end')
        else:
            t0, t1 = _f(r, 't_step_start'), _f(r, 't_step_end')
        if not (np.isfinite(t0) and np.isfinite(t1)) or t1 <= t0:
            continue
        rec.append((int(_f(r, 'row')), k, t0, t1, int(np.nan_to_num(_f(r, 'point'), nan=-1)),
                    int(np.nan_to_num(_f(r, 'subscan_index'), nan=-1)),
                    int(np.nan_to_num(_f(r, 'subscan_try'), nan=0)), k == 'sentinel_step',
                    k == 'dwell'))
    rec.sort(key=lambda x: x[2])
    cols = list(zip(*rec)) if rec else [[]] * 9
    w = Windows(row=np.array(cols[0], int), kind=np.array(cols[1], object),
                t0=np.array(cols[2], float), t1=np.array(cols[3], float),
                point=np.array(cols[4], int), sub=np.array(cols[5], int),
                attempt=np.array(cols[6], int), sentinel=np.array(cols[7], bool),
                production=np.array(cols[8], bool))
    if check_overlap and len(w) > 1:
        bad = np.nonzero(w.t0[1:] < w.t1[:-1] - 1e-6)[0]
        if bad.size:
            i = int(bad[0])
            raise SchemaError(f"overlapping windows: rows {w.row[i]} [{w.t0[i]:.3f},{w.t1[i]:.3f}) "
                              f"and {w.row[i + 1]} [{w.t0[i + 1]:.3f},{w.t1[i + 1]:.3f}) "
                              f"({bad.size} overlaps)")
    return w


# alias, column, unit scale (EPICS value * scale = eV), rows
WRITE_SPECS = (
    ('dccm_sp', 'dccm_sp_eV', 1000.0, ('dccm_move',)),
    ('k_set', 'set2_eV', 1.0, ('k_request',)),
    ('REQ', 'request_eV', 1.0, ('approach', 'subscan_step', 'request', 'sentinel_step')),
)


def writes(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Writes of epicsArch-recorded values: {row, alias, value_eV, scale, t_cmd, t_settled, kind}.
    The stepped request is SET1 (``vern_set``) under coupled and SET3 (``seed_set``) under
    independent seed control. Null writes (value equal to the channel's previous write) are
    dropped. ``set_center`` / ``sentinel_center`` rows are left out: the row holds two writes
    (1 eV below, then the centre) with only the first time recorded (deviation, see report)."""
    out = []
    last: Dict[str, float] = {}
    for r in rows:
        for alias, col, scale, kinds in WRITE_SPECS:
            if r['kind'] not in kinds:
                continue
            v = _f(r, col)
            t = _f(r, 't_move_start')
            if alias == 'REQ':
                alias = 'seed_set' if str(r.get('seed_ctrl', '')).startswith('indep') else 'vern_set'
            if not (np.isfinite(v) and np.isfinite(t)):
                continue
            prev = last.get(alias)
            last[alias] = v
            if prev is not None and abs(prev - v) < 1e-3:
                continue
            out.append(dict(row=int(_f(r, 'row')), alias=alias, value_eV=v, scale=scale,
                            t_cmd=t, t_settled=_f(r, 't_settled'), kind=r['kind']))
    return out


def run_end_row(rows) -> Optional[Dict[str, Any]]:
    for r in rows:
        if r['kind'] == 'run_end':
            return r
    return None


def stop_rows(rows) -> List[Dict[str, Any]]:
    return [r for r in rows if r['kind'] in STOP_KINDS]


def dispatch_key(side: Dict[str, Any]) -> str:
    """``kind`` plus ``when`` (s4_dccm_foil) / ``mode`` (acceptance): e.g. 'acceptance:sase',
    's4_dccm_foil:end'. acceptance also carries when: 'acceptance:seeded:end'."""
    k = str(side.get('kind') or '')
    if k == 's4_dccm_foil':
        return f"{k}:{side.get('when') or 'start'}"
    if k == 'acceptance':
        key = f"{k}:{side.get('mode') or 'seeded'}"
        if side.get('when'):
            key += f":{side.get('when')}"
        return key
    return k


def analyses_for(key: str) -> Optional[List[str]]:
    """Per-type analyses for a dispatch key; None = unknown (PA1 only, tag unknown_method)."""
    if key in DISPATCH:
        return DISPATCH[key]
    base = ':'.join(key.split(':')[:2])
    return DISPATCH.get(base)


def check_kind(side: Dict[str, Any]) -> List[str]:
    """Tags: 'unknown_method' (kind not in P1's KIND_BY_METHOD / dispatch table),
    'kind_scan_id_mismatch' (scan_id with '<shift_id>_' and '_<nnn>' removed differs)."""
    tags = []
    k = side.get('kind')
    try:
        kinds = set(kind_by_method().values())
    except ImportError:
        kinds = set()
        tags.append('no_kind_table')
    if k not in kinds or analyses_for(dispatch_key(side)) is None:
        tags.append('unknown_method')
    sid, shift = str(side.get('scan_id') or ''), str(side.get('shift_id') or '')
    if sid:
        core = sid[len(shift) + 1:] if shift and sid.startswith(shift + '_') else sid
        core = re.sub(r'_\d{3,}$', '', core)
        if core != k:
            tags.append('kind_scan_id_mismatch')
    return tags


def rows_table(rows: List[Dict[str, Any]]) -> Dict[str, np.ndarray]:
    """Column -> array (float or object) for every column, 02 names."""
    if not rows:
        return {}
    out = {}
    for c in rows[0]:
        vals = [r.get(c) for r in rows]
        if all(isinstance(v, float) for v in vals):
            out[c] = np.array(vals, float)
        else:
            out[c] = np.array(vals, object)
    return out
