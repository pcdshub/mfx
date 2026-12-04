"""
Energy requests and the write interlock (02 sections 5.0, 5.2, 7.3, 7.8).

- ``VernierRequest`` writes SET1 directly (D48: never through the DCCM's combined
  energy-plus-request axes), ``put(wait=True, timeout=2.0)`` then the PV readback
  compared within 0.005 eV; a mismatch raises ``RequestError``.
- ``SeedRequest`` the same on SET3, only if SET3 exists (OPEN 2: absent on 12/4).
- ``KRequest`` writes SET2 only through ``mfx.undulator_timing.request_k(...,
  k_max=ut.K_MAX_EV)`` on live devices, with a watchdog that alerts at 60 s and
  every 60 s after (console, eLog, ``hold`` row) and records the AO805 ack/done
  times. On simulated devices the same handshake runs on the sim clock.
- ``WriteInterlock``: per-path locks ``vernier``, ``k``, ``seed``, ``dccm_insert``.
  On live devices a protected write raises ``InterlockError`` unless (a) a real
  shift window is open (``shift_active()``) and (b) the path's first-use record
  has passed, or the write is made inside that path's first-use method. Off-shift
  tests on live devices therefore can never write SET1/SET2/SET3 or insert the
  DCCM. ``force`` never opens a lock. Simulated devices bypass the interlock.
- ``insert_dccm`` / ``remove_dccm``: the insertion with the D76 attenuator rule
  and the D59 removal; ``first_use_vernier`` / ``first_use_k`` / ``first_use_seed``.

REF1/REF2 are never written (Devices.put refuses them).
"""

from __future__ import annotations

import contextlib
import logging
import math
import threading
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

FIRST_USE_METHOD = {
    'vernier': 'x.first_use_vernier()',
    'k': 'x.first_use_k()',
    'seed': 'x.first_use_seed()',
    'dccm_insert': 'x.first_use_dccm_insert()',
}
LOCK_PATHS = tuple(FIRST_USE_METHOD)

K_APPROACH_EV = 5.0          # 4.2: K always reached from below
REQUEST_TOL_EV = 0.005       # 7.3 readback match
REQUEST_FOLLOW_S = 1.0       # D8: SET1 readable < 1 s after the put
K_FIRST_USE_ACK_S = 20.0     # 5.2 pass rule
K_FIRST_USE_DONE_S = 30.0    # 5.2 pass rule (ASSUMED)
K_MAX_WAIT_LIVE_S = 600.0    # no wait forever (lead override 2); ASSUMED
K_MAX_WAIT_SIM_S = 300.0


class InterlockError(RuntimeError):
    """A protected write (SET1/SET2/SET3, DCCM insertion) refused by the 02 5.0 interlock."""


class RequestError(RuntimeError):
    """A request write did not take (readback mismatch, refused target, K manual mismatch)."""


class KRequestTimeout(RequestError):
    pass


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float('nan')


# ---------------------------------------------------------------------------
# interlock


