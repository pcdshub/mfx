"""
run_common(exp, run, ...) -> RunData: the per-run part every ARP job runs, in the 04 0.2 order:
PA0 check; PA-SC steps 1-6 (read, clock offset, assignment, edge guard, label check); PA2;
PA-SC steps 7-8 (lags and pedestals applied, chain flags); PA1. P4's driver calls it, then the
per-type analyses named in ``RunData.analyses``.

Never raises for data problems: they become run tags and ``RunData.errors``; only a missing
smalldata file raises ``FileNotFoundError``.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from . import ANALYSIS_VERSION, FILTER_VERSION
from . import assign as A
from . import chain as C
from . import clock as K
from . import io as IO
from . import jf as JF
from . import lags as L
from . import points as P
from . import qa as Q

REQUIRED_SMD = ('hxx', 'dg1', 'dg2', 'gd', 'timestamp')
COMPLETE_MIN = 0.95
NO_WINDOW_BLOCK = 120          # PA2 groups without a points record: 1 s blocks at 120 Hz


@dataclass
class RunData:
    exp: str
    run: int
    kind: str = ''
    dispatch_key: str = ''
    analyses: List[str] = field(default_factory=list)
    shift_id: str = ''
    sidecar: Dict[str, Any] = field(default_factory=dict)
    rows: List[Dict[str, Any]] = field(default_factory=list)     # points record, 02 names
    rows_by_index: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    windows: Optional[P.Windows] = None
    window_table: List[Dict[str, Any]] = field(default_factory=list)   # PA1 point table
    shots: Dict[str, Any] = field(default_factory=dict)        # raw canonical per-shot arrays
    shots_corr: Dict[str, Any] = field(default_factory=dict)   # lag- and pedestal-corrected
    shot_table: Dict[str, np.ndarray] = field(default_factory=dict)    # assignment + flags
    t_host: Optional[np.ndarray] = None
    clock: Dict[str, Any] = field(default_factory=dict)
    label: Dict[str, Any] = field(default_factory=dict)
    lags: Dict[str, Any] = field(default_factory=dict)          # PA2 result
    flags: Dict[str, Any] = field(default_factory=dict)         # chain output
    counts: Dict[str, np.ndarray] = field(default_factory=dict)
    qa: Dict[str, Any] = field(default_factory=dict)            # retakes, events, elog
    calib: Optional[Dict[str, Any]] = None
    calib_path: Optional[str] = None
    calib_problems: List[str] = field(default_factory=list)
    calib_events: List[Dict[str, Any]] = field(default_factory=list)
    lag_alarms: List[Dict[str, Any]] = field(default_factory=list)
    thresholds: Dict[str, Any] = field(default_factory=dict)
    dccm_offset: Dict[str, Any] = field(default_factory=dict)  # {value_eV, source, entry_id, flag}
    jungfrau: Dict[str, Any] = field(default_factory=dict)
    subscans: List[Dict[str, Any]] = field(default_factory=list)
    subscan_log: List[Dict[str, Any]] = field(default_factory=list)
    pa0: Dict[str, Any] = field(default_factory=dict)
    tags: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    timing: Dict[str, float] = field(default_factory=dict)
    paths: Dict[str, str] = field(default_factory=dict)
    filter_version: str = FILTER_VERSION
    analysis_version: str = ANALYSIS_VERSION

    def tag(self, t):
        if t not in self.tags:
            self.tags.append(t)

    # convenience for P4
    def dwell_mask(self, version: str = 'v2') -> np.ndarray:
        """Shots accepted by chain ``version`` in production (dwell) windows."""
        return self.flags[version] & self.flags['f3_production']

    def summary(self) -> Dict[str, Any]:
        """JSON-able per-run result (written as results/shift_<id>/sd/run<NNNN>_common.json)."""
        return _jsonable(dict(
            exp=self.exp, run=self.run, kind=self.kind, dispatch_key=self.dispatch_key,
            analyses=self.analyses, shift_id=self.shift_id, tags=self.tags, errors=self.errors,
            warnings=self.warnings, clock=self.clock, label={k: v for k, v in self.label.items()
                                                             if k != 'mismatch'},
            lags=self.lags, dccm_offset=self.dccm_offset, jungfrau=self.jungfrau, pa0=self.pa0,
            thresholds=self.thresholds, calib_path=self.calib_path,
            calib_problems=self.calib_problems, calib_events=self.calib_events,
            lag_alarms=self.lag_alarms, subscans=self.subscans, retakes=self.qa.get('retakes'),
            events=self.qa.get('events'), elog=self.qa.get('elog'), timing=self.timing,
            paths=self.paths, filter_version=self.filter_version,
            analysis_version=self.analysis_version, chain_tags=self.flags.get('tags'),
            state_source=self.flags.get('state_source')))


def _jsonable(o):
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, np.ndarray):
        return _jsonable(o.tolist())
    if isinstance(o, (np.floating, float)):
        return None if not np.isfinite(o) else float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, Path):
        return str(o)
    return o


def _dccm_offset(rec, shift_id) -> Dict[str, Any]:
    """Accepted DCCM offset of this shift: ledger entry with source 'sd' preferred, else 'live'
    (flag 'dccm_offset_live'); else the ``dccm`` view; never another shift (D5)."""
    if not rec:
        return dict(value_eV=None, source=None, flag='no_dccm_offset')
    if rec.get('shift_id') != shift_id:
        return dict(value_eV=None, source=None, flag='calib_other_shift')
    led = [e for e in ((rec.get('ledger') or {}).get('dccm_offset') or [])
           if e.get('status') == 'accepted' and e.get('shift_id') == shift_id]
    for src in ('sd', 'live'):
        hit = [e for e in led if e.get('source') == src]
        if hit:
            e = hit[-1]
            v = e.get('offset_eV', e.get('value'))
            return dict(value_eV=float(v), source=src, entry_id=e.get('id'),
                        flag='' if src == 'sd' else 'dccm_offset_live')
    d = rec.get('dccm') or {}
    v = d.get('offset_eV', d.get('value'))
    if v is not None and d.get('status', 'accepted') == 'accepted':
        src = d.get('source', 'live')
        return dict(value_eV=float(v), source=src, entry_id=d.get('id'),
                    flag='' if src == 'sd' else 'dccm_offset_live')
    return dict(value_eV=None, source=None, flag='no_dccm_offset')


def _shift_default_lags(rec) -> Dict[str, int]:
    out = {}
    canon = {'HxxDg1BmMon': 'hxx', 'MfxDg1BmMon': 'dg1', 'MfxDg2BmMon': 'dg2', 'gasdet': 'gd'}
    for m in (rec or {}).get('monitors', []) or []:
        c = canon.get(m.get('bld_name'))
        if c is not None and m.get('lag_shots') is not None:
            try:
                out[c] = int(m['lag_shots'])
            except (TypeError, ValueError):
                pass
    return out


def _settle_drop(rows, w, win, th) -> np.ndarray:
    """v2 settle drop: the first ``drop_first_n[x]`` shots of a window after a write of type x
    (dccm move, SET1, SET3, K) since the previous window."""
    nw = len(w)
    n_drop = np.zeros(nw, int)
    dfn = th.get('drop_first_n', {})
    if nw == 0 or not any(dfn.values()):
        return np.zeros(win.size, bool)
    wrow = {int(r): j for j, r in enumerate(w.row)}
    pending = set()
    for r in rows:
        k = r['kind']
        req = 'set3' if str(r.get('seed_ctrl', '')).startswith('indep') else 'set1'
        if k == 'dccm_move':
            pending.add('dccm')
        elif k == 'k_request':
            pending.add('k')
        elif k in ('approach', 'set_center', 'request', 'sentinel_center'):
            pending.add(req)
        if k in ('subscan_step', 'sentinel_step'):
            pending.add(req)
        j = wrow.get(int(r['row']))
        if j is not None:
            n_drop[j] = max([int(dfn.get(x, 0)) for x in pending] + [0])
            pending = set()
    drop = np.zeros(win.size, bool)
    m = win >= 0
    if m.any():
        idx = np.nonzero(m)[0]
        # rank of each shot inside its window
        o = idx[np.lexsort((idx, win[idx]))]
        ws = win[o]
        first = np.r_[0, np.nonzero(np.diff(ws))[0] + 1]
        rank = np.arange(o.size) - np.repeat(first, np.diff(np.r_[first, o.size]))
        drop[o] = rank < n_drop[ws]
    return drop


def run_common(exp: str = IO.EXPERIMENT, run: int = 0, smd_path=None, results_root=None,
               points_csv=None, sidecar_json=None, legacy_points=None, calib_path=None,
               out_dir=None, write: bool = True, heavy: bool = False, i0: Optional[str] = None,
               jf_key: str = 'jf_line') -> RunData:
    """Run PA0 check, PA-SC 1-6, PA2, PA-SC 7-8 and PA1 for one run.

    exp, run       experiment and run number
    smd_path       smalldata h5 (default /sdf/data/lcls/ds/mfx/<exp>/hdf5/smalldata/<exp>_Run<NNNN>.h5)
    results_root   where points records and calibration JSONs are searched (default <exp>/results)
    points_csv, sidecar_json   override the search; legacy_points = an 11-16 points CSV
    calib_path     override the calibration JSON (default from the sidecar shift_id)
    out_dir        output folder (default results/shift_<shift_id>/sd; no shift: results/sd_noshift)
    write          write run<NNNN>_shots.h5, run<NNNN>_common.json, run<NNNN>_points_table.csv
    heavy          also load per-shot projections (xrt_proj, seer_proj, jf_modules)
    i0             normalization monitor override ('dg1'|'dg2'); default the record's i0_mon
    """
    rd = RunData(exp=exp, run=int(run))
    tm = time.perf_counter()

    def stage(name):
        nonlocal tm
        t = time.perf_counter()
        rd.timing[name] = round(t - tm, 3)
        tm = t

    root = Path(results_root) if results_root else IO.results_root(exp)
    # ---- PA-SC 1: points record
    try:
        if legacy_points:
            rd.rows, rd.sidecar = IO.read_legacy_points(legacy_points, run)
            rd.tag('legacy_points')
            rd.paths['points_csv'] = str(legacy_points)
        else:
            if points_csv is None:
                points_csv, sj, w = IO.find_points(run, root, exp)
                sidecar_json = sidecar_json or sj
                rd.warnings += w
            if points_csv is not None:
                rd.rows = IO.read_points_csv(points_csv)
                rd.sidecar = IO.read_sidecar(sidecar_json) if sidecar_json else {}
                rd.paths['points_csv'] = str(points_csv)
                if not rd.sidecar:
                    rd.tag('no_sidecar')
    except IO.SchemaError as e:
        rd.errors.append(str(e))
        rd.tag('points_refused')
        rd.rows, rd.sidecar = [], {}
    if str(rd.sidecar.get('run', '')).startswith('norec_'):
        rd.tag('norec')
        return rd
    if not rd.rows:
        rd.tag('no_points_record')
    rd.rows_by_index = {int(r['row']): r for r in rd.rows}
    rd.kind = str(rd.sidecar.get('kind') or '')
    rd.shift_id = str(rd.sidecar.get('shift_id') or '')
    if rd.rows and not legacy_points:
        rd.dispatch_key = P.dispatch_key(rd.sidecar)
        for t in P.check_kind(rd.sidecar):
            rd.tag(t)
        rd.analyses = [] if 'unknown_method' in rd.tags else (P.analyses_for(rd.dispatch_key) or [])
        if P.run_end_row(rd.rows) is None:
            rd.tag('partial')
        if rd.sidecar.get('status') in ('aborted', 'failed'):
            rd.tag(f"status_{rd.sidecar['status']}")
        for k in ('forced', 'k_manual'):
            if rd.sidecar.get(k):
                rd.tag(k)
        if rd.sidecar.get('k_override'):
            rd.tag('k_override')
        try:
            if str(int(float(rd.rows[0]['run']))) != str(int(run)):
                rd.errors.append(f"points record run {rd.rows[0]['run']} != {run}")
                rd.tag('run_mismatch')
        except (TypeError, ValueError):
            pass
        rd.subscan_log = IO.read_subscan_log(IO.find_subscan_log(points_csv, run))
    stage('read_points')

    # ---- smalldata (PA0 check)
    smd_path = Path(smd_path) if smd_path else Path(IO.SMD_PATH_FMT.format(exp=exp, run=int(run)))
    if not smd_path.exists():
        raise FileNotFoundError(f"smalldata file {smd_path} not found")
    s = IO.read_smd(smd_path, heavy=heavy)
    rd.shots = s
    rd.paths['smd'] = str(smd_path)
    n = s['n']
    missing = [k for k in REQUIRED_SMD if k not in s]
    jfk = jf_key if jf_key in s else ('jf_total' if 'jf_total' in s else None)
    if jfk is None:
        missing.append('jf_line')
    present = np.ones(n, bool)
    for k in [k for k in ('hxx', 'dg1', 'dg2', 'gd') if k in s] + ([jfk] if jfk else []):
        present &= np.isfinite(np.asarray(s[k], float))
    rd.pa0 = dict(n_events=n, missing=missing, complete_frac=round(float(present.mean()), 4) if n else 0.0,
                  seer_frac=round(float(np.isfinite(np.asarray(s['seer_sum'], float)).mean()), 4)
                  if 'seer_sum' in s else None,
                  n_ec162=int(np.nansum(s['ec162'])) if 'ec162' in s else None,
                  epics_aliases=sorted(s['epics']), gasdet_channels=s['meta'].get('gasdet_channels'),
                  keys={k[4:]: v for k, v in s['meta'].items() if k.startswith('key_')},
                  producer={k: v for k, v in s['meta'].items() if not k.startswith('key_')
                            and k != 'gasdet_channels'})
    if missing:
        rd.tag('smd_incomplete_fields')
    if n and rd.pa0['complete_frac'] < COMPLETE_MIN:
        rd.tag('complete_below_95pct')
    t_daq = s['t_daq']
    shot_s = float(np.median(np.diff(t_daq))) if n > 1 else 1 / 120
    stage('read_smd')

    # ---- calibration JSON of the run's shift
    if calib_path is None and rd.shift_id:
        calib_path = IO.find_calib(rd.shift_id, root, exp)
    rd.calib, rd.calib_problems = IO.load_calib(calib_path) if calib_path else (None, ['no calibration JSON'])
    rd.calib_path = str(calib_path) if calib_path else None
    if rd.calib is None:
        rd.tag('no_calib')
    elif rd.calib_problems:
        rd.tag('calib_invalid')
    if rd.calib and rd.shift_id and rd.calib.get('shift_id') != rd.shift_id:
        rd.errors.append(f"calibration JSON shift {rd.calib.get('shift_id')} != run shift {rd.shift_id}")
        rd.calib = None               # never another shift's constants (D5)
        rd.tag('calib_other_shift')
    rd.thresholds = C.thresholds(rd.calib)
    rd.dccm_offset = _dccm_offset(rd.calib, rd.shift_id)
    if rd.dccm_offset.get('flag'):
        rd.tag(rd.dccm_offset['flag'])
    t0 = float(rd.sidecar.get('t_start') or (t_daq[0] if n else 0))
    t1 = float(rd.sidecar.get('t_end') or (t_daq[-1] if n else 0))
    rd.calib_events = IO.calib_events_for_run(rd.calib, run, t0, t1)
    rd.lag_alarms = IO.lag_alarms(rd.calib, run)
    if rd.lag_alarms:
        rd.tag('lag_alarm_logged')
    darks = IO.dark_runs(rd.calib)
    rd.jungfrau = dict((rd.calib or {}).get('jungfrau') or {})
    pc = JF.pedestal_check(rd.calib, darks, run, 'jungfrau')
    rd.jungfrau['pedestal_check'] = pc
    rd.jungfrau['epix100_pedestal_check'] = JF.pedestal_check(rd.calib, darks, run, 'epix100')
    rd.jungfrau['roi_set_id'] = s['meta'].get('jungfrau_roi_set_id', rd.jungfrau.get('roi_set_id'))
    if not pc['ok']:
        rd.tag('jf_pedestal_fail')
    if str(rd.jungfrau.get('roi_set_id') or '').startswith('v0') or not rd.jungfrau.get('roi_set_id'):
        rd.tag('roi_before_v1')
    stage('calib')

    # ---- PA-SC 3: clock
    wr = P.writes(rd.rows) if rd.rows else []
    rd.clock = K.estimate(wr, t_daq, s['epics'])
    rd.clock['run'] = int(run)
    if rd.clock['delta_s'] is None:
        delta, sigma = 0.0, 1.0
        if rd.rows:
            rd.tag('clock_unknown')
    else:
        delta, sigma = rd.clock['delta_s'], rd.clock['sigma_s']
        if rd.clock['fault']:
            rd.tag('clock_fault')
    rd.t_host = t_daq - delta
    stage('clock')

    # ---- PA-SC 4-6: windows, assignment, edge guard, label check
    try:
        w = P.windows(rd.rows)
    except IO.SchemaError as e:
        rd.errors.append(str(e))
        rd.tag('overlapping_windows')
        w = P.windows([])
    rd.windows = w
    rows_t = np.array([r.get('t_move_start') if np.isfinite(r.get('t_move_start', np.nan))
                       else r.get('t_dwell_start', r.get('t_step_start', np.nan))
                       for r in rd.rows], float) if rd.rows else None
    rows_i = np.array([int(r['row']) for r in rd.rows], int) if rd.rows else None
    asg = A.assign(rd.t_host, w, rows_t, rows_i)
    win = asg['win']
    eg = A.edge_guard(rd.t_host, win, w, sigma if rd.clock['delta_s'] is not None else None, shot_s)
    if eg['clock_wide'] and rd.rows:
        rd.tag('clock_wide')
    rd.label = A.label_check(rd.t_host, win, w, rd.rows_by_index, s['epics'], rd.clock.get('p_hat_s') or 0.0)
    if rd.label['review']:
        rd.tag('label_review')
    label_ok_shot = np.ones(n, bool)
    if len(w):
        label_ok_shot[win >= 0] = ~rd.label['mismatch'][win[win >= 0]]
    stage('assign')

    # ---- PA2
    grp = win if len(w) else (np.arange(n) // NO_WINDOW_BLOCK)
    drops = (np.asarray(s['ec162']) > 0) if 'ec162' in s else None
    names = {k: v for k, v in IO.BLD_FULL.items()}
    try:
        rd.lags = L.pa2(s, grp, drops, names, jf_key=jfk or 'jf_line',
                        shift_default=_shift_default_lags(rd.calib))
    except Exception as e:
        rd.errors.append(f"PA2 failed: {e!r}")
        rd.lags = dict(monitors=[], pairs=[], jf_off=False, tags=['pa2_failed'])
    for t in rd.lags.get('tags', []):
        rd.tag(t)
    for al in rd.lag_alarms:          # does the offline lag confirm a logged alarm?
        mon = str(al.get('monitor', ''))
        for d in rd.lags.get('monitors', []):
            if mon and (mon in d['bld_name'] or mon in d['pv'] or mon.lower() == d['monitor']):
                al['offline_best_lag'] = d['best_lag']
                al['confirmed'] = str(d['best_lag']) == str(al.get('lag'))
    stage('pa2')

    # ---- PA-SC 7: lags and pedestals
    sc = L.apply({k: v for k, v in s.items() if isinstance(v, np.ndarray) and v.shape[:1] == (n,)},
                 rd.lags)
    for d in rd.lags.get('monitors', []):
        m = d['monitor']
        if m in ('hxx', 'dg1', 'dg2') and d.get('pedestal') is not None and d['bykik_drops'] >= 10:
            sc[m] = sc[m] - d['pedestal']
            d['pedestal_subtracted'] = True
    rd.shots_corr = sc

    # ---- PA-SC 8: chain
    ctx_rows = rd.rows_by_index
    row_of = asg['row']

    def per_shot(col, default=np.nan, as_obj=False):
        vals = {i: r.get(col, default) for i, r in ctx_rows.items()}
        if as_obj:
            return np.array([vals.get(int(i), default) for i in row_of], object)
        lut = np.full(max(ctx_rows) + 2 if ctx_rows else 1, np.nan)
        for i, v in vals.items():
            try:
                lut[i] = float(v)
            except (TypeError, ValueError):
                pass
        return np.where(row_of >= 0, lut[np.clip(row_of, 0, None)], np.nan)

    ep = s['epics']
    i0_name = i0
    if i0_name is None:
        im = next((r.get('i0_mon') for r in rd.rows if r.get('i0_mon')), 'MFX:DG2:BMMON')
        i0_name = 'dg1' if 'DG1' in str(im).upper() and 'HXX' not in str(im).upper() else 'dg2'
    # E_dccm per window: epicsArch mean in window, fallback the row readback (04 0.4)
    nw = len(w)
    e_row = np.array([float(rd.rows_by_index[int(r)].get('dccm_rbv_eV', np.nan)) for r in w.row]) if nw else np.zeros(0)
    e_ep = A.window_epics_mean(rd.t_host, win, w, ep['dccm_rbv'], 1000.0) if 'dccm_rbv' in ep else np.full(nw, np.nan)
    e_dccm = np.where(np.isfinite(e_ep), e_ep, e_row)
    e_src = np.where(np.isfinite(e_ep), 'epicsArch', 'points')
    e_flag = np.isfinite(e_ep) & np.isfinite(e_row) & (np.abs(e_ep - e_row) > 0.05)
    off = rd.dccm_offset.get('value_eV')
    e_real = e_dccm + off if off is not None else np.full(nw, np.nan)
    e_real_shot = np.where(win >= 0, e_real[np.clip(win, 0, None)] if nw else np.nan, np.nan)
    tcut, why = C.t_cut_model(rd.calib)
    ctx = dict(win=win, in_window=asg['in_window'], edge_ok=eg['edge_ok'], label_ok_shot=label_ok_shot,
               production=np.where(win >= 0, w.production[np.clip(win, 0, None)] if nw else False, False),
               e_real=e_real_shot, beam_mode=per_shot('beam_mode', '', as_obj=True) if rd.rows else None,
               dccm_sp_eV=(ep['dccm_sp'] * 1000.0 if 'dccm_sp' in ep else (per_shot('dccm_sp_eV') if rd.rows else None)),
               dccm_rbv_eV=(ep['dccm_rbv'] * 1000.0 if 'dccm_rbv' in ep else (per_shot('dccm_rbv_eV') if rd.rows else None)),
               k_done=(ep['k_done'] if 'k_done' in ep else (per_shot('k_done') if rd.rows else None)),
               dccm_state=None, t_cut=tcut, i0_key=i0_name, s_raw=s,
               settle_drop=_settle_drop(rd.rows, w, win, rd.thresholds))
    if ctx['k_done'] is not None:
        kd = np.asarray(ctx['k_done'], float)
        ctx['k_done'] = np.where(np.isfinite(kd), kd, 1.0)      # not recorded -> pass
    rd.flags = C.compute(sc, ctx, rd.thresholds)
    for t in rd.flags['tags']:
        if not (t == 'no_d1_levels' and rd.kind in ('', 'legacy_1116')):
            rd.tag(t)
    rd.counts = C.window_counts(rd.flags, win, nw)
    edge_drop = np.bincount(win[(win >= 0) & ~eg['edge_ok']], minlength=nw) if nw else np.zeros(0, int)
    rd.counts['edge_dropped'] = edge_drop
    rd.shot_table = dict(
        t_daq=t_daq, t_host=rd.t_host, row=row_of, win=win, in_window=asg['in_window'],
        edge_ok=eg['edge_ok'], label_ok=label_ok_shot,
        point=np.where(win >= 0, w.point[np.clip(win, 0, None)] if nw else -1, -1),
        subscan_index=np.where(win >= 0, w.sub[np.clip(win, 0, None)] if nw else -1, -1),
        subscan_try=np.where(win >= 0, w.attempt[np.clip(win, 0, None)] if nw else 0, 0),
        sentinel=np.where(win >= 0, w.sentinel[np.clip(win, 0, None)] if nw else False, False),
        e_real_eV=e_real_shot, settle_drop=ctx['settle_drop'],
        **{k: rd.flags[k] for k in C.FLAG_NAMES + ('v1', 'v2', 'jet_hit', 'jf_inlier',
                                                   'xrt_present', 'seer_present')})
    stage('chain')

    # ---- subscan offsets, both conventions (04 0.7, OPEN 1b)
    by_pt = {}
    for j in range(nw):
        by_pt.setdefault((int(w.point[j]), str(w.kind[j])), []).append(j)
    for r in rd.rows:
        if r['kind'] not in ('set_center', 'sentinel_center'):
            continue
        p = int(r['point']) if np.isfinite(r.get('point', np.nan)) else -1
        js = by_pt.get((p, 'dwell' if r['kind'] == 'set_center' else 'sentinel_step'), [])
        ed = float(np.nanmean(e_dccm[js])) if js else float(r.get('dccm_rbv_eV', np.nan))
        cen = float(r.get('subscan_center_eV', np.nan))
        o_sp = float(r.get('subscan_offset_eV', np.nan))
        o_rbv = cen - ed
        rd.subscans.append(dict(row=int(r['row']), kind=r['kind'], point=p, center_eV=cen,
                                offset_sp_eV=o_sp, offset_rbv_eV=o_rbv,
                                offset_real_eV=(cen - (ed + off)) if off is not None else None,
                                sp_rbv_mismatch=bool(np.isfinite(o_rbv) and np.isfinite(o_sp)
                                                     and abs(o_rbv - o_sp) > 0.05),
                                ok=r.get('subscan_ok'), flag=r.get('subscan_flag', '')))

    # ---- PA1
    pk_names = [k for k in rd.counts]
    extra = dict(e_dccm_eV=e_dccm, e_dccm_src=e_src, e_dccm_flag=e_flag, e_real_eV=e_real,
                 label_mismatch=rd.label['mismatch'] if nw else np.zeros(0, bool),
                 bypass_gd=rd.flags['bypass_gd'][:nw] if rd.flags['bypass_gd'].size >= nw
                 else np.zeros(nw, bool))
    jet_frac = np.zeros(nw)
    if nw:
        m = win >= 0
        a = np.bincount(win[m], minlength=nw)
        jh = np.bincount(win[m], weights=(~rd.flags['jet_hit'][m]).astype(float), minlength=nw)
        jet_frac = np.where(a > 0, jh / np.maximum(a, 1), np.nan)
    extra['jet_miss_frac'] = jet_frac
    rd.window_table = Q.point_table(w, rd.rows_by_index, {k: rd.counts[k] for k in pk_names}, extra)
    rd.qa['retakes'] = Q.retakes(rd.window_table)
    rd.qa['events'] = Q.event_log(rd.rows, rd.calib_events, (rd.calib or {}).get('settings_log', []),
                                  t_daq, ep, delta, t0, t1)
    rd.qa['elog'] = Q.elog_table(run, rd.window_table, rd.tags, rd.clock, rd.lags)
    # attenuation on mono beam (D70, ASSUMED tag)
    att = [r.get('att_trans') for r in rd.rows if r['kind'] in ('dwell', 'subscan_step')]
    att = np.array([a for a in att if isinstance(a, float) and np.isfinite(a)])
    if att.size and (att < 0.999).any() and rd.kind not in ('e1_pink_foil', 'rowland_align'):
        rd.tag('attenuated_mono')
    stage('pa1')

    if write:
        try:
            _write(rd, out_dir, root)
        except Exception as e:
            rd.errors.append(f"write failed: {e!r}")
            rd.warnings.append(traceback.format_exc(limit=3))
        stage('write')
    rd.timing['total'] = round(sum(rd.timing.values()), 3)
    return rd


def _write(rd: RunData, out_dir, root: Path):
    import h5py
    if out_dir is None:
        out_dir = root / (f'shift_{rd.shift_id}' if rd.shift_id else 'sd_noshift') / 'sd'
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"run{rd.run:04d}"
    hp = out / f"{stem}_shots.h5"
    tmp = hp.with_name(hp.name + '.tmp')
    with h5py.File(tmp, 'w') as h:
        g = h.create_group('shots')
        for k, v in rd.shot_table.items():
            g.create_dataset(k, data=np.asarray(v), compression='lzf')
        g2 = h.create_group('signals')
        for k, v in rd.shots_corr.items():
            if isinstance(v, np.ndarray) and v.ndim == 1 and k not in ('timestamp',):
                g2.create_dataset(k, data=v, compression='lzf')
        gw = h.create_group('windows')
        for k, v in rd.windows.as_dict().items():
            gw.create_dataset(k, data=v.astype('S') if v.dtype == object else v)
        for k, v in rd.counts.items():
            gw.create_dataset(f'n_{k}', data=v)
        h.attrs['kind'] = rd.kind
        h.attrs['dispatch_key'] = rd.dispatch_key
        h.attrs['tags'] = json.dumps(rd.tags)
        h.attrs['clock'] = json.dumps(_jsonable(rd.clock))
        h.attrs['filter_version'] = rd.filter_version
        h.attrs['analysis_version'] = rd.analysis_version
        h.attrs['smd'] = rd.paths.get('smd', '')
    os.replace(tmp, hp)
    rd.paths['shots_h5'] = str(hp)
    tp = out / f"{stem}_points_table.csv"
    Q.write_csv(tp, rd.window_table)
    rd.paths['point_table'] = str(tp)
    jp = out / f"{stem}_common.json"
    rd.paths['common_json'] = str(jp)
    jp.write_text(json.dumps(rd.summary(), indent=1))
