"""
Subscan (02 section 6; D11, D12, D13, D14): a peak search at one DCCM energy.

At each point: five request values 1 eV apart centred on the previous subscan
offset, entered from below (a write 1 eV below the window first), a ~1 s CA
mean of throughput monitor / gas detector at each (0.5 s settle first), the
3-point log-parabola estimator through the maximum and its neighbours on raw
intensity (D12; argmax selectable), one retry with the window shifted 2 eV
toward an end maximum, then ``edge_after_retry``; the request is left at the
estimated centre, approached from below.

The old code and files call this "tchk" (mfx/exafs.py); nothing here reuses it.

Pure functions (numpy only, P3 copies the estimator into AMI, T3.5):
    window(e_sp, centre_offset, n=5, step=1.0) -> list[float]
    log_parabola(t_minus, t0, t_plus) -> (delta, ok, reason)
    estimate(requests, values, method='logparabola') -> Estimate
Runner:
    Subscan(devices, clock, settings, row=None, log=None).run(e_sp, o_prev, point_index)
    Subscan.wide_search(e_sp, centre_offset, half=8.0)
Ladder (6.4): LEVELS, level_monitor(), level_preconditions(); AMI handshake (6.5): AmiExport.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

# 4.3 constants
SUBSCAN_N = 5
SUBSCAN_STEP_EV = 1.0
SUBSCAN_READ_S = 1.0
SUBSCAN_SETTLE_S = 0.5
SUBSCAN_APPROACH_EV = 1.0
SUBSCAN_RETRY_SHIFT_EV = 2.0
SUBSCAN_MAX_RETRY = 1
SUBSCAN_ESTIMATORS = ('logparabola', 'argmax')
SUBSCAN_DEFAULT_ESTIMATOR = 'logparabola'
SUBSCAN_WIDE_HALF_EV = 8.0
AMI_SUBSTEP_MIN_S = 2.0
AMI_STALE_S = 10.0
AMI_MAX_DELTA_EV = 2.5            # 6.5: fresh AMI centre used only within 2.5 eV of r_2
AMI_STALE_ALERT_N = 5             # alert after more than 5 consecutive stale points
HOLD_POLL_S = 1.0
HOLD_MAX_S = 60.0
HOLD_MAX_N = 3

LEVELS = {
    0: "hutch python, CA means, HXX:DG1:BMMON:SUM / GDET:FEE1:241:ENRC (default, option a)",
    1: "hutch python, CA means, DG1 or DG2 as throughput monitor",
    2: "AMI-II per-shot estimate via PvExport (option b), hutch python fallback, >= 2 s sub-steps",
    3: "no subscan: request from the shift's subscan map",
    4: "SASE production: SET1 follows the DCCM",
}

FLAGS = ('edge_after_retry', 'logparabola_invalid', 'wide_edge', 'no_beam', 'ami_stale',
         'ami_invalid', 'unsettled', 'few_updates', '')


# ---------------------------------------------------------------------------
# pure functions


def window(e_sp: float, centre_offset: float, n: int = SUBSCAN_N,
           step: float = SUBSCAN_STEP_EV) -> List[float]:
    """Request values r_i = e_sp + centre_offset + (i - (n-1)/2) * step, ascending."""
    half = (n - 1) / 2.0
    return [round(float(e_sp) + float(centre_offset) + (i - half) * step, 6) for i in range(n)]


def log_parabola(t_minus: float, t0: float, t_plus: float) -> Tuple[float, bool, str]:
    """
    Vertex of the parabola through (−1, ln t_minus), (0, ln t0), (+1, ln t_plus), in steps:
    delta = 0.5 (ln t- − ln t+) / (ln t- − 2 ln t0 + ln t+)   (D12)
    Returns (delta, ok, reason); invalid (any value <= 0 or not finite, or
    curvature >= 0) gives (0.0, False, 'logparabola_invalid').
    """
    vals = (t_minus, t0, t_plus)
    try:
        fv = [float(v) for v in vals]
    except (TypeError, ValueError):
        return 0.0, False, 'logparabola_invalid'
    if not all(math.isfinite(v) and v > 0 for v in fv):
        return 0.0, False, 'logparabola_invalid'
    a, b, d = (math.log(v) for v in fv)
    den = a - 2.0 * b + d
    if not den < 0:
        return 0.0, False, 'logparabola_invalid'
    delta = 0.5 * (a - d) / den
    if abs(delta) > 0.5 + 1e-12:
        # only when t0 is not the maximum; keep it bounded to the step
        delta = max(-0.5, min(0.5, delta))
    return float(delta), True, ''


@dataclass
class Estimate:
    centre: float
    k: int
    delta: float
    ok: bool
    flag: str = ''
    n_valid: int = 0


def estimate(requests: Sequence[float], values: Sequence[float],
             method: str = SUBSCAN_DEFAULT_ESTIMATOR) -> Estimate:
    """
    Estimator on one window. ``k`` = argmax over finite values. An end maximum
    returns ok=False, flag='edge' (the runner retries). 'logparabola': centre =
    r_k + delta * step; invalid -> centre = r_k, flag 'logparabola_invalid'.
    'argmax': centre = r_k. Fewer than 3 finite values: flag 'too_few'.
    """
    if method not in SUBSCAN_ESTIMATORS:
        raise ValueError(f"estimator {method!r} not in {SUBSCAN_ESTIMATORS}")
    r = np.asarray(requests, float)
    v = np.asarray(values, float)
    good = np.isfinite(v)
    n_valid = int(good.sum())
    if n_valid < 3:
        k = int(len(r) // 2)
        return Estimate(float(r[k]), k, 0.0, False, 'too_few', n_valid)
    vv = np.where(good, v, -np.inf)
    k = int(np.argmax(vv))
    if k == 0 or k == len(r) - 1:
        return Estimate(float(r[k]), k, 0.0, False, 'edge', n_valid)
    if method == 'argmax':
        return Estimate(float(r[k]), k, 0.0, True, '', n_valid)
    delta, ok, reason = log_parabola(v[k - 1], v[k], v[k + 1])
    step = float(r[k + 1] - r[k])
    if not ok:
        return Estimate(float(r[k]), k, 0.0, False, reason, n_valid)
    return Estimate(float(r[k] + delta * step), k, delta, True, '', n_valid)


def first_offset(e_real: float, frozen_table=None, d3_model=None,
                 d1: Optional[Sequence[Tuple[float, float]]] = None) -> Tuple[Optional[float], str]:
    """Window centre offset for the first point of a scan (6.1): the frozen subscan map at E,
    else the accepted D3 smooth model at E, else the D1 offset at the nearest D1 energy.
    ``frozen_table``: [{e_real_eV, offset_eV}]; ``d3_model``: fits.smooth_map model;
    ``d1``: [(e_real_eV, offset_eV)]. Returns (offset, source) or (None, '') when none exists
    (x.xanes() and the seeded x.acceptance() then refuse)."""
    if frozen_table:
        from .fits import map_lookup
        return map_lookup(frozen_table, e_real), 'frozen_map'
    if d3_model:
        from .fits import eval_map
        return eval_map(d3_model, e_real), 'd3'
    if d1:
        e0, o0 = min(d1, key=lambda eo: abs(float(eo[0]) - e_real))
        return float(o0), 'd1'
    return None, ''


# ---------------------------------------------------------------------------
# settings and results


@dataclass
class SubscanSettings:
    """What the runner needs from the session settings (5.3). Any object with these
    attribute names works (``User.settings``)."""
    subscan_level: int = 0
    tput_mon: str = 'HXX'
    estimator: str = SUBSCAN_DEFAULT_ESTIMATOR
    seed_ctrl: str = 'coupled'


@dataclass
class SubscanResult:
    requests: List[float] = field(default_factory=list)
    values: List[float] = field(default_factory=list)
    n_signal: List[int] = field(default_factory=list)
    n_norm: List[int] = field(default_factory=list)
    tries: int = 0
    k: int = -1
    delta: float = 0.0
    centre: float = float('nan')
    offset: float = float('nan')
    ok: bool = False
    flag: str = ''
    level: int = 0
    monitor: str = ''
    estimator: str = SUBSCAN_DEFAULT_ESTIMATOR
    ami_centre: Optional[float] = None
    ami_seq: Optional[int] = None
    ami_age_s: Optional[float] = None
    t_start: float = float('nan')
    t_end: float = float('nan')
    holds: int = 0
    few_updates: int = 0
    e_sp: float = float('nan')
    window_centre_offset: float = float('nan')
    kind: str = 'subscan'          # 'subscan' | 'wide' | 'sentinel'
    hp_centre: Optional[float] = None   # hutch-python estimate (level 2: the fallback)

    def to_dict(self) -> Dict[str, Any]:
        return {k: _clean(v) for k, v in asdict(self).items()}


def _clean(v):
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, (np.floating, np.integer)):
        return _clean(v.item())
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return v


def _get(obj, name, default):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


# ---------------------------------------------------------------------------
# AMI export (6.5)


class AmiExport:
    """Reader of the four AMI PvExport subscan scalars (profile 3.8): center, seq, dccm, ok.
    Live transport per ``ami_transport``: 'pva' with p4p (falls back to CA), or 'ca'."""

    def __init__(self, devices, timeout: float = 1.0):
        self.devices = devices
        p = devices.profile
        self.pvs = dict(center=p.ami_subscan_center_pv, seq=p.ami_subscan_seq_pv,
                        dccm=p.ami_subscan_dccm_pv, ok=p.ami_subscan_ok_pv)
        self.transport = p.ami_transport
        self.timeout = timeout
        self._ctx = None
        self.t_seq_change: Optional[float] = None
        self._last_seq = None

    def configured(self) -> bool:
        return all(self.pvs.values())

    def _get(self, pv):
        d = self.devices
        if d.world is None and self.transport == 'pva':
            try:
                if self._ctx is None:
                    from p4p.client.thread import Context
                    self._ctx = Context('pva')
                v = self._ctx.get(pv, timeout=self.timeout)
                return float(getattr(v, 'real', v))
            except Exception:
                pass
        v = d.get(pv, timeout=self.timeout)
        return None if v is None else float(v)

    def connected(self) -> bool:
        if not self.configured():
            return False
        return all(self._get(pv) is not None for pv in self.pvs.values())

    def read(self) -> Dict[str, Any]:
        if not self.configured():
            return dict(center=None, seq=None, dccm=None, ok=None, t=self.devices.clock.time())
        out = {k: self._get(pv) for k, pv in self.pvs.items()}
        now = self.devices.clock.time()
        out['t'] = now
        if out['seq'] is not None:
            out['seq'] = int(out['seq'])
            if self._last_seq is None or out['seq'] != self._last_seq:
                if self._last_seq is not None:
                    self.t_seq_change = now
                self._last_seq = out['seq']
        out['age_s'] = None if self.t_seq_change is None else now - self.t_seq_change
        return out


# ---------------------------------------------------------------------------
# ladder (6.4)


def level_monitor(level: int, tput_mon: str, profile) -> str:
    """Throughput monitor label used at ``level``: the stored monitor at 0-2 (profile default
    means level 0, any other means 1)."""
    if level in (0, 1, 2):
        return tput_mon or profile.throughput_default
    return ''


def level_preconditions(level: int, devices, tput_mon: Optional[str] = None,
                        has_map: bool = False, beam_mode: str = 'seeded',
                        measure_rate: bool = True, rate_s: float = 5.0) -> List[str]:
    """Unmet code preconditions of ladder ``level`` (02 5.3 / 6.4); empty = allowed."""
    p = devices.profile
    unmet = []
    if level not in LEVELS:
        return [f"level {level} not in 0-4"]
    if level in (0, 1):
        mon = tput_mon or (p.throughput_default if level == 0 else p.throughput_fallback)
        if measure_rate:
            for pv in (p.throughput_monitors[mon], p.gas_detector_pv):
                rate = devices.ca_rate(pv, rate_s)
                if rate < p.ca_min_updates_per_s:
                    unmet.append(f"{pv} {rate:.1f} CA updates/s < {p.ca_min_updates_per_s:g}")
    elif level == 2:
        ami = AmiExport(devices)
        if not ami.configured():
            unmet.append("AMI subscan export PVs not named in the profile (ami_subscan_*_pv, P3)")
        elif not ami.connected():
            unmet.append("AMI subscan export PVs not connected")
    elif level == 3:
        if not has_map:
            unmet.append("no accepted subscan map of this shift (frozen map or D3)")
    elif level == 4:
        if beam_mode != 'sase':
            unmet.append("level 4 is SASE production: x.beam_mode('sase')")
    return unmet


# ---------------------------------------------------------------------------
# log (6.7)


class SubscanLog:
    """results/shift_<id>/subscan/run<NNNN>_subscans.jsonl, one line per subscan."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.n = 0

    def append(self, result: SubscanResult, **ctx) -> None:
        d = result.to_dict()
        d.update({k: _clean(v) for k, v in ctx.items()})
        with open(self.path, 'a') as f:
            f.write(json.dumps(d) + '\n')
            f.flush()
        self.n += 1


