"""
Scan engine and points record (02 section 7; D10, D29, D34).

``ScanEngine(devices, shift_dir, shift_id).run_scan(plan)`` runs every
DAQ-recorded step: one free-running DAQ run per scan (no step transitions, no
pauses), K placement before point 0 (K steps only between K windows), DCCM
moves through ``dccm.energy.move(E_sp/1000, wait=True, timeout=30)``, approach
from below, per-point request handling (full subscan, SASE follow, map mode
with sentinel subscans, level 3 map, independent seed control, or none), the
dwell, and the host-timestamped ``points-1.0`` record (CSV flushed per row +
sidecar JSON). Ctrl+C stops issuing moves, writes an ``aborted`` row, ends the
DAQ run, writes ``run_end`` and returns the partial result; nothing is undone.

Grid helpers: ``XANES_SEGMENTS``, ``xanes_grid()`` (51 points, D29),
``place_k(...)`` (K request and window centre, 7.2), ``check_k_window(...)``.
``KIND_BY_METHOD`` maps each x.<method> to the sidecar ``kind`` (P2, P4 import it).
"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import socket
import statistics
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import SEEDED_XAS_VERSION
from .subscan import (SUBSCAN_DEFAULT_ESTIMATOR, Subscan, SubscanLog, SubscanResult,
                      SubscanSettings)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# constants (02 4.2, 4.4, 4.5)

POINTS_SCHEMA = 'points-1.0'
XANES_SEGMENTS = ((7085, 7100, 5), (7105, 7109, 1), (7110, 7117, 0.5), (7118, 7140, 1),
                  (7145, 7160, 5))
XANES_N_POINTS = 51
DWELL_S = 3.0
XANES_K_CENTER_EV = 7122.0
K_WINDOW_HALF_EV = 40.0
K_APPROACH_EV = 5.0
DCCM_APPROACH_EV = 2.0
DCCM_MIN_MOVE_EV = 0.05            # smaller DCCM moves are skipped (review M1)
SENTINEL_EV = (7100.0, 7117.0, 7140.0)
SENTINEL_MISS_EV = 0.2
PLAN_S_PER_POINT = {'full': 13.0, 'map': 6.0, 'ami': 18.0, 'sase': 6.0}
SENTINEL_S = 9.0
K_PLACE_S = 15.0
DCCM_MOVE_S_MODEL = (1.0, 0.4)       # 1.0 s + 0.4 s/eV (sim model, 6.2)
DAQ_STATE_TIMEOUT_S = 30.0
DAQ_BEGIN_TIMEOUT_S = 180.0        # configure / begin (Jungfrau 16M configure, review M3)
DAQ_PROGRESS_S = 10.0
FLAG_WARN_FRAC = 0.05

# x.<method> -> sidecar kind (02 7, D49). lens_ab by the same rule (not in 02's list).
KIND_BY_METHOD = {
    'e1_pink_foil': 'e1_pink_foil',
    'rowland_align': 'rowland_align',
    's7_k_offset': 's7_k_offset',
    's4_dccm_foil': 's4_dccm_foil',
    'd1_sase': 'd1_sase',
    's1_crosshairs': 's1_crosshairs',
    's2_dccm_walk': 's2_dccm_walk',
    's6_spec_maps': 's6_spec_maps',
    's8_lag_test': 's8_lag_test',
    'seer_check': 'seer_check',
    's10_seer_align': 'seer_check',
    'd1_seeded': 'd1_seeded',
    'd3_subscan_map': 'd3_subscan_map',
    'acceptance': 'acceptance',
    'sase_xanes': 'sase_xanes',
    'xanes': 'xanes',
    'solvent_blank': 'solvent_blank',
    'dccm_test': 'dccm_test',
    'lens_ab': 'lens_ab',
}
KINDS = tuple(sorted(set(KIND_BY_METHOD.values())))

ROW_KINDS = ('run_start', 'run_end', 'k_request', 'dccm_move', 'approach', 'subscan_step',
             'set_center', 'request', 'dwell', 'filter', 'sentinel_step', 'sentinel_center',
             'xrt', 'lens', 'att', 'hold', 'note', 'event', 'daq_lost', 'dccm_not_in',
             'dccm_timeout', 'aborted')

POINTS_COLUMNS = (
    'schema_version', 'run', 'scan_id', 'shift_id', 'row', 'kind', 'point', 'e_real_eV',
    'dccm_sp_eV', 'dccm_rbv_eV', 'dccm2_rbv_eV', 'set1_eV', 'set2_eV', 'set3_eV', 'k_done',
    'k_window', 'subscan_index', 'subscan_try', 'request_eV', 't_move_start', 't_settled',
    't_step_start', 't_step_end', 't_dwell_start', 't_dwell_end', 'tput_mean', 'tput_n',
    'gd_mean_mJ', 'gd_n', 'tput_ratio', 'subscan_center_eV', 'subscan_offset_eV',
    'subscan_delta', 'subscan_k', 'subscan_ok', 'subscan_flag', 'ami_center_eV', 'ami_seq',
    'ami_age_s', 'xrt_foil', 'xrt_total', 'zyla_max_adu', 'beam_mode', 'seed_ctrl',
    'subscan_mode', 'map_mode', 'estimator', 'tput_mon', 'i0_mon', 'sample', 'lens_set',
    'tfs_z_mm', 'att_trans', 'att_at2l0', 'forced', 'note')

SIDECAR_KEYS = ('schema_version', 'experiment', 'run', 'scan_id', 'shift_id', 'kind', 'when',
                'mode', 'sample', 'grid', 'plan', 'host', 'clock', 'code', 'hutch_profile',
                'constants_used', 'settings', 'forced', 'k_manual', 'k_override',
                'normalization_option', 'status', 't_start', 't_end')

STATUSES = ('running', 'complete', 'aborted', 'failed')
_TIME_COLS = tuple(c for c in POINTS_COLUMNS if c.startswith('t_'))
_INT_COLS = ('row', 'point', 'k_done', 'k_window', 'subscan_index', 'subscan_try', 'tput_n',
             'gd_n', 'subscan_k', 'subscan_ok', 'ami_seq', 'subscan_mode', 'map_mode', 'forced')


class PlanError(ValueError):
    """A scan plan refused before any write (grid outside the K window, missing input)."""


class ScanStop(Exception):
    """Internal: stop the scan with a stop-condition row (daq_lost, dccm_not_in, ...)."""

    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind


# ---------------------------------------------------------------------------
# grid and K window (7.2)


def segments_grid(segments: Sequence[Tuple[float, float, float]]) -> List[float]:
    """Inclusive segment grid, rounded to 0.01 eV, ascending, duplicates removed."""
    out: List[float] = []
    for lo, hi, step in segments:
        n = int(round((hi - lo) / step))
        for i in range(n + 1):
            v = round(lo + i * step, 2)
            if not out or v > out[-1] + 1e-9:
                out.append(v)
    return out


def xanes_grid() -> List[float]:
    """D29 XANES grid: 51 points 7085-7160 eV (real), ascending."""
    g = segments_grid(XANES_SEGMENTS)
    assert len(g) == XANES_N_POINTS, len(g)
    return g


assert len(segments_grid(XANES_SEGMENTS)) == XANES_N_POINTS


def _const_or_fn(x):
    if callable(x):
        return x
    v = float(x)
    return lambda k: v


def place_k(k_offset_real, centre_target: float = XANES_K_CENTER_EV,
            acr_list: Optional[Sequence[float]] = None) -> Tuple[float, float]:
    """
    K_req = ACR-list point nearest ``centre_target - k_offset_real(K)`` (iterated for a
    K-dependent model); window centre c_K = K_req + k_offset_real(K_req). Checks the list
    and cap (``ut.check_on_list``). Returns (K_req, c_K).
    """
    import mfx.undulator_timing as ut
    koff = _const_or_fn(k_offset_real)
    lst = np.asarray(ut.acr_list() if acr_list is None else acr_list, float)
    k = centre_target - koff(centre_target)
    for _ in range(5):
        k_new = float(lst[int(np.argmin(np.abs(lst - (centre_target - koff(k)))))])
        if abs(k_new - k) < 1e-9:
            break
        k = k_new
    k = float(lst[int(np.argmin(np.abs(lst - (centre_target - koff(k)))))])
    ut.check_on_list([k], allowed=lst)
    return round(k, 1), float(k + koff(k))


def check_k_window(energies: Sequence[float], centre_eV: float,
                   half_eV: float = K_WINDOW_HALF_EV) -> List[float]:
    """Energies outside |E - c_K| <= half (D10). Empty list = all inside."""
    return [float(e) for e in energies if abs(float(e) - centre_eV) > half_eV + 1e-9]


# ---------------------------------------------------------------------------
# plan


@dataclass
class PointSpec:
    """One scan point. ``e_real`` (real eV; E_sp = e_real - DCCM offset) or ``e_dccm``
    (DCCM axis, used as given). ``request``: None = plan default, or 'subscan',
    'follow', 'map', 'none'. ``lens``: lens set to put in before this point (12/6)."""
    e_real: Optional[float] = None
    e_dccm: Optional[float] = None
    dwell_s: float = DWELL_S
    subscan: bool = False
    filter: Optional[str] = None
    k_window: int = 0
    request: Optional[str] = None
    lens: Optional[Tuple[int, ...]] = None
    note: str = ''


@dataclass
class KWindow:
    k_req_eV: float
    centre_eV: float
    index: int = 0


@dataclass
class ScanPlan:
    """
    Everything a scan needs (02 7 intro). ``request_mode``: 'auto' (subscan when seeded
    at level 0-2, map at level 3 or in map mode, SASE follow when beam_mode == 'sase' or
    level 4), or 'subscan' / 'follow' / 'map' / 'none' for every point.

    Hooks for steps: ``point_hook(engine, i, spec, ctx)`` replaces the default dwell
    read at each point (it writes its own rows with ``engine.row`` / ``engine.dwell``);
    ``lens_hook(engine, lenses)`` makes a lens change (rows ``lens``).
    """
    kind: str
    points: List[PointSpec]
    sample: str = 'none'
    k_windows: List[KWindow] = field(default_factory=list)
    beam_mode: str = 'sase'
    seed_ctrl: str = 'coupled'
    level: int = 0
    map_mode: bool = False
    record: bool = True
    request_mode: str = 'auto'
    when: Optional[str] = None
    mode: Optional[str] = None
    scan_id: Optional[str] = None
    dccm_offset_eV: float = 0.0                 # real - DCCM (accepted constant, 0 before S4)
    k_offset_dccm: Any = 6.4                    # float or callable(K) -> eV
    vernier_gain: float = 1.0
    vernier_follow_offset: Optional[float] = None   # independent seed control
    map_fn: Optional[Callable[[float], float]] = None   # offset at real E (map mode, level 3)
    o_first: Optional[float] = None             # window centre offset at point 0
    estimator: str = SUBSCAN_DEFAULT_ESTIMATOR
    tput_mon: str = 'HXX'
    i0_mon: str = 'DG2'
    settings: Dict[str, Any] = field(default_factory=dict)
    constants_used: Dict[str, Any] = field(default_factory=dict)
    forced: bool = False
    k_manual: bool = False
    k_manual_ask: Optional[Callable[[str], str]] = None
    k_override: Optional[Dict[str, float]] = None
    normalization_option: Optional[str] = None
    require_dccm_in: bool = True
    approach_first: bool = True
    xrt_check: bool = True
    sentinels: Tuple[float, ...] = SENTINEL_EV
    point_hook: Optional[Callable] = None
    lens_hook: Optional[Callable] = None
    sidecar_extra: Dict[str, Any] = field(default_factory=dict)
    label: str = ''

    def grid(self) -> List[float]:
        return [p.e_real if p.e_real is not None else p.e_dccm for p in self.points]

    def to_json(self) -> Dict[str, Any]:
        """JSON-safe copy for the sidecar ``plan`` field (callables named, not copied)."""
        import dataclasses as _dc
        d: Dict[str, Any] = {}
        for f in _dc.fields(self):
            v = getattr(self, f.name)
            if f.name == 'points':
                d[f.name] = [{g.name: getattr(pt, g.name) for g in _dc.fields(pt)} for pt in v]
            elif f.name == 'k_windows':
                d[f.name] = [{g.name: getattr(w, g.name) for g in _dc.fields(w)} for w in v]
            elif callable(v):
                d[f.name] = 'model' if f.name == 'k_offset_dccm' else getattr(v, '__name__', 'callable')
            else:
                d[f.name] = v
        return _jsonable(d)


def xanes_points(dwell_s: float = DWELL_S, subscan: bool = True) -> List[PointSpec]:
    return [PointSpec(e_real=e, dwell_s=dwell_s, subscan=subscan) for e in xanes_grid()]


def multi_window_points(windows: Sequence[Sequence[float]], dwell_s: float = DWELL_S,
                        repeat_edge: bool = True,
                        lenses: Optional[Dict[int, Tuple[int, ...]]] = None) -> List[PointSpec]:
    """Points for a plan over several K windows (12/6, 02 1.1): ``windows[n]`` lists the
    real energies of window n (a k-spaced grid passed as a list). ``repeat_edge`` repeats
    the last energy of window n as the first point of window n+1 (AMI P7). ``lenses``
    maps a window index to the lens set put in before its first point."""
    pts: List[PointSpec] = []
    for n, energies in enumerate(windows):
        es = [float(e) for e in energies]
        if n > 0 and repeat_edge and pts:
            es = [pts[-1].e_real] + es
        for j, e in enumerate(es):
            lens = (lenses or {}).get(n) if j == 0 and n > 0 else None
            pts.append(PointSpec(e_real=e, dwell_s=dwell_s, k_window=n, lens=lens))
    return pts


# ---------------------------------------------------------------------------
# time estimate (7.7)


def point_mode(plan: ScanPlan, spec: Optional[PointSpec] = None) -> str:
    """'subscan', 'follow', 'map' or 'none' for one point."""
    m = (spec.request if spec is not None and spec.request else None) or plan.request_mode
    if m != 'auto':
        return m
    if plan.beam_mode == 'sase' or plan.level == 4:
        return 'follow'
    if plan.level == 3 or plan.map_mode:
        return 'map'
    return 'subscan'


def estimate_time(plan: ScanPlan, k_needed: Optional[bool] = None) -> Dict[str, Any]:
    """N points x s/point (PLAN_S_PER_POINT) + sentinels (6 x 9 s in map mode) + K placement."""
    per = []
    for spec in plan.points:
        m = point_mode(plan, spec)
        if m == 'subscan':
            s = PLAN_S_PER_POINT['ami'] if plan.level == 2 else PLAN_S_PER_POINT['full']
            s += spec.dwell_s - DWELL_S
        elif m == 'map':
            s = PLAN_S_PER_POINT['map'] + spec.dwell_s - DWELL_S
        elif m == 'follow':
            s = PLAN_S_PER_POINT['sase'] + spec.dwell_s - DWELL_S
        else:
            s = 1.6 + spec.dwell_s
        per.append(s)
    sent = (2 * len(plan.sentinels) * SENTINEL_S) if (plan.map_mode and plan.level in (0, 1, 2)) else 0.0
    nk = len(plan.k_windows)
    if k_needed is None:
        k_needed = nk > 0
    k_s = (K_PLACE_S if k_needed else 0.0) + max(0, nk - 1) * K_PLACE_S
    total = float(sum(per) + sent + k_s)
    spp = float(np.mean(per)) if per else 0.0
    text = (f"{len(per)} points x {spp:.1f} s + sentinels {sent:.0f} s + K {k_s:.0f} s = "
            f"{total / 60:.1f} min")
    return dict(n_points=len(per), s_per_point=spp, sentinels_s=sent, k_s=k_s, total_s=total,
                text=text)


# ---------------------------------------------------------------------------
# points record (7.4)


def _fmt(col, v) -> str:
    if v is None:
        return ''
    if isinstance(v, bool):
        return '1' if v else '0'
    if isinstance(v, (np.integer,)):
        v = int(v)
    if isinstance(v, (np.floating,)):
        v = float(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            return ''
        if col in _TIME_COLS:
            return f"{v:.6f}"
        if col in _INT_COLS and v == int(v):
            return str(int(v))
        return f"{v:.10g}"
    if isinstance(v, int):
        return str(v)
    s = str(v)
    if s.lower() in ('nan', 'none', 'inf', '-inf'):
        return ''
    return s


def _jsonable(v):
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, (np.floating,)):
        v = float(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)


class PointsRecord:
    """
    ``run<NNNN>_points.csv`` + sidecar ``run<NNNN>_points.json`` (points-1.0). Every
    row has every column; empty field for not applicable; host times with 6 decimals;
    flushed after every row. ``label`` is the run number or ``norec_<UTC stamp>``.
    """

    def __init__(self, folder, label, sidecar: Dict[str, Any]):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.label = label
        self.sidecar = {k: None for k in SIDECAR_KEYS}
        self.sidecar.update(_jsonable(sidecar))
        self.sidecar['schema_version'] = POINTS_SCHEMA
        self.sidecar['status'] = 'running'
        self.n_rows = 0
        self.kinds = Counter()
        base = label_stem(label)
        # never overwrite a points record (review M4): exclusive create, else <stem>_dupN
        n = 0
        while True:
            stem = base if n == 0 else f"{base}_dup{n}"
            csv_path = self.folder / f"{stem}_points.csv"
            json_path = self.folder / f"{stem}_points.json"
            if not json_path.exists():
                try:
                    self._f = open(csv_path, 'x', newline='')
                    break
                except FileExistsError:
                    pass
            n += 1
        self.stem, self.csv_path, self.json_path = stem, csv_path, json_path
        if n:
            msg = (f"{base}_points.csv already existed: this record is {stem}_points.csv "
                   f"(run label guess repeated?)")
            logger.warning(msg)
            self.sidecar['duplicate_of'] = f"{base}_points.csv"
            self.sidecar['notes'] = list(self.sidecar.get('notes') or []) + [msg]
        self._w = csv.writer(self._f)
        self._w.writerow(POINTS_COLUMNS)
        self._f.flush()
        self.write_sidecar()

    def relabel(self, label, note: str = '') -> bool:
        """Rename the CSV and sidecar to ``label``'s stem (the DAQ run number confirmed
        after the run began); never onto an existing file (``_dupN``). True when renamed."""
        base = label_stem(label)
        if base == self.stem:
            return False
        n = 0
        while True:
            stem = base if n == 0 else f"{base}_dup{n}"
            c, j = self.folder / f"{stem}_points.csv", self.folder / f"{stem}_points.json"
            if not c.exists() and not j.exists():
                break
            n += 1
        os.rename(self.csv_path, c)            # the open file handle stays valid (POSIX)
        old_json = self.json_path
        self.stem, self.csv_path, self.json_path, self.label = stem, c, j, label
        self.sidecar['run'] = label if isinstance(label, int) else self.sidecar.get('run')
        self.sidecar['notes'] = list(self.sidecar.get('notes') or []) + [note or f"renamed to {stem}"]
        self.write_sidecar()
        try:
            old_json.unlink()
        except OSError:
            pass
        return True

    def write_sidecar(self) -> None:
        tmp = self.json_path.with_name(self.json_path.name + '.tmp')
        tmp.write_text(json.dumps(self.sidecar, indent=1, sort_keys=False))
        tmp.replace(self.json_path)

    def write(self, kind: str, **cols) -> int:
        if kind not in ROW_KINDS:
            raise ValueError(f"row kind {kind!r} not in points-1.0")
        unknown = set(cols) - set(POINTS_COLUMNS)
        if unknown:
            raise ValueError(f"unknown points columns {sorted(unknown)}")
        cols = dict(cols)
        cols['schema_version'] = POINTS_SCHEMA
        cols['kind'] = kind
        cols['row'] = self.n_rows
        if 'note' in cols and cols['note'] is not None:
            cols['note'] = str(cols['note']).replace('\n', ' ')
        self._w.writerow([_fmt(c, cols.get(c)) for c in POINTS_COLUMNS])
        self._f.flush()
        self.n_rows += 1
        self.kinds[kind] += 1
        return self.n_rows - 1

    def close(self, status: str, t_end: float, **extra) -> None:
        if status not in STATUSES:
            raise ValueError(status)
        try:
            self._f.flush()
            os.fsync(self._f.fileno())
        except Exception:
            pass
        try:
            self._f.close()
        except Exception:
            pass
        self.sidecar['status'] = status
        self.sidecar['t_end'] = t_end
        self.sidecar.update(_jsonable(extra))
        self.write_sidecar()

    def validate(self) -> List[str]:
        return validate_points(self.csv_path, self.json_path)

    @staticmethod
    def recover(csv_path) -> Optional[str]:
        """After a crash: a sidecar still 'running' is set to 'aborted' (T2.15). Returns the
        new status or None when nothing changed."""
        csv_path = Path(csv_path)
        jp = csv_path.with_name(csv_path.name.replace('_points.csv', '_points.json'))
        if not jp.exists():
            return None
        d = json.loads(jp.read_text())
        if d.get('status') == 'running':
            d['status'] = 'aborted'
            d['recovered'] = True
            tmp = jp.with_name(jp.name + '.tmp')
            tmp.write_text(json.dumps(d, indent=1))
            tmp.replace(jp)
            return 'aborted'
        return None

    @staticmethod
    def recover_folder(folder) -> List[str]:
        out = []
        for p in sorted(Path(folder).glob('*_points.csv')):
            if PointsRecord.recover(p):
                out.append(str(p))
        return out


def _fnum(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float('nan')


def _same_pos(a, b, motor: bool, tol: float) -> bool:
    if a is None or b is None:
        return False
    if motor:
        return abs(_fnum(a) - _fnum(b)) < tol
    return str(a) == str(b)


def label_stem(label) -> str:
    """File stem of a run label: ``run<NNNN>`` for a run number, else the label itself."""
    return f"run{int(label):04d}" if isinstance(label, int) else str(label)


def validate_points(csv_path, json_path=None) -> List[str]:
    """Problems with a points-1.0 CSV and its sidecar. Empty list = valid."""
    probs: List[str] = []
    csv_path = Path(csv_path)
    json_path = Path(json_path) if json_path else csv_path.with_name(
        csv_path.name.replace('_points.csv', '_points.json'))
    try:
        text = csv_path.read_text()
    except OSError as e:
        return [f"cannot read {csv_path}: {e}"]
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or tuple(rows[0]) != POINTS_COLUMNS:
        probs.append("header differs from POINTS_COLUMNS")
        return probs
    ix = {c: i for i, c in enumerate(POINTS_COLUMNS)}
    for n, r in enumerate(rows[1:]):
        if len(r) != len(POINTS_COLUMNS):
            probs.append(f"row {n}: {len(r)} fields, want {len(POINTS_COLUMNS)}")
            continue
        if r[ix['schema_version']] != POINTS_SCHEMA:
            probs.append(f"row {n}: schema_version {r[ix['schema_version']]!r}")
        if r[ix['row']] != str(n):
            probs.append(f"row {n}: row index {r[ix['row']]!r}")
        if r[ix['kind']] not in ROW_KINDS:
            probs.append(f"row {n}: kind {r[ix['kind']]!r}")
        for c, v in zip(POINTS_COLUMNS, r):
            if v.lower() in ('nan', 'none', 'inf', '-inf'):
                probs.append(f"row {n}: {c} = {v!r}")
            if c in _TIME_COLS and v:
                try:
                    float(v)
                except ValueError:
                    probs.append(f"row {n}: {c} not a number: {v!r}")
                if '.' not in v or len(v.split('.')[1]) != 6:
                    probs.append(f"row {n}: {c} not 6 decimals: {v!r}")
            if c in _INT_COLS and v:
                try:
                    int(v)
                except ValueError:
                    probs.append(f"row {n}: {c} not an integer: {v!r}")
    try:
        side = json.loads(json_path.read_text())
    except Exception as e:
        probs.append(f"sidecar unreadable: {e}")
        return probs
    for k in SIDECAR_KEYS:
        if k not in side:
            probs.append(f"sidecar missing {k}")
    if side.get('schema_version') != POINTS_SCHEMA:
        probs.append(f"sidecar schema_version {side.get('schema_version')!r}")
    if side.get('status') not in STATUSES:
        probs.append(f"sidecar status {side.get('status')!r}")
    if side.get('kind') not in KINDS:
        probs.append(f"sidecar kind {side.get('kind')!r} not in KIND_BY_METHOD")
    return probs


def read_points(csv_path) -> List[Dict[str, str]]:
    with open(csv_path, newline='') as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------------------
# DAQ (7.1)


class DaqError(RuntimeError):
    pass


class DaqRun:
    """Free-running LCLS-II DAQ run: configured -> setRecord -> running; end: configured,
    setRecord(False), then back to running WITHOUT recording, the default operational state (PI 12-11: AMI and
    the monitors keep data). Never a step transition, never paused (D34)."""

    def __init__(self, devices, clock=None, state_timeout: float = DAQ_STATE_TIMEOUT_S,
                 begin_timeout: float = DAQ_BEGIN_TIMEOUT_S, printer=print):
        self.devices = devices
        self.clock = clock or devices.clock
        self.state_timeout = state_timeout
        self.begin_timeout = begin_timeout
        self.print = printer
        self.ctrl = None
        self.run: Optional[int] = None
        self.record = False
        self.started = False

    def _wait(self, state, timeout: Optional[float] = None):
        """Poll getState() until ``state``; progress line every 10 s; Ctrl+C interrupts
        the sleep (KeyboardInterrupt propagates)."""
        timeout = self.state_timeout if timeout is None else float(timeout)
        t0 = self.clock.time()
        t_next = t0 + DAQ_PROGRESS_S
        while True:
            st = self.ctrl.getState()
            if st == state:
                return
            now = self.clock.time()
            if now - t0 > timeout:
                raise DaqError(f"DAQ did not reach {state!r} in {timeout:g} s (state {st!r})")
            if now >= t_next:
                t_next += DAQ_PROGRESS_S
                try:
                    self.print(f"  DAQ: waiting for {state!r} ({now - t0:.0f} s of {timeout:g} s, "
                               f"state {st!r}; Ctrl+C aborts)")
                except Exception:
                    pass
            self.clock.sleep(0.05)

    def begin(self, record: bool = True) -> Optional[int]:
        self.ctrl = self.devices.daq
        st = self.ctrl.getState()
        if st == 'error':
            raise DaqError("DAQ is in error state")
        self.record = bool(record)
        self.run_guess = None
        self.run_confirmed = False
        self.run_note = ''
        if record:
            try:
                self.run_guess = int(self.devices.get_run()) + 1
            except KeyboardInterrupt:
                raise
            except Exception as e:
                self.run_note = f"run number not read before the run ({type(e).__name__}: {e})"
                self.print(f"WARNING {self.run_note}: points record named norec_<stamp> until confirmed")
        self.run = self.run_guess
        self.started = True
        self.ctrl.setState('configured')
        self._wait('configured', self.begin_timeout)
        self.ctrl.setRecord(bool(record))
        self.ctrl.setState('running')
        self._wait('running', self.begin_timeout)
        if record:
            self.confirm_run()
        return self.run

    def confirm_run(self, tries: int = 3) -> Optional[int]:
        """Re-read the current run from the DAQ/logbook after the run began (as the
        template does for its eLog post). A value different from the guess replaces it
        (logged). The logbook may still show the previous run: then retried, and left
        unconfirmed if it never changes. Never raises (except Ctrl+C)."""
        for i in range(tries):
            try:
                cur = int(self.devices.get_run())
            except KeyboardInterrupt:
                raise
            except Exception as e:
                # no retry on a failure: a hanging logbook costs at most one 10 s timeout here
                self.run_note = f"run number not confirmed ({type(e).__name__}: {e})"
                return None
            lagging = cur is not None and self.run_guess is not None and cur == self.run_guess - 1
            if cur is not None and not lagging:
                if self.run is not None and cur != self.run:
                    self.run_note = f"run number guess {self.run} but the DAQ reports {cur}: using {cur}"
                    self.print(f"WARNING {self.run_note}")
                self.run, self.run_confirmed = cur, True
                return cur
            if i < tries - 1:
                self.clock.sleep(1.0)
        return None

    def running(self) -> bool:
        try:
            return self.ctrl is not None and self.ctrl.getState() == 'running'
        except Exception:
            return False

    def end(self) -> None:
        """End the recorded run and leave the DAQ running with record off (default operational state)."""
        if self.ctrl is None or not self.started:
            return
        try:
            self.ctrl.setState('configured')
            self._wait('configured')
        finally:
            self.ctrl.setRecord(False)
            try:
                self.ctrl.setState('running')
                self._wait('running', self.begin_timeout)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                self.print(f"WARNING DAQ not back to running (record off): {type(e).__name__}: {e}; "
                           f"set it to running from the DAQ GUI")
            self.started = False


# ---------------------------------------------------------------------------
# result


@dataclass
class ScanResult:
    status: str = 'failed'
    kind: str = ''
    scan_id: str = ''
    run: Optional[int] = None
    label: str = ''
    points_csv: Optional[str] = None
    sidecar: Optional[str] = None
    subscan_log: Optional[str] = None
    n_points: int = 0
    n_done: int = 0
    subscans: List[SubscanResult] = field(default_factory=list)
    dwell: List[Dict[str, Any]] = field(default_factory=list)
    point_times: List[float] = field(default_factory=list)
    s_per_point_median: Optional[float] = None
    components: Dict[str, float] = field(default_factory=dict)
    k_requests: List[Dict[str, Any]] = field(default_factory=list)
    sentinels: List[Dict[str, Any]] = field(default_factory=list)
    map_mode_used: bool = False
    map_mode_off: Optional[str] = None
    flags: Dict[str, int] = field(default_factory=dict)
    retries: int = 0
    stop_kind: Optional[str] = None
    stop_reason: str = ''
    estimate: Dict[str, Any] = field(default_factory=dict)
    t_start: float = float('nan')
    t_end: float = float('nan')
    rows: int = 0
    xrt_moved: bool = False
    warnings: List[str] = field(default_factory=list)

    def summary(self) -> str:
        """One eLog line per scan (6.7): points, ok fraction, retries, flags by kind, offset
        range, median |centre - window centre|, s per point."""
        subs = [s for s in self.subscans if s.kind != 'sentinel']
        spp = f"{self.s_per_point_median:.1f}" if self.s_per_point_median else '?'
        fl = ', '.join(f"{k} {v}" for k, v in sorted(self.flags.items())) or 'none'
        txt = (f"{self.kind} {self.scan_id} run {self.label}: {self.status}, "
               f"{self.n_done}/{self.n_points} points")
        if subs:
            okf = sum(1 for s in subs if s.ok) / len(subs)
            offs = [s.offset for s in subs if s.offset == s.offset]
            dc = [abs(s.offset - s.window_centre_offset) for s in subs
                  if s.offset == s.offset and s.window_centre_offset == s.window_centre_offset]
            txt += (f", subscans ok {okf:.0%}, retries {self.retries}, flags {fl}")
            if offs:
                txt += f", offset {min(offs):+.2f}..{max(offs):+.2f} eV"
            if dc:
                txt += f", median |centre - window centre| {statistics.median(dc):.2f} eV"
        elif self.flags:
            txt += f", flags {fl}"
        return txt + f", {spp} s/point"


# ---------------------------------------------------------------------------
# engine


class ScanEngine:
    """
    Runs ScanPlans. ``shift_dir`` = results/shift_<shift_id> (points/ and subscan/ are
    made under it). ``code`` = dict(branch, commit) for the sidecar. ``print_fn`` for
    the per-point console line.
    """

    def __init__(self, devices, shift_dir, shift_id: str, clock=None,
                 code: Optional[Dict[str, Any]] = None, print_fn: Callable = print, kreq=None):
        self.devices = devices
        self.clock = clock or devices.clock
        self.profile = devices.profile
        self.shift_dir = Path(shift_dir)
        self.shift_id = shift_id
        self.code = dict(code or {})
        self.code.setdefault('version', SEEDED_XAS_VERSION)
        self.print = print_fn
        self.running = False
        self.record: Optional[PointsRecord] = None
        self.plan: Optional[ScanPlan] = None
        self._ctx: Dict[str, Any] = {}
        self.on_scan_end: List[Callable] = []
        # one KRequest for the session: it remembers that SET2 was reached from below (7.2)
        from .requests import KRequest
        self.kreq = kreq if kreq is not None else KRequest(devices, self.clock)
        self._profile_sha = None

    # -- context and rows ----------------------------------------------------
    def _base_cols(self) -> Dict[str, Any]:
        return dict(self._ctx)

    def row(self, kind: str, **cols) -> Optional[int]:
        """Write a points row: plan context + live request/DCCM state at row end + cols.
        Raises ScanStop('dccm_not_in') after a read row when the DCCM left IN."""
        if self.record is None:
            return None
        d = self.devices
        p = self.profile
        base = self._base_cols()
        base.update({k: v for k, v in cols.items() if v is not None})
        if 'set1_eV' not in cols:
            base['set1_eV'] = d.get(p.vernier_pv)
        if 'set2_eV' not in cols:
            base['set2_eV'] = d.get(p.k_pv)
        if 'set3_eV' not in cols and self._ctx.get('_set3', False):
            base['set3_eV'] = d.get(p.seed_pv)
        if 'k_done' not in cols:
            base['k_done'] = d.get(p.k_done_pv)
        if 'dccm_rbv_eV' not in cols:
            r1, r2 = d.dccm_rbv_eV()
            base['dccm_rbv_eV'], base['dccm2_rbv_eV'] = r1, r2
        base.pop('_set3', None)
        idx = self.record.write(kind, **{k: v for k, v in base.items() if k in POINTS_COLUMNS})
        if (kind in ('subscan_step', 'sentinel_step', 'dwell') and self.plan is not None
                and self.plan.require_dccm_in):
            if d.dccm_state() != 'IN':
                raise ScanStop('dccm_not_in', f"DCCM state {d.dccm_state()!r} during a read")
        return idx

    def note(self, text: str) -> None:
        """x.log() during a scan: a ``note`` row in the open record."""
        if self.running and self.record is not None:
            self.record.write('note', note=text, **{k: v for k, v in self._base_cols().items()
                                                     if k in POINTS_COLUMNS})

    def dwell(self, seconds: float, point: int = -1, **cols) -> Dict[str, Any]:
        """Dwell of ``seconds`` with a CA mean of throughput monitor / gas detector; writes the
        ``dwell`` row (subscan_index 0). Returns the mean dict."""
        p = self.profile
        mon = self.plan.tput_mon if self.plan else p.throughput_default
        t0 = self.clock.time()
        rd = self.devices.read_mean(p.throughput_monitors[mon], p.gas_detector_pv, seconds)
        t1 = self.clock.time()
        note = cols.pop('note', '')
        if rd.get('few_updates'):
            note = ';'.join(x for x in (note, 'few_updates') if x)
        self.row('dwell', point=point, subscan_index=0, t_dwell_start=t0, t_dwell_end=t1,
                 tput_mean=rd['signal'], tput_n=rd['n_signal'], gd_mean_mJ=rd['norm'],
                 gd_n=rd['n_norm'], tput_ratio=rd['ratio'] if rd['ok'] else None, note=note,
                 **cols)
        rd['t_dwell_start'], rd['t_dwell_end'] = t0, t1
        return rd

    def filter_move(self, position, timeout: Optional[float] = None, point: int = -1) -> bool:
        """XRT filter wheel move (E1, S4) with a ``filter`` row; True when the readback
        reached ``position`` within ``timeout`` (30 s).

        Motor mode (``xrt_filter_pv`` None, review M8): ``position`` in degrees, written
        to ``<xrt_filter_motor>:MOTR``, done when ``|:MOTR.RBV - position| <
        xrt_filter_tol_deg``. String mode (``xrt_filter_pv`` named): the position name
        is written to that PV and read back."""
        d, p = self.devices, self.profile
        timeout = p.xrt_filter_timeout_s if timeout is None else float(timeout)
        t0 = self.clock.time()
        ok, err = False, ''
        motor = not p.xrt_filter_pv
        try:
            if motor:
                target = float(position)
                sp = f"{p.xrt_filter_motor}:MOTR"
                d.put(sp, target, wait=False)
                done = lambda: abs(_fnum(d.get(sp + '.RBV')) - target) < p.xrt_filter_tol_deg  # noqa: E731
            else:
                d.put(p.xrt_filter_pv, position, wait=False)
                done = lambda: str(d.get(p.xrt_filter_pv)) == str(position)  # noqa: E731
            while self.clock.time() - t0 < timeout:
                if done():
                    ok = True
                    break
                self.clock.sleep(0.2)
        except (TypeError, ValueError) as e:
            err = f"bad filter position {position!r}: {e}"
        except Exception as e:
            err = f"filter write failed: {type(e).__name__}: {e}"
        foil = 'in' if _same_pos(position, p.xrt_fe_foil_position, motor, p.xrt_filter_tol_deg) else 'out'
        self._ctx['xrt_foil'] = foil
        unit = ' deg' if motor else ''
        self.row('filter', point=point, t_move_start=t0, t_settled=self.clock.time() if ok else None,
                 xrt_foil=foil, note='' if ok else (err or f"filter not at {position}{unit} after {timeout:g} s"))
        return ok

    # -- moves ---------------------------------------------------------------
    def _check_in(self):
        if self.plan.require_dccm_in and self.devices.dccm_state() != 'IN':
            raise ScanStop('dccm_not_in', f"DCCM state {self.devices.dccm_state()!r}, not IN")

    def move_dccm(self, e_sp: float, point: int = -1, e_real: Optional[float] = None,
                  approach: bool = False) -> Dict[str, Any]:
        """DCCM to ``e_sp`` (DCCM axis), from below when ``approach`` or downward; one
        ``dccm_move`` row per move. Raises ScanStop on timeout / PLC error / not IN."""
        d = self.devices
        cur = d.dccm_setpoint_eV()
        targets = []
        if approach or (math.isfinite(cur) and e_sp < cur - DCCM_MIN_MOVE_EV):
            targets.append((e_sp - DCCM_APPROACH_EV, 'approach'))
        targets.append((e_sp, ''))
        last = None
        for tgt, note in targets:
            cur = d.dccm_setpoint_eV()
            if note != 'approach' and math.isfinite(cur) and abs(tgt - cur) < DCCM_MIN_MOVE_EV:
                # M1: zero-length move (one-point runs, E1 with the DCCM OUT): no PLC handshake
                last = self._no_move(tgt, point, e_real)
                continue
            self._check_in()
            try:
                mv = d.move_dccm(tgt, timeout=self.profile.dccm_move_timeout_s)
            except Exception as e:
                from .devices import DCCMTimeout
                kind = 'dccm_timeout' if isinstance(e, DCCMTimeout) or 'timeout' in str(e).lower() \
                    else 'event'
                raise ScanStop(kind, f"DCCM move to {tgt:.2f} eV: {e}")
            flag = '' if mv['settled'] else 'unsettled'
            self.row('dccm_move', point=point, e_real_eV=e_real, dccm_sp_eV=tgt,
                     dccm_rbv_eV=mv['rbv_eV'], dccm2_rbv_eV=mv['rbv2_eV'],
                     t_move_start=mv['t_move_start'], t_settled=mv['t_settled'],
                     subscan_flag=flag or None, note=note)
            last = mv
        return last

    def _no_move(self, tgt: float, point: int, e_real: Optional[float]) -> Dict[str, Any]:
        """``dccm_move`` row with note ``no_move``; the DCCM is not commanded."""
        d, p = self.devices, self.profile
        t = self.clock.time()
        rbv, rbv2 = d.dccm_rbv_eV()
        self.row('dccm_move', point=point, e_real_eV=e_real, dccm_sp_eV=tgt, dccm_rbv_eV=rbv,
                 dccm2_rbv_eV=rbv2, t_move_start=t, t_settled=t, note='no_move')
        return dict(t_move_start=t, t_done=t, t_settled=t, settled=True, rbv_eV=rbv, rbv2_eV=rbv2,
                    no_move=True)

    # -- main ----------------------------------------------------------------
    def _scan_id(self, plan: ScanPlan) -> str:
        if plan.scan_id:
            return plan.scan_id
        folder = self.shift_dir / 'points'
        n = 0
        if folder.exists():
            for p in folder.glob('*_points.json'):
                try:
                    if json.loads(p.read_text()).get('kind') == plan.kind:
                        n += 1
                except Exception:
                    pass
        return f"{self.shift_id}_{plan.kind}_{n + 1:03d}"

    def _k_offset_dccm(self, plan, k):
        return _const_or_fn(plan.k_offset_dccm)(k)

    def follow_value(self, plan: ScanPlan, e_sp: float, k: float) -> float:
        """SASE follow (7.3): SET1 = K + (E_sp - K - k_offset_dccm(K)) / g."""
        return k + (e_sp - k - self._k_offset_dccm(plan, k)) / (plan.vernier_gain or 1.0)

    def _check_plan(self, plan: ScanPlan):
        if plan.kind not in KINDS:
            raise PlanError(f"kind {plan.kind!r} not in KIND_BY_METHOD")
        if not plan.points:
            raise PlanError("plan has no points")
        for w in plan.k_windows:
            pts = [s.e_real for s in plan.points if s.k_window == w.index and s.e_real is not None]
            bad = check_k_window(pts, w.centre_eV)
            if bad:
                raise PlanError(f"grid energies outside K window {w.index} "
                                f"({w.centre_eV - K_WINDOW_HALF_EV:.1f}-"
                                f"{w.centre_eV + K_WINDOW_HALF_EV:.1f} eV): {bad}")
        if plan.k_windows:
            import mfx.undulator_timing as ut
            try:
                ut.check_on_list([w.k_req_eV for w in plan.k_windows])
            except ValueError as e:
                raise PlanError(f"K request refused: {e}")
        modes = {point_mode(plan, s) for s in plan.points}
        if 'subscan' in modes and plan.o_first is None:
            raise PlanError("no window centre for point 0 (frozen map, D3 model or D1 offset, 6.1)")
        if 'map' in modes and plan.map_fn is None:
            raise PlanError("map mode / level 3 without a subscan map")
        if 'follow' in modes and not plan.k_windows and plan.seed_ctrl != 'independent':
            # SASE follow needs K; take SET2 when no window is given
            pass
        if plan.seed_ctrl == 'independent' and plan.vernier_follow_offset is None:
            raise PlanError("independent seed control needs vernier_follow_offset (7.3)")

    def _precheck_locks(self, plan: ScanPlan):
        """Write locks the plan will need, checked before the DAQ run starts (live only;
        raises InterlockError)."""
        il = self.devices.interlock
        modes = {point_mode(plan, s) for s in plan.points}
        if plan.k_windows and not plan.k_manual:
            cur = self.devices.get(self.profile.k_pv)
            try:
                same = abs(float(cur) - plan.k_windows[0].k_req_eV) < self.profile.k_same_eV
            except (TypeError, ValueError):
                same = False
            if not same or self.kreq.reached_from_below is None or len(plan.k_windows) > 1:
                il.check('k')
        if modes & {'subscan', 'map', 'follow'}:
            il.check('seed' if plan.seed_ctrl == 'independent' and modes & {'subscan', 'map'}
                     else 'vernier')
            if plan.seed_ctrl == 'independent':
                il.check('vernier')

    def run_scan(self, plan: ScanPlan) -> ScanResult:
        """Run one scan as one free-running DAQ run. Never raises for a stop condition or
        Ctrl+C (status 'failed' / 'aborted'); raises PlanError before any write."""
        from .requests import VernierRequest
        self._check_plan(plan)
        d, p, clk = self.devices, self.profile, self.clock
        res = ScanResult(kind=plan.kind, n_points=len(plan.points))
        res.scan_id = self._scan_id(plan)
        k_needed = None
        if plan.k_windows:
            cur = d.get(p.k_pv)
            try:
                same = abs(float(cur) - plan.k_windows[0].k_req_eV) < p.k_same_eV
            except (TypeError, ValueError):
                same = False
            k_needed = not (same and self.kreq.reached_from_below is not None) and not plan.k_manual
        res.estimate = estimate_time(plan, k_needed=k_needed)
        self.print(f"{plan.kind} {res.scan_id}: {res.estimate['text']}")
        self._precheck_locks(plan)
        self.plan = plan
        self.kreq.on_hold = self._hold_row
        vr = VernierRequest(d, clk)
        # K manual (5.0): confirmed before the run, no SET2 write
        k_manual_rec = None
        if plan.k_manual and plan.k_windows:
            if plan.k_manual_ask is None:
                raise PlanError("k_manual needs k_manual_ask")
            k_manual_rec = self.kreq.manual(plan.k_windows[0].k_req_eV, plan.k_manual_ask)
        daq = DaqRun(d, clk, printer=self.print)
        res.t_start = clk.time()
        try:
            run = daq.begin(plan.record)
        except KeyboardInterrupt:
            self._safe_end(daq)
            res.status, res.stop_kind, res.stop_reason = 'aborted', 'aborted', 'Ctrl+C at DAQ begin'
            self.print("ABORTED at DAQ begin; DAQ run ended")
            return res
        except Exception as e:
            self._safe_end(daq)
            res.status, res.stop_kind, res.stop_reason = 'failed', 'daq', f"DAQ begin failed: {e}"
            d.post(f"FAIL {plan.kind} {res.scan_id}: {res.stop_reason}", tag=plan.kind)
            return res
        label = run if run is not None else 'norec_' + clk.iso().replace(':', '').replace('-', '')[:15]
        res.run, res.label = run, str(label)
        if daq.run_note:
            res.warnings.append(daq.run_note)
        try:
            try:
                if not d.pp_open(who=f"{plan.kind} {res.scan_id}"):
                    res.warnings.append("pulse picker not OPEN 10 s after the open command")
            except Exception as e:
                res.warnings.append(f"pulse picker open failed: {e!r}")
            sidecar = self._sidecar(plan, res, run if run is not None else str(label))
            sidecar.update(run_guess=daq.run_guess, run_confirmed=daq.run_confirmed,
                           run_note=daq.run_note or None)
            try:
                self.record = PointsRecord(self.shift_dir / 'points', label, sidecar)
                base_dir = self.shift_dir
            except OSError as e:
                base_dir = Path(os.path.expanduser(p.home_fallback.format(shift_id=self.shift_id)))
                res.warnings.append(f"results folder not writable ({e}); points record in {base_dir}")
                self.print(f"WARNING {res.warnings[-1]}")
                self.record = PointsRecord(base_dir / 'points', label, sidecar)
            res.points_csv, res.sidecar = str(self.record.csv_path), str(self.record.json_path)
            stem = self.record.stem
            slog = SubscanLog(base_dir / 'subscan' / f"{stem}_subscans.jsonl")
            self._slog = slog
            res.subscan_log = str(slog.path)
            self._ctx = self._context(plan, run if run is not None else label, res.scan_id)
            settings = SubscanSettings(subscan_level=plan.level, tput_mon=plan.tput_mon,
                                       estimator=plan.estimator, seed_ctrl=plan.seed_ctrl)
            sub = Subscan(d, clk, settings, row=self.row, log=slog)
            sub.on_alert = lambda msg: d.alert(msg, tag='subscan', run=run)
        except BaseException as e:
            self._safe_end(daq)
            self.record = None
            res.status = 'aborted' if isinstance(e, KeyboardInterrupt) else 'failed'
            res.stop_kind, res.stop_reason = 'event', f"scan setup failed: {type(e).__name__}: {e}"
            d.post(f"FAIL {plan.kind} {res.scan_id} run {res.label}: {res.stop_reason}; DAQ run ended",
                   tag=plan.kind, run=run)
            return res
        self.running = True
        status, stop_kind, stop_msg = 'complete', None, ''
        flagged_warned = False
        xrt0 = None
        try:
            self.row('run_start', t_move_start=res.t_start, note=f"DAQ running, record={plan.record}")
            if plan.require_dccm_in:
                T = d.att_T()
                if math.isfinite(T) and T < p.att_mfx_open_min:
                    self.row('att', att_trans=T, note='att_in_mono')
                    res.warnings.append(f"MFX attenuator at {T:.3g} with the DCCM IN (D70)")
            if plan.xrt_check:
                xrt0 = self._xrt_row('start')
            if k_manual_rec is not None:
                self.row('event', note=f"k_manual: SET2 {k_manual_rec['set2']:.2f} eV set by ACR")
            # K placement for window 0, inside the run, before point 0
            cur_window = None
            mode0 = point_mode(plan, plan.points[0])
            o_prev = plan.o_first
            # map mode: start sentinels
            map_active = (plan.map_mode and plan.level in (0, 1, 2) and mode0 == 'map'
                          and plan.map_fn is not None)
            if plan.k_windows and not plan.k_manual:
                self._place_k(plan.k_windows[0], res)
            cur_window = plan.k_windows[0] if plan.k_windows else None
            if cur_window is not None:
                self._ctx['k_window'] = cur_window.index
            switch_full = False
            if map_active:
                res.map_mode_used = True
                misses = self._sentinels(plan, sub, res, 'start', cur_window)
                if any(m > SENTINEL_MISS_EV for m in misses):
                    switch_full = True
                    res.map_mode_off = (f"start sentinel miss {max(misses):.2f} eV > "
                                        f"{SENTINEL_MISS_EV} eV: this scan runs full subscan")
                    d.post(f"{res.scan_id}: {res.map_mode_off}", tag='map', run=run)
            prev_e_sp = None
            t_prev_end = None
            for i, spec in enumerate(plan.points):
                t_pt0 = clk.time()
                # K step between windows (12/6)
                if plan.k_windows and spec.k_window != (cur_window.index if cur_window else 0):
                    w = [w for w in plan.k_windows if w.index == spec.k_window][0]
                    self._place_k(w, res)
                    cur_window = w
                    self._ctx['k_window'] = w.index
                if spec.lens is not None and plan.lens_hook is not None:
                    plan.lens_hook(self, spec.lens)
                    self.row('lens', point=i, lens_set=','.join(f"{n:02d}" for n in spec.lens))
                    self._ctx['lens_set'] = ','.join(f"{n:02d}" for n in spec.lens)
                e_real = spec.e_real
                e_sp = spec.e_dccm if spec.e_dccm is not None else e_real - plan.dccm_offset_eV
                approach = (i == 0 and plan.approach_first) or (prev_e_sp is not None and e_sp < prev_e_sp)
                if e_real is None and spec.request == 'none' and not plan.require_dccm_in \
                        and d.dccm_state() != 'IN':
                    # M1: one-point run at the current DCCM energy with the DCCM not IN (E1,
                    # rowland OUT): the DCCM is never commanded
                    mv = self._no_move(e_sp, i, e_real)
                else:
                    mv = self.move_dccm(e_sp, point=i, e_real=e_real, approach=approach)
                t_moved = clk.time()
                prev_e_sp = e_sp
                mode = point_mode(plan, spec)
                if switch_full and mode == 'map':
                    mode = 'subscan'
                    if o_prev is None:
                        o_prev = plan.map_fn(e_real)
                k_now = cur_window.k_req_eV if cur_window else float(d.get(p.k_pv, float('nan')))
                c_k = cur_window.centre_eV if cur_window else None
                # independent seed control: SET1 follows the DCCM + one constant (6.6)
                if plan.seed_ctrl == 'independent' and mode in ('subscan', 'map'):
                    recs = vr.set(e_sp + plan.vernier_follow_offset, from_below=True)
                    for r in recs:
                        self.row('request', point=i, e_real_eV=e_real, dccm_sp_eV=e_sp,
                                 request_eV=r['value'], t_move_start=r['t_move_start'],
                                 t_settled=r['t_settled'], note='vernier_follow')
                sres = None
                if mode == 'subscan':
                    if o_prev is None:
                        o_prev = plan.map_fn(e_real) if plan.map_fn else 0.0
                    sres = sub.run(e_sp, o_prev, point_index=i, e_real=e_real, k_centre=c_k)
                    o_prev = sres.offset
                    res.subscans.append(sres)
                    res.retries += sres.tries
                    if sres.flag:
                        res.flags[sres.flag] = res.flags.get(sres.flag, 0) + 1
                    slog.append(sres, run=run if run is not None else label, scan_id=res.scan_id,
                                point=i, e_real_eV=e_real, e_sp_eV=e_sp, e_rbv_eV=mv['rbv_eV'])
                elif mode == 'map':
                    off = plan.map_fn(e_real)
                    req = sub.req
                    recs = req.set(e_sp + off, from_below=True, settle_s=0.5)
                    for r in recs:
                        self.row('request', point=i, e_real_eV=e_real, dccm_sp_eV=e_sp,
                                 request_eV=r['value'], t_move_start=r['t_move_start'],
                                 t_settled=r['t_settled'], subscan_offset_eV=off, note='map')
                elif mode == 'follow':
                    v = self.follow_value(plan, e_sp, k_now)
                    recs = vr.set(v, from_below=True, settle_s=0.5)
                    for r in recs:
                        self.row('request', point=i, e_real_eV=e_real, dccm_sp_eV=e_sp,
                                 request_eV=r['value'], t_move_start=r['t_move_start'],
                                 t_settled=r['t_settled'], note='sase_follow')
                t_req = clk.time()
                if mv and not mv['settled']:
                    res.flags['unsettled'] = res.flags.get('unsettled', 0) + 1
                # dwell (or the step's own reads)
                if plan.point_hook is not None:
                    out = plan.point_hook(self, i, spec, dict(e_sp=e_sp, e_real=e_real,
                                                              subscan=sres, move=mv))
                    res.dwell.append(out if isinstance(out, dict) else {})
                else:
                    rd = self.dwell(spec.dwell_s, point=i, e_real_eV=e_real, dccm_sp_eV=e_sp,
                                    note=spec.note or None)
                    res.dwell.append(dict(e_real=e_real, e_sp=e_sp, ratio=rd['ratio'],
                                          signal=rd['signal'], gd=rd['norm'], ok=rd['ok']))
                t_end = clk.time()
                res.n_done = i + 1
                res.point_times.append(t_end - (t_prev_end if t_prev_end is not None else t_pt0))
                t_prev_end = t_end
                self._components(res, t_moved - t_pt0, t_req - t_moved, t_end - t_req)
                self._console(i, len(plan.points), e_real if e_real is not None else e_sp,
                              sres, t_end - t_pt0)
                if not daq.running():
                    raise ScanStop('daq_lost', 'DAQ left running')
                nflag = sum(1 for s in res.subscans if s.flag and s.kind == 'subscan')
                if (not flagged_warned and res.subscans and i >= 5
                        and nflag > FLAG_WARN_FRAC * len(res.subscans)):
                    flagged_warned = True
                    d.post(f"WARNING {res.scan_id}: {nflag} of {len(res.subscans)} subscans flagged "
                           f"(> 5%): consider the ladder (x.procedure('ladder'))", tag='subscan', run=run)
            if map_active:
                misses = self._sentinels(plan, sub, res, 'end', cur_window)
                if any(m > SENTINEL_MISS_EV for m in misses) and res.map_mode_off is None:
                    res.map_mode_off = (f"sentinel miss {max(misses):.2f} eV > {SENTINEL_MISS_EV} eV: "
                                        f"map mode off for the next scan")
            if plan.xrt_check and xrt0 is not None:
                xrt1 = self._xrt_row('end')
                if xrt1 is not None and any(abs(a - b) > 1e-3 for a, b in zip(xrt0, xrt1)
                                            if a is not None and b is not None):
                    res.xrt_moved = True
                    res.warnings.append('XRT arm RBVs changed during the scan')
        except KeyboardInterrupt:
            status, stop_kind, stop_msg = 'aborted', 'aborted', 'Ctrl+C'
        except ScanStop as e:
            status, stop_kind, stop_msg = 'failed', e.kind, str(e)
        except Exception as e:
            status, stop_kind, stop_msg = 'failed', 'event', f"{type(e).__name__}: {e}"
        finally:
            self._finish(plan, res, daq, status, stop_kind, stop_msg, run)
        return res

    # -- pieces ----------------------------------------------------------------
    def _finish(self, plan, res, daq, status, stop_kind, stop_msg, run):
        clk = self.clock
        d = self.devices
        interrupted = False
        try:
            if stop_kind is not None:
                kind = stop_kind if stop_kind in ROW_KINDS else 'event'
                try:
                    self.record.write(kind, note=stop_msg, t_move_start=clk.time(),
                                      **{k: v for k, v in self._base_cols().items() if k in POINTS_COLUMNS})
                except Exception:
                    pass
            try:
                daq.end()
            except KeyboardInterrupt:
                interrupted = True
                try:
                    daq.end()
                except Exception:
                    pass
            except Exception as e:
                res.warnings.append(f"DAQ end failed: {e!r}")
                if status == 'complete':
                    status = 'failed'
            try:
                self.record.write('run_end', t_move_start=clk.time(), note=f"status={status}",
                                  **{k: v for k, v in self._base_cols().items() if k in POINTS_COLUMNS})
            except Exception:
                pass
            self._confirm_label(res, daq)
            res.t_end = clk.time()
            res.status, res.stop_kind, res.stop_reason = status, stop_kind, stop_msg
            res.rows = self.record.n_rows
            if res.point_times:
                res.s_per_point_median = float(statistics.median(res.point_times))
            self.record.close(status, res.t_end, t_start=res.t_start)
        finally:
            self.running = False
            self.plan = None
        if status == 'aborted':
            set1 = d.get(self.profile.vernier_pv)
            set2 = d.get(self.profile.k_pv)
            msg = (f"ABORTED {res.scan_id} run {res.label} at point {res.n_done}/{res.n_points} "
                   f"(Ctrl+C); DCCM left at {d.dccm_setpoint_eV():.2f} eV, SET1 {set1}, SET2 {set2}")
        elif status == 'failed':
            msg = f"FAIL {res.scan_id} run {res.label}: {stop_kind}: {stop_msg}"
        else:
            msg = f"DONE {res.summary()}"
        d.post(msg, tag=plan.kind, run=run)
        if res.components:
            self.print("time per point: median {} s; mean DCCM move {:.1f} s, requests/subscan "
                       "{:.1f} s, dwell {:.1f} s; plan {:.1f} s".format(
                           'n/a' if res.s_per_point_median is None else f"{res.s_per_point_median:.1f}",
                           res.components.get('dccm_move_s', 0.0), res.components.get('request_s', 0.0),
                           res.components.get('dwell_s', 0.0), res.estimate.get('s_per_point', 0.0)))
        for cb in list(self.on_scan_end):
            try:
                cb(res)
            except Exception as e:
                res.warnings.append(f"scan-end callback failed: {e!r}")
        if interrupted:
            raise KeyboardInterrupt

    def _confirm_label(self, res: ScanResult, daq) -> None:
        """Run number still unconfirmed at the run end (logbook lag, get_run failure): read
        it once more and rename the points record / subscan log if it differs (M4)."""
        try:
            if not (daq.record and not daq.run_confirmed):
                return
            run = daq.confirm_run(tries=1)
            self.record.sidecar.update(run_confirmed=daq.run_confirmed, run_note=daq.run_note or None)
            if run is None or run == res.run:
                return
            note = f"run label {res.label} -> {run} (DAQ run number read after the run began)"
            self.record.relabel(run, note)
            slog = getattr(self, '_slog', None)
            if slog is not None:
                new = slog.path.with_name(f"{self.record.stem}_subscans.jsonl")
                if slog.path.exists() and not new.exists():
                    os.rename(slog.path, new)
                slog.path = new
                res.subscan_log = str(new)
            res.run, res.label = run, str(run)
            res.points_csv, res.sidecar = str(self.record.csv_path), str(self.record.json_path)
            res.warnings.append(note)
            self.print(f"WARNING {note}")
        except KeyboardInterrupt:
            raise
        except Exception as e:
            res.warnings.append(f"run number confirmation failed: {e!r}")

    def _safe_end(self, daq):
        try:
            daq.end()
        except BaseException as e:      # noqa: B036 (never leave the DAQ running on our account)
            self.print(f"WARNING DAQ end failed: {e!r}")

    def _hold_row(self, msg, t):
        if self.record is not None:
            self.record.write('hold', note=msg, t_move_start=t,
                              **{k: v for k, v in self._base_cols().items() if k in POINTS_COLUMNS})

    def _place_k(self, w: KWindow, res: ScanResult):
        def on_request(stage, tgt, rec=None):
            if stage == 'done':
                self.row('k_request', request_eV=tgt, set2_eV=tgt,
                         t_move_start=rec.get('t_write') or rec.get('t_done'),
                         t_settled=rec.get('t_done'), k_window=w.index,
                         note='' if rec.get('sent', True) else 'already requested: not sent')
                res.k_requests.append(rec)
        self.kreq.place(w.k_req_eV, on_request=on_request)

    def _sentinels(self, plan, sub, res, when, window):
        misses = []
        for e in sorted(plan.sentinels):
            e_sp = e - plan.dccm_offset_eV
            self.move_dccm(e_sp, point=-1, e_real=e, approach=True)
            m = plan.map_fn(e)
            sres = sub.run(e_sp, m, point_index=-1, e_real=e,
                           k_centre=window.centre_eV if window else None, kind_prefix='sentinel')
            miss = abs(sres.offset - m)
            misses.append(miss)
            res.subscans.append(sres)
            res.sentinels.append(dict(scan_id=res.scan_id, when=when, e_real_eV=e,
                                      offset_eV=sres.offset, map_eV=m, miss_eV=miss))
        return misses

    def _xrt_row(self, when):
        d, p = self.devices, self.profile
        try:
            vals = [d.xrt_motor_rbv(p.xrt_motors[k]) for k in ('th', 'tth', 'camy')]
            note = f"xrt {when}: th={vals[0]} tth={vals[1]} camy={vals[2]}"
            self.row('xrt', note=note)
            return vals
        except Exception:
            return None

    def _components(self, res, move_s, req_s, dwell_s):
        c = res.components
        n = res.n_done
        for k, v in (('dccm_move_s', move_s), ('request_s', req_s), ('dwell_s', dwell_s)):
            c[k] = (c.get(k, 0.0) * (n - 1) + v) / n

    def _console(self, i, n, e, sres, dt):
        if sres is None:
            self.print(f"pt {i + 1}/{n}  {e:.2f} eV  {dt:.1f} s")
            return
        st = 'ok' if sres.ok else (sres.flag or 'flag')
        self.print(f"pt {i + 1}/{n}  {e:.2f} eV  off {sres.offset:+.2f} eV  k={sres.k} "
                   f"d={sres.delta:+.2f}  {st}  {dt:.1f} s")

    def _context(self, plan: ScanPlan, run, scan_id) -> Dict[str, Any]:
        d, p = self.devices, self.profile
        try:
            lenses = d.tfs.inserted() if d.world is not None else \
                [n for n in range(2, 11) if getattr(d.tfs, f'tfs_{n:02d}').inserted]
            lens_set = ','.join(f"{n:02d}" for n in lenses)
        except Exception:
            lens_set = None
        try:
            tz = float(d.tfs.translation.position)
        except Exception:
            tz = None
        set3 = d.connected(p.seed_pv, timeout=0.5) if plan.seed_ctrl == 'independent' else False
        return dict(run=run, scan_id=scan_id, shift_id=self.shift_id, k_window=0,
                    beam_mode=plan.beam_mode, seed_ctrl=plan.seed_ctrl, subscan_mode=plan.level,
                    map_mode=int(bool(plan.map_mode)), estimator=plan.estimator,
                    tput_mon=p.throughput_monitors.get(plan.tput_mon, plan.tput_mon),
                    i0_mon=p.throughput_monitors.get(plan.i0_mon, plan.i0_mon),
                    sample=plan.sample, lens_set=lens_set, tfs_z_mm=tz, att_trans=d.att_T(),
                    att_at2l0=d.at2l0_T(), forced=int(bool(plan.forced)), _set3=set3)

    def _sidecar(self, plan: ScanPlan, res: ScanResult, run) -> Dict[str, Any]:
        p = self.profile
        if self._profile_sha is None:
            try:
                self._profile_sha = p.sha256()
            except Exception:
                self._profile_sha = None
        side = dict(
            experiment=p.experiment, run=run, scan_id=res.scan_id, shift_id=self.shift_id,
            kind=plan.kind, when=plan.when, mode=plan.mode, sample=plan.sample,
            grid=plan.grid(), plan=plan.to_json(), host=socket.gethostname(),
            clock='time.time, UTC', code=self.code,
            hutch_profile=dict(id=p.profile_id, sha256=self._profile_sha),
            constants_used=plan.constants_used, settings=plan.settings, forced=bool(plan.forced),
            k_manual=bool(plan.k_manual), k_override=plan.k_override,
            normalization_option=plan.normalization_option, t_start=res.t_start,
            daq_run_name=f"{plan.sample}_{plan.kind}_{res.scan_id}", estimate=res.estimate)
        side.update(plan.sidecar_extra)
        return side