class WriteInterlock:
    """
    Per-path write locks (02 5.0). ``live=False`` (simulated devices): every
    check passes. ``live=True``: ``check(path)`` raises InterlockError unless
    ``shift_active()`` is True and the lock is open (``open_from_first_use`` /
    ``open_lock`` with a passed first-use record) or the path's first-use method
    is running (``with interlock.first_use(path):``).
    """

    def __init__(self, live: bool, shift_active: Optional[Callable[[], bool]] = None):
        self.live = bool(live)
        self.shift_active = shift_active
        self.locks: Dict[str, Dict[str, Any]] = {p: dict(open=False) for p in LOCK_PATHS}
        self._first_use_active: set = set()

    def is_open(self, path: str) -> bool:
        return bool(self.locks[path]['open'])

    def open_lock(self, path: str, record: Dict[str, Any]) -> None:
        """Open ``path`` from a first-use record ``{passed: True, shift_id, t_utc, run, ...}``."""
        if path not in self.locks:
            raise KeyError(path)
        if not record or record.get('passed') is not True:
            raise InterlockError(f"{path} lock opens only on a passed {FIRST_USE_METHOD[path]}")
        self.locks[path] = dict(open=True, shift_id=record.get('shift_id'),
                                t_utc=record.get('t_utc'), run=record.get('run'))

    def open_from_first_use(self, first_use: Dict[str, Any]) -> List[str]:
        """Open every lock whose record in ``first_use`` (calibration JSON block or
        results/first_use.json) has ``passed: True``. Returns the paths opened."""
        opened = []
        for path in LOCK_PATHS:
            rec = (first_use or {}).get(path)
            if isinstance(rec, dict) and rec.get('passed') is True:
                self.open_lock(path, rec)
                opened.append(path)
        return opened

    def close_all(self):
        for p in LOCK_PATHS:
            self.locks[p] = dict(open=False)

    @contextlib.contextmanager
    def first_use(self, path: str):
        """Allow writes on ``path`` inside its first-use method (still needs an open shift)."""
        if self.live:
            self._need_shift(path)
        self._first_use_active.add(path)
        try:
            yield
        finally:
            self._first_use_active.discard(path)

    def _need_shift(self, path):
        ok = False
        try:
            ok = bool(self.shift_active()) if self.shift_active is not None else False
        except Exception:
            ok = False
        if not ok:
            raise InterlockError(
                f"{path} write refused: no shift window is open on live devices (D42: "
                f"off-shift tests never write SET1/SET2/SET3 or insert the DCCM)")

    def check(self, path: str) -> None:
        if not self.live:
            return
        if path not in self.locks:
            raise KeyError(path)
        self._need_shift(path)
        if path in self._first_use_active:
            return
        if not self.locks[path]['open']:
            raise InterlockError(f"{path} lock closed: {FIRST_USE_METHOD[path]} has not passed "
                                 f"(02 5.0; force=True does not open a lock)")

    def status(self) -> Dict[str, str]:
        out = {}
        for p, rec in self.locks.items():
            if not self.live:
                out[p] = 'sim (bypassed)'
            elif rec['open']:
                out[p] = f"open (proven on {rec.get('shift_id')})"
            else:
                out[p] = f"closed ({FIRST_USE_METHOD[p]})"
        return out


# ---------------------------------------------------------------------------
# SET1 / SET3


class VernierRequest:
    """
    SET1 writer (7.3). ``set(value, from_below=True)``: when the new value is
    lower than the present one, first ``value - approach_eV``, then the value.
    ``write(value, settle_s)``: one put, ``settle_s`` wait, readback check.
    Each write returns ``dict(value, t_move_start, t_settled)``.
    """

    path = 'vernier'

    def __init__(self, devices, clock=None, pv: Optional[str] = None,
                 approach_eV: float = 1.0, follow_s: float = REQUEST_FOLLOW_S,
                 tol_eV: float = REQUEST_TOL_EV):
        self.devices = devices
        self.clock = clock or devices.clock
        self.pv = pv or devices.profile.vernier_pv
        self.approach_eV = approach_eV
        self.follow_s = follow_s
        self.tol_eV = tol_eV
        self.history: List[Dict[str, Any]] = []

    def get(self) -> float:
        return _f(self.devices.get(self.pv))

    def write(self, value: float, settle_s: float = 0.0, verify: bool = True) -> Dict[str, Any]:
        value = float(value)
        if not math.isfinite(value):
            raise RequestError(f"{self.pv}: refusing non-finite request {value}")
        t0 = self.clock.time()
        self.devices.put(self.pv, value, wait=True, timeout=2.0, _path=self.path)
        if settle_s > 0:
            self.clock.sleep(settle_s)
        rb = self.get()
        if verify:
            t_end = t0 + max(self.follow_s, settle_s)
            while not (math.isfinite(rb) and abs(rb - value) <= self.tol_eV):
                if self.clock.time() >= t_end:
                    raise RequestError(f"{self.pv} write ignored: wrote {value:.3f} eV, "
                                       f"reads {rb:.3f} eV after {self.clock.time() - t0:.2f} s")
                self.clock.sleep(0.05)
                rb = self.get()
        rec = dict(value=value, readback=rb, t_move_start=t0, t_settled=self.clock.time())
        self.history.append(rec)
        return rec

    def set(self, value: float, from_below: bool = True, settle_s: float = 0.0) -> List[Dict[str, Any]]:
        value = float(value)
        recs = []
        if from_below:
            cur = self.get()
            if not math.isfinite(cur) or value < cur - 1e-9:
                recs.append(self.write(value - self.approach_eV))
        recs.append(self.write(value, settle_s=settle_s))
        return recs


