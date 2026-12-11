"""
Simulated devices for the seeded XAS series (02 section 11, 05 section 6.2).

Everything here runs on a ``SimClock``: ``sleep(s)`` advances virtual time,
so a 12-minute scan simulates in well under a second. One ``SimWorld`` holds
the whole beamline state (DCCM, requests, beam, monitors, attenuator, pulse
picker, TFS, XRT, DAQ, AMI exports, cameras, SEER stages, eLog) and logs every
write in ``world.writes`` as ``{t, target, value, kind, ...}`` with ``target`` the
full PV name where one exists and ``kind`` in ``put``, ``move``, ``insert``,
``remove``, ``daq_state``, ``motor``, ``plc``.

Scenario names (comma- or plus-separated, combinable): ``nominal``,
``dccm_stuck``, ``dccm_error``, ``dccm_noisy``, ``insert_short``,
``remove_short``, ``dccm_leaves_in``, ``state_unreadable``, ``set1_ignored``,
``vernier_offset``, ``k_no_ack``, ``k_never_done``, ``no_set3``,
``peak_at_edge``, ``peak_far``, ``gd_dropout``, ``low_rate``, ``very_low_rate``,
``drift``, ``hxx_dead``, ``foil_main``, ``foil_branch``, ``xrt_moved``,
``ami_stale``, ``ami_wrong_dccm``, ``ami_not_ok``, ``daq_lost``, ``daq_error``,
``align_att``, ``pp_stuck``, ``att_stuck``, ``saturated``, ``seeded``,
``no_pp_block``, ``blade11_stuck``.

No import of epics, ophyd, pcdsdevices or hutch_python (T2.12).
"""

from __future__ import annotations

import json
import math
import os
import time as _time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

KNOWN_SCENARIOS = (
    'nominal', 'dccm_stuck', 'dccm_error', 'dccm_noisy', 'insert_short', 'remove_short',
    'dccm_leaves_in', 'state_unreadable', 'set1_ignored', 'vernier_offset', 'k_no_ack',
    'k_never_done', 'no_set3', 'peak_at_edge', 'peak_far', 'gd_dropout', 'low_rate',
    'very_low_rate', 'drift', 'hxx_dead', 'foil_main', 'foil_branch', 'xrt_moved',
    'ami_stale', 'ami_wrong_dccm', 'ami_not_ok', 'daq_lost', 'daq_error', 'align_att',
    'pp_stuck', 'att_stuck', 'saturated', 'seeded', 'no_pp_block', 'blade11_stuck',
)

LN2_4 = 4.0 * math.log(2.0)

# default start: 2026-12-04 20:00 PST (04:00 UTC on 12-05), inside the 12/4 night shift
DEFAULT_START = datetime(2026, 12, 5, 4, 0, 0, tzinfo=timezone.utc).timestamp()


class SimError(RuntimeError):
    """A simulated device refused an action (e.g. a DAQ step transition)."""


class SimTimeout(TimeoutError):
    pass


# ---------------------------------------------------------------------------
# clock


