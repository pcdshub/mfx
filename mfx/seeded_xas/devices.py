"""
Devices container (02 sections 2, 10): live devices built from a hutch profile,
or simulated ones, behind one interface; and the ``Clock``.

Every module of the package takes ``devices`` and ``clock`` as arguments and
reaches hardware only through this object:

    dev = Devices.from_profile(MFX_PROFILE, live=True)     # hutch python
    dev = Devices.simulated('nominal')                     # tests, x.dry_run()
    dev.get(pv); dev.put(pv, value)                        # CA (protected PVs refused)
    dev.read_mean(signal_pv, norm_pv, seconds)             # CA-callback mean + counts
    dev.move_dccm(e_sp_eV, timeout)                        # dccm.energy.move, settle
    dev.dccm_state(); dev.att_T(); dev.set_att(T); dev.pp_open(); dev.pp_close()
    dev.post(msg, tag, run)                                # eLog
    dev.writes                                             # write log [{t, target, value, kind}]

Hardware packages (epics, ophyd, pcdsdevices, mfx.dccm, psdaq, hutch_python)
are imported lazily inside the live builders, never at module import.
SET1/SET2/SET3 and the DCCM insertion are written only through
``requests.py`` (``VernierRequest``, ``KRequest``, ``SeedRequest``,
``insert_dccm``), which hold the write interlock (02 5.0); ``Devices.put``
refuses those PVs from anywhere else, and refuses REF1/REF2, the raw DCCM PVs
and the Kohzu motors always.
"""

from __future__ import annotations

import logging
import math
import threading
import time as _time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np

from .profile import MFX_PROFILE, HutchProfile

logger = logging.getLogger(__name__)


class DeviceError(RuntimeError):
    pass


class DCCMTimeout(DeviceError):
    """The DCCM energy move did not finish within its timeout."""