class SeedRequest(VernierRequest):
    """SET3 writer (independent seed control, 6.6); only if SET3 exists."""

    path = 'seed'

    def __init__(self, devices, clock=None, pv: Optional[str] = None, **kw):
        super().__init__(devices, clock, pv or devices.profile.seed_pv, **kw)

    def exists(self, timeout: float = 2.0) -> bool:
        return self.devices.connected(self.pv, timeout=timeout)


# ---------------------------------------------------------------------------
# SET2


class _KWatch:
    """Watchdog for one K request: AO805 ack/done times and the 60 s alerts."""

    def __init__(self, kreq, target, t_write):
        self.k, self.target, self.t_write = kreq, target, t_write
        self.t_ack = None
        self.t_done = None
        self.n_alerts = 0
        self._next_alert = t_write + kreq.alert_s

    def poll(self):
        k = self.k
        now = k.clock.time()
        v = k.done()
        if v is None:
            return              # failed AO805 read: neither an ack nor done (review MINOR 5)
        if self.t_ack is None and v != k.done_value:
            self.t_ack = now
        if self.t_ack is not None and self.t_done is None and v == k.done_value:
            self.t_done = now
        if self.t_done is None and now >= self._next_alert:
            self.n_alerts += 1
            k._alert(self.target, now - self.t_write)
            self._next_alert += k.alert_s


