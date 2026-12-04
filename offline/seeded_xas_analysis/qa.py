"""
PA1: per-window point table, event log, retake list, short eLog table.
"""
from __future__ import annotations

import csv
from typing import Any, Dict, List

import numpy as np

from .io import iso_to_unix

RETAKE_MIN_ACCEPTED = 100
RETAKE_MIN_FRAC = 0.5
CRYS_FLAG_EV = 0.1
EDCCM_FLAG_EV = 0.05
ROW_EVENT_KINDS = ('note', 'event', 'hold', 'att', 'lens', 'filter', 'xrt', 'daq_lost',
                   'dccm_not_in', 'dccm_timeout', 'aborted', 'run_start', 'run_end', 'k_request')
STATE_ALIASES = ('att_mfx', 'att_at2l0', 'dccm_state', 'tfs_lens', 'tfs_z', 'xrt_filter',
                 'ip_target', 'kapton_flag', 'seer_z', 'seer_y', 'k_set')


def point_table(w, rows_by_index, counts, extra: Dict[str, np.ndarray]) -> List[Dict[str, Any]]:
    """One dict per window. ``counts`` from chain.window_counts (+ 'edge_dropped');
    ``extra``: per-window arrays e_dccm_eV, e_dccm_src, e_real_eV, label_mismatch, ..."""
    out = []
    for j in range(len(w)):
        r = rows_by_index.get(int(w.row[j]), {})
        d = dict(win=j, row=int(w.row[j]), kind=str(w.kind[j]), point=int(w.point[j]),
                 subscan_index=int(w.sub[j]), subscan_try=int(w.attempt[j]),
                 sentinel=bool(w.sentinel[j]), t_start=round(float(w.t0[j]), 6),
                 t_end=round(float(w.t1[j]), 6), beam_mode=r.get('beam_mode', ''),
                 e_target_real_eV=r.get('e_real_eV', np.nan), dccm_sp_eV=r.get('dccm_sp_eV', np.nan),
                 request_eV=r.get('request_eV', np.nan))
        for k, v in counts.items():
            d[f'n_{k}'] = int(v[j])
        for k, v in extra.items():
            x = v[j]
            d[k] = x.item() if hasattr(x, 'item') else x
        c1, c2 = r.get('dccm_rbv_eV', np.nan), r.get('dccm2_rbv_eV', np.nan)
        try:
            d['crys_diff_eV'] = float(c1) - float(c2)
        except (TypeError, ValueError):
            d['crys_diff_eV'] = np.nan
        d['crys_flag'] = bool(np.isfinite(d['crys_diff_eV']) and abs(d['crys_diff_eV']) > CRYS_FLAG_EV)
        out.append(d)
    return out


def retakes(table: List[Dict[str, Any]], key: str = 'n_v2') -> List[Dict[str, Any]]:
    """Dwell windows with < 100 accepted shots or < 50% of the assigned shots."""
    out = []
    for d in table:
        if d['kind'] != 'dwell':
            continue
        n, a = d.get(key, 0), d.get('n_assigned', 0)
        if n < RETAKE_MIN_ACCEPTED or (a > 0 and n < RETAKE_MIN_FRAC * a):
            out.append(dict(point=d['point'], row=d['row'], e_target_real_eV=d['e_target_real_eV'],
                            accepted=n, assigned=a))
    return out


def event_log(rows: List[Dict[str, Any]], calib_events: List[Dict[str, Any]],
              settings_log: List[Dict[str, Any]], t_daq: np.ndarray, epics: Dict[str, np.ndarray],
              delta_s: float, t0: float, t1: float) -> List[Dict[str, Any]]:
    """Merged, time-ordered event list (host time): points-record rows, calibration-JSON events
    and settings_log in [t0, t1], epicsArch state changes."""
    ev = []
    for r in rows:
        if r['kind'] in ROW_EVENT_KINDS:
            t = r.get('t_move_start')
            if not (isinstance(t, float) and np.isfinite(t)):
                t = r.get('t_dwell_start', np.nan)
            ev.append(dict(t=float(t) if np.isfinite(t) else None, source='points', type=r['kind'],
                           row=int(r['row']), detail=str(r.get('note', ''))))
    for e in calib_events:
        ev.append(dict(t=iso_to_unix(e.get('t_utc', '')), source='calib.events', type=e.get('type'),
                       detail=e.get('detail')))
    for s in settings_log or []:
        t = iso_to_unix(s.get('t_utc', ''))
        if t is not None and t0 is not None and t0 - 1 <= t <= (t1 or t0) + 1:
            ev.append(dict(t=t, source='calib.settings_log', type=f"setting:{s.get('setting')}",
                           detail={k: s.get(k) for k in ('old', 'new', 'reason', 'forced')}))
    d = float(delta_s or 0.0)
    for a in STATE_ALIASES:
        v = epics.get(a)
        if v is None or v.size < 2:
            continue
        ch = np.nonzero(np.diff(v) != 0)[0]
        ch = ch[np.isfinite(v[ch]) & np.isfinite(v[ch + 1])]
        for i in ch[:200]:
            ev.append(dict(t=float(t_daq[i + 1] - d), source='epicsArch', type=f'change:{a}',
                           detail={'old': float(v[i]), 'new': float(v[i + 1])}))
    ev.sort(key=lambda x: (x['t'] is None, x['t'] or 0))
    return ev


def write_csv(path, table: List[Dict[str, Any]]):
    if not table:
        open(path, 'w').close()
        return
    cols = list(table[0].keys())
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for d in table:
            w.writerow({k: ('' if isinstance(v, float) and not np.isfinite(v) else v)
                        for k, v in d.items()})


def elog_table(run: int, table, tags, clock, lag_res, key: str = 'n_v2') -> str:
    """Short plain-text summary for the eLog (full monitor names)."""
    dw = [d for d in table if d['kind'] == 'dwell']
    ss = [d for d in table if d['kind'] != 'dwell']
    lines = [f"run {run}: {len(dw)} dwell windows, {len(ss)} subscan/sentinel windows; tags: "
             f"{', '.join(tags) if tags else 'none'}"]
    if clock.get('delta_s') is not None:
        lines.append(f"clock: Delta {clock['delta_s']:+.3f} s, sigma {clock['sigma_s']:.3f} s, "
                     f"P_hat {clock['p_hat_s']:.3f} s, n {clock['n_writes']}")
    else:
        lines.append("clock: no usable writes (Delta assumed 0)")
    if dw:
        acc = [d.get(key, 0) for d in dw]
        lines.append(f"dwell accepted ({key[2:]}): median {int(np.median(acc))}, min {min(acc)}")
    for m in lag_res.get('monitors', []):
        lines.append(f"  {m['bld_name']} ({m['pv']}): r0 {m['r0']}, best lag {m['best_lag']}, "
                     f"applied {m['lag_shots']} ({m['lag_source']}), BYKIK drops {m['bykik_drops']}")
    return "\n".join(lines)