class Clock:
    """Real clock: ``time()`` (host time.time, UTC s), ``sleep(s)``, ``iso(t)``."""

    simulated = False

    def time(self) -> float:
        return _time.time()

    def sleep(self, s: float) -> None:
        if s > 0:
            _time.sleep(s)

    def iso(self, t: Optional[float] = None) -> str:
        t = self.time() if t is None else t
        return datetime.fromtimestamp(t, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


# ---------------------------------------------------------------------------
# mean reads


def mean_result(raw: Dict[str, Any], norm_min: float, min_updates: int,
                norm_pv: Optional[str] = None) -> Dict[str, Any]:
    """Post-process a raw CA mean (signal, norm, n_signal, n_norm): ratio, ok, flagged."""
    sig = raw.get('signal', float('nan'))
    nrm = raw.get('norm', float('nan')) if norm_pv else float('nan')
    out = dict(signal=_f(sig), norm=_f(nrm), n_signal=int(raw.get('n_signal', 0)),
               n_norm=int(raw.get('n_norm', 0)), t_start=raw.get('t_start'),
               t_end=raw.get('t_end'), ok=True, reason='', few_updates=False)
    few = out['n_signal'] < min_updates or (norm_pv is not None and out['n_norm'] < min_updates)
    if few:
        out['few_updates'] = True
        out['reason'] = (f"fewer than {min_updates} CA updates in the window "
                         f"(signal {out['n_signal']}, norm {out['n_norm']})")
    out['ratio'] = out['signal']
    if norm_pv is not None:
        if not math.isfinite(out['norm']) or out['norm'] < norm_min:
            out.update(ok=False, ratio=float('nan'),
                       reason=f"{norm_pv} {out['norm']:.3g} < {norm_min:g}: no beam")
        elif not math.isfinite(out['signal']):
            out.update(ok=False, ratio=float('nan'), reason='no signal update')
        else:
            out['ratio'] = out['signal'] / out['norm']
    elif not math.isfinite(out['signal']):
        out.update(ok=False, reason='no signal update')
    return out


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float('nan')


class CAMeanReader:
    """
    Live mean of a signal PV and a normalization PV over a time window from CA
    monitor callbacks (camonitor style), whatever the update rate: every update
    received in the window is averaged and counted. A PV with no update in the
    window gets one direct read so a value exists, and the read is flagged
    (``few_updates``) when either PV delivered fewer than ``min_updates``.
    """

    def __init__(self, signal_pv, norm_pv, clock, norm_min=0.02, min_updates=2,
                 timeout=2.0, epics_mod=None):
        epics = epics_mod
        if epics is None:
            import epics  # noqa: F811 (lazy hardware import)
        self.clock = clock
        self.signal_pv, self.norm_pv = signal_pv, norm_pv
        self.norm_min, self.min_updates = norm_min, min_updates
        self._lock = threading.Lock()
        self._pvs = {'signal': epics.PV(signal_pv, auto_monitor=True)}
        if norm_pv:
            self._pvs['norm'] = epics.PV(norm_pv, auto_monitor=True)
        for name, pv in self._pvs.items():
            if not pv.wait_for_connection(timeout=timeout):
                raise DeviceError(f"{pv.pvname} ({name}) not connected in {timeout:g} s")
        self._buf: Dict[str, List[float]] = {k: [] for k in self._pvs}
        self._open = False
        for name, pv in self._pvs.items():
            pv.add_callback(self._make_cb(name))

    def _make_cb(self, name):
        def cb(value=None, **kw):
            if self._open and value is not None:
                with self._lock:
                    self._buf[name].append(float(value))
        return cb

    def read(self, seconds=1.0) -> Dict[str, Any]:
        with self._lock:
            for k in self._buf:
                self._buf[k] = []
        t0 = self.clock.time()
        self._open = True
        try:
            while self.clock.time() - t0 < seconds:
                self.clock.sleep(min(0.05, max(0.0, seconds - (self.clock.time() - t0))))
        finally:
            self._open = False
        with self._lock:
            vals = {k: list(v) for k, v in self._buf.items()}
        raw = dict(t_start=t0, t_end=self.clock.time())
        for k, pv in self._pvs.items():
            v = vals[k]
            raw['n_' + k] = len(v)
            if not v:
                try:
                    g = pv.get(use_monitor=False, timeout=0.5)
                    v = [float(g)] if g is not None else []
                except Exception:
                    v = []
            raw[k] = float(np.mean(v)) if v else float('nan')
        return mean_result(raw, self.norm_min, self.min_updates, self.norm_pv)

    def close(self):
        for pv in self._pvs.values():
            try:
                pv.clear_callbacks()
                pv.disconnect()
            except Exception:
                pass


class SimMeanReader:
    def __init__(self, world, signal_pv, norm_pv, norm_min=0.02, min_updates=2):
        self.world = world
        self.signal_pv, self.norm_pv = signal_pv, norm_pv
        self.norm_min, self.min_updates = norm_min, min_updates

    def read(self, seconds=1.0) -> Dict[str, Any]:
        raw = self.world.mean(self.signal_pv, self.norm_pv, seconds)
        return mean_result(raw, self.norm_min, self.min_updates, self.norm_pv)

    def close(self):
        pass


# ---------------------------------------------------------------------------
# live CA backend


class PyEpicsCA:
    """caget/caput with explicit timeouts (ophyd 1.10 lacks the later timeout fixes, 10 item 9)."""

    CONNECTION_TIMEOUT_S = 1.0      # pyepics default is 5 s per call on a dead PV (review M2)
    DEAD_CACHE_S = 5.0              # a PV that did not connect is not searched again for 5 s

    def __init__(self, epics_mod=None, clock=None):
        if epics_mod is None:
            import epics as epics_mod
        self.epics = epics_mod
        self._now = clock.time if clock is not None else _time.monotonic
        self._dead: Dict[str, float] = {}

    def _is_connected(self, pv) -> bool:
        try:
            return bool(self.epics.get_pv(pv, connect=False).connected)
        except Exception:
            return False

    def _skip_dead(self, pv) -> bool:
        """True while ``pv`` is in the not-connected cache (and still not connected)."""
        t = self._dead.get(pv)
        if t is None:
            return False
        if self._now() < t and not self._is_connected(pv):
            return True
        self._dead.pop(pv, None)
        return False

    def _mark(self, pv, result):
        if result is None and not self._is_connected(pv):
            self._dead[pv] = self._now() + self.DEAD_CACHE_S
            logger.warning(f"{pv} not connected (cached as dead for {self.DEAD_CACHE_S:g} s)")

    def get(self, pv, timeout=1.0, as_string=False):
        if self._skip_dead(pv):
            return None
        v = self.epics.caget(pv, timeout=timeout, as_string=as_string,
                             connection_timeout=min(float(timeout), self.CONNECTION_TIMEOUT_S))
        self._mark(pv, v)
        return v

    def put(self, pv, value, wait=True, timeout=2.0):
        if self._skip_dead(pv):
            raise DeviceError(f"caput {pv} = {value}: PV not connected (searched in the last "
                              f"{self.DEAD_CACHE_S:g} s)")
        ok = self.epics.caput(pv, value, wait=wait, timeout=timeout,
                              connection_timeout=self.CONNECTION_TIMEOUT_S)
        self._mark(pv, ok)
        if ok is None or ok is False or (isinstance(ok, int) and not isinstance(ok, bool) and ok < 0):
            raise DeviceError(f"caput {pv} = {value} failed (returned {ok!r}: not connected or "
                              f"put timeout)")
        return ok

    def connected(self, pv, timeout=2.0):
        p = self.epics.PV(pv)
        return bool(p.wait_for_connection(timeout=timeout))


def _call_nowait(obj, cmd):
    try:
        getattr(obj, cmd)(wait=False)
    except TypeError:
        getattr(obj, cmd)()
    except Exception as e:
        logger.warning(f"{cmd} failed: {e!r}")


def _hutch_ns(name):
    """Beamline object from the hutch-python namespace, falling back to mfx.beamline / mfx.db."""
    try:
        from IPython import get_ipython
        ip = get_ipython()
        if ip is not None and name in ip.user_ns:
            return ip.user_ns[name]
    except ImportError:
        pass
    try:
        import mfx.beamline as bl
        if hasattr(bl, name):
            return getattr(bl, name)
    except Exception as e:
        logger.warning(f"mfx.beamline import failed: {e!r}")
    import mfx.db as db
    if name == 'crl1' and not hasattr(db, 'crl1'):
        return getattr(db, 'mfx_prefocus')      # 10 item 11
    return getattr(db, name)


def check_dccm(dccm) -> List[str]:
    """Problems with the DCCM object (D47, T0.3): class from mfx.dccm, five 300 s timeouts."""
    probs = []
    mod = type(dccm).__module__
    if mod != 'mfx.dccm':
        probs.append(f"DCCM class from {mod}, not mfx.dccm (never pcdsdevices.dccm.DCCM, D47)")
    for cpt in ('energy', 'energy_with_vernier', 'energy_with_acr_status', 'crys_01', 'crys_02'):
        try:
            t = float(getattr(getattr(dccm, cpt), 'timeout'))
        except Exception as e:
            probs.append(f"dccm.{cpt}.timeout unreadable: {e!r}")
            continue
        if abs(t - 300.0) > 1e-6:
            probs.append(f"dccm.{cpt}.timeout = {t:g} s, not 300 s")
    return probs


# ---------------------------------------------------------------------------
# devices


PROTECTED = ('vernier', 'k', 'seed')

# DCCM move timeouts (B1): large or first moves use the 300 s class timeout
DCCM_LARGE_MOVE_EV = 20.0
DCCM_MIN_TIMEOUT_S = 30.0
DCCM_TIMEOUT_S_PER_EV = 1.0



def tag_list(tags) -> list:
    """'seeded_xas,note' or ['a', 'b'] -> ['seeded_xas', 'note'] (the eLog API takes a list of tags)."""
    if tags is None:
        return []
    if isinstance(tags, str):
        tags = tags.split(',')
    return [t.strip() for t in tags if t and t.strip()]


def post_elog(msg, tags=None, run=None, ns=None, expected='mfx102094727'):
    """Post to the experiment eLog via hutch-python's elog object (namespace 'elog', else mfx.db.elog,
    as experiments/102095027.py does). Raises on failure."""
    elog = None
    if ns is not None:
        try:
            elog = ns('elog')
        except Exception:
            elog = None
    if elog is None:
        try:
            from IPython import get_ipython
            ip = get_ipython()
            elog = ip.user_ns.get('elog') if ip is not None else None
        except Exception:
            elog = None
    if elog is None:
        from mfx.db import elog          # noqa: F811 (hutch-python session module)
    _check_elog_experiment(elog, expected)
    elog.post(msg=msg, tags=tag_list(tags), run=run)


_ELOG_WARNED = set()


def _check_elog_experiment(elog, expected='mfx102094727'):
    """HutchELog picks the MFX experiment that was active in the eLog when hutch-python started and
    never re-checks. Warn (once per logbook) when that is not this experiment."""
    try:
        book = str((getattr(elog, 'logbooks', {}) or {}).get('experiment'))
    except Exception:
        return
    if expected not in book and book not in _ELOG_WARNED:
        _ELOG_WARNED.add(book)
        print(f"WARNING eLog posts go to logbook {book!r}, not {expected}: hutch-python picked the experiment "
              f"active when mfx3 started. Make {expected} active in the eLog, then restart mfx3 (or "
              f"elog = elog.__class__('MFX')).")

class Devices:
    """
    One container for every device the series uses; build with
    ``Devices.from_profile(profile, live=True)`` or ``Devices.simulated(scenario)``.

    ``live`` is True only for real hardware: the write interlock (requests.py)
    is enforced only then; simulated devices bypass it (02 5.0).
    """

    def __init__(self, profile: HutchProfile, clock, live: bool, world=None,
                 namespace: Optional[Dict[str, Any]] = None, ca=None,
                 connect_timeout: float = 2.0, shift_active=None):
        from .requests import WriteInterlock
        self.profile = profile
        self.clock = clock
        self.live = bool(live)
        self.world = world
        self._ns_over = dict(namespace or {})
        self._ca = ca
        self.connect_timeout = connect_timeout
        self.writes: List[Dict[str, Any]] = world.writes if world is not None else []
        self._readers: Dict[tuple, Any] = {}
        self._obj: Dict[str, Any] = {}
        # the interlock is enforced on every non-simulated Devices, whatever ``live`` says
        self.interlock = WriteInterlock(live=(world is None), shift_active=shift_active)
        self.alerts: List[str] = []
        self._dccm_moves = 0          # DCCM moves this session (first move: 300 s timeout, B1)

    # -- builders ------------------------------------------------------------
    @classmethod
    def from_profile(cls, profile: Optional[HutchProfile] = None, live: bool = True,
                     clock=None, namespace: Optional[Dict[str, Any]] = None, ca=None,
                     connect_timeout: float = 2.0, check_dccm_class: bool = True,
                     shift_active=None) -> 'Devices':
        """
        Live devices. Objects come from ``namespace`` (tests: a fake layer), else
        from the hutch-python namespace / mfx.db, built on first use. ``ca`` is
        the CA backend (default pyepics with 2 s timeouts). With
        ``check_dccm_class`` the DCCM is built now and must be ``mfx.dccm.DCCM``
        with the five 300 s timeouts (T0.3), else DeviceError.
        ``shift_active`` is a callable that returns True while a real shift
        window is open; the interlock refuses every protected write when it
        is missing or False (02 5.0).
        """
        dev = cls(profile or MFX_PROFILE, clock or Clock(), live, namespace=namespace,
                  ca=ca, connect_timeout=connect_timeout, shift_active=shift_active)
        if check_dccm_class:
            probs = check_dccm(dev.dccm)
            if probs:
                raise DeviceError("DCCM check failed: " + "; ".join(probs))
        return dev

    @classmethod
    def simulated(cls, scenario: str = 'nominal', profile: Optional[HutchProfile] = None,
                  clock=None, seed: int = 0, **world_kw) -> 'Devices':
        """
        Simulated devices (sim.SimWorld) on a SimClock. ``world_kw``: dccm='OUT'|'IN',
        beam='sase'|'seeded', att=<T>, set2=<eV>, results_home=<dir>.
        The profile gets sim names for the fields Tier 1 has not filled (XRT
        foil positions, AMI export PVs) so every step can run.
        """
        from .sim import SimClock, SimWorld
        prof = profile or MFX_PROFILE
        fill = {}
        motor = not prof.xrt_filter_pv            # motor mode: degrees on STEP:XRT1:446 (M8)
        if prof.xrt_fe_foil_position is None:
            fill['xrt_fe_foil_position'] = 87.0 if motor else 'Fe'
        if prof.xrt_foil_out_position is None:
            fill['xrt_foil_out_position'] = 0.0 if motor else 'OUT'
        if prof.ami_subscan_center_pv is None:
            base = 'SIM:AMI:ana:subscan:data:'
            fill.update(ami_subscan_center_pv=base + 'subscan_center',
                        ami_subscan_seq_pv=base + 'subscan_seq',
                        ami_subscan_dccm_pv=base + 'subscan_dccm',
                        ami_subscan_ok_pv=base + 'subscan_ok')
        if fill:
            prof = prof.with_changes(**fill)
        clock = clock or SimClock()
        world = SimWorld(scenario, clock=clock, seed=seed, profile=prof, **world_kw)
        world.ami.configure(prof.ami_subscan_center_pv, prof.ami_subscan_seq_pv,
                            prof.ami_subscan_dccm_pv, prof.ami_subscan_ok_pv)
        return cls(prof, clock, live=False, world=world)

    @property
    def simulated_world(self):
        return self.world

    # -- object lookup -------------------------------------------------------
    def ns(self, name: str):
        """Live hutch-python object by name (namespace override first)."""
        if name in self._ns_over:
            return self._ns_over[name]
        if name not in self._obj:
            self._obj[name] = _hutch_ns(name)
        return self._obj[name]

    @property
    def ca(self):
        if self._ca is None:
            self._ca = PyEpicsCA()
        return self._ca

    # -- logging -------------------------------------------------------------
    def _log(self, target, value, kind, **extra):
        if self.world is not None:
            return          # sim objects log their own writes
        rec = dict(t=self.clock.time(), target=target, value=value, kind=kind)
        rec.update(extra)
        self.writes.append(rec)

    def post(self, msg: str, tag: Optional[str] = None, run=None, quiet: bool = False) -> Optional[str]:
        """Print and post to the eLog (tag 'seeded_xas' + step tag). Never raises.
        Returns None when posted, else the failure reason (also printed)."""
        if not quiet:
            print(msg)
        tags = self.profile.elog_tag if not tag else (
            tag if tag.startswith(self.profile.elog_tag) else f"{self.profile.elog_tag},{tag}")
        try:
            if self.world is not None:
                self.world.elog.post(msg, tags=tags, run=run)
            else:
                post_elog(msg, tags=tag_list(tags), run=run, ns=self.ns, expected=self.profile.experiment)
            return None
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            print(f"WARNING eLog post failed ({err}); the note is in the calibration record only")
            logger.warning(f"elog post failed: {e!r}")
            return err

    def alert(self, msg: str, tag: Optional[str] = None, run=None) -> None:
        bar = '!' * 72
        print(f"{bar}\n{msg}\n{bar}")
        self.alerts.append(msg)
        self.post(msg, tag=tag, run=run)

    # -- CA --------------------------------------------------------------------
    def get(self, pv: str, default=None, timeout: float = 1.0, as_string: bool = False):
        """Read a PV; ``default`` on any failure (logged)."""
        try:
            if self.world is not None:
                v = self.world.get(pv)
            else:
                v = self.ca.get(pv, timeout=timeout, as_string=as_string)
            return default if v is None else v
        except Exception as e:
            logger.debug(f"get {pv} failed: {e!r}")
            return default

    def connected(self, pv: str, timeout: Optional[float] = None) -> bool:
        timeout = self.connect_timeout if timeout is None else timeout
        try:
            if self.world is not None:
                return self.world.connected(pv)
            return self.ca.connected(pv, timeout=timeout)
        except Exception:
            return False

    def _protected_path(self, pv: str) -> Optional[str]:
        p = self.profile
        return {p.vernier_pv: 'vernier', p.k_pv: 'k', p.seed_pv: 'seed'}.get(pv)

    def put(self, pv: str, value, wait: bool = True, timeout: float = 2.0,
            _path: Optional[str] = None) -> None:
        """Write an existing PV (D35). SET1/SET2/SET3 only from requests.py (``_path``);
        REF1/REF2, raw DCCM PVs, Kohzu motors never."""
        from .requests import InterlockError
        p = self.profile
        if pv in p.ref_pvs_never_write:
            raise InterlockError(f"{pv} is never written (D35)")
        if pv in (p.dccm_cmd, p.dccm_state_cmd, p.dccm_state_cmd + ':SET') or \
                pv.startswith('MFX:HRA:MMS') or \
                pv in p.seer_crystal_motors:
            raise InterlockError(f"{pv} is not written by this code (dccm.energy.move / "
                                 f"insert / remove only; Kohzu motors never, OPEN 11)")
        path = self._protected_path(pv)
        if path is not None:
            if _path != path:
                raise InterlockError(f"{pv} is written only through requests.py "
                                     f"({path} request object, 02 5.0)")
            self.interlock.check(path)
        if self.world is not None:
            self.world.put(pv, value, wait=wait, timeout=timeout)
            return
        self._log(pv, value, 'put')
        self.ca.put(pv, value, wait=wait, timeout=timeout)

    def check_connections(self, pvs, timeout: Optional[float] = None) -> List[str]:
        """Names of the PVs that do not connect within ``timeout`` (2 s default, 10 item 9)."""
        return [pv for pv in pvs if pv and not self.connected(pv, timeout=timeout)]

    def ca_rate(self, pv: str, seconds: float = 5.0) -> float:
        """CA monitor updates per second of ``pv`` over ``seconds``."""
        if self.world is not None:
            self.clock.sleep(seconds)
            return float(self.world.ca_rate(pv))
        r = self.mean_reader(pv, None).read(seconds)
        return r['n_signal'] / max(seconds, 1e-6)

    def mean_reader(self, signal_pv: str, norm_pv: Optional[str] = 'default'):
        """Reader with ``read(seconds) -> dict(signal, norm, ratio, n_signal, n_norm, ok,
        reason, few_updates, t_start, t_end)``. ``norm_pv='default'`` = gas detector."""
        if norm_pv == 'default':
            norm_pv = self.profile.gas_detector_pv
        key = (signal_pv, norm_pv)
        if key not in self._readers:
            mn = self.profile.gd_min_mJ
            mu = self.profile.ca_min_updates_per_read
            if self.world is not None:
                self._readers[key] = SimMeanReader(self.world, signal_pv, norm_pv, mn, mu)
            else:
                self._readers[key] = CAMeanReader(signal_pv, norm_pv, self.clock, mn, mu,
                                                  timeout=self.connect_timeout)
        return self._readers[key]

    def read_mean(self, signal_pv: str, norm_pv: Optional[str] = 'default',
                  seconds: float = 1.0) -> Dict[str, Any]:
        return self.mean_reader(signal_pv, norm_pv).read(seconds)

    # -- DCCM ----------------------------------------------------------------
    @property
    def dccm(self):
        if self.world is not None:
            return self.world.dccm
        if 'dccm' in self._ns_over:
            return self._ns_over['dccm']
        if 'dccm' not in self._obj:
            from mfx.dccm import DCCM      # lazy; never pcdsdevices.dccm.DCCM (D47)
            d = DCCM(self.profile.dccm_prefix, name='seeded_xas_dccm',
                     hutch=self.profile.dccm_hutch)
            try:
                d.wait_for_connection(timeout=self.connect_timeout)
            except Exception as e:
                logger.warning(f"DCCM not fully connected in {self.connect_timeout:g} s: {e}")
            self._obj['dccm'] = d
        return self._obj['dccm']

    def dccm_state(self) -> Optional[str]:
        """'IN', 'OUT', 'MOVING' or another string from the state RBV; None if unreadable."""
        v = self.get(self.profile.dccm_state_rbv, as_string=True)
        if v is None:
            return None
        s = str(v).strip()
        up = s.upper()
        if up == self.profile.dccm_state_in.upper():
            return 'IN'
        if up == self.profile.dccm_state_out.upper():
            return 'OUT'
        return s

    def dccm_rbv_eV(self):
        """(CRYS:01, CRYS:02) EstEnergy readbacks in eV (nan if unreadable)."""
        p = self.profile
        r1 = _f(self.get(p.dccm_energy_rbv)) * 1000.0
        r2 = _f(self.get(p.dccm_energy2_rbv)) * 1000.0
        return r1, r2

    def dccm_setpoint_eV(self) -> float:
        if self.world is not None:
            return self.world.dccm.energy.setpoint_keV * 1000.0
        return _f(self.get(self.profile.dccm_cmd)) * 1000.0

    def dccm_timeout_for(self, e_sp_eV: float, timeout: Optional[float] = None) -> float:
        """
        Timeout of one DCCM move (B1). An ophyd timeout calls ``stop()`` and halts the
        PLC mid-move, so never let it be short for a long move:
        the first move of a session, a move from an unreadable setpoint, or a move
        larger than ``DCCM_LARGE_MOVE_EV`` get ``dccm_class_timeout_s`` (300 s);
        every other move gets at least 30 s + 1 s/eV of step (and at least the
        requested ``timeout`` / ``dccm_move_timeout_s``).
        """
        p = self.profile
        req = p.dccm_move_timeout_s if timeout is None else float(timeout)
        cur = self.dccm_setpoint_eV()
        if self._dccm_moves == 0 or not math.isfinite(cur):
            return max(req, p.dccm_class_timeout_s)
        step = abs(float(e_sp_eV) - cur)
        if step > DCCM_LARGE_MOVE_EV:
            return max(req, p.dccm_class_timeout_s)
        return max(req, DCCM_MIN_TIMEOUT_S + DCCM_TIMEOUT_S_PER_EV * step)

    def move_dccm(self, e_sp_eV: float, timeout: Optional[float] = None) -> Dict[str, Any]:
        """
        ``dccm.energy.move(E_sp / 1000, wait=True, timeout=dccm_move_timeout_s)`` (7.5),
        then poll the RBV every 0.05 s until |RBV - SP| < dccm_settle_tol_eV, up to
        dccm_settle_max_s. Returns dict(t_move_start, t_done, t_settled, settled,
        rbv_eV, rbv2_eV). Raises DCCMTimeout on a move timeout; PLC errors propagate.
        """
        p = self.profile
        timeout = self.dccm_timeout_for(e_sp_eV, timeout)
        t0 = self.clock.time()
        self._log(p.dccm_cmd, e_sp_eV / 1000.0, 'move', timeout=timeout)
        self._dccm_moves += 1
        try:
            self.dccm.energy.move(e_sp_eV / 1000.0, wait=True, timeout=timeout)
        except Exception as e:
            name = type(e).__name__.lower()
            if 'timeout' in name or 'timeout' in str(e).lower():
                raise DCCMTimeout(f"DCCM move to {e_sp_eV:.2f} eV not done in "
                                  f"{timeout:g} s: {e}") from e
            raise
        t_done = self.clock.time()
        t_settled, rbv, rbv2 = None, float('nan'), float('nan')
        t_end = t_done + p.dccm_settle_max_s
        while True:
            rbv, rbv2 = self.dccm_rbv_eV()
            if math.isfinite(rbv) and abs(rbv - e_sp_eV) < p.dccm_settle_tol_eV:
                t_settled = self.clock.time()
                break
            if self.clock.time() >= t_end:
                break
            self.clock.sleep(0.05)
        return dict(t_move_start=t0, t_done=t_done, t_settled=t_settled,
                    settled=t_settled is not None, rbv_eV=rbv, rbv2_eV=rbv2)

    def _dccm_insert_cmd(self):
        """Raw insert command; called only by requests.insert_dccm (interlock checked there)."""
        self.interlock.check('dccm_insert')
        self._log(self.profile.dccm_state_cmd, 'IN', 'insert')
        self.dccm.insert()

    def dccm_remove_cmd(self):
        """Removal command (x.dccm_out only; not a D42 path, no lock)."""
        self._log(self.profile.dccm_state_cmd, 'OUT', 'remove')
        self.dccm.remove()

    # -- attenuators, pulse picker -------------------------------------------
    @property
    def att(self):
        return self.world.att if self.world is not None else self.ns(self.profile.att_mfx)

    def att_T(self) -> float:
        """MFX attenuator transmission (att_mfx_trans_pv if named, else att.position)."""
        p = self.profile
        try:
            if self.world is not None:
                return float(self.world.att.position)
            if p.att_mfx_trans_pv:
                return _f(self.get(p.att_mfx_trans_pv))
            return _f(self.att.position)
        except Exception:
            return float('nan')

    def at2l0_T(self) -> float:
        """AT2L0 transmission, read only (D58, D68); nan if unknown."""
        p = self.profile
        if self.world is not None:
            return float(self.world.at2l0_T)
        if p.att_at2l0_trans_pv:
            return _f(self.get(p.att_at2l0_trans_pv))
        try:
            return _f(self.ns(p.att_at2l0).position)
        except Exception:
            return float('nan')

    def set_att(self, T: float, wait: bool = True, timeout: Optional[float] = None) -> float:
        """MFX attenuator to transmission T (callers enforce D70). Returns the readback."""
        timeout = self.profile.att_mfx_move_timeout_s if timeout is None else timeout
        if self.world is not None:
            self.world.att(T, wait=wait, timeout=timeout)
        else:
            self._log(self.profile.att_mfx_rdes_pv, float(T), 'put',
                      dccm_state=self.dccm_state(), before=self.att_T())
            self.att(T, wait=wait, timeout=timeout)
        return self.att_T()

    @property
    def pp(self):
        return self.world.pp if self.world is not None else self.ns(self.profile.pulse_picker)

    def pp_state(self) -> Optional[str]:
        try:
            return str(self.pp.position)
        except Exception:
            return None

    PP_TIMEOUT_S = 10.0

    def _pp_command(self, cmd: str, goal: str, timeout: float) -> bool:
        """
        ``pp.open`` / ``pp.close`` with wait=False in a daemon thread (pcdsdevices
        calls ``reset(wait=True)`` first, which has no timeout), then poll
        ``pp.position`` until ``goal`` within ``timeout`` (review M5/M6). True when
        reached; False (and an alert) otherwise. Never blocks longer than ``timeout``.
        """
        pp = self.pp
        box: Dict[str, Any] = {}

        def work():
            try:
                try:
                    getattr(pp, cmd)(wait=False)
                except TypeError:
                    getattr(pp, cmd)()
            except BaseException as e:      # noqa: B036
                box['e'] = e
        t0 = self.clock.time()
        th = threading.Thread(target=work, name=f'seeded_xas_pp_{cmd}', daemon=True)
        th.start()
        th.join(timeout)
        if 'e' in box:
            self.alert(f"PULSE PICKER {cmd} failed: {box['e']!r}; check the picker screen "
                       f"(mode IDLE?)", tag='pulse_picker')
            return False
        while True:
            st = self.pp_state()
            if st is not None and st.upper() == goal:
                return True
            if self.clock.time() - t0 >= timeout:
                break
            self.clock.sleep(0.1)
        self.alert(f"PULSE PICKER not {goal} {timeout:g} s after {cmd} (reads {st}; command "
                   f"{'still blocked in reset' if th.is_alive() else 'sent'}): check the picker "
                   f"screen, RESET the mode (FLIP-FLOP/BURST?)", tag='pulse_picker')
        return False

    def pp_open(self, timeout: Optional[float] = None, who: str = '') -> bool:
        """Open the pulse picker if it is not OPEN (bounded wait, alert on failure)."""
        st = self.pp_state()
        if st is not None and st.upper() == 'OPEN':
            return True
        self._log(self.profile.pulse_picker, 'OPEN', 'motor')
        ok = self._pp_command('open', 'OPEN', self.PP_TIMEOUT_S if timeout is None else timeout)
        if ok and who:
            self.post(f"pulse picker opened by {who} (was {st})", tag='pulse_picker')
        return ok

    def pp_close(self, wait: bool = False, timeout: Optional[float] = None) -> bool:
        """Close the pulse picker; with ``wait`` poll until CLOSED (bounded, alert on failure)."""
        self._log(self.profile.pulse_picker, 'CLOSED', 'motor')
        if not wait:
            pp = self.pp
            th = threading.Thread(target=lambda: _call_nowait(pp, 'close'), daemon=True,
                                  name='seeded_xas_pp_close')
            th.start()
            th.join(self.PP_TIMEOUT_S if timeout is None else timeout)
            return True
        return self._pp_command('close', 'CLOSED', self.PP_TIMEOUT_S if timeout is None else timeout)

    # -- other devices (steps use these) -------------------------------------
    @property
    def tfs(self):
        return self.world.tfs if self.world is not None else self.ns(self.profile.tfs_object)

    @property
    def xrt(self):
        return self.world.xrt if self.world is not None else self.ns('xrtspec')

    @property
    def fee_slits(self):
        """FEE power slits SL1L0 (hutch-python sl1l0: pcdsdevices PowerSlits, prefix SL1L0:POWER) or the sim; None
        when the session has no such object."""
        if self.world is not None:
            return self.world.fee_slits
        try:
            return self.ns('sl1l0')
        except Exception:
            return None

    @property
    def zyla(self):
        """ZylaLine (energy_calib) or its sim; read(frames) -> dict(px, fwhm_px, total, ...)."""
        if self.world is not None:
            return self.world.zyla
        if 'zyla' not in self._obj:
            from mfx.energy_calib import ZylaLine
            self._obj['zyla'] = ZylaLine(prefix=self.profile.xrt_camera)
        return self._obj['zyla']

    def camera(self, name: str):
        """Sim camera with grab(frames); live: the profile PV for the steps' camera accessor."""
        if self.world is not None:
            return self.world.cameras[name]
        return self.profile.yag_cams.get(name)

    def seer_motor(self, axis: str):
        if self.world is not None:
            return self.world.seer[axis]
        return self.ns(f'seer_{axis}') if f'seer_{axis}' in self._ns_over else None

    @property
    def daq(self):
        """DAQ control object (getState, setState, setRecord)."""
        if self.world is not None:
            return self.world.daq
        if 'daq' in self._ns_over:
            return self._ns_over['daq']
        daq = self.ns('daq')
        try:
            from psdaq.control.DaqControl import DaqControl
            daq.control = DaqControl(host=daq.control.host, platform=daq.control.platform,
                                     timeout=10000)
        except Exception as e:
            logger.warning(f"DaqControl re-create failed, using the existing control: {e!r}")
        return daq.control

    GET_RUN_TIMEOUT_S = 10.0

    def get_run(self, timeout: Optional[float] = None) -> Optional[int]:
        """Last run number of the experiment (mfx.macros.get_run(station=0)). The logbook
        HTTP call has no timeout of its own: it runs in a daemon thread and DeviceError is
        raised after ``timeout`` (10 s) or on any failure (review M4)."""
        if self.world is not None:
            return self.world.daq.get_run()
        if 'get_run' in self._ns_over:
            fn = self._ns_over['get_run']
        else:
            from mfx.macros import get_run as _gr
            st = self.profile.daq_station
            fn = lambda: _gr(station=st)       # noqa: E731
        timeout = self.GET_RUN_TIMEOUT_S if timeout is None else float(timeout)
        box: Dict[str, Any] = {}

        def work():
            try:
                box['v'] = fn()
            except BaseException as e:      # noqa: B036
                box['e'] = e
        th = threading.Thread(target=work, name='seeded_xas_get_run', daemon=True)
        th.start()
        th.join(timeout)
        if th.is_alive():
            raise DeviceError(f"get_run (logbook) did not answer in {timeout:g} s")
        if 'e' in box:
            raise DeviceError(f"get_run failed: {box['e']!r}") from box['e']
        return box.get('v')

    @property
    def k_positioner(self):
        """Dedicated BeamEnergyRequestACRWait for request_k (7.8; unique ophyd name)."""
        if self.world is not None:
            return self.world.k
        if 'k_positioner' in self._ns_over:
            return self._ns_over['k_positioner']
        if 'k_positioner' not in self._obj:
            try:
                from pcdsdevices.beam_stats import BeamEnergyRequestACRWait
            except Exception as e:
                raise DeviceError(f"pcdsdevices.beam_stats import failed: {e!r}") from e
            p = self.profile
            pos = BeamEnergyRequestACRWait(name=p.k_positioner_name, prefix=p.k_positioner_prefix,
                                           acr_status_suffix=p.k_positioner_ack_suffix,
                                           pv_index=p.k_positioner_pv_index)
            try:
                pos.wait_for_connection(timeout=self.connect_timeout)
            except Exception as e:
                raise DeviceError(f"K request positioner not connected: {e}") from e
            self._obj['k_positioner'] = pos
        return self._obj['k_positioner']

    def xrt_motor_rbv(self, base: str) -> Optional[float]:
        """XRT arm motor readback. ``xrt_motors`` holds the bases (``STEP:XRT1:442``); the
        live motor record is ``<base>:MOTR`` (readback ``<base>:MOTR.RBV``, Step 0 facts)."""
        if self.world is not None:
            v = self.get(base)
        else:
            pv = base + '.RBV' if base.endswith(':MOTR') else base + ':MOTR.RBV'
            v = self.get(pv)
        return None if v is None else _f(v)

    def wave8_xy(self) -> Dict[str, tuple]:
        """Instant wave8 x/y (mm) of HXX, DG1, DG2."""
        out = {}
        for name, (xpv, ypv) in self.profile.wave8_xy_pvs.items():
            out[name] = (_f(self.get(xpv)), _f(self.get(ypv)))
        return out