class KRequest:
    """
    SET2 + AO805 (7.8). ``request(target)`` makes one request; ``place(k_req)``
    reaches ``k_req`` from below (k_req - 5 eV, then k_req) unless SET2 already
    holds it and was reached from below in this session; ``manual(target, ask)``
    is the K-manual rule of 5.0. ``on_hold(msg, t)`` is called with each alert
    (the scan writes a ``hold`` row).
    """

    path = 'k'

    def __init__(self, devices, clock=None, alert_s: Optional[float] = None,
                 on_hold: Optional[Callable] = None, max_wait_s: Optional[float] = None,
                 tag: str = 'k'):
        self.devices = devices
        self.clock = clock or devices.clock
        p = devices.profile
        self.pv, self.done_pv, self.done_value = p.k_pv, p.k_done_pv, p.k_done_value
        self.alert_s = p.k_alert_s if alert_s is None else float(alert_s)
        self.ack_s = p.k_ack_s
        self.same_eV = p.k_same_eV
        self.on_hold = on_hold
        self.tag = tag
        if max_wait_s is None:
            max_wait_s = K_MAX_WAIT_LIVE_S if devices.live else K_MAX_WAIT_SIM_S
        self.max_wait_s = float(max_wait_s)
        self.reached_from_below: Optional[float] = None
        self.history: List[Dict[str, Any]] = []
        self.alerts: List[str] = []

    def get(self) -> float:
        return _f(self.devices.get(self.pv))

    def done(self):
        v = self.devices.get(self.done_pv)
        try:
            return int(round(float(v)))
        except (TypeError, ValueError):
            return None

    def _alert(self, target, elapsed):
        msg = (f"K REQUEST {target:.1f} eV NOT DONE after {elapsed:.0f} s: "
               f"caget {self.done_pv}, call ACR")
        self.alerts.append(msg)
        try:
            self.devices.alert(msg, tag=self.tag)
        except Exception:
            print(msg)
        if self.on_hold is not None:
            try:
                self.on_hold(msg, self.clock.time())
            except Exception as e:
                logger.warning(f"hold row failed: {e!r}")

    def request(self, target: float) -> Dict[str, Any]:
        """One K request through request_k (live) or its sim-clock twin. Returns
        dict(target, sent, t_write, t_ack, t_done, ack_s, done_s, n_alerts)."""
        import mfx.undulator_timing as ut
        target = float(target)
        self.devices.interlock.check(self.path)
        if target > ut.K_MAX_EV + 1e-6:
            raise ValueError(f"K request {target:.1f} eV above k_max {ut.K_MAX_EV:.1f} eV, not sent")
        current = self.get()
        sent = not (math.isfinite(current) and abs(current - target) < self.same_eV)
        if self.devices.world is not None:
            rec = self._request_sim(target, sent)
        else:
            rec = self._request_live(ut, target, sent)
        rec['from_below'] = bool(math.isfinite(current) and target > current)
        self.history.append(rec)
        return rec

    def _request_live(self, ut, target, sent):
        t0 = self.clock.time()
        watch = _KWatch(self, target, t0)
        stop = threading.Event()
        state = dict(timed_out=False)

        def run():
            import _thread
            try:
                import epics
                epics.ca.use_initial_context()      # CA reads from this thread
            except Exception:
                pass
            while not stop.wait(0.1):
                try:
                    watch.poll()
                except Exception:
                    pass
                if self.clock.time() - t0 > self.max_wait_s:
                    if stop.is_set():       # request_k returned meanwhile: no late Ctrl+C (MINOR 6)
                        return
                    state['timed_out'] = True
                    _thread.interrupt_main()
                    return

        th = threading.Thread(target=run, name='seeded_xas_k_watch', daemon=True)
        th.start()
        try:
            self.devices._log(self.pv, target, 'put', path='k_request')     # SET2 in the write log (MINOR 12)
            ut.request_k(self.devices.k_positioner, target, k_max=ut.K_MAX_EV)
        except KeyboardInterrupt:
            if state['timed_out']:
                raise KRequestTimeout(f"K request {target:.1f} eV not done after "
                                      f"{self.max_wait_s:.0f} s; call ACR")
            raise
        finally:
            stop.set()
            th.join(timeout=1.0)
        t1 = self.clock.time()
        return dict(target=target, sent=sent, t_write=t0, t_ack=watch.t_ack,
                    t_done=watch.t_done or t1, ack_s=_dt(watch.t_ack, t0),
                    done_s=t1 - t0, n_alerts=watch.n_alerts)

    def _request_sim(self, target, sent):
        """request_k semantics on the sim clock (undulator_timing.py:99-172)."""
        import mfx.undulator_timing as ut
        clk = self.clock
        poll = 0.1
        t_call = clk.time()
        if not sent:
            watch = _KWatch(self, target, t_call)
            while self.done() != self.done_value:
                clk.sleep(poll)
                watch.poll()
                if clk.time() - t_call > self.max_wait_s:
                    raise KRequestTimeout(f"K request {target:.1f} eV not done")
            return dict(target=target, sent=False, t_write=None, t_ack=None,
                        t_done=clk.time(), ack_s=None, done_s=clk.time() - t_call, n_alerts=0)
        since = None                       # K_READY_S hold-off
        while True:
            if self.done() == self.done_value:
                since = clk.time() if since is None else since
                if clk.time() - since >= ut.K_READY_S:
                    break
            else:
                since = None
            clk.sleep(poll)
            if clk.time() - t_call > self.max_wait_s:
                raise KRequestTimeout("previous K request never finished")
        self.devices.put(self.pv, target, wait=True, timeout=2.0, _path=self.path)
        t0 = clk.time()
        watch = _KWatch(self, target, t0)
        while watch.t_ack is None:
            clk.sleep(poll)
            watch.poll()
            if watch.t_ack is None and clk.time() - t0 > self.ack_s:
                raise RuntimeError(f"AO805 stayed 1 for {self.ack_s:.0f} s after the K request to "
                                   f"{target:.1f} eV; the listener did not act on it. Check K "
                                   f"with ACR before taking data.")
        while watch.t_done is None:
            clk.sleep(poll)
            watch.poll()
            if clk.time() - t0 > self.max_wait_s:
                raise KRequestTimeout(f"K request {target:.1f} eV not done after "
                                      f"{self.max_wait_s:.0f} s; call ACR")
        return dict(target=target, sent=True, t_write=t0, t_ack=watch.t_ack, t_done=watch.t_done,
                    ack_s=watch.t_ack - t0, done_s=watch.t_done - t0, n_alerts=watch.n_alerts)

    def place(self, k_req: float, approach_eV: float = K_APPROACH_EV,
              on_request: Optional[Callable] = None) -> List[Dict[str, Any]]:
        """K placement at scan start (7.2): none if SET2 already holds k_req and was
        reached from below here; else k_req - approach_eV, then k_req."""
        k_req = float(k_req)
        cur = self.get()
        if (self.reached_from_below is not None and abs(self.reached_from_below - k_req) < self.same_eV
                and math.isfinite(cur) and abs(cur - k_req) < self.same_eV):
            return []
        out = []
        for tgt in (k_req - approach_eV, k_req):
            if on_request is not None:
                on_request('start', tgt)
            rec = self.request(tgt)
            out.append(rec)
            if on_request is not None:
                on_request('done', tgt, rec)
        self.reached_from_below = k_req
        return out

    def manual(self, target: float, ask: Callable[[str], str]) -> Dict[str, Any]:
        """K-manual rule (5.0, D52): no SET2 write; ACR sets ``target`` by hand."""
        print(f"K lock closed: ask ACR to set the K request (SET2) to {target:.1f} eV by hand "
              f"(approach from below: {target - K_APPROACH_EV:.1f} eV first, then {target:.1f} eV).")
        ans = str(ask(f"Type yes when ACR confirms SET2 = {target:.1f} eV and done: ")).strip().lower()
        if ans != 'yes':
            raise RequestError("K manual: not confirmed (answer was not 'yes')")
        cur, done = self.get(), self.done()
        if not math.isfinite(cur) or abs(cur - target) > self.same_eV:
            raise RequestError(f"K manual: SET2 reads {cur:.2f} eV, wanted {target:.2f} eV "
                               f"(> {self.same_eV} eV apart)")
        if done == 0:
            raise RequestError("K manual: AO805 reads 0 (K still moving)")
        self.reached_from_below = target
        return dict(target=target, set2=cur, ao805=done, k_manual=True, t=self.clock.time())