# ---------------------------------------------------------------------------
# runner (6.2)


class Subscan:
    """
    One subscan per call (02 6.2 steps 2-10; the scan engine does the DCCM move
    before and the production dwell after).

    ``settings``: object with ``subscan_level``, ``tput_mon``, ``estimator``,
    ``seed_ctrl`` (SubscanSettings or User.settings). ``row(kind, **cols)``
    writes a points-record row (ScanEngine.row); ``log`` a SubscanLog.
    Requests go through VernierRequest (coupled) or SeedRequest (independent).
    """

    def __init__(self, devices, clock=None, settings=None, row: Optional[Callable] = None,
                 log: Optional[SubscanLog] = None, ami: Optional[AmiExport] = None):
        from .requests import SeedRequest, VernierRequest
        self.devices = devices
        self.clock = clock or devices.clock
        self.settings = settings if settings is not None else SubscanSettings()
        self.row = row or (lambda kind, **cols: None)
        self.log = log
        self.ami = ami if ami is not None else AmiExport(devices)
        seed = _get(self.settings, 'seed_ctrl', 'coupled') == 'independent'
        self.req = SeedRequest(devices, self.clock) if seed else VernierRequest(devices, self.clock)
        self.read_s = SUBSCAN_READ_S
        self.settle_s = SUBSCAN_SETTLE_S
        self.n_stale_run = 0
        self.stale_alerted = False
        self.on_alert: Optional[Callable] = None

    # -- helpers -------------------------------------------------------------
    @property
    def level(self) -> int:
        return int(_get(self.settings, 'subscan_level', 0))

    @property
    def monitor(self) -> str:
        return _get(self.settings, 'tput_mon', None) or self.devices.profile.throughput_default

    @property
    def estimator(self) -> str:
        return _get(self.settings, 'estimator', SUBSCAN_DEFAULT_ESTIMATOR) or SUBSCAN_DEFAULT_ESTIMATOR

    def _sub_read_s(self) -> float:
        return max(self.read_s, AMI_SUBSTEP_MIN_S) if self.level == 2 else self.read_s

    def _read(self, seconds):
        p = self.devices.profile
        mpv = p.throughput_monitors[self.monitor]
        r = self.devices.read_mean(mpv, p.gas_detector_pv, seconds)
        if not r['ok']:          # GD below gd_min_mJ (or no update): repeated once
            r2 = self.devices.read_mean(mpv, p.gas_detector_pv, seconds)   # repeated once
            r2['repeated'] = True
            r = r2
        return r

    def _hold(self, ctx) -> bool:
        """Beam-loss hold: wait for GD > gd_min_mJ (1 s polls, up to 60 s). True when back."""
        p = self.devices.profile
        t0 = self.clock.time()
        self.row('hold', t_move_start=t0, note='beam-loss hold: gas detector below '
                 f'{p.gd_min_mJ} mJ', **ctx)
        while self.clock.time() - t0 < HOLD_MAX_S:
            r = self.devices.read_mean(p.gas_detector_pv, None, HOLD_POLL_S)
            if math.isfinite(r['signal']) and r['signal'] > p.gd_min_mJ:
                return True
        return False

    def _outside(self, r_i, centre_req, e_real, k_centre):
        if k_centre is None or e_real is None:
            return ''
        e_line = e_real + (r_i - centre_req)
        return 'outside_k_window' if abs(e_line - k_centre) > 40.0 + 1e-9 else ''

    # -- main ------------------------------------------------------------------
    def run(self, e_sp: float, o_prev: float, point_index: int = -1,
            e_real: Optional[float] = None, k_centre: Optional[float] = None,
            kind_prefix: str = 'subscan', row_extra: Optional[Dict[str, Any]] = None) -> SubscanResult:
        """Subscan at DCCM setpoint ``e_sp`` with window centre offset ``o_prev``.
        ``kind_prefix='sentinel'`` writes sentinel_step/sentinel_center rows."""
        ctx = dict(point=point_index, e_real_eV=e_real, dccm_sp_eV=e_sp)
        ctx.update(row_extra or {})
        step_kind = 'sentinel_step' if kind_prefix == 'sentinel' else 'subscan_step'
        centre_kind = 'sentinel_center' if kind_prefix == 'sentinel' else 'set_center'
        res = SubscanResult(level=self.level, monitor=self.devices.profile.throughput_monitors[self.monitor],
                            estimator=self.estimator, t_start=self.clock.time(), e_sp=float(e_sp),
                            kind='sentinel' if kind_prefix == 'sentinel' else 'subscan')
        c = float(o_prev)
        tries = 0
        holds = 0
        level = self.level
        seq0 = None
        sub_s = self._sub_read_s()
        centre = None
        while True:
            r = window(e_sp, c)
            res.window_centre_offset = c
            if level == 2:
                a = self.ami.read()
                seq0 = a.get('seq')
            # step 4: approach write 1 eV below the window, no read
            w = self.req.write(r[0] - SUBSCAN_APPROACH_EV)
            self.row('approach', request_eV=w['value'], t_move_start=w['t_move_start'],
                     t_settled=w['t_settled'], subscan_index=-1, subscan_try=tries,
                     note=self._outside(w['value'], e_sp + c, e_real, k_centre), **ctx)
            vals, ns, nn = [], [], []
            for i, ri in enumerate(r):
                w = self.req.write(ri, settle_s=self.settle_s)
                rd = self._read(sub_s)
                t_val = rd['ratio'] if rd['ok'] else float('nan')
                vals.append(t_val)
                ns.append(rd['n_signal'])
                nn.append(rd['n_norm'])
                notes = [self._outside(ri, e_sp + c, e_real, k_centre)]
                if rd.get('few_updates'):
                    res.few_updates += 1
                    notes.append('few_updates')
                if not rd['ok']:
                    notes.append('no_beam_read')
                self.row(step_kind, request_eV=ri, t_move_start=w['t_move_start'],
                         t_settled=w['t_settled'], t_step_start=rd['t_start'], t_step_end=rd['t_end'],
                         tput_mean=rd['signal'], tput_n=rd['n_signal'], gd_mean_mJ=rd['norm'],
                         gd_n=rd['n_norm'], tput_ratio=t_val, subscan_index=i + 1,
                         subscan_try=tries, note=';'.join(n for n in notes if n), **ctx)
            t_last = self.clock.time()
            res.requests, res.values, res.n_signal, res.n_norm = list(r), vals, ns, nn
            n_valid = int(np.isfinite(np.asarray(vals, float)).sum())
            if n_valid < 3:
                if holds >= HOLD_MAX_N:
                    centre, res.ok, res.flag, res.k = r[2], False, 'no_beam', 2
                    self._alert(f"subscan at {e_sp:.2f} eV: no beam after {HOLD_MAX_N} holds; "
                                f"centre left at the window centre")
                    break
                holds += 1
                self._hold(ctx)
                continue
            est = estimate(r, vals, self.estimator)
            res.k = est.k
            if est.flag == 'edge':
                if tries < SUBSCAN_MAX_RETRY:
                    c = c - SUBSCAN_RETRY_SHIFT_EV if est.k == 0 else c + SUBSCAN_RETRY_SHIFT_EV
                    tries += 1
                    continue
                centre, res.ok, res.flag = r[est.k], False, 'edge_after_retry'
                break
            centre, res.delta, res.ok, res.flag = est.centre, est.delta, est.ok, est.flag
            break
        res.tries, res.holds = tries, holds
        if res.few_updates and not res.flag:
            res.flag = 'few_updates'      # a read with < 2 CA updates (rate too low)
        res.hp_centre = float(centre)
        # level 2: AMI handshake
        if level == 2 and res.flag not in ('edge_after_retry', 'no_beam'):
            centre = self._ami_handshake(res, seq0, e_sp, r[2], t_last, centre)
        centre = float(centre)
        # step 10: centre approached from below
        w1 = self.req.write(centre - SUBSCAN_APPROACH_EV)
        w2 = self.req.write(centre, settle_s=self.settle_s)
        if level in (0, 1):
            self._ami_crosscheck(res)
        res.centre = centre
        res.offset = centre - float(e_sp)
        res.t_end = self.clock.time()
        self.row(centre_kind, request_eV=centre, t_move_start=w1['t_move_start'], t_settled=w2['t_settled'],
                 subscan_center_eV=centre, subscan_offset_eV=res.offset, subscan_delta=res.delta,
                 subscan_k=res.k, subscan_ok=int(bool(res.ok)), subscan_flag=res.flag,
                 ami_center_eV=res.ami_centre, ami_seq=res.ami_seq, ami_age_s=res.ami_age_s,
                 subscan_index=-1, subscan_try=tries, **ctx)
        return res

    def _alert(self, msg):
        if self.on_alert is not None:
            try:
                self.on_alert(msg)
                return
            except Exception:
                pass
        self.devices.alert(msg, tag='subscan')

    def _ami_handshake(self, res, seq0, e_sp, r2, t_end, hp_centre):
        fresh, a = False, {}
        deadline = t_end + AMI_STALE_S
        while True:
            a = self.ami.read()
            seq, dccm, ok = a.get('seq'), a.get('dccm'), a.get('ok')
            fresh = (seq is not None and seq0 is not None and seq > seq0 and dccm is not None
                     and abs(dccm - e_sp) < 0.05 and ok is not None and int(ok) == 1)
            if fresh or self.clock.time() >= deadline:
                break
            self.clock.sleep(0.1)
        res.ami_centre, res.ami_seq, res.ami_age_s = a.get('center'), a.get('seq'), a.get('age_s')
        if fresh and a.get('center') is not None and abs(a['center'] - r2) <= AMI_MAX_DELTA_EV:
            self.n_stale_run = 0
            return float(a['center'])
        if fresh:
            self.n_stale_run = 0
            res.flag = res.flag or 'ami_invalid'
            return hp_centre
        res.flag = res.flag or 'ami_stale'
        self.n_stale_run += 1
        if self.n_stale_run > AMI_STALE_ALERT_N and not self.stale_alerted:
            self.stale_alerted = True
            self._alert("AMI export not updating: subscan_mode(0 or 1, reason)")
        return hp_centre

    def _ami_crosscheck(self, res):
        if not self.ami.configured():
            return
        try:
            a = self.ami.read()
            res.ami_centre, res.ami_seq, res.ami_age_s = a.get('center'), a.get('seq'), a.get('age_s')
        except Exception:
            pass

    # -- wide search (6.3) -----------------------------------------------------
    def wide_search(self, e_sp: float, centre_offset: float = 0.0, half: float = SUBSCAN_WIDE_HALF_EV,
                    point_index: int = -1, e_real: Optional[float] = None,
                    k_centre: Optional[float] = None,
                    row_extra: Optional[Dict[str, Any]] = None) -> SubscanResult:
        """17 points (``centre_offset`` +- 8 eV at 1 eV) from below, argmax, then one normal
        subscan centred on it. Argmax at an end: flag 'wide_edge', ok False (caller FAILs)."""
        ctx = dict(point=point_index, e_real_eV=e_real, dccm_sp_eV=e_sp)
        ctx.update(row_extra or {})
        n = int(round(2 * half)) + 1
        r = [round(e_sp + centre_offset - half + i * 1.0, 6) for i in range(n)]
        t0 = self.clock.time()
        w = self.req.write(r[0] - SUBSCAN_APPROACH_EV)
        self.row('approach', request_eV=w['value'], t_move_start=w['t_move_start'],
                 t_settled=w['t_settled'], subscan_index=-1, subscan_try=0, note='wide_search', **ctx)
        vals = []
        for i, ri in enumerate(r):
            w = self.req.write(ri, settle_s=self.settle_s)
            rd = self._read(self.read_s)
            v = rd['ratio'] if rd['ok'] else float('nan')
            vals.append(v)
            self.row('subscan_step', request_eV=ri, t_move_start=w['t_move_start'],
                     t_settled=w['t_settled'], t_step_start=rd['t_start'], t_step_end=rd['t_end'],
                     tput_mean=rd['signal'], tput_n=rd['n_signal'], gd_mean_mJ=rd['norm'],
                     gd_n=rd['n_norm'], tput_ratio=v, subscan_index=-1, subscan_try=0,
                     note=f'wide_search {i + 1}/{n}', **ctx)
        vv = np.where(np.isfinite(vals), vals, -np.inf)
        k = int(np.argmax(vv))
        if not np.isfinite(vv[k]) or k in (0, n - 1):
            res = SubscanResult(requests=r, values=vals, k=k, centre=r[k], offset=r[k] - e_sp,
                                ok=False, flag='wide_edge', level=self.level, kind='wide',
                                monitor=self.devices.profile.throughput_monitors[self.monitor],
                                estimator='argmax', t_start=t0, t_end=self.clock.time(), e_sp=e_sp)
            return res
        res = self.run(e_sp, r[k] - e_sp, point_index=point_index, e_real=e_real,
                       k_centre=k_centre, row_extra=row_extra)
        res.kind = 'wide'
        res.t_start = t0
        return res