class SimClock:
    """Virtual clock: ``time()``, ``sleep(s)``, ``iso()``. ``realtime_factor`` > 0
    also sleeps real time s / factor (for watching a dry run)."""

    def __init__(self, start: Optional[float] = None, realtime_factor: float = 0.0):
        self._t = float(DEFAULT_START if start is None else start)
        self.realtime_factor = float(realtime_factor)
        self.simulated = True

    def time(self) -> float:
        return self._t

    def sleep(self, s: float) -> None:
        s = max(0.0, float(s))
        self._t += s
        if self.realtime_factor > 0:
            _time.sleep(s / self.realtime_factor)

    def iso(self, t: Optional[float] = None) -> str:
        t = self._t if t is None else t
        return datetime.fromtimestamp(t, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')

    def set(self, t: float) -> None:
        self._t = float(t)


# ---------------------------------------------------------------------------
# world


class SimWorld:
    """All simulated devices on one clock. ``world.get(pv)`` / ``world.put(pv, v)``
    serve every PV of profile 3.10 the code touches."""

    def __init__(self, scenario: str = 'nominal', clock: Optional[SimClock] = None,
                 seed: int = 0, profile=None, dccm: str = 'OUT', beam: Optional[str] = None,
                 att: float = 1.0, set2: float = 7115.5, results_home: Optional[str] = None):
        from .profile import MFX_PROFILE
        self.clock = clock or SimClock()
        self.profile = profile or MFX_PROFILE
        names = [s.strip() for s in str(scenario).replace('+', ',').split(',') if s.strip()]
        unknown = [n for n in names if n not in KNOWN_SCENARIOS]
        if unknown:
            raise ValueError(f"unknown sim scenario(s) {unknown}; known: {KNOWN_SCENARIOS}")
        self.scenario = set(names) or {'nominal'}
        self.rng = np.random.default_rng(seed)
        self.writes: List[Dict[str, Any]] = []
        self.forbidden: List[str] = []
        self.t0 = self.clock.time()
        self.results_home = results_home
        p = self.params = dict(
            k_offset_dccm=6.0, vernier_gain=1.0, dccm_offset=1.3, sase_fwhm=25.0,
            a_sase=1.0, a_seeded=3.0, pedestal=0.15, line_fwhm=1.1, noise=0.05,
            o_base=3.0, o_amp=1.0, drift_eV_per_h=0.0, jump_eV=0.0, jump_above_eV=7120.0,
            gd_mJ=2.0, gd_rel=0.10, ca_rate_hz=10.0, gd_rate_hz=10.0,
            xrt_c1=0.03, xrt_px_park=1024.0, zyla_fwhm_px=15.0,
            xrt_true_offset_deg=-1.96, xrt_rock_rms_deg=0.03, xrt_th_short_deg=0.0, xrt_tth_offset_eV=-4.5,
            foil_edge_real=7111.2, foil_jump=1.5, foil_mu_pre=0.3, foil_gamma=1.0,
            insert_s=25.0, leave_after_s=60.0, daq_lost_after_s=60.0,
            waist_offset_mm=6.0, lens_t=0.196, dg2_lens_shift_mm=0.3, ip_lens_shift_px=12.0,
            ami_latency_s=2.0)
        if 'drift' in self.scenario:
            p['drift_eV_per_h'] = 0.3
        if 'peak_at_edge' in self.scenario:
            p['jump_eV'] = 3.0
        if 'peak_far' in self.scenario:
            p['jump_eV'] = 6.5
        if 'low_rate' in self.scenario:
            p['ca_rate_hz'] = p['gd_rate_hz'] = 2.0
        if 'very_low_rate' in self.scenario:
            p['ca_rate_hz'] = p['gd_rate_hz'] = 0.5
        if 'dccm_noisy' in self.scenario:
            p['rbv_noise'] = 0.08
        self.beam_mode = beam or ('seeded' if 'seeded' in self.scenario else 'sase')
        self.pvs: Dict[str, Any] = {}
        self.dccm = SimDCCM(self, state=dccm)
        self.k = SimK(self, set2)
        v = 8.0 if 'vernier_offset' in self.scenario else 0.0
        self.set1 = SimRequestPV(self, self.profile.vernier_pv, set2 + v,
                                 ignored='set1_ignored' in self.scenario)
        self.set3 = SimRequestPV(self, self.profile.seed_pv, set2 + v,
                                 exists='no_set3' not in self.scenario)
        self.seed_ctrl = 'coupled'      # which request sets the seeded line (world truth)
        self.att = SimAtt(self, att)
        self.pp = SimPulsePicker(self)
        self.tfs = SimTFS(self)
        self.fee_slits = SimSlits(self)
        self.xrt = SimXRT(self)
        self.zyla = SimZylaLine(self)
        self.daq = SimDAQ(self)
        self.ami = SimAMI(self)
        self.elog = SimElog(self)
        self.cameras = {n: SimCamera(self, n) for n in ('DG1', 'DG2', 'IP')}
        self.seer = {ax: SimMotor(self, pv) for ax, pv in self.profile.seer_parker.items()}
        self.at2l0_T = 1.0
        self._t_dropout = None
        self._t_leave = None
        self._t_daq_lost = None
        self._t_xrt_move = None
        self.request_hist: List[tuple] = []     # (t, value, e_sp_eV, pv) SET1/SET3 writes
        # generic read-only PVs
        ref = self.profile.ref_pvs_never_write
        self.pvs[ref[0]] = set2 + v
        self.pvs[ref[1]] = set2
        self.pvs[self.profile.vernier_limit_pv] = 120.0
        self.pvs[self.profile.scan_range_pv] = 1.0
        for cam, d in self.profile.yag_exposure_pvs.items():
            for k, pv in d.items():
                if pv:
                    self.pvs[pv] = 0.01 if k == 'exposure_s' else 1.0
        for cam, pv in self.profile.color_mode_pvs.items():
            if pv:
                self.pvs[pv] = 0
        self.pvs[self.profile.xrt_exposure_pvs['exposure_s']] = 0.01

    # -- helpers -----------------------------------------------------------
    def now(self) -> float:
        return self.clock.time()

    def log_write(self, target, value, kind='put', **extra):
        rec = dict(t=self.now(), target=target, value=_jsonable(value), kind=kind)
        rec.update(extra)
        self.writes.append(rec)
        return rec

    def forbid(self, what):
        self.forbidden.append(what)
        raise SimError(f"forbidden call in the December code: {what}")

    def set_beam(self, mode: str):
        if mode not in ('sase', 'seeded'):
            raise ValueError(mode)
        self.beam_mode = mode

    # -- truth -------------------------------------------------------------
    def o_true(self, e_sp: float, t: Optional[float] = None) -> float:
        """True subscan offset (request - DCCM setpoint at the line peak)."""
        p = self.params
        t = self.now() if t is None else t
        o = p['o_base'] + p['o_amp'] * math.sin(2 * math.pi * (e_sp - 7085.0) / 150.0)
        o += p['drift_eV_per_h'] * (t - self.t0) / 3600.0
        if p['jump_eV'] and e_sp >= p['jump_above_eV']:
            o += p['jump_eV']
        return o

    def sase_centre(self, t: float) -> float:
        p = self.params
        k = self.k.effective(t)
        return k + p['k_offset_dccm'] + p['vernier_gain'] * (self.set1.value_at(t) - k)

    def transmission(self, t: float) -> float:
        """Mono throughput per mJ (HXX/GD units) at time t, before monitor gains."""
        state = self.dccm.state(t, raw=True)
        if state == 'OUT':
            return 50.0           # pink beam straight through
        e = self.dccm.actual_eV
        p = self.params
        s = math.exp(-LN2_4 * ((e - self.sase_centre(t)) / p['sase_fwhm']) ** 2)
        if self.beam_mode == 'sase':
            tt = p['a_sase'] * s
        else:
            r = self.set3.value_at(t) if self.seed_ctrl == 'independent' else self.set1.value_at(t)
            line = math.exp(-LN2_4 * ((r - e - self.o_true(e, t)) / p['line_fwhm']) ** 2)
            tt = p['a_seeded'] * (p['pedestal'] * s + (1 - p['pedestal']) * line)
        if state != 'IN':
            tt *= 0.5
        return tt

    def gd(self, t: float) -> float:
        if 'gd_dropout' in self.scenario and self._t_dropout is not None:
            if self._t_dropout <= t < self._t_dropout + 20.0:
                return 0.005
        return self.params['gd_mJ']

    def foil_T_real(self, e_real: float) -> float:
        p = self.params
        mu = p['foil_mu_pre'] + p['foil_jump'] * (
            0.5 + math.atan((e_real - p['foil_edge_real']) / p['foil_gamma']) / math.pi)
        return math.exp(-mu)

    def e_real(self) -> float:
        return self.dccm.actual_eV + self.params['dccm_offset']

    def monitor_value(self, name: str, t: float) -> float:
        """Noise-free monitor sum at time t (HXX, DG1, DG2 in a.u.)."""
        tt = self.transmission(t) * self.gd(t)
        if name == 'HXX':
            return 0.0 if 'hxx_dead' in self.scenario else 1000.0 * tt
        att = self.att.position_at(t)
        foil = 1.0
        if 'foil_main' in self.scenario and self.xrt.foil_in():
            foil = self.foil_T_real(self.e_real())
        if name == 'DG1':
            return 800.0 * tt * att * foil
        if name == 'DG2':
            lens = self.params['lens_t'] if self.tfs.inserted() else 1.0
            return 600.0 * tt * att * lens * foil
        raise KeyError(name)

    def monitor_name(self, pv: str) -> Optional[str]:
        for name, mpv in self.profile.throughput_monitors.items():
            if pv == mpv:
                return name
        return None

    # -- events triggered by the DAQ -----------------------------------------
    def on_run_start(self):
        t = self.now()
        if 'gd_dropout' in self.scenario and self._t_dropout is None:
            self._t_dropout = t + 30.0
        if 'dccm_leaves_in' in self.scenario and self._t_leave is None:
            self._t_leave = t + self.params['leave_after_s']
        if 'daq_lost' in self.scenario and self._t_daq_lost is None:
            self._t_daq_lost = t + self.params['daq_lost_after_s']
        if 'xrt_moved' in self.scenario and self._t_xrt_move is None:
            self._t_xrt_move = t + 30.0

    # -- CA ------------------------------------------------------------------
    def ca_rate(self, pv: str) -> float:
        if pv == self.profile.gas_detector_pv:
            return self.params['gd_rate_hz']
        if self.monitor_name(pv):
            return self.params['ca_rate_hz']
        return 1.0

    def connected(self, pv: str) -> bool:
        if pv == self.profile.seed_pv:
            return self.set3.exists
        try:
            self.get(pv)
            return True
        except KeyError:
            return False

    def get(self, pv: str):
        t = self.now()
        p = self.profile
        if pv == p.vernier_pv:
            return self.set1.get()
        if pv == p.seed_pv:
            return self.set3.get()
        if pv == p.k_pv:
            return self.k.set2
        if pv == p.k_done_pv:
            return self.k.ao805(t)
        if pv == p.dccm_state_rbv:
            return self.dccm.state(t)
        if pv in (p.dccm_energy_rbv, p.dccm_energy2_rbv):
            return self.dccm.rbv_keV(second=(pv == p.dccm_energy2_rbv))
        if pv in (p.dccm_cmd, p.dccm_cmd_rbv):
            return self.dccm.energy.setpoint_keV
        if pv == p.dccm_done:
            return 0
        if pv == p.dccm_plc_state:
            return 0
        if pv == p.dccm_error:
            return 1 if 'dccm_error' in self.scenario else 0
        if pv == p.gas_detector_pv:
            return self.gd(t) * (1 + self.params['gd_rel'] * self.rng.standard_normal())
        name = self.monitor_name(pv)
        if name:
            return self.monitor_value(name, t) * (1 + 0.1 * self.rng.standard_normal())
        for name, (xpv, ypv) in p.wave8_xy_pvs.items():
            if pv in (xpv, ypv):
                return self.position(name, 'x' if pv == xpv else 'y')
        if p.xrt_filter_pv and pv == p.xrt_filter_pv:
            return self.xrt.filter_position(t)
        if pv == p.xrt_filter_motor + ':MOTR.RBV':
            return self.xrt.filter_rbv_deg(t)
        if pv == p.xrt_filter_motor + ':MOTR':
            return self.xrt.filter_sp_deg()
        if pv in p.xrt_motors.values():
            return self.xrt.motor(pv)
        if pv == p.xrt_max_pv:
            return self.zyla.max_adu()
        if pv == p.xrt_total_pv:
            return self.zyla.read(1, sleep=False)['total']
        if pv == p.att_mfx_rdes_pv:
            return self.att.T
        if p.att_mfx_trans_pv and pv == p.att_mfx_trans_pv:
            return self.att.position
        if p.att_at2l0_trans_pv and pv == p.att_at2l0_trans_pv:
            return self.at2l0_T
        for ax, m in self.seer.items():
            if pv in (m.pvname, m.pvname + '.RBV', m.pvname + '.VAL'):
                return m.position
        ami = self.ami.pv_value(pv)
        if ami is not None:
            return ami
        if pv in self.pvs:
            return self.pvs[pv]
        raise KeyError(f"sim PV {pv} not modelled")

    def put(self, pv: str, value, wait: bool = True, timeout: float = 2.0):
        p = self.profile
        if pv in p.ref_pvs_never_write:
            self.forbid(f"write to {pv} (REF PVs are never written, D35)")
        if pv == p.vernier_pv:
            return self.set1.put(value)
        if pv == p.seed_pv:
            return self.set3.put(value)
        if pv == p.k_pv:
            return self.k.put(value)
        if pv in p.seer_crystal_motors or pv.startswith('MFX:HRA:MMS'):
            self.forbid(f"write to {pv} (Kohzu motors never moved, OPEN 11)")
        if pv in (p.dccm_cmd, p.dccm_state_cmd):
            self.forbid(f"raw write to {pv}: use dccm.energy.move / insert / remove")
        for ax, m in self.seer.items():
            if pv in (m.pvname, m.pvname + '.VAL'):
                return m.mv(value)
        if p.xrt_filter_pv and pv == p.xrt_filter_pv:
            return self.xrt.filter_move(value, wait=wait)
        if pv in (p.xrt_filter_motor + ':MOTR', p.xrt_filter_motor + ':MOTR.VAL'):
            return self.xrt.filter_move(float(value), wait=wait)
        if pv in p.xrt_motors.values():
            return self.xrt.set_motor(pv, value)
        self.log_write(pv, value, 'put')
        self.pvs[pv] = value

    # -- positions ---------------------------------------------------------
    def position(self, name: str, axis: str) -> float:
        base = {'HXX': 0.10, 'DG1': -0.20, 'DG2': 0.30}[name] * (1 if axis == 'x' else -0.5)
        if self.dccm.state(self.now(), raw=True) == 'IN':
            base += 0.05
        if name == 'DG2' and axis == 'x' and self.tfs.inserted():
            base += self.params['dg2_lens_shift_mm']
        base += self.pvs.get(f'_sim_shift_{name}_{axis}', 0.0)
        return base + 0.005 * self.rng.standard_normal()

    # -- mean reads ----------------------------------------------------------
    def mean(self, signal_pv: str, norm_pv: Optional[str], seconds: float) -> Dict[str, Any]:
        """CA-mean read over ``seconds`` (advances the clock). Same dict as MeanReader.read."""
        t0 = self.now()
        self.clock.sleep(seconds)
        out = dict(t_start=t0, t_end=self.now())
        for key, pv in (('signal', signal_pv), ('norm', norm_pv)):
            if pv is None:
                continue
            rate = self.ca_rate(pv)
            n = int(math.floor(rate * seconds + self.rng.uniform(0, 1)))
            if n <= 0:
                out[key], out['n_' + key] = float('nan'), 0
                continue
            ts = t0 + (np.arange(n) + self.rng.uniform(0, 1)) / max(rate, 1e-9)
            ts = np.clip(ts, t0, t0 + seconds)
            if pv == self.profile.gas_detector_pv:
                vals = np.array([self.gd(t) for t in ts])
                val = float(np.mean(vals)) * (1 + 0.01 * self.rng.standard_normal())
            else:
                name = self.monitor_name(pv)
                if name is None:
                    vals = np.array([float(self.get(pv)) for _ in ts])
                    val = float(np.mean(vals))
                else:
                    vals = np.array([self.monitor_value(name, t) for t in ts])
                    noise = self.params['noise'] / math.sqrt(max(seconds, 1e-3))
                    val = float(np.mean(vals)) * (1 + noise * self.rng.standard_normal())
            out[key], out['n_' + key] = val, n
        return out


def _jsonable(v):
    if isinstance(v, (np.floating, np.integer)):
        return v.item()
    return v


# ---------------------------------------------------------------------------
# DCCM


class SimForbiddenAxis:
    def __init__(self, world, name):
        self._world, self._name = world, name

    def move(self, *a, **k):
        self._world.forbid(f"dccm.{self._name}.move")

    def set(self, *a, **k):
        self._world.forbid(f"dccm.{self._name}.set")

    def put(self, *a, **k):
        self._world.forbid(f"dccm.{self._name}.put")


class SimDCCMEnergy:
    """mfx.dccm DCCMEnergy look-alike: ``move(keV, wait, timeout)`` with the PLC timing of 02 11."""

    DEFAULT_MOVE_TIMEOUT = 300.0

    def __init__(self, dccm, e_eV=7122.0):
        self._d = dccm
        self.setpoint_keV = e_eV / 1000.0
        self.timeout = 300.0
        self.moves: List[Dict[str, Any]] = []

    @property
    def position(self) -> float:
        return self._d.rbv_keV()

    def move(self, keV, wait=True, timeout=None):
        w = self._d.world
        target = float(keV)
        if not (4.0 <= target <= 25.0):
            raise ValueError(f"DCCM energy {target} keV outside 4-25 keV")
        timeout = self.timeout if timeout is None else float(timeout)
        w.log_write(w.profile.dccm_cmd, target, 'move', timeout=timeout,
                    dccm_state=self._d.state(w.now(), raw=True))
        t0 = w.now()
        de = abs(target * 1000.0 - self._d.actual_eV)
        self.setpoint_keV = target
        if 'dccm_error' in w.scenario:
            raise RuntimeError("DCCM PLC reports an error (sim Error_RBV)")
        if 'dccm_stuck' in w.scenario:
            w.clock.sleep(timeout)
            raise SimTimeout(f"DCCM move to {target:.5f} keV: Done_RBV never high in {timeout:g} s")
        dt = min(1.0 + 0.4 * de, 5.0)
        w.clock.sleep(dt)
        self._d.actual_eV = target * 1000.0
        self.moves.append(dict(t0=t0, t1=w.now(), keV=target, dE=de))
        return SimStatus(True)


class SimStatus:
    def __init__(self, success=True):
        self.success = success
        self.done = True

    def wait(self, timeout=None):
        return None


class SimDCCM:
    def __init__(self, world: SimWorld, state='OUT', e_eV=7122.0):
        self.world = world
        self.actual_eV = float(e_eV)
        self.energy = SimDCCMEnergy(self, e_eV)
        self.crys_01 = self.energy
        self.crys_02 = SimDCCMEnergy(self, e_eV)
        self.energy_with_vernier = SimForbiddenAxis(world, 'energy_with_vernier')
        self.energy_with_acr_status = SimForbiddenAxis(world, 'energy_with_acr_status')
        self._state0 = state
        self._cmd = None            # (t, 'IN'|'OUT')
        self._from_state = state
        self.commands: List[tuple] = []

    def force_state(self, state: str):
        """Test helper: set the insertion state now (no command, no log)."""
        self._state0, self._cmd, self._from_state = state, None, state

    def state(self, t=None, raw=False) -> Optional[str]:
        w = self.world
        t = w.now() if t is None else t
        if not raw and 'state_unreadable' in w.scenario:
            return None
        if self._cmd is None:
            s = self._state0
        else:
            tc, target = self._cmd
            short = ('insert_short' in w.scenario and target == 'IN') or \
                    ('remove_short' in w.scenario and target == 'OUT')
            if target == self._from_state:
                s = target
            elif short or t < tc + w.params['insert_s']:
                s = 'MOVING'
            else:
                s = target
        if s == 'IN' and w._t_leave is not None and t >= w._t_leave:
            s = 'MOVING'
        return s

    def _command(self, target):
        w = self.world
        self._from_state = self.state(raw=True)
        self._cmd = (w.now(), target)
        self.commands.append((w.now(), target))

    def insert(self, *a, **k):
        w = self.world
        w.log_write(w.profile.dccm_state_cmd, 'IN', 'insert', att_T=w.att.position)
        self._command('IN')
        return SimStatus(True)

    def remove(self, *a, **k):
        w = self.world
        w.log_write(w.profile.dccm_state_cmd, 'OUT', 'remove', att_T=w.att.position)
        self._command('OUT')
        return SimStatus(True)

    def rbv_keV(self, second=False) -> float:
        w = self.world
        sig = w.params.get('rbv_noise', 0.01)
        e = self.actual_eV + sig * w.rng.standard_normal() + (0.01 if second else 0.0)
        return e / 1000.0


# ---------------------------------------------------------------------------
# requests


class SimRequestPV:
    """SET1 / SET3: put -> value readable after 0.1-0.5 s (D8 < 1 s)."""

    def __init__(self, world, pvname, value, ignored=False, exists=True):
        self.world, self.pvname = world, pvname
        self.hist = [(-1e18, float(value))]      # (t_ready, value)
        self.ignored, self.exists = ignored, exists
        self.puts: List[tuple] = []

    def value_at(self, t) -> float:
        v = self.hist[0][1]
        for tr, val in self.hist:
            if tr <= t:
                v = val
            else:
                break
        return v

    def get(self):
        if not self.exists:
            raise SimTimeout(f"{self.pvname} not connected (absent)")
        return self.value_at(self.world.now())

    def put(self, value):
        w = self.world
        if not self.exists:
            raise SimTimeout(f"{self.pvname} not connected (absent)")
        value = float(value)
        w.log_write(self.pvname, value, 'put')
        self.puts.append((w.now(), value))
        w.request_hist.append((w.now(), value, w.dccm.energy.setpoint_keV * 1000.0, self.pvname))
        w.clock.sleep(0.05)                       # put with callback
        if self.ignored:
            return
        delay = float(w.rng.uniform(0.1, 0.5))
        self.hist.append((w.now() - 0.05 + delay, value))
        self.hist.sort(key=lambda x: x[0])


class SimK:
    """SET2 + AO805: ack (AO805 -> 0) 0.3 s after the write, done after 11.5 s (p 0.87),
    17.5 s (0.11) or 24 s (0.02); SASE centre moves to the new K 7.5 s after the write."""

    def __init__(self, world, set2):
        self.world = world
        self.set2 = float(set2)
        self._k_eff = [(-1e18, float(set2))]
        self._busy = None            # (t_ack, t_done)
        self.puts: List[tuple] = []
        self.done_value = 1

    def put(self, value):
        w = self.world
        value = float(value)
        w.log_write(w.profile.k_pv, value, 'put')
        t = w.now()
        self.puts.append((t, value))
        if abs(value - self.set2) < 0.05 - 1e-9:
            return                       # listener sees no change
        self.set2 = value
        if 'k_no_ack' in w.scenario:
            return
        dt = float(w.rng.choice([11.5, 17.5, 24.0], p=[0.87, 0.11, 0.02]))
        t_done = float('inf') if 'k_never_done' in w.scenario else t + dt
        self._busy = (t + 0.3, t_done)
        self._k_eff.append((t + 7.5, value))

    def ao805(self, t=None) -> int:
        t = self.world.now() if t is None else t
        if self._busy is None:
            return 1
        ta, td = self._busy
        return 0 if ta <= t < td else 1

    def effective(self, t) -> float:
        k = self._k_eff[0][1]
        for tt, v in self._k_eff:
            if tt <= t:
                k = v
        return k


# ---------------------------------------------------------------------------
# attenuator, pulse picker, TFS


class SimAtt:
    """MFX attenuator: ``att(T, wait=True)``, ``position`` (readback with blade 11)."""

    BLADE11_T = 1e-3

    def __init__(self, world, T=1.0):
        self.world = world
        self.T = float(T)
        self.blade11_until = -1e18
        self.log: List[Dict[str, Any]] = []

    def blade11_in(self, t=None) -> bool:
        t = self.world.now() if t is None else t
        if 'blade11_stuck' in self.world.scenario and self.blade11_until > -1e17:
            return True
        return t < self.blade11_until

    def position_at(self, t) -> float:
        return self.T * (self.BLADE11_T if self.blade11_in(t) else 1.0)

    @property
    def position(self) -> float:
        return self.position_at(self.world.now())

    def __call__(self, T, wait=True, timeout=None, source='code'):
        return self.mv(T, wait=wait, timeout=timeout, source=source)

    def mv(self, T, wait=True, timeout=None, source='code'):
        w = self.world
        before = self.position
        target = float(T)
        self.T = target
        if target >= 0.99:
            self.blade11_until = -1e18      # re-applying the transmission takes blade 11 out (11-16 code)
        if 'att_stuck' in w.scenario and target >= 0.99 and before < 0.99:
            self.T = 0.5
        w.clock.sleep(1.0)
        after = self.position
        rec = dict(t=w.now(), target=w.profile.att_mfx_rdes_pv, value=target, kind='put',
                   source=source, dccm_state=w.dccm.state(raw=True), before=before, after=after)
        self.log.append(rec)
        w.writes.append(dict(rec))
        return SimStatus(True)

    move = mv

    def plc_blade11(self, until):
        """TFS PLC puts blade 11 in (a machine-side action, logged kind='plc')."""
        w = self.world
        self.blade11_until = max(self.blade11_until, until)
        rec = dict(t=w.now(), target=w.profile.att_blade11_pv, value='IN', kind='plc',
                   source='plc', dccm_state=w.dccm.state(raw=True))
        self.log.append(rec)
        w.writes.append(dict(rec))


class SimPulsePicker:
    def __init__(self, world):
        self.world = world
        self._pos = 'OPEN'
        self.log: List[tuple] = []

    @property
    def position(self) -> str:
        return self._pos

    def open(self, wait=False, **k):
        w = self.world
        w.log_write('mfx_pulsepicker', 'OPEN', 'motor', device='pulse_picker')
        self._pos = 'OPEN'
        self.log.append((w.now(), 'OPEN'))

    def close(self, wait=False, **k):
        w = self.world
        w.log_write('mfx_pulsepicker', 'CLOSED', 'motor', device='pulse_picker')
        if 'pp_stuck' not in w.scenario:
            self._pos = 'CLOSED'
        self.log.append((w.now(), 'CLOSED' if self._pos == 'CLOSED' else 'CLOSE_FAILED'))
        if wait:
            w.clock.sleep(0.2)


class SimLens:
    def __init__(self, tfs, n):
        self.tfs, self.n = tfs, n
        self.inserted = False
        self.y = 0.0

    @property
    def removed(self):
        return not self.inserted

    def insert(self, wait=True):
        self.tfs._move_lens(self, True)

    def remove(self, wait=True):
        self.tfs._move_lens(self, False)


class SimStage:
    def __init__(self, tfs, z=168.8):
        self.tfs = tfs
        self.position = float(z)

    def mv(self, z, wait=True, timeout=None):
        w = self.tfs.world
        w.log_write(w.profile.tfs_stage_pv, float(z), 'motor')
        w.clock.sleep(0.5 + abs(float(z) - self.position) / 20.0)
        self.position = float(z)

    move = mv


class SimTFS:
    """Transfocator 02-10, stage, prefocus; blade 11 while a lens travels (TFS PLC);
    ``align_lenses`` and ``lens_minder_correct`` stubs with the 02 9.3 beam block."""

    LENS_MOVE_S = 1.5

    def __init__(self, world):
        self.world = world
        self.lenses = {n: SimLens(self, n) for n in range(2, 11)}
        for n, lens in self.lenses.items():
            setattr(self, f'tfs_{n:02d}', lens)
        self.translation = SimStage(self)
        self.prefocus_in = False
        self.PP_BLOCK = 'no_pp_block' not in world.scenario
        self.zips: List[str] = []

    def inserted(self) -> List[int]:
        return sorted(n for n, l in self.lenses.items() if l.inserted)

    def _move_lens(self, lens, state):
        w = self.world
        if lens.inserted == state:
            return
        w.log_write(f'MFX:LENS:TFS:{lens.n:02d}', 'IN' if state else 'OUT', 'motor')
        t = w.now()
        w.att.plc_blade11(t + self.LENS_MOVE_S + 0.5)
        w.clock.sleep(self.LENS_MOVE_S)
        lens.inserted = state

    def remove_all(self):
        for lens in self.lenses.values():
            lens.remove()

    def insert_set(self, lenses):
        for n in lenses:
            self.lenses[int(n)].insert()

    # -- stubs of tfs.align.align_lenses and tfs.lens_minder (02 9.3, sim) ---
    def _wait_pp_closed(self, timeout=10.0):
        w = self.world
        t_end = w.now() + timeout
        while w.now() < t_end:
            if w.pp.position == 'CLOSED':
                return True
            w.clock.sleep(0.2)
        return False

    def _wait_blade11_out(self, timeout=10.0):
        w = self.world
        t_end = w.now() + timeout
        while w.now() < t_end:
            if not w.att.blade11_in():
                return True
            w.clock.sleep(0.2)
        return False

    def align_lenses(self, lenses=(4, 5, 6), cam=None, method='ring', write_in_set=None,
                     zip_dir=None, **kw):
        """Sim align_lenses: pulse picker closed before every lens move (9.3), blade 11 by
        the PLC during the move, start transmission restored after blade 11 reads OUT."""
        w = self.world
        saved_T = w.att.T
        saved_pp = w.pp.position
        if 'align_att' in w.scenario:
            w.att(0.0, source='code')        # the fault: the stub writes att(0) itself
        for n in lenses:
            lens = self.lenses[int(n)]
            for state in (True, False, True):
                w.pp.close(wait=True)
                if not self._wait_pp_closed():
                    raise RuntimeError(f"pulse picker not CLOSED before moving TFS:{int(n):02d}: "
                                       f"{w.pp.position}")
                self._move_lens(lens, state)
                if kw.get('blade11_restore') and w.dccm.state() == 'IN' and w.att.position < 0.99:
                    w.att(1.0, source='code')        # opt-in (PI ruling): T=1 only, never lower
                if not self._wait_blade11_out():
                    # D78: attenuator readback not back to 1 in 10 s: picker stays closed
                    raise RuntimeError(f"attenuator blade 11 still in 10 s after moving TFS:{int(n):02d}: "
                                       f"pulse picker left CLOSED; reset from the TFS/attenuator screen")
                if w.att.T != saved_T:
                    w.att(saved_T, source='code')
                if saved_pp == 'OPEN':
                    w.pp.open()
        zip_dir = Path(zip_dir or w.results_home or os.path.expanduser('~'))
        zip_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(w.now(), tz=timezone.utc).strftime('%Y%m%dT%H%M%S')
        path = zip_dir / f'tfs_align_{stamp}.zip'
        with zipfile.ZipFile(path, 'w') as z:
            z.writestr('result.json', json.dumps(dict(lenses=list(lenses), method=method)))
        self.zips.append(str(path))
        return dict(zip=str(path), lenses=list(lenses), method=method)

    def lens_minder_correct(self, lenses=(4, 5, 6), att_block=None, pp_timeout=5.0):
        """One sim lens_minder correction cycle with the 9.3 att_block rule. Returns the block used."""
        w = self.world
        state = w.dccm.state()
        pp_only = att_block is False or state != 'OUT'
        att_prev = w.att.T
        pp_prev = w.pp.position
        w.pp.close(wait=True)
        if not pp_only:
            w.att(0.0, source='code')
        closed = self._wait_pp_closed(pp_timeout) or (not pp_only and w.att.position <= 1e-9)
        try:
            if not closed:
                return dict(block='pp' if pp_only else 'pp+att', moved=False,
                            note='beam not confirmed closed by the pulse picker; skipping')
            lens = self.lenses[int(lenses[0])]
            w.log_write(f'MFX:LENS:TFS:{lens.n:02d}:Y', lens.y + 0.001, 'motor')
            w.att.plc_blade11(w.now() + 1.0)
            w.clock.sleep(0.5)
            lens.y += 0.001
            return dict(block='pp' if pp_only else 'pp+att', moved=True, note='')
        finally:
            clear = self._wait_blade11_out()
            if w.att.T != att_prev:
                w.att(att_prev, source='code')
            if pp_prev == 'OPEN' and clear:
                w.pp.open()


# ---------------------------------------------------------------------------
# XRT


def _xrt_gui_th(e_eV, offset_deg=0.0):
    """XRT GUI crystal angle for e_eV (mfx/xrt_spec.py: 140.08 - 21.2 E + 1.02 E^2, E in keV) plus the offset."""
    E = float(e_eV) / 1000.0
    return 140.08 - 21.2 * E + 1.02 * E * E + float(offset_deg)


class SimAxis:
    """Motor look-alike: position, move / mv / umv(value, wait, timeout), readback.get(). ``short``: the axis stops
    that far short of its target (XRT th on 12-11: 0.004-0.008 deg); ``fail``: an exception the next move raises
    (a motor fault)."""

    def __init__(self, world, name, position=0.0, speed=1.0, short=0.0):
        from types import SimpleNamespace
        self.world, self.name = world, name
        self._pos = float(position)
        self.speed, self.short = float(speed), float(short)
        self.fail = None
        self.readback = SimpleNamespace(get=lambda **kw: self._pos)

    @property
    def position(self):
        return self._pos

    def move(self, value, wait=True, timeout=None):
        w = self.world
        v = float(value)
        w.log_write(self.name, v, 'motor')
        if self.fail is not None:
            err, self.fail = self.fail, None
            raise err
        d = v - self._pos
        w.clock.sleep(abs(d) / self.speed + 0.2)
        self._pos = v - math.copysign(min(abs(d), self.short), d) if self.short else v
        return self._pos

    mv = umv = move


class _SimSig:
    """ophyd signal look-alike: get(**kw) -> fn() (the published value), put(value, wait=False) -> putter(value),
    ``connected`` / ``write_access`` flags, wait_for_connection(timeout)."""

    def __init__(self, fn, putter=None, pvname=''):
        self._fn, self._putter, self.pvname = fn, putter, pvname
        self.connected, self.write_access = True, putter is not None

    def get(self, **kw):
        return self._fn()

    def put(self, value, wait=False, **kw):
        if not self.connected:
            raise TimeoutError(f"{self.pvname} not connected")
        if not self.write_access or self._putter is None:
            raise PermissionError(f"no write access to {self.pvname}")
        self._putter(value)

    def wait_for_connection(self, timeout=2.0):
        if not self.connected:
            raise TimeoutError(f"{self.pvname} could not connect within {float(timeout):.1f}-second timeout")


class _SimSlitAxis:
    """Slit axis look-alike (pcdsdevices BeckhoffSlitPositioner): setpoint (the *_REQ request; get = *_REQ_RBV),
    readback (ACTUAL_*_RBV), position = the readback."""

    def __init__(self, readback, setpoint):
        self.readback, self.setpoint = readback, setpoint

    @property
    def position(self):
        return self.readback.get()


class SimSlits:
    """FEE power slits SL1L0 look-alike (pcdsdevices PowerSlits, prefix SL1L0:POWER) with the PLC behaviour
    (lcls-plc-lfe-motion FB_SLITS + FB_StatePTPMove): nominal 10.0 x 10.0 mm (12-11); the x blades move only when
    XWID_REQ changes (the held value again does nothing) and a request written while they move is lost; ``speed``
    mm/s in width (0.36, archiver 12-11). The IOC publishes the blade DMOVs, ACTUAL_XWIDTH and XWID_REQ_RBV every
    ``poll`` s (stale in between; the readback ``rbv_lag`` s after the DMOVs, plus ``rbv_offset`` mm: 12-11 9.9997 at
    XWID_REQ 10.0); ``post_s``: after an XWID_REQ write it publishes nothing newer than the write for post_s (archiver
    12-11: DMOV 0 posted 1.09 / 1.17 s after a write); ``take_s``: the PLC acts on a request that long after the
    write. Hooks: ``refuse(width) -> True``: the PLC takes the request but does not move (PMPS aperture); ``fault =
    True``: the next move stops halfway (blade fault); ``stuck = 'north'``: that blade's DMOV reads 0 (NC error).
    ``x_centre`` / ``x_centre_req``: ACTUAL_XCENTER / XCEN_REQ.
    ``xwidth_at(t)`` is the true width; ``set_now(w)`` puts the blades and the request at w at once (test setup)."""

    def __init__(self, world, prefix='SL1L0:POWER', width=10.0, height=10.0, speed=0.36, poll=1.0):
        self.world, self.prefix = world, prefix
        self.speed, self.poll, self.rbv_lag, self.rbv_offset = float(speed), float(poll), 0.0, 0.0
        self.post_s, self.take_s = 0.0, 0.0
        self.refuse, self.fault, self.stuck = None, False, None
        self.x_centre, self.x_centre_req = 0.0006, 0.0          # 12-11: ACTUAL_XCENTER 0.0006, XCEN_REQ 0.0
        self.lost, self.refused = [], []
        self.set_now(width)
        sig = lambda fn, suffix, putter=None: _SimSig(fn, putter, f"{prefix}:{suffix}")     # noqa: E731
        self.xwidth = _SimSlitAxis(sig(lambda: round(self.xwidth_at(self._polled(self.rbv_lag)) + self.rbv_offset, 4),
                                       'ACTUAL_XWIDTH_RBV'),
                                   sig(lambda: self._req_at(self._polled()), 'XWID_REQ', self._request))
        self.ywidth = _SimSlitAxis(sig(lambda: float(height), 'ACTUAL_YWIDTH_RBV'),
                                   sig(lambda: float(height), 'YWID_REQ'))
        self.xcenter = _SimSlitAxis(sig(lambda: self.x_centre, 'ACTUAL_XCENTER_RBV'),
                                    sig(lambda: self.x_centre_req, 'XCEN_REQ'))
        for b in ('north', 'south', 'top', 'bottom'):
            setattr(self, 'done_' + b, sig(lambda b=b: self._dmov(b), f"{b.upper()}:DMOV_RBV"))

    def set_now(self, xwidth):
        """Blades and request at xwidth now: no move, no write logged (test setup)."""
        t = self.world.now() - 2 * self.poll
        self._segs = [(t, float(xwidth), float(xwidth))]     # x blade moves (t0, from, to)
        self._reqs = [(t, float(xwidth))]                    # XWID_REQ as the PLC holds it (t taken, value)
        self._t_writes = []                                  # XWID_REQ write times within post_s

    def _seg(self, t):
        return next((g for g in reversed(self._segs) if g[0] <= t), self._segs[0])

    def xwidth_at(self, t):
        """True x width (mm) at time t."""
        t0, a, b = self._seg(t)
        d, run = b - a, self.speed * max(0.0, t - t0)
        return b if run >= abs(d) else a + math.copysign(run, d)

    def xwidth_now(self):
        return self.xwidth_at(self.world.now())

    def moving_at(self, t):
        t0, a, b = self._seg(t)
        return t0 <= t < t0 + abs(b - a) / self.speed

    def _polled(self, lag=0.0):
        """Time of the snapshot the IOC shows: the last poll (every poll s; lag s after the DMOV poll), and nothing
        newer than an XWID_REQ write until post_s after it."""
        now = self.world.now()
        t = math.floor((now - lag) / self.poll) * self.poll + lag
        hold = [tw for tw in self._t_writes if tw <= now < tw + self.post_s]
        return min(t, hold[0] - 1e-6) if hold else t

    def _req_at(self, t):
        return next((v for t0, v in reversed(self._reqs) if t0 <= t), self._reqs[0][1])

    def _dmov(self, blade):
        return 0 if blade == self.stuck or (blade in ('north', 'south') and self.moving_at(self._polled())) else 1

    def _request(self, value):
        """XWID_REQ write, taken by the PLC take_s later: FB_SLITS starts the x blades only on a changed request,
        FB_StatePTPMove only when idle."""
        w = self.world
        t, v = w.now(), float(value)
        w.log_write(self.prefix + ':XWID_REQ', v, 'put')
        self._t_writes = [tw for tw in self._t_writes if t < tw + self.post_s] + [t]
        held = self._reqs[-1][1]
        t += self.take_s
        self._reqs.append((t, v))
        if v == held:
            return
        if self.moving_at(t):
            self.lost.append(v)
            return
        if self.refuse is not None and self.refuse(v):
            self.refused.append(v)
            return
        a = self.xwidth_at(t)
        self._segs.append((t, a, a + (v - a) / 2.0 if self.fault else v))
        self.fault = False


class SimHXRSS:
    """XRT spectrometer axes (mfx/xrt_spec.py HXRSpectrometer on STEP:XRT1): crystal th, camera arm tth and camy,
    starting at the GUI position for the park energy with the true crystal angle offset."""

    def __init__(self, world):
        p, prof = world.params, world.profile
        e = float(prof.xrt_park_eV)
        th0 = _xrt_gui_th(e)
        m = prof.xrt_motors
        self.th = SimAxis(world, m.get('th', 'SIM:XRT:TH') + ':MOTR', th0 + p['xrt_true_offset_deg'], speed=0.05,
                          short=p['xrt_th_short_deg'])
        self.tth = SimAxis(world, m.get('tth', 'SIM:XRT:TTH') + ':MOTR', -1.91 + 2 * th0, speed=0.1)
        self.camy = SimAxis(world, m.get('camy', 'SIM:XRT:CAMY') + ':MOTR', -4.72 - 0.111 * e / 1000.0, speed=0.5)


class SimXRT:
    def __init__(self, world):
        self.world = world
        self.hxrsss = SimHXRSS(world)
        self.motors = {pv: 0.0 for pv in world.profile.xrt_motors.values()}
        self._filter = 'OUT'
        self._filter_target = 0.0 if not world.profile.xrt_filter_pv else 'OUT'
        self._filter_prev_deg = 0.0
        self._filter_t = -1e18
        self.parked_eV = world.profile.xrt_park_eV

    def motor(self, pv):
        w = self.world
        v = self.motors[pv]
        if w._t_xrt_move is not None and w.now() >= w._t_xrt_move:
            v += 0.05
        return v

    def set_motor(self, pv, value):
        w = self.world
        w.log_write(pv, float(value), 'motor')
        w.clock.sleep(1.0)
        self.motors[pv] = float(value)

    def park(self, energy_eV, offset_deg=0.0):
        th = math.degrees(math.asin(12398.42 / (2 * 1.3577 * energy_eV))) + offset_deg
        for name, val in (('th', th), ('tth', 2 * th), ('camy', 0.0)):
            self.set_motor(self.world.profile.xrt_motors[name], round(val, 4))
        self.parked_eV = energy_eV

    def filter_position(self, t=None):
        t = self.world.now() if t is None else t
        return self._filter_target if t >= self._filter_t + 3.0 else 'MOVING'

    def _motor_mode(self) -> bool:
        return not self.world.profile.xrt_filter_pv

    def filter_sp_deg(self) -> float:
        try:
            return float(self._filter_target)
        except (TypeError, ValueError):
            return 0.0

    def filter_rbv_deg(self, t=None) -> float:
        """STEP:XRT1:446:MOTR.RBV: the previous angle until the 3 s move is over."""
        t = self.world.now() if t is None else t
        if t >= self._filter_t + 3.0:
            return self.filter_sp_deg()
        return float(self._filter_prev_deg)

    def filter_move(self, value, wait=True):
        w = self.world
        p = w.profile
        target = p.xrt_filter_pv if p.xrt_filter_pv else p.xrt_filter_motor + ':MOTR'
        w.log_write(target, value, 'motor')
        self._filter_prev_deg = self.filter_rbv_deg()
        self._filter_target = value if isinstance(value, float) else str(value)
        self._filter_t = w.now()
        if wait:
            w.clock.sleep(3.0)

    def foil_in(self) -> bool:
        p = self.world.profile
        if self._motor_mode():
            fe = p.xrt_fe_foil_position
            try:
                return abs(self.filter_rbv_deg() - float(fe if fe is not None else 87.0)) < p.xrt_filter_tol_deg
            except (TypeError, ValueError):
                return False
        fe = p.xrt_fe_foil_position or 'Fe'
        return self.filter_position() == fe


class SimZylaLine:
    """ZylaLine look-alike: read(frames) -> dict(px, fwhm_px, total, n, ok, reason, max)."""

    def __init__(self, world):
        self.world = world

    def c0(self):
        p = self.world.params
        return self.world.profile.xrt_park_eV - p['xrt_px_park'] * p['xrt_c1']

    def total_now(self, t=None):
        w = self.world
        t = w.now() if t is None else t
        tot = 1e6 * w.transmission(t) * w.gd(t) * self.rock_factor(t)
        if w.xrt.foil_in():
            tot *= w.foil_T_real(w.e_real())
        return tot

    def _pink(self, t=None):
        w = self.world
        return w.dccm.state(w.now() if t is None else t, raw=True) == 'OUT'

    def e_centre(self):
        """Real energy at the camera centre (pink): the GUI energy of the camera arm angle tth plus xrt_tth_offset_eV
        (12-11: tth 79.7786, the GUI 7120, is 7115.5 eV). The crystal angle th sets only the intensity (rock_factor)."""
        w = self.world
        c = 140.08 - (w.xrt.hxrsss.tth.position + 1.91) / 2.0
        return 1000.0 * (21.2 - math.sqrt(21.2 ** 2 - 4 * 1.02 * c)) / (2 * 1.02) + w.params['xrt_tth_offset_eV']

    def rock_factor(self, t=None):
        """XRT signal against the crystal angle with the FEE slits closed horizontally on pink beam: Gaussian
        (xrt_rock_rms_deg) around the angle where the SASE centre reflects; 1 with the slits open or the DCCM in."""
        w = self.world
        t = w.now() if t is None else t
        sl = w.fee_slits
        if sl is None or sl.xwidth_at(t) > 0.5 or not self._pink(t):
            return 1.0
        p = w.params
        th_opt = _xrt_gui_th(w.sase_centre(t), p['xrt_true_offset_deg'])
        return math.exp(-0.5 * ((w.xrt.hxrsss.th.position - th_opt) / p['xrt_rock_rms_deg']) ** 2)

    def profile(self, frames=5):
        """Mean projection along the dispersion (xrt_npx px), pink SASE: Gaussian (sase_fwhm) at the SASE centre on
        E(px) = E_centre + xrt_map_disp (px - npx/2), times the Fe foil transmission when the XRT foil is in."""
        w = self.world
        p, prof = w.params, w.profile
        w.clock.sleep(0.1 * frames)
        n = int(prof.xrt_npx)
        e = self.e_centre() + float(prof.xrt_map_disp) * (np.arange(n) - n / 2.0)
        s = 3000.0 * self.rock_factor() * np.exp(-LN2_4 * ((e - w.sase_centre(w.now())) / p['sase_fwhm']) ** 2)
        if w.xrt.foil_in():
            s = s * np.array([w.foil_T_real(v) for v in e])
        return s + 3.0 * w.rng.standard_normal(n) / math.sqrt(max(int(frames), 1))

    def max_adu(self):
        w = self.world
        exp_s = w.pvs.get(w.profile.xrt_exposure_pvs['exposure_s'], 0.01)
        m = 4000.0 * w.transmission(w.now()) * w.at2l0_T * exp_s / 0.01
        if 'saturated' in w.scenario:
            m *= 100
        return float(min(w.profile.xrt_full_scale_adu, m))

    def read(self, frames=5, sleep=True):
        w = self.world
        p = w.params
        if sleep:
            w.clock.sleep(0.1 * frames)
        fw = p['zyla_fwhm_px']
        if self._pink():            # pink SASE: the centroid of the spectrum on the GUI-formula energy axis
            disp = float(w.profile.xrt_map_disp)
            px = w.profile.xrt_npx / 2.0 + (w.sase_centre(w.now()) - self.e_centre()) / disp
            px += 0.3 * w.rng.standard_normal()
            fw = p['sase_fwhm'] / disp
        else:
            px = (w.dccm.actual_eV - self.c0()) / p['xrt_c1'] + 0.3 * w.rng.standard_normal()
        tot = self.total_now() * (1 + 0.01 * w.rng.standard_normal() / math.sqrt(max(frames, 1)))
        ok = 0 <= px < w.profile.xrt_npx
        return dict(px=float(px), fwhm_px=fw, total=float(tot), n=int(frames),
                    ok=bool(ok), reason='' if ok else 'line off the Zyla', max=self.max_adu())

    __call__ = read


# ---------------------------------------------------------------------------
# DAQ, AMI, eLog, cameras, motors


class SimDAQ:
    """LCLS-II DAQ control look-alike. ``control`` is the object itself
    (``daq.control.getState()``). Refuses ``paused`` and every step transition."""

    def __init__(self, world):
        self.world = world
        self._state = 'connected'
        self._record = False
        self.run = 100
        self.transitions: List[tuple] = []
        self.step_calls: List[str] = []
        self.control = self

    def getState(self):
        w = self.world
        if 'daq_error' in w.scenario:
            return 'error'
        if self._state == 'running' and w._t_daq_lost is not None and w.now() >= w._t_daq_lost:
            self._state = 'configured'
            self.transitions.append((w.now(), 'configured', 'lost'))
        return self._state

    def setState(self, state):
        w = self.world
        if str(state).startswith('pause'):
            self.step_calls.append(f'setState({state})')
            raise SimError("DAQ pause refused: free-running DAQ, no pauses (D34)")
        if state not in ('connected', 'configured', 'running', 'unconfigured', 'allocated'):
            raise SimError(f"unknown DAQ state {state}")
        w.log_write('DAQ', state, 'daq_state', record=self._record)
        if state == 'running' and self._state != 'running':
            if self._record:
                self.run += 1
            w.on_run_start()
        self._state = state
        self.transitions.append((w.now(), state, ''))
        w.clock.sleep(0.2)

    def setRecord(self, record):
        w = self.world
        w.log_write('DAQ:record', bool(record), 'daq_state')
        self._record = bool(record)

    def get_run(self):
        return self.run

    def getInstrument(self):
        return 'mfx'

    # step transitions do not exist in the December code
    def _step(self, name):
        self.step_calls.append(name)
        raise SimError(f"DAQ step transition {name} refused (D34)")

    def beginStep(self, *a, **k):
        self._step('beginStep')

    def endStep(self, *a, **k):
        self._step('endStep')

    def setTransition(self, *a, **k):
        self._step('setTransition')


class SimAMI:
    """AMI PvExport subscan exports (02 6.5) computed from the SET1/SET3 write history:
    a ladder of five writes rising by exactly 1.00 eV at one DCCM setpoint, each held for
    >= 100 shots, is one subscan;
    its estimate appears ``ami_latency_s`` after the ladder ends."""

    def __init__(self, world):
        self.world = world
        self.seq = 0
        self.center = float('nan')
        self.dccm = float('nan')
        self.ok = 0
        self._done_idx = 0
        self.pv_names = {}

    def configure(self, center_pv, seq_pv, dccm_pv, ok_pv):
        self.pv_names = {center_pv: 'center', seq_pv: 'seq', dccm_pv: 'dccm', ok_pv: 'ok'}

    def _update(self):
        w = self.world
        h = w.request_hist
        now = w.now()
        i = self._done_idx
        while i + 4 < len(h):
            vals = [h[i + j][1] for j in range(5)]
            esp = h[i][2]
            # >= 100 shots per sub-step (0.83 s at 120 Hz): excludes the approach write
            ladder = all(abs(vals[j + 1] - vals[j] - 1.0) < 1e-6 for j in range(4)) and \
                all(abs(h[i + j][2] - esp) < 1e-6 for j in range(5)) and \
                all(h[i + j + 1][0] - h[i + j][0] >= 0.83 for j in range(4))
            if not ladder:
                i += 1
                continue
            # end of sub-step 5: the next write, or 2 s of shots (AMI_SUBSTEP_MIN_S) without one
            if i + 5 < len(h) and h[i + 5][0] - h[i + 4][0] < 2.0:
                t_end = h[i + 5][0]
                if t_end - h[i + 4][0] < 0.83:
                    i += 1
                    continue
            else:
                t_end = h[i + 4][0] + 2.0
            if now < t_end + w.params['ami_latency_s']:
                break
            if 'ami_stale' not in w.scenario:
                from .subscan import estimate
                tvals = []
                for j in range(5):
                    r = vals[j]
                    p = w.params
                    line = math.exp(-LN2_4 * ((r - esp - w.o_true(esp, h[i + j][0])) / p['line_fwhm']) ** 2)
                    tvals.append(p['a_seeded'] * (p['pedestal'] * 0.7 + (1 - p['pedestal']) * line)
                                 * (1 + 0.01 * w.rng.standard_normal()))
                est = estimate(vals, tvals, 'logparabola')
                self.seq += 1
                self.center = float(est.centre)
                self.dccm = esp + (1.0 if 'ami_wrong_dccm' in w.scenario else 0.0)
                self.ok = 0 if ('ami_not_ok' in w.scenario or not est.ok) else 1
            i += 5
        self._done_idx = i

    def pv_value(self, pv):
        key = self.pv_names.get(pv)
        if key is None:
            return None
        self._update()
        return getattr(self, key)


class SimElog:
    def __init__(self, world):
        self.world = world
        self.posts: List[Dict[str, Any]] = []

    def post(self, msg, tags=None, run=None, **kw):
        self.posts.append(dict(t=self.world.now(), msg=str(msg), tags=tags, run=run))


class SimCamera:
    """YAG / IP camera: grab(frames) -> centroid with 10 px jitter; IP spot FWHM against TFS z."""

    def __init__(self, world, name):
        self.world, self.name = world, name

    def grab(self, frames=50):
        w = self.world
        w.clock.sleep(0.1 * frames)
        base = {'DG1': (600.0, 500.0), 'DG2': (640.0, 480.0), 'IP': (512.0, 512.0)}[self.name]
        cx, cy = base
        if w.dccm.state(raw=True) == 'IN':
            cx += 5.0
        if self.name == 'IP' and w.tfs.inserted():
            cx += w.params['ip_lens_shift_px']
        cx += w.pvs.get(f'_sim_cam_shift_{self.name}', 0.0)
        j = 10.0 / math.sqrt(max(frames, 1))
        fw = 40.0
        if self.name == 'IP':
            from .profile import tfs_model_z
            zw = tfs_model_z(w.profile, w.e_real()) + w.params['waist_offset_mm']
            fw = 3.0 * math.sqrt(1.0 + ((w.tfs.translation.position - zw) / 10.0) ** 2)
        peak = 2000.0 * 3.0 / fw
        sat = 'saturated' in w.scenario
        return dict(cx=cx + j * w.rng.standard_normal(), cy=cy + j * w.rng.standard_normal(),
                    fwhm_x=fw, fwhm_y=fw, peak=4095.0 if sat else min(peak, 4000.0),
                    saturated=sat, frames=frames)


class SimMotor:
    def __init__(self, world, pvname, position=0.0):
        self.world, self.pvname = world, pvname
        self.position = float(position)

    def mv(self, value, wait=True, timeout=None):
        w = self.world
        w.log_write(self.pvname, float(value), 'motor')
        w.clock.sleep(abs(float(value) - self.position) / 1.0 + 0.2)
        self.position = float(value)

    move = mv