def _dt(t, t0):
    return None if t is None else t - t0


# ---------------------------------------------------------------------------
# DCCM insertion (D76) and removal (D59)


def insert_dccm(devices, clock=None, timeout: Optional[float] = None, poll_s: float = 0.2,
                first_use: bool = False) -> Dict[str, Any]:
    """
    Insert the DCCM with the attenuation as found and set the MFX attenuator to 1
    at the first poll that reads IN (D76). No attenuator write precedes the insert.
    State already IN: no insert command, no lock needed; the attenuator still goes
    to 1. ``first_use=True`` runs inside ``interlock.first_use('dccm_insert')``.

    Returns dict(passed, state_in, sent_insert, time_to_in_s, states, att_mfx_before,
    att_mfx_at_in, att_mfx_after, att_to_1_s, att_ok, att_at2l0, wave8_before,
    wave8_after, reason).
    """
    clock = clock or devices.clock
    p = devices.profile
    timeout = p.dccm_insert_timeout_s if timeout is None else float(timeout)
    out: Dict[str, Any] = dict(passed=False, state_in=False, sent_insert=False, states=[],
                               att_mfx_at_in=None, att_mfx_after=None, att_to_1_s=None,
                               att_ok=False, reason='')
    state0 = devices.dccm_state()
    if state0 is None:
        out['reason'] = 'DCCM state unreadable: refused'
        return out
    out['att_mfx_before'] = devices.att_T()
    out['att_at2l0'] = devices.at2l0_T()
    out['wave8_before'] = devices.wave8_xy()
    t0 = clock.time()
    if state0 != 'IN':
        if first_use:
            with devices.interlock.first_use('dccm_insert'):
                devices._dccm_insert_cmd()
        else:
            devices._dccm_insert_cmd()
        out['sent_insert'] = True
    states = out['states']
    while True:
        s = devices.dccm_state()
        if not states or states[-1][1] != s:
            states.append((clock.time() - t0, s))
        if s == 'IN':
            break
        if clock.time() - t0 > timeout:
            out['reason'] = (f"DCCM not IN after {timeout:g} s (last state {s}): insert from the "
                             f"DCCM/PMPS screen, confirm IN on the screen and by the DG1/DG2 drop, "
                             f"then run x.dccm_in() (it sets the attenuator to 1); log the code "
                             f"fault for PCDS controls")
            return out
        clock.sleep(poll_s)
    t_in = clock.time()
    out['state_in'] = True
    out['time_to_in_s'] = t_in - t0
    T = devices.att_T()
    out['att_mfx_at_in'] = T
    att_timeout = p.att_mfx_move_timeout_s
    if not (math.isfinite(T) and T >= p.att_mfx_open_min):
        try:
            devices.set_att(1.0, wait=True, timeout=att_timeout)
        except Exception as e:
            out['reason'] = f"att(1) failed: {e!r}"
        while True:
            T = devices.att_T()
            if math.isfinite(T) and T >= p.att_mfx_open_min:
                break
            if clock.time() - t_in > att_timeout:
                break
            clock.sleep(poll_s)
    out['att_mfx_after'] = T
    out['att_ok'] = bool(math.isfinite(T) and T >= p.att_mfx_open_min)
    if out['att_ok']:
        out['att_to_1_s'] = clock.time() - t_in
    else:
        out['reason'] = (f"MFX attenuator at {T:.3g} with the DCCM IN: set it to 1 (att(1) or the "
                         f"attenuator screen) before any step (D70)")
    out['wave8_after'] = devices.wave8_xy()
    out['passed'] = out['state_in'] and out['att_ok']
    return out


def remove_dccm(devices, clock=None, att_t: float = 1e-2, timeout: Optional[float] = None,
                poll_s: float = 0.2) -> Dict[str, Any]:
    """
    D59 removal core of x.dccm_out(): MFX attenuator to min(present, att_t) (never
    raised), refuse if it then reads above 2 x att_t, ``dccm.remove()``, poll OUT.
    State already OUT: no command. Unreadable state: refused.
    Returns dict(passed, sent_remove, states, time_to_out_s, att_before, att_after,
    wave8_before, wave8_after, reason).
    """
    clock = clock or devices.clock
    p = devices.profile
    timeout = p.dccm_insert_timeout_s if timeout is None else float(timeout)
    out: Dict[str, Any] = dict(passed=False, sent_remove=False, states=[], reason='')
    s0 = devices.dccm_state()
    if s0 is None:
        out['reason'] = 'DCCM state unreadable: refused'
        return out
    if s0 == 'OUT':
        out.update(passed=True, reason='already OUT: no command sent')
        return out
    out['wave8_before'] = devices.wave8_xy()
    T = devices.att_T()
    out['att_before'] = T
    target = min(T, float(att_t)) if math.isfinite(T) else float(att_t)
    if not math.isfinite(T) or T > target * (1 + 1e-9):
        devices.set_att(target, wait=True)
    T2 = devices.att_T()
    out['att_after'] = T2
    if not math.isfinite(T2) or T2 > 2.0 * float(att_t):
        out['reason'] = f"attenuator reads {T2:.1e}, not <= {2 * att_t:.1e}: DCCM left in"
        return out
    t0 = clock.time()
    devices.dccm_remove_cmd()
    out['sent_remove'] = True
    while True:
        s = devices.dccm_state()
        if not out['states'] or out['states'][-1][1] != s:
            out['states'].append((clock.time() - t0, s))
        if s == 'OUT':
            break
        if clock.time() - t0 > timeout:
            out['reason'] = ("remove from the DCCM/PMPS screen and confirm OUT on the screen and "
                             "by the DG1/DG2 jump")
            return out
        clock.sleep(poll_s)
    out['time_to_out_s'] = clock.time() - t0
    out['wave8_after'] = devices.wave8_xy()
    out['passed'] = True
    return out


# ---------------------------------------------------------------------------
# first use (5.2); each returns {passed, t_utc, detail}; the caller records it
# in first_use.<path> and opens the lock with devices.interlock.open_lock(path, rec)


def _ask_yes(ask, prompt) -> bool:
    try:
        return str(ask(prompt)).strip().lower() == 'yes'
    except (EOFError, KeyboardInterrupt):
        return False


def _tput(devices, seconds=1.0):
    p = devices.profile
    r = devices.read_mean(p.throughput_monitors[p.throughput_default], p.gas_detector_pv, seconds)
    return dict(ratio=r['ratio'], gd=r['norm'], ok=r['ok'])


def first_use_vernier(devices, ask, delta_eV: float = 1.0, follow_s: float = 1.0,
                      clock=None) -> Dict[str, Any]:
    """SET1 + delta and back (from_below=False, smallest move first). Opens no lock itself
    on failure; on pass opens the ``vernier`` lock."""
    clock = clock or devices.clock
    p = devices.profile
    rec: Dict[str, Any] = dict(passed=False, t_utc=clock.iso(), detail={})
    d = rec['detail']
    if not _ask_yes(ask, "First use of SET1 (vernier): ACR informed, beam on? Type yes: "):
        d['reason'] = 'not confirmed'
        return rec
    d['dccm_state'] = devices.dccm_state()
    if d['dccm_state'] != 'IN':
        print("WARNING: DCCM not IN: the throughput response is not visible; readback rule still holds")
    vr = VernierRequest(devices, clock, follow_s=follow_s)
    try:
        with devices.interlock.first_use('vernier'):
            v0 = vr.get()
            d['set1_start'] = v0
            d['ref1'] = _f(devices.get(p.ref_pvs_never_write[0]))
            d['ao805_before'] = devices.get(p.k_done_pv)
            d['tput_before'] = _tput(devices)
            w1 = vr.write(v0 + delta_eV)
            d['ao805_after_up'] = devices.get(p.k_done_pv)
            d['tput_up'] = _tput(devices)
            w2 = vr.write(v0)
            d['ao805_after_back'] = devices.get(p.k_done_pv)
            d['tput_after'] = _tput(devices)
            d['follow_s'] = [w1['t_settled'] - w1['t_move_start'], w2['t_settled'] - w2['t_move_start']]
    except RequestError as e:
        d['reason'] = str(e)
        return rec
    gd_ok = all(_f(d[k]['gd']) >= p.gd_min_mJ for k in ('tput_before', 'tput_up', 'tput_after'))
    d['gd_ok'] = gd_ok
    d['ao805_toggled'] = d['ao805_after_up'] != d['ao805_before']
    rec['passed'] = bool(gd_ok)
    if not gd_ok:
        d['reason'] = 'gas detector below gd_min_mJ (beam off?)'
    if rec['passed']:
        devices.interlock.open_lock('vernier', rec)
    return rec


def first_use_k(devices, ask, acr_list=None, target: Optional[float] = None,
                clock=None, kreq: Optional[KRequest] = None) -> Dict[str, Any]:
    """
    One SET2 request one list step above SET2 (P22d), or to ``target``; a target
    below SET2 is reached from below (two requests). Pass per request: AO805 leaves 1
    within 20 s and returns to 1 within 30 s. On pass opens the ``k`` lock.
    """
    import mfx.undulator_timing as ut
    clock = clock or devices.clock
    p = devices.profile
    rec: Dict[str, Any] = dict(passed=False, t_utc=clock.iso(), detail={})
    d = rec['detail']
    acr = tuple(acr_list) if acr_list is not None else tuple(p.acr_list_request)
    if acr_list is None:
        print(f"WARNING: ACR list {acr} is the request, not ACR's confirmation")
    lo, hi, step, kmax = acr
    ut.set_acr_list(lo, hi, step, k_max=kmax)
    d['acr_list_eV'] = [lo, hi, step]
    d['k_max_eV'] = ut.K_MAX_EV
    kreq = kreq or KRequest(devices, clock)
    set2 = kreq.get()
    d['set2_start'] = set2
    allowed = ut.acr_list()
    if target is None:
        idx = int(math.floor((set2 - lo) / step + 1e-6)) + 1
        target = round(lo + idx * step, 1)
        if target - set2 < p.k_same_eV:
            target = round(target + step, 1)
    target = float(target)
    d['target'] = target
    problems = []
    if abs(target - set2) < p.k_same_eV:
        problems.append(f"target {target:.1f} eV equals SET2 (request_k would skip it; AO805 "
                        f"would not toggle)")
    if round(target, 1) not in set(float(x) for x in allowed):
        problems.append(f"target {target:.1f} eV off the ACR list")
    if target > ut.K_MAX_EV + 1e-6:
        problems.append(f"target {target:.1f} eV above the K cap {ut.K_MAX_EV:.1f} eV")
    if problems:
        d['reason'] = '; '.join(problems) + ". Use x.first_use_k(target=<list point>)"
        return rec
    if not _ask_yes(ask, f"First use of SET2: one K request {set2:.1f} -> {target:.1f} eV. "
                         f"ACR informed, beam on? Type yes: "):
        d['reason'] = 'not confirmed'
        return rec
    targets = [target] if target > set2 else [target - K_APPROACH_EV, target]
    d['requests'] = []
    try:
        with devices.interlock.first_use('k'):
            for tgt in targets:
                r = kreq.request(tgt)
                d['requests'].append(r)
    except Exception as e:
        d['reason'] = f"{type(e).__name__}: {e}"
        return rec
    ok = True
    for r in d['requests']:
        ack, done = r.get('ack_s'), r.get('done_s')
        if ack is None or ack > K_FIRST_USE_ACK_S or done is None or done > K_FIRST_USE_DONE_S:
            ok = False
    d['dead_band'] = None
    try:
        if devices.world is None:
            d['dead_band'] = ut.read_deadband(timeout=0.5)
    except Exception:
        pass
    kreq.reached_from_below = target
    rec['passed'] = ok
    if not ok:
        d['reason'] = 'AO805 ack > 20 s or done > 30 s'
    if ok:
        devices.interlock.open_lock('k', rec)
    return rec


def first_use_seed(devices, ask, delta_eV: float = 1.0, follow_s: float = 1.0,
                   clock=None) -> Dict[str, Any]:
    """SET3 (5.2): absent -> {passed: None, detail: 'absent'} and no write; present ->
    +delta and back after yes, plus ACR confirmation; on pass opens the ``seed`` lock."""
    clock = clock or devices.clock
    sr = SeedRequest(devices, clock, follow_s=follow_s)
    if not sr.exists(timeout=2.0):
        print("SET3 absent: coupled seed control")
        return dict(passed=None, t_utc=clock.iso(), detail='absent')
    rec: Dict[str, Any] = dict(passed=False, t_utc=clock.iso(), detail={})
    d = rec['detail']
    if not _ask_yes(ask, "First use of SET3: seed crystal in, ACR on the phone? Type yes: "):
        d['reason'] = 'not confirmed'
        return rec
    try:
        with devices.interlock.first_use('seed'):
            v0 = sr.get()
            d['set3_start'] = v0
            d['tput_before'] = _tput(devices)
            sr.write(v0 + delta_eV)
            d['tput_up'] = _tput(devices)
            sr.write(v0)
            d['tput_after'] = _tput(devices)
    except RequestError as e:
        d['reason'] = str(e)
        return rec
    if not _ask_yes(ask, "ACR confirms the seed crystal moved and returned? Type yes: "):
        d['reason'] = 'ACR did not confirm the seed crystal move'
        return rec
    rec['passed'] = True
    devices.interlock.open_lock('seed', rec)
    return rec
