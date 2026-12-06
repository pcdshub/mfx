"""
One function per operator step of the seeded XAS series (02 section 5).

Every step takes a ``Session`` (devices, calibration record, settings, scan
engine, AMI constants writer, prompt function) and keyword arguments with the
README / 02 names, and returns a ``StepResult(name, passed, run, values,
flags, text)``. Steps never call another step (no sequencer, D39); the only
sequence is ``dry_run()`` at the end of this module, on simulated devices.

The User class in experiments/102094727.py is a thin delegate: it catches
every exception and prints ``FAIL <reason>``.

Attenuator rule (D70, D76, D78): the only attenuator writes in this module
are ``e1_pink_foil(att=...)`` with the DCCM OUT, the D76 move to 1 inside
``requests.insert_dccm`` (``dccm_in`` / ``first_use_dccm_insert``) and the
lowering inside ``requests.remove_dccm`` (``dccm_out``).
"""

from __future__ import annotations

import getpass
import json
import math
import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np

from . import calib, fits, scan as sc, subscan as ss
from . import requests as rq
from .calib import GuardError, Settings
from .scan import KWindow, PointSpec, ScanEngine, ScanPlan

# ---------------------------------------------------------------------------
# constants (02 section 4; the experiment file re-exports them)

REFERENCE_EDGE_EV = 7111.2
XANES_K_CENTER_EV = sc.XANES_K_CENTER_EV
PRIOR_K_OFFSET_EV = 6.4
E1_STATE_S, E1_SEQUENCE = 30.0, ('out', 'in', 'out', 'in')
S7_HALF_EV, S7_STEP_EV, S7_READ_S, S7_SETTLE_S = 40.0, 2.0, 1.0, 0.2
S7_FWHM_OK_EV = (8.0, 30.0)
S4_SEGMENTS_DCCM = ((7090, 7105, 1.0), (7105.25, 7118, 0.25), (7119, 7140, 1.0))
S4_WIDE_SEGMENTS_DCCM = ((7070, 7160, 1.0),)
S4_DWELL_S = 2.0
S4_NORM_OPTIONS = ('xrt_line_over_hxx', 'inout')
S4E_HALF_EV, S4E_STEP_EV = 5.0, 0.25
S4_SIGMA_FAIL_EV = 0.1
D1_ENERGIES_EV, D1_DWELL_S = (7090.0, 7122.0, 7155.0), 12.0
D1_RATIO_MIN = 1.5
D3_ENERGIES_EV = tuple(float(e) for e in list(range(7085, 7160, 10)) + [7160])
S6_GRID_EV, S6_DWELL_S = tuple(float(e) for e in range(7085, 7161, 5)), 5.0
S6_RESID_PX_MAX, S6_C1_RANGE, S6_TARGET_PX_TOL = 2.0, (0.015, 0.07), 10
S8_ENERGY_EV, S8_RUN_S = 7130.0, 360.0
S1_TOL_MM = 0.1
S3_T_FLAG = 0.10
SEER_CHECK_S = 60.0
SUBSCAN_WIDE_HALF_EV = 8.0
RP_EXCEPTION_750, LENS_AB_EV = False, 7120.0
KEEP_K = True   # PI 12-04: the operator controls K; scans never write SET2 (k_request= still explicit)
S2_ENERGIES_EV = (7085.0, 7160.0, 7122.0)
S5_ENERGIES_EV = (7085.0, 7104.0, 7122.5, 7141.0, 7160.0)


@dataclass
class StepResult:
    name: str
    passed: Optional[bool] = None
    run: Any = None
    values: Dict[str, Any] = field(default_factory=dict)
    flags: List[str] = field(default_factory=list)
    text: str = ''
    posted: bool = False            # True when the step already printed/posted its line

    def __repr__(self):
        return f"StepResult({self.name}: {self.text})"


class StepError(RuntimeError):
    """A refusal or failure with an operator-facing message."""


# ---------------------------------------------------------------------------
# session


class Session:
    """Everything a step needs. ``ask(prompt) -> str`` answers yes/Enter prompts."""

    def __init__(self, devices, rec, settings: Settings, shift_dir, shift_id: str,
                 ask: Callable[[str], str] = input, printer: Callable = print,
                 shifts=None, code=None, writer=None, results_root=None, dry=False):
        self.dev = devices
        self.profile = devices.profile
        self.rec = rec
        self.settings = settings
        self.shift_dir = Path(shift_dir)
        self.shift_id = shift_id
        self.ask = ask
        self.print = printer
        self.shifts = shifts
        self.code = code or {}
        self.writer = writer
        self.results_root = results_root
        self.dry = dry
        self.engine = ScanEngine(devices, self.shift_dir, shift_id, code=self.code, print_fn=printer)
        if writer is not None:
            self.engine.on_scan_end.append(lambda res: writer.scan_ended())
        self.last_d1_offsets: List[tuple] = []
        self.wave8_refs: Dict[str, Any] = {}
        self.blank_runs = 0

    @property
    def clock(self):
        return self.dev.clock

    def now(self) -> float:
        return self.clock.time()

    def ami(self, trigger: str):
        if self.writer is not None:
            self.writer.request(trigger)


# ---------------------------------------------------------------------------
# small helpers


def _f(x, default=float('nan')) -> float:
    try:
        v = float(x)
        return v
    except (TypeError, ValueError):
        return default


def _fin(x) -> bool:
    return isinstance(x, (int, float)) and math.isfinite(float(x))


def _yes(s: Session, prompt: str) -> bool:
    try:
        return str(s.ask(prompt + ' Type yes: ')).strip().lower() == 'yes'
    except (EOFError, KeyboardInterrupt):
        return False


def _enter(s: Session, prompt: str) -> None:
    try:
        s.ask(prompt + ' Press Enter: ')
    except EOFError:
        pass


def _done(s: Session, name: str, passed: Optional[bool], text: str, run=None, values=None,
          flags=None, scan_id=None, status=None, tag=None) -> StepResult:
    word = 'DONE' if passed is None else ('PASS' if passed else 'FAIL')
    line = text if text.startswith(('PASS', 'FAIL', 'DONE')) else f"{word} {name}: {text}"
    st = status or ('run' if passed is None else ('pass' if passed else 'fail'))
    try:
        s.rec.step(name, st, run=run if isinstance(run, int) else None, scan_id=scan_id,
                   detail={k: v for k, v in (values or {}).items() if _jsonable(v)})
    except Exception as e:
        s.print(f"WARNING step registry: {e!r}")
    s.dev.post(line, tag=tag or name, run=run if isinstance(run, int) else None)
    return StepResult(name, passed, run, dict(values or {}), list(flags or []), line, posted=True)


def _jsonable(v) -> bool:
    try:
        json.dumps(v)
        return True
    except Exception:
        return False


def _guard_check(s: Session, g, force, reason):
    for w in g.warnings:
        s.print(f"WARNING {g.method}: {w}")
    return g.check(force=force, reason=reason)


def dccm_offset(s: Session):
    """(offset_eV, accepted?)  real - DCCM, 0 before S4."""
    e = s.rec.accepted('dccm_offset')
    if e is None:
        return 0.0, False
    return _f(e.get('offset_eV', e.get('value')), 0.0), True


def k_offset_dccm(s: Session):
    """(k_offset on the DCCM axis, accepted?); prior 6.4 eV before S7 (D5: starting guess)."""
    e = s.rec.accepted('k_offset')
    if e is None:
        return PRIOR_K_OFFSET_EV, False
    for w in e.get('windows') or []:
        if _fin(w.get('k_offset_dccm_eV')):
            return float(w['k_offset_dccm_eV']), True
    return _f(e.get('value'), PRIOR_K_OFFSET_EV), True


def k_window(s: Session, k_request: Optional[float] = None) -> KWindow:
    off, _ = dccm_offset(s)
    kd, k_acc = k_offset_dccm(s)
    k_real = kd + off
    cur = _f(s.dev.get(s.profile.k_pv)) if k_request is None and (KEEP_K or not k_acc) else None
    if cur is not None and _fin(cur):
        # no K offset accepted this shift (S7 not run / forced): keep the K that ACR set, never move K on a guess
        k, c = float(cur), float(cur) + k_real
        try:
            s.engine.kreq.reached_from_below = k        # K is where ACR put it: no approach move either
        except Exception:
            pass
        s.print(f"NOTE K stays at SET2 {cur:.1f} eV (operator controls K; no SET2 write)")
    elif k_request is None:
        k, c = sc.place_k(k_real)
    else:
        k, c = float(k_request), float(k_request) + k_real
    return KWindow(k, c, 0)


def _level(s: Session) -> int:
    return int(s.settings.subscan_mode)


def _constants_used(s: Session) -> Dict[str, Any]:
    out = {}
    for n in calib.CONSTANTS:
        try:
            e = s.rec.accepted(n)
        except Exception:
            e = None
        if e is not None:
            out[n] = dict(id=e.get('id'), value=e.get('value') if _jsonable(e.get('value')) else None,
                          shift_id=e.get('shift_id'))
    return out


def _plan(s: Session, kind: str, points: List[PointSpec], **kw) -> ScanPlan:
    st = s.settings
    off, _ = dccm_offset(s)
    kd, _ = k_offset_dccm(s)
    base = dict(kind=kind, points=points, sample=st.sample, beam_mode=st.beam_mode,
                seed_ctrl=st.seed_ctrl, level=_level(s), map_mode=bool(st.map_mode),
                dccm_offset_eV=off, k_offset_dccm=kd, estimator=st.estimator, tput_mon=st.tput_mon,
                i0_mon=st.i0_mon, settings=st.to_dict(), constants_used=_constants_used(s))
    base.update(kw)
    return ScanPlan(**base)


def _prefocus_state(s: Session):
    """'OUT' / an IN state name / None if unreadable (mfx_prefocus = XFLS MFX:DIA:XFLS)."""
    try:
        if s.dev.world is not None:
            return 'IN' if getattr(s.dev.world.tfs, 'prefocus_in', False) else 'OUT'
        return str(s.dev.ns('mfx_prefocus').position).upper()
    except Exception:
        return None


def _require_no_prefocus(s: Session, what: str):
    """D79: no prefocus lens in December; the TFS interlock stays active (no bypass)."""
    st = _prefocus_state(s)
    if st is None:
        s.print(f"WARNING prefocus state (MFX:DIA:XFLS) unreadable before {what}: D79 requires it OUT; check by eye")
        return
    if st != 'OUT':
        raise StepError(f"prefocus MFX:DIA:XFLS reads {st}: D79 = no prefocus lens, TFS interlock active. "
                        f"Remove it (mfx_prefocus.remove()) before {what}; force does not override")


def _run(s: Session, plan: ScanPlan, step: str):
    """Run a plan; AMI writes deferred during the scan; summary into the record."""
    _require_no_prefocus(s, step)
    if s.writer is not None:
        s.writer.scan_started()
    try:
        res = s.engine.run_scan(plan)
    finally:
        if s.writer is not None and not s.engine.running:
            # on_scan_end already flushed; make sure the flag is down after a PlanError too
            s.writer.scan_ended()
    try:
        s.rec.add_scan(dict(scan_id=res.scan_id, kind=plan.kind, step=step, run=res.run,
                            label=res.label, status=res.status, when=plan.when, mode=plan.mode,
                            sample=plan.sample, beam_mode=plan.beam_mode, n_points=res.n_points,
                            n_done=res.n_done, s_per_point_median=res.s_per_point_median,
                            points_csv=res.points_csv, sidecar=res.sidecar,
                            forced=bool(plan.forced), t_start=res.t_start, t_end=res.t_end))
    except Exception as e:
        s.print(f"WARNING scans[] not written: {e!r}")
    return res


def _run_int(res):
    return res.run if isinstance(res.run, int) else None


def _att_warn(s: Session) -> float:
    T = s.dev.att_T()
    if _fin(T) and T < s.profile.att_mfx_open_min and s.dev.dccm_state() == 'IN':
        s.print(f"WARNING MFX attenuator at {T:.3g} with the DCCM IN: att(1) or the attenuator "
                f"screen (D70); this step writes no attenuator")
    return T


def _lock_ok(s: Session, path: str) -> bool:
    il = s.dev.interlock
    return (not il.live) or il.is_open(path)


def _nanmean(v) -> float:
    a = np.asarray([_f(x) for x in v], dtype=float)
    a = a[np.isfinite(a)]
    return float(a.mean()) if a.size else float('nan')


def _wave8_mean(s: Session, seconds: float = 2.0, n: int = 10) -> Dict[str, list]:
    """Mean wave8 x/y per monitor; record only: an unreadable PV gives nan (with one
    warning), never an exception (review B3)."""
    acc: Dict[str, list] = {}
    for _ in range(n):
        try:
            xy = s.dev.wave8_xy()
        except Exception as e:
            s.print(f"WARNING wave8 x/y read failed: {type(e).__name__}: {e} (recorded as nan)")
            xy = {}
        for k, (x, y) in xy.items():
            acc.setdefault(k, []).append((x, y))
        s.clock.sleep(seconds / n)
    if not acc:
        acc = {k: [] for k in s.profile.wave8_xy_pvs}
    out = {k: [_nanmean([a[0] for a in v]), _nanmean([a[1] for a in v])] for k, v in acc.items()}
    dead = [k for k, xy in out.items() if not any(_fin(c) for c in xy)]
    if dead:
        s.print(f"WARNING wave8 x/y unreadable for {dead}: recorded as nan (record only)")
    return out


def _xrt_rbv(s: Session) -> Dict[str, Optional[float]]:
    out = {}
    for k, pv in s.profile.xrt_motors.items():
        out[k] = s.dev.xrt_motor_rbv(pv)
    return out


def _xrt_park(s: Session, e_eV: float):
    if getattr(s.profile, 'xrt_locked', False):
        s.print(f"XRT locked (profile xrt_locked): not parked for {e_eV:.1f} eV; the arm stays where it is "
                f"(x.profile_set(xrt_locked=False) to allow)")
        return
    off = s.profile.xrt_crystal_offset_deg
    if s.dev.world is not None:
        s.dev.xrt.park(e_eV, off)
    else:
        # move_feespec_energy uses pcdsdevices .mv(), which does not wait: wait here for all three
        # axes (E1 run 8, 12-04: th was still moving during the run)
        x = s.dev.xrt
        pos = x.get_feespec_positions(e_eV / 1000.0, crystal_angle_offset=off)
        h = x.hxrsss
        sts = [h.tth.move(pos['camera_angle'], wait=False), h.camy.move(pos['camera_y'], wait=False),
               h.th.move(pos['crystal_angle'], wait=False)]
        for st in sts:
            st.wait(timeout=120)
        s.print(f"XRT parked for {e_eV:.1f} eV: th {h.th.position:.4f} (target {pos['crystal_angle']:.4f}), "
                f"tth {h.tth.position:.4f} (target {pos['camera_angle']:.4f}), camy {h.camy.position:.4f}")


def _xrt_parked(s: Session) -> bool:
    if s.dev.world is not None:
        return abs(s.dev.xrt.parked_eV - s.profile.xrt_park_eV) < 0.01 and \
            any(v for v in s.dev.xrt.motors.values())
    st = s.rec.data.get('steps', {}).get('e1') or {}
    return bool(st)


def _zyla(s: Session, frames: int = 5) -> dict:
    try:
        z = s.dev.zyla.read(frames)
    except TypeError:
        z = s.dev.zyla.read()
    z = dict(z)
    if 'max' not in z:
        z['max'] = _f(s.dev.get(s.profile.xrt_max_pv))
    return z


def _grab(s: Session, cam: str, frames: int = 50) -> dict:
    """Camera centroid (px) and FWHM over ``frames`` frames."""
    if s.dev.world is not None:
        return s.dev.camera(cam).grab(frames)
    pv = s.profile.yag_cams.get(cam)
    if not pv:
        raise StepError(f"camera {cam}: no PV in the profile")
    from tfs.transfocator_scan import gigE_camera_accessor
    acc = gigE_camera_accessor(pv)
    imgs = []
    t_end = time.time() + max(10.0, 0.2 * frames)
    while len(imgs) < frames and time.time() < t_end:
        imgs.append(np.asarray(acc.get_image(), dtype=float))
        time.sleep(0.05)
    if not imgs:
        raise StepError(f"camera {cam} ({pv}): no frame")
    img = np.mean(imgs, axis=0)
    peak = float(img.max())
    im = img - np.median(img)
    im[im < 0.1 * im.max()] = 0
    if not im.sum() > 0:
        raise StepError(f"no beam on camera {cam} ({pv}): beam, pulse picker, YAG, exposure/gain")
    rows, cols = np.indices(im.shape)
    w = im.sum()
    cx, cy = (cols * im).sum() / w, (rows * im).sum() / w
    sx = math.sqrt(max(((cols - cx) ** 2 * im).sum() / w, 0.0))
    sy = math.sqrt(max(((rows - cy) ** 2 * im).sum() / w, 0.0))
    return dict(cx=float(cx), cy=float(cy), fwhm_x=2.355 * sx, fwhm_y=2.355 * sy, peak=peak,
                saturated=bool(peak >= 0.98 * (4095 if peak < 4096 else 65535)), frames=len(imgs))


def _cam_settings(s: Session, cam: str) -> dict:
    out = {}
    for k, pv in (s.profile.yag_exposure_pvs.get(cam) or {}).items():
        if pv:
            out[k] = s.dev.get(pv)
    return out


def _lenses_in(s: Session) -> List[int]:
    try:
        if s.dev.world is not None:
            return s.dev.tfs.inserted()
        t = s.dev.tfs
        return [n for n in range(2, 11) if getattr(getattr(t, f'tfs_{n:02d}'), 'inserted', False)]
    except Exception:
        return []


def _tfs_lens_objs(s: Session, lenses):
    if s.dev.world is not None:
        return tuple(int(n) for n in lenses)
    return [getattr(s.dev.tfs, f'tfs_{int(n):02d}') for n in lenses]


def _pp_block_markers(s: Session) -> Dict[str, bool]:
    if s.dev.world is not None:
        v = bool(getattr(s.dev.world.tfs, 'PP_BLOCK', False))
        return {'tfs.align': v, 'tfs.transfocator': v}
    out = {}
    for mod in ('tfs.align', 'tfs.transfocator'):
        try:
            import importlib
            out[mod] = getattr(importlib.import_module(mod), 'PP_BLOCK', False) is True
        except Exception:
            out[mod] = False
    return out


def _require_profile(s: Session, step: str):
    miss = s.profile.validate(step)
    if miss:
        raise StepError(f"profile fields not set for {step}: {miss} (x.profile_set(<field>=...) "
                        f"after Tier 1)")


def _one_point(s: Session, kind: str, e_real: Optional[float], dwell: float, hook=None,
               require_in=True, **kw):
    """One-point scan (one DAQ run): DCCM to e_real (or where it is), request per settings."""
    if e_real is None:
        sp = s.dev.dccm_setpoint_eV()
        if not _fin(sp):
            sp = s.dev.dccm_rbv_eV()[0]
        if not _fin(sp):
            raise StepError("DCCM energy setpoint and readback unreadable: refused (no DCCM move to an unknown energy)")
        pt = PointSpec(e_dccm=float(sp), dwell_s=dwell, request='none')
        kw.setdefault('approach_first', False)
    else:
        pt = PointSpec(e_real=float(e_real), dwell_s=dwell)
    kws = dict(require_dccm_in=require_in, point_hook=hook)
    if e_real is not None and require_in:
        kws['k_windows'] = [k_window(s)]
        kws['o_first'] = _o_first(s, float(e_real))
    kws.update(kw)
    return _plan(s, kind, [pt], **kws)


def _o_first(s: Session, e_real: float) -> float:
    """Window centre offset for the first subscan (6.1); 0 before D1 (the retry covers +-2 eV)."""
    frozen = None
    rep = s.rec.accepted('repeatability')
    if rep and isinstance(rep.get('map'), dict):
        frozen = rep['map'].get('table')
    sm = s.rec.accepted('subscan_map')
    d3m = sm.get('smooth_model') if sm else None
    d1 = None
    e = s.rec.accepted('d1_seeded')
    if e:
        d1 = [(r['e_real_eV'], r['subscan_offset_eV']) for r in e.get('d1') or []
              if _fin(r.get('subscan_offset_eV'))]
    if not d1 and s.last_d1_offsets:
        d1 = s.last_d1_offsets
    o, _src = ss.first_offset(e_real, frozen, d3m, d1)
    if o is None:
        o = getattr(s.profile, 'seed_offset_eV', None)     # measured SET1 - DCCM (x.overlap / profile default)
    return 0.0 if o is None else float(o)


def _propose(s: Session, name: str, value, unit: str, **kw):
    if 'forced' in kw:                       # envelope key: the step's force goes in its own field
        kw['forced_step'] = bool(kw.pop('forced'))
    try:
        return s.rec.propose(name, value, unit, **kw)
    except Exception as e:
        s.print(f"WARNING pending {name} not written: {type(e).__name__}: {e}")
        return None


# ---------------------------------------------------------------------------
# 5.3 settings


def _setting(s: Session, name: str, new, reason: str = '', forced=False):
    if s.engine.running:
        raise StepError("a scan is running: settings change applies to the next scan; refused now")
    old = getattr(s.settings, name)
    setattr(s.settings, name, new)
    if old != new:
        s.rec.settings_change(name, old, new, reason=reason, forced=forced)
    return old


def set_monitor(s: Session, i0='DG2') -> StepResult:
    if i0 not in s.profile.normalization_monitors:
        raise StepError(f"i0 must be one of {s.profile.normalization_monitors}")
    old = _setting(s, 'i0_mon', i0, 'set_monitor')
    pv = s.profile.throughput_monitors[i0]
    return StepResult('set_monitor', None, None, dict(old=old, new=i0),
                      text=f"DONE I0 monitor {old} -> {i0}: {pv} (BLD {s.profile.bld_names.get(i0)})")


def set_throughput_monitor(s: Session, name, force=False, reason='') -> StepResult:
    p = s.profile
    if name not in p.throughput_monitors:
        raise StepError(f"name must be one of {list(p.throughput_monitors)}")
    r_m = s.dev.ca_rate(p.throughput_monitors[name], 5.0)
    r_g = s.dev.ca_rate(p.gas_detector_pv, 5.0)
    lim = p.ca_min_updates_per_s
    if (r_m < lim or r_g < lim) and not force:
        raise StepError(f"CA rate {name} {r_m:.1f}/s, GD {r_g:.1f}/s below {lim}/s (force=True, reason=...)")
    old = _setting(s, 'tput_mon', name, reason or 'set_throughput_monitor', forced=force)
    lvl = _level(s)
    if lvl in (0, 1):
        new_lvl = 0 if name == p.throughput_default else 1
        if new_lvl != lvl:
            _setting(s, 'subscan_mode', new_lvl, 'set_throughput_monitor')
    s.ami('set_throughput_monitor')
    return StepResult('set_throughput_monitor', None, None, dict(rate=r_m, gd_rate=r_g),
                      text=f"DONE throughput monitor {old} -> {name} ({p.throughput_monitors[name]}, "
                           f"{r_m:.0f} updates/s; GD {r_g:.0f}/s); level {_level(s)}")


def seed_control(s: Session, mode) -> StepResult:
    if mode not in ('coupled', 'independent'):
        raise StepError("mode 'coupled' or 'independent'")
    if mode == 'independent':
        if not s.dev.interlock.is_open('seed') and s.dev.interlock.live:
            raise StepError("independent seed control needs SET3 and a passed x.first_use_seed() "
                            "(SET3 absent on 12/4: coupled only)")
        if not s.dev.interlock.live and not s.dev.connected(s.profile.seed_pv):
            raise StepError("SET3 absent: coupled seed control only")
    old = s.settings.seed_ctrl
    if old != mode:
        _setting(s, 'seed_ctrl', mode, 'seed_control')
        s.rec.on_seed_control_switch(f'seed control {old} -> {mode}')
        if s.settings.map_mode:
            _setting(s, 'map_mode', False, 'seed control switch')
    s.ami('seed_control')
    return StepResult('seed_control', None, text=f"DONE seed control {old} -> {mode}")


def subscan_mode(s: Session, level, reason) -> StepResult:
    if not reason or not str(reason).strip():
        raise StepError("reason must be a non-empty string")
    level = int(level)
    if level not in (0, 1, 2, 3, 4):
        raise StepError("level 0-4 (D14)")
    if level == 2:
        miss = s.profile.validate('subscan_level2')
        if miss:
            raise StepError(f"level 2 needs the AMI export PVs in the profile: {miss}")
    if level == 3 and s.rec.accepted('subscan_map') is None and s.rec.accepted('repeatability') is None:
        raise StepError("level 3 needs an accepted subscan map of this shift")
    if level == 4:
        return beam_mode(s, 'sase', reason=reason)
    old = _level(s)
    if s.settings.beam_mode == 'sase':
        _setting(s, 'remembered_level', level, reason)
        txt = f"DONE level {level} remembered (beam SASE, level 4 until x.beam_mode('seeded'))"
    else:
        _setting(s, 'subscan_mode', level, reason)
        txt = f"DONE SUBSCAN LEVEL {old} -> {level}: {reason}"
    s.dev.post(txt, tag='subscan')
    s.ami('subscan_mode')
    return StepResult('subscan_mode', None, text=txt, posted=True)


def map_mode(s: Session, on, reason='', force=False) -> StepResult:
    if not on:
        _setting(s, 'map_mode', False, reason or 'off')
        s.ami('map_mode')
        return StepResult('map_mode', None, text='DONE map mode off')
    g = calib.guard_map_mode(s.rec, s.settings, s.shift_id)
    unmet = _guard_check(s, g, force, reason)
    _setting(s, 'map_mode', True, reason, forced=bool(unmet))
    s.ami('map_mode')
    return StepResult('map_mode', None, text='DONE map mode on')


def beam_mode(s: Session, mode, retune=False, keep=False, force=False, reason='') -> StepResult:
    if mode not in ('seeded', 'sase'):
        raise StepError("mode 'seeded' or 'sase'")
    st = s.settings
    old = st.beam_mode
    flags = []
    if mode == 'sase':
        if st.subscan_mode != 4:
            _setting(s, 'remembered_level', st.subscan_mode, 'beam_mode sase')
        _setting(s, 'subscan_mode', 4, 'beam_mode sase')
        _setting(s, 'beam_mode', 'sase', reason or 'beam_mode')
    else:
        dl = calib.seeding_deadline(s.shift_id, s.shifts)
        if calib.TIME_GUARDS and dl is not None and calib.to_local(s.now()) > dl and s.rec.accepted('d1_seeded') is None \
                and not force:
            raise StepError(f"seeding deadline {dl:%H:%M} passed and no D1-seeded this shift (D31): "
                            f"SASE production for the rest of the shift; force=True, reason=... to override")
        was_sase = old == 'sase' or any(r.get('setting') == 'beam_mode' and r.get('new') == 'sase'
                                        for r in s.rec.data.get('settings_log', [])[-50:])
        _setting(s, 'beam_mode', 'seeded', reason or 'beam_mode')
        _setting(s, 'subscan_mode', int(st.remembered_level), 'beam_mode seeded')
        if (retune or (was_sase and old == 'sase')) and not keep:
            if s.rec.accepted('d1_seeded') or s.rec.accepted('subscan_map') or \
                    s.rec.accepted('repeatability') or s.rec.accepted('acceptance'):
                s.rec.on_retune(reason or ('retune' if retune else 'SASE interlude'))
                flags.append('retune: d1_seeded, subscan_map, repeatability, acceptance stale')
        elif keep:
            flags.append('keep=True: seeded constants kept (logged departure)')
    s.rec.event('beam_mode', old=old, new=mode, retune=bool(retune), keep=bool(keep), reason=reason)
    s.ami('beam_mode %s' % mode)
    txt = f"DONE beam mode {old} -> {mode}, subscan level {st.subscan_mode}" + \
        (f"; {'; '.join(flags)}" if flags else '')
    s.dev.post(txt, tag='beam_mode')
    return StepResult('beam_mode', None, flags=flags, text=txt, posted=True)


def set_sample(s: Session, name) -> StepResult:
    prob = calib.sample_problem(name)
    if prob:
        raise StepError(prob)
    old = _setting(s, 'sample', str(name), 'set_sample')
    s.ami('set_sample')
    return StepResult('set_sample', None, text=f"DONE sample {old} -> {name} "
                                                f"({'jet' if calib.sample_is_jet(name) else 'not a jet sample'})")


# ---------------------------------------------------------------------------
# 5.2 first use


def first_use_dccm_insert(s: Session, timeout=60.0) -> StepResult:
    st = s.dev.dccm_state()
    if st != 'OUT':
        raise StepError(f"DCCM state {st}: first use needs OUT (already IN: x.dccm_in())")
    if s.rec.step_status('e1') is None:
        s.print("WARNING E1 not in the registry: E1 needs the DCCM out (D6)")
    if not _yes(s, "DG1/DG2 YAGs out and ACR told the DCCM goes in (it serves every HXR hutch)?"):
        raise StepError("not confirmed")
    T0 = s.dev.att_T()
    s.print(f"MFX attenuator T = {T0:.3g} (stays in through the insertion; set to 1 at IN, D76); "
            f"AT2L0 T = {s.dev.at2l0_T():.3g} (read only)")
    out = rq.insert_dccm(s.dev, timeout=timeout, first_use=True)
    rec = dict(passed=bool(out['state_in']), t_utc=s.clock.iso(), shift_id=s.shift_id,
               detail={k: out.get(k) for k in ('att_at2l0', 'att_mfx_before', 'att_mfx_at_in',
                                               'att_mfx_after', 'att_to_1_s', 'time_to_in_s',
                                               'states', 'reason')})
    if out['state_in']:
        s.dev.interlock.open_lock('dccm_insert', rec)
    s.rec.set_first_use('dccm_insert', rec['passed'], detail=rec['detail'])
    s.rec.event('dccm_in', first_use=True, **{k: out.get(k) for k in (
        'att_at2l0', 'att_mfx_before', 'att_mfx_after', 'att_to_1_s', 'wave8_before', 'wave8_after')})
    txt = (f"DCCM IN in {out.get('time_to_in_s') or float('nan'):.1f} s; MFX att {out['att_mfx_before']:.3g} "
           f"-> {out.get('att_mfx_after')}; AT2L0 {out.get('att_at2l0')}")
    if not out['passed']:
        txt += f"; {out['reason']}"
    return _done(s, 'first_use_dccm_insert', out['passed'], txt, values=out)


def dccm_in(s: Session, e_dccm=None, timeout=60.0) -> StepResult:
    st0 = s.dev.dccm_state()
    if st0 is None:
        raise StepError("DCCM state unreadable")
    had_out = bool(s.rec.events('dccm_out'))
    out = rq.insert_dccm(s.dev, timeout=timeout)
    if not out['state_in']:
        return _done(s, 'dccm_in', False, out['reason'], values=out)
    off, ok = dccm_offset(s)
    e = float(e_dccm) if e_dccm is not None else XANES_K_CENTER_EV - off
    # B1: the first move after an insertion can be from the 9 keV park (~40 s): 300 s
    tmo = s.profile.dccm_class_timeout_s
    mv1 = s.dev.move_dccm(e - sc.DCCM_APPROACH_EV, timeout=tmo)
    mv = s.dev.move_dccm(e, timeout=tmo)
    s.rec.event('dccm_in', **{k: out.get(k) for k in ('att_mfx_before', 'att_mfx_after', 'att_to_1_s',
                                                      'wave8_before', 'wave8_after', 'sent_insert')})
    if had_out and out['sent_insert']:
        s.rec.on_dccm_reinsert('DCCM out and in again')
    s.print("NOTE x.s1_check() after seeded beam is final (D26)")
    passed = out['passed'] and mv['settled']
    txt = (f"DCCM IN (insert sent: {out['sent_insert']}), MFX att {out.get('att_mfx_after')}, DCCM "
           f"{mv['rbv_eV']:.2f} eV (sp {e:.2f}{'' if ok else ', no DCCM offset yet'})")
    if not out['att_ok']:
        txt += '; ' + out['reason']
    return _done(s, 'dccm_in', passed, txt, values=dict(out, e_dccm=e))


def dccm_out(s: Session, att_t=1e-2, timeout=60.0, force=False, reason='') -> StepResult:
    if s.engine.running:
        raise StepError("a scan is running")
    st = s.dev.dccm_state()
    if st is None:
        raise StepError("DCCM state unreadable: refused")
    if st == 'OUT':
        return StepResult('dccm_out', None, text='DONE DCCM already OUT: no command sent')
    if not _yes(s, "DG1/DG2 YAGs out?") or not _yes(s, "ACR told the DCCM comes out?"):
        raise StepError("not confirmed")
    out = rq.remove_dccm(s.dev, att_t=att_t, timeout=timeout)
    s.rec.event('dccm_out', reason=reason, **{k: out.get(k) for k in (
        'att_before', 'att_after', 'time_to_out_s', 'wave8_before', 'wave8_after')})
    txt = f"DCCM OUT: {reason or '(no reason)'}; att {out.get('att_before')} -> {out.get('att_after')}"
    if not out['passed']:
        txt += '; ' + (out.get('reason') or '') + \
            " (remove from the DCCM/PMPS screen, confirm OUT by the DG1/DG2 jump)"
    return _done(s, 'dccm_out', out['passed'], txt, values=out, tag='dccm')


def dccm_test(s: Session, delta_eV=20.0, move=True, timeout=60.0, settle=3.0, walk=False,
              sweep=False, record=False, force=False, reason='') -> StepResult:
    p, d = s.profile, s.dev
    g = lambda pv: d.get(pv)
    lines = [f"CODE  state {d.dccm_state()}, PLC State {g(p.dccm_plc_state)}, Done {g(p.dccm_done)}, "
             f"Error {g(p.dccm_error)}",
             f"CAL   AngleOffset {[g(x) for x in p.dccm_angle_offset_pvs]}, Coupled {g(p.dccm_coupled_rbv)}"]
    r1, r2 = d.dccm_rbv_eV()
    lines.append(f"NOW   CRYS:01 {r1:.2f} eV, CRYS:02 {r2:.2f} eV, setpoint {d.dccm_setpoint_eV():.2f} eV")
    if walk or sweep:
        lines.append("walk/sweep are Tier 4 options not in this build")
    if not move:
        for ln in lines:
            s.print(ln)
        return _done(s, 'dccm_test', None, 'readout only', values=dict(lines=lines))
    sp0 = d.dccm_setpoint_eV()
    if not _fin(sp0):
        sp0 = r1
    t0 = s.now()
    up = d.move_dccm(sp0 + delta_eV, timeout=timeout)
    lines.append(f"UP    {sp0 + delta_eV:.2f}: rbv {up['rbv_eV']:.2f}, {up['t_done'] - up['t_move_start']:.1f} s, "
                 f"settled {up['settled']}")
    s.clock.sleep(settle)
    back = d.move_dccm(sp0 - sc.DCCM_APPROACH_EV, timeout=timeout)
    back = d.move_dccm(sp0, timeout=timeout)
    lines.append(f"BACK  {sp0:.2f}: rbv {back['rbv_eV']:.2f}, settled {back['settled']}")
    moved = _fin(up['rbv_eV']) and abs(up['rbv_eV'] - r1) > 0.5 * abs(delta_eV)
    lines.append(f"VERDICT {'MOVED' if moved else 'NO MOTION'} ({s.now() - t0:.1f} s)")
    for ln in lines:
        s.print(ln)
    return _done(s, 'dccm_test', bool(moved), lines[-1], values=dict(lines=lines))


def first_use_vernier(s: Session, delta_eV=1.0, follow_s=1.0) -> StepResult:
    out = rq.first_use_vernier(s.dev, s.ask, delta_eV=delta_eV, follow_s=follow_s)
    out['shift_id'] = s.shift_id
    s.rec.set_first_use('vernier', out['passed'], detail=out.get('detail'))
    det = out.get('detail') or {}
    txt = f"SET1 +{delta_eV} eV and back; AO805 toggled {det.get('ao805_toggled')}" + \
        ('' if out['passed'] else f"; {det.get('reason')}")
    return _done(s, 'first_use_vernier', bool(out['passed']), txt, values=out)


def first_use_k(s: Session, acr_list=None, target=None) -> StepResult:
    out = rq.first_use_k(s.dev, s.ask, acr_list=acr_list, target=target, kreq=s.engine.kreq)
    out['shift_id'] = s.shift_id
    s.rec.set_first_use('k', out['passed'], detail=out.get('detail'))
    det = out.get('detail') or {}
    try:
        import mfx.undulator_timing as ut
        s.rec.set_block(('machine',), dict(s.rec.data.get('machine') or {}, acr_list_eV=list(ut.ACR_LIST_EV),
                                            k_max_eV=ut.K_MAX_EV, dead_band_um=det.get('dead_band')))
    except Exception:
        pass
    reqs = det.get('requests') or []
    txt = (f"K {det.get('set2_start')} -> {det.get('target')}: " +
           ', '.join(f"ack {r.get('ack_s')} s done {r.get('done_s')} s" for r in reqs))
    if not out['passed']:
        txt += f"; {det.get('reason')}; ACR sets K by hand, x.procedure('k_manual')"
    return _done(s, 'first_use_k', bool(out['passed']), txt, values=out)


def first_use_seed(s: Session, delta_eV=1.0, follow_s=1.0) -> StepResult:
    out = rq.first_use_seed(s.dev, s.ask, delta_eV=delta_eV, follow_s=follow_s)
    s.rec.set_first_use('seed', out['passed'], detail=out.get('detail'))
    if out['passed'] is None:
        if s.settings.seed_ctrl != 'coupled':
            _setting(s, 'seed_ctrl', 'coupled', 'SET3 absent')
        return _done(s, 'first_use_seed', None, "SET3 absent: coupled seed control", values=out)
    return _done(s, 'first_use_seed', bool(out['passed']),
                 'SET3 +delta and back' + ('' if out['passed'] else f"; {out['detail'].get('reason')}"),
                 values=out)


# ---------------------------------------------------------------------------
# 5.4 phase P (pink)


def e1_pink_foil(s: Session, k=None, state_s=E1_STATE_S, att=None, record=True) -> StepResult:
    d, p = s.dev, s.profile
    st = d.dccm_state()
    if st != 'OUT':
        raise StepError(f"E1 needs the DCCM OUT (reads {st}; D6)")
    _require_profile(s, 'e1')
    if s.rec.events('dccm_in'):
        s.print("WARNING the DCCM was already inserted this shift: E1 belongs before the first insertion")
    if k is not None:
        s.engine.kreq.place(float(k))
    set2 = _f(d.get(p.k_pv))
    s.print(f"SASE centre guess SET2 + {PRIOR_K_OFFSET_EV} = {set2 + PRIOR_K_OFFSET_EV:.1f} eV (prior)")
    rbv = _xrt_rbv(s)
    if not _xrt_parked(s):
        _xrt_park(s, p.xrt_park_eV)
    arm0 = _xrt_rbv(s)
    # pink beam: default att=None leaves the MFX attenuator as the operator set it (safety, 12-04:
    # T=1 would send full pink downstream); att=<T> writes it (DCCM OUT only)
    T = d.att_T()
    if att is not None and not (_fin(T) and abs(T - float(att)) <= 0.01 * max(float(att), 1e-6)):
        d.set_att(float(att))
    pos = {'out': p.xrt_foil_out_position, 'in': p.xrt_fe_foil_position}
    zmax = []

    def hook(eng, i, spec, ctx):
        ok_all = True
        for state in E1_SEQUENCE:
            ok = eng.filter_move(pos[state], point=i)
            ok_all = ok_all and ok
            if not ok:
                raise sc.ScanStop('event', f"filter not at {pos[state]} in 30 s")
            z = _zyla(s, 1)
            rd = eng.dwell(state_s, point=i, xrt_foil=state, zyla_max_adu=z.get('max'),
                           xrt_total=z.get('total'), note=f"e1 {state}")
            zmax.append((state, z.get('max')))
        eng.filter_move(pos['out'], point=i)
        return dict(ok=ok_all)

    plan = _one_point(s, 'e1_pink_foil', None, state_s, hook=hook, require_in=False, record=record,
                      xrt_check=True)
    res = _run(s, plan, 'e1')
    arm1 = _xrt_rbv(s)
    moved = any(_fin(arm0.get(k_)) and _fin(arm1.get(k_)) and abs(arm0[k_] - arm1[k_]) > 2e-3 for k_ in arm0)
    zexp = {k_: d.get(v) for k_, v in p.xrt_exposure_pvs.items() if v}
    s.rec.set_block(('repointing', 'e1'), dict(run=_run_int(res), arm_rbv=arm1, arm_rbv_before_park=rbv,
                                               filter_positions=pos, att=d.att_T(), att_at2l0=d.at2l0_T(),
                                               zyla=zexp, zyla_max_adu=zmax))
    passed = res.status == 'complete' and not moved
    txt = (f"run {res.label}: {len(zmax)} foil states x {state_s:g} s, Zyla max {[m for _, m in zmax]} "
           f"(recorded, not judged, D66); AT2L0 {d.at2l0_T():.3g}; ARP PA-E1 gives the edge pixel")
    if moved:
        txt += '; XRT arm moved during the run'
    if res.status != 'complete':
        txt += f"; {res.stop_reason}"
    return _done(s, 'e1', passed, txt, run=res.run, scan_id=res.scan_id,
                 values=dict(zyla_max=zmax, status=res.status), tag='e1')


def rowland_align(s: Session, run_length=60, energy=7130.0, record=True, force=False, reason='') -> StepResult:
    d, p = s.dev, s.profile
    st = d.dccm_state()
    g = s.rec.guard('rowland_align')
    g.require(s.settings.sample == 'ip_foil', f"sample 'ip_foil' (is '{s.settings.sample}')")
    g.require(st in ('IN', 'OUT'), f"DCCM state readable IN or OUT (reads {st})")
    if st == 'IN':
        g.constant('dccm_offset').constant('k_offset')
        g.never_forceable(_lock_ok(s, 'vernier'), 'vernier lock closed (x.first_use_vernier())')
    unmet = _guard_check(s, g, force, reason)
    if not p.rowland_motors:
        s.print("WARNING rowland_motors empty: RBVs not recorded")
    rbv0 = {k: _f(d.get(pv + ('' if d.world is not None else '.RBV'))) for k, pv in p.rowland_motors.items()}
    T = d.att_T()

    def hook(eng, i, spec, ctx):
        rd = eng.dwell(float(run_length), point=i, note='rowland ' + ','.join(f"{k}={v}" for k, v in rbv0.items()))
        return dict(ratio=rd['ratio'])

    plan = _one_point(s, 'rowland_align', float(energy) if st == 'IN' else None, float(run_length),
                      hook=hook, require_in=(st == 'IN'), record=record, forced=bool(unmet))
    res = _run(s, plan, 'rowland')
    _propose(s, 'rowland', p.rowland.get('bragg_deg'), 'deg', sigma_reason='record only; ARP PA-RW',
             method=dict(kind='check run', dccm_state=st), runs=[_run_int(res)] if _run_int(res) else [],
             reflection=p.rowland.get('crystal'), bragg_deg=p.rowland.get('bragg_deg'), motor_rbv=rbv0,
             att_mfx=T, run=_run_int(res))
    return _done(s, 'rowland', None, f"run {res.label} ({res.status}), DCCM {st}, analyzer {rbv0}, "
                 f"MFX att {T:.3g}; ARP PA-RW posts the line; accept after ROI v0",
                 run=res.run, scan_id=res.scan_id, tag='rowland')


def _ratio_dg2_dg1(s: Session, seconds=10.0) -> float:
    """DG2/DG1 W8 ratio for T_meas; record only: nan with a warning when a PV does not
    connect or the read fails (review B3), never an exception."""
    p = s.profile
    try:
        r = s.dev.read_mean(p.throughput_monitors['DG2'], p.throughput_monitors['DG1'], seconds)
    except Exception as e:
        s.print(f"WARNING DG2/DG1 ratio not read ({type(e).__name__}: {e}): T_meas recorded as nan")
        return float('nan')
    return _f(r.get('ratio')) if r.get('ok') or _fin(r.get('ratio')) else float('nan')


def _att_write_count(s: Session, t0: float) -> int:
    """Code writes that lower the attenuator below att_mfx_open_min since t0 (D70); a write of
    T=1 (blade11_restore, D76) is not a breach."""
    rdes = s.profile.att_mfx_rdes_pv
    lo = s.profile.att_mfx_open_min
    return sum(1 for w in s.dev.writes if w.get('t', 0) >= t0 and w.get('target') == rdes
               and w.get('source', 'code') == 'code' and not _f(w.get('value')) >= lo)


def _copy_zip(s: Session, src, prefix=''):
    if not src:
        return None, None
    src = Path(src)
    dst_dir = s.shift_dir / 'tfs'
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / (prefix + src.name)
    shutil.copy2(src, dst)
    import hashlib
    return str(dst), hashlib.sha256(dst.read_bytes()).hexdigest()


def _newest_zip(t0: float):
    home = Path(os.path.expanduser('~'))
    zs = [z for z in home.glob('tfs_align_*.zip') if z.stat().st_mtime >= t0 - 5]
    return str(max(zs, key=lambda z: z.stat().st_mtime)) if zs else None


def _align(s: Session, lenses, method, write_in_set, dccm_in, blade11_restore=False, reason=None):
    d = s.dev
    if d.world is not None:
        out = d.tfs.align_lenses(tuple(lenses), cam='DG2', method=method, write_in_set=write_in_set,
                                 zip_dir=s.shift_dir / 'tfs' / 'raw', blade11_restore=blade11_restore)
        return out.get('zip')
    import tfs.align as tal
    from tfs.transfocator_scan import gigE_camera_accessor
    cam = gigE_camera_accessor(s.profile.yag_cams['DG2'])
    t0 = time.time()
    kw = dict(method=method, write_in_set=write_in_set)
    # M7: decide from the signature, never from a TypeError raised inside the alignment
    params = _sig_params(tal.align_lenses)
    if 'dccm_in' in params:
        kw['dccm_in'] = dccm_in
    elif dccm_in:
        raise StepError("tfs.align.align_lenses has no dccm_in argument (old tfs on the path?): "
                        "restart mfx3 on the 1020947-seeded-xas branch (review B0)")
    if blade11_restore:
        if 'blade11_restore' not in params:
            raise StepError("tfs.align.align_lenses has no blade11_restore argument (old tfs): restart mfx3")
        kw.update(blade11_restore=True, reason=reason, _logged=True)
    tal.align_lenses(d.tfs, _tfs_lens_objs(s, lenses), cam, **kw)
    return _newest_zip(t0)


def _sig_params(fn) -> set:
    import inspect
    try:
        return set(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        return set()


def s3_crl_align(s: Session, lenses=(4, 5, 6), method='ring', write_in_set=None, test=False,
                 force=False, reason='', blade11_restore=False, external=False) -> StepResult:
    d, p = s.dev, s.profile
    st = d.dccm_state()
    lenses = tuple(int(n) for n in lenses)
    if external:
        return _s3_external(s, lenses, test, st)
    if blade11_restore:
        if test:
            raise StepError("blade11_restore applies to the alignment of record (DCCM IN); the pink test "
                            "re-applies the transmission itself")
        if not reason or not str(reason).strip():
            raise StepError("blade11_restore=True needs reason='<PI ruling>' (D78 departure: T=1.0 only, "
                            "never lower, after each lens move with the DCCM IN)")
    _require_no_prefocus(s, 's3_crl_align')
    markers = _pp_block_markers(s)
    t_start = s.now()
    if test:
        if st != 'OUT':
            raise StepError(f"pink CRL test needs the DCCM OUT (reads {st}); with the DCCM IN run "
                            f"x.s3_crl_align(lenses) (the alignment of record)")
        if write_in_set is not None:
            raise StepError("pink test: write_in_set must stay at its default (the pink result is "
                            "never the lens in-set)")
        if not _yes(s, "DG2 YAG in, exposure/gain set for pink flux (attenuator as you set it)?"):
            raise StepError("not confirmed")
        T = d.att_T()
        exc, zip_path = None, None
        t_out = _ratio_dg2_dg1(s, 10.0)
        try:
            zip_path = _align(s, lenses, method, None, False)
        except Exception as e:
            exc = f"{type(e).__name__}: {e}"
        t_in = _ratio_dg2_dg1(s, 10.0)
        try:
            d.tfs.remove_all()
        except Exception as e:
            exc = (exc or '') + f"; remove_all failed: {e!r}"
        z, sha = (None, None)
        try:
            z, sha = _copy_zip(s, zip_path, 'pink_test_')
        except Exception as e:
            s.print(f"WARNING zip copy: {e!r}")
        dur = s.now() - t_start
        tm = t_in / t_out if _fin(t_in) and _fin(t_out) and t_out > 0 else None
        s.rec.event('crl_align_test', lens_set=list(lenses), method=method, dccm_state='OUT', att_mfx=T,
                    t_meas=tm, duration_s=dur, align_zip=z, align_zip_sha256=sha, exception=exc)
        return _done(s, 's3_pink_test', None, f"S3 pink test (D77, record only): {dur / 60:.1f} min "
                     f"(~20 min planned), T_meas {tm}, att {T:.3g}, lenses removed"
                     + (f"; exception: {exc}" if exc else ''), values=dict(exception=exc, zip=z))
    # alignment of record, DCCM IN
    g = s.rec.guard('s3_crl_align')
    g.dccm_state(st, 'IN')
    g.require(markers.get('tfs.align') is True,
              "tfs.align.PP_BLOCK absent: the D75 pulse-picker-only beam block is not on the branch "
              "(force=True, reason=<PI ruling> records it, 9.3)")
    pps = d.pp_state()
    g.require(str(pps).upper() in ('OPEN', 'IN', 'NONE') or d.world is not None,
              f"pulse picker OPEN (reads {pps}; no FLIP-FLOP/BURST)")
    unmet = _guard_check(s, g, force, reason)
    if not _yes(s, f"DG2 YAG in, exposure/gain set for mono beam (no attenuator, D70); lenses {lenses}?"):
        raise StepError("not confirmed")
    T0 = _att_warn(s)
    rdes0 = _f(d.get(p.att_mfx_rdes_pv))
    # no lens move here: align_lenses takes the lenses out itself, behind the pulse picker (D75);
    # the lenses-out DG2/DG1 reference needs the lenses out already (S1 runs lenses out)
    t_out = _ratio_dg2_dg1(s, 10.0) if not _lenses_in(s) else float('nan')
    if not _fin(t_out):
        s.print("NOTE lenses in at the start: T_meas needs a lenses-out reading; not measured")
    tw = s.now()
    if blade11_restore:
        d.post(f"PI RULING S3 blade11_restore: after each lens move with the DCCM IN the attenuator is set to "
               f"T=1.0 (never lower) if its readback is < {p.att_mfx_open_min}: {reason}", tag='pi_ruling')
    try:
        zip_path = _align(s, lenses, method, write_in_set, True, blade11_restore, reason)
    except Exception as e:
        return _done(s, 's3', False, f"align_lenses raised: {type(e).__name__}: {e}; lenses left where "
                     f"align_lenses left them (its printout says where each was)", values=dict(unmet=unmet))
    n_att = _att_write_count(s, tw) if d.world is not None else 0
    rdes1 = _f(d.get(p.att_mfx_rdes_pv))
    att_moved = n_att > 0 or (_fin(rdes0) and _fin(rdes1) and rdes1 < rdes0 - 1e-9)
    n_b11 = sum(1 for w in d.writes if w.get('t', 0) >= tw and w.get('kind') == 'plc')
    if sorted(_lenses_in(s)) != sorted(lenses):
        d.tfs.insert_set(lenses) if d.world is not None else None
    t_in = _ratio_dg2_dg1(s, 10.0)
    tm = t_in / t_out if _fin(t_in) and _fin(t_out) and t_out > 0 else float('nan')
    tmod = p.tfs_model_t
    flag = _fin(tm) and abs(tm / tmod - 1) > S3_T_FLAG
    yag = _grab(s, 'DG2', 50)
    _enter(s, "Take the DG2 YAG out (lenses-in reference wave8 next).")
    w8 = _wave8_mean(s, 10.0, 20)
    z, sha = _copy_zip(s, zip_path)
    ref = dict(dg2_yag_px=[yag['cx'], yag['cy']], wave8_xy_mm=w8, e_real_eV=XANES_K_CENTER_EV,
               lens_set=list(lenses))
    _propose(s, 'lenses', ','.join(f"{n:02d}" for n in lenses), '-',
             sigma_reason='alignment; T_meas from 10 s means', method=dict(kind='tfs.align', method=method),
             runs=[], lens_set=list(lenses), t_meas=tm if _fin(tm) else None, t_model=tmod,
             ref_lenses_in=ref, align_zip=z, align_zip_sha256=sha, att_moved=bool(att_moved),
             blade11_in_count=n_b11, forced=bool(unmet))
    if markers.get('tfs.transfocator'):
        b11 = f", blade11_restore=True, reason={reason!r}" if blade11_restore else ''
        s.print(f"lens_minder: tfs.lens_minder(lenses={lenses}{b11}) in a second mfx3 session "
                f"(pulse-picker-only block, D75)")
    else:
        s.print("lens_minder: tfs.transfocator.PP_BLOCK absent: do not start lens_minder with the DCCM IN (9.3)")
    txt = f"lenses {lenses} aligned; T_meas {tm:.3f} vs model {tmod} ({'FLAG' if flag else 'ok'})"
    passed = not att_moved
    if att_moved:
        txt += "; att_moved: the attenuator request dropped during the alignment (D70 breach): att(1), rerun"
    return _done(s, 's3', passed, txt, values=dict(t_meas=tm, att_moved=att_moved, unmet=unmet),
                 flags=['t_meas'] if flag else [])


def _s3_external(s: Session, lenses, test, st) -> StepResult:
    """S3 run by Amine Lamouchi / slimbark with their own alignment code (outside this session):
    no lens or attenuator motion here. Pink test: one event. DCCM IN: record the lenses-in
    references (DG2 YAG, wave8) for x.s1_check() and propose 'lenses' (D59, D69)."""
    d, p = s.dev, s.profile
    _require_no_prefocus(s, 's3_crl_align')
    T = d.att_T()
    if test:
        if st != 'OUT':
            raise StepError(f"pink CRL test needs the DCCM OUT (reads {st})")
        s.rec.event('crl_align_test', lens_set=list(lenses), method='external', dccm_state='OUT',
                    att_mfx=T, lenses_in_after=_lenses_in(s))
        return _done(s, 's3_pink_test', None, f"S3 pink test by external code recorded (D77, record only); "
                     f"att {T}; lenses now in: {_lenses_in(s)} (should be none)")
    if st != 'IN':
        raise StepError(f"S3 of record needs the DCCM IN (reads {st})")
    if sorted(_lenses_in(s)) != sorted(lenses):
        raise StepError(f"inserted lenses {_lenses_in(s)} differ from {lenses}: finish the external alignment "
                        f"with exactly these lenses in, then rerun x.s3_crl_align({lenses}, external=True)")
    if not _yes(s, f"external alignment of lenses {lenses} finished, DG2 YAG in (exposure/gain, no attenuator)?"):
        raise StepError("not confirmed")
    yag = _grab(s, 'DG2', 50)
    _enter(s, "Take the DG2 YAG out (lenses-in reference wave8 next).")
    w8 = _wave8_mean(s, 10.0, 20)
    t_in = _ratio_dg2_dg1(s, 10.0)
    ref = dict(dg2_yag_px=[yag['cx'], yag['cy']], wave8_xy_mm=w8, e_real_eV=XANES_K_CENTER_EV,
               lens_set=list(lenses))
    att_low = _fin(T) and T < p.att_mfx_open_min
    _propose(s, 'lenses', ','.join(f"{n:02d}" for n in lenses), '-',
             sigma_reason='external alignment (Amine Lamouchi / slimbark code); references recorded here',
             method=dict(kind='external', method='external'), runs=[], lens_set=list(lenses),
             t_meas=None, t_model=p.tfs_model_t, ref_lenses_in=ref, align_zip=None, align_zip_sha256=None,
             att_moved=bool(att_low), blade11_in_count=None, forced=False, dg2_dg1_lenses_in=t_in)
    txt = (f"lenses {lenses} aligned externally; references recorded (DG2 YAG {yag['cx']}, {yag['cy']} px); "
           f"att {T}")
    if att_low:
        txt += "; attenuator readback < 1 with the DCCM IN (D70): set it back to 1 before any measurement"
    return _done(s, 's3', not att_low, txt, values=dict(att=T, dg2_dg1=t_in))


def _blade11_state(s: Session):
    """Blade 11 state: the attenuator object's filter11 if it has one, else caget <att_blade11_pv>:STATE."""
    d, p = s.dev, s.profile
    if d.world is not None:
        return 'IN' if d.world.att.blade11_in() else 'OUT'
    try:
        f11 = getattr(d.att, 'filter11', None)
        if f11 is not None:
            return str(f11.state.get(as_string=True))
    except Exception:
        pass
    v = d.get(p.att_blade11_pv + ':STATE', as_string=True)
    return None if v is None else str(v)


def blade11_watch(s: Session, seconds=15) -> StepResult:
    """Read only (review B2 / D78 check): print blade 11 state, MFX:ATT:COM:R_CUR and the lens
    interlock once per second for ``seconds``. Writes nothing."""
    d, p = s.dev, s.profile
    rcur = p.att_mfx_trans_pv or (p.att_mfx_rdes_pv.replace('R_DES', 'R_CUR'))
    rows = []
    n = max(1, int(round(float(seconds))))
    for i in range(n + 1):
        b = _blade11_state(s)
        T = d.att_T()
        flt = d.get('MFX:LENS:BEAM:FAULTED') if d.world is None else None
        rows.append(dict(t=i, blade11=b, r_cur=T, faulted=flt))
        s.print(f"  t={i:3d} s  {p.att_blade11_pv}:STATE {b}   {rcur} {T:.3g}"
                + (f"   MFX:LENS:BEAM:FAULTED {flt}" if flt is not None else ''))
        if i < n:
            s.clock.sleep(1.0)
    last = rows[-1]
    out = last['blade11'] is not None and str(last['blade11']).upper() == 'OUT' and _fin(last['r_cur']) \
        and last['r_cur'] >= p.att_mfx_open_min
    txt = (f"blade 11 {last['blade11']}, R_CUR {last['r_cur']:.3g} after {n} s: " +
           ("D78 holds (the PLC took blade 11 out)" if out else
            "blade 11 still in / readback < 0.99: D78 does not hold; with a PI ruling use "
            "x.s3_crl_align(lenses, blade11_restore=True, reason='<ruling>')"))
    return StepResult('blade11_watch', None, values=dict(rows=rows), text=f"DONE {txt}")


def lens_ab(s: Session, energy=LENS_AB_EV, measure_s=60, **kw) -> StepResult:
    raise StepError("lens_ab withdrawn (D79, 2026-12-04): no prefocus lens in December, the TFS interlock "
                    "stays active; lens sets come from the no-prefocus plan B (04,05,06; 02,07 from 7200 eV; "
                    "02,03,05,06 from 7343 eV)")


# ---------------------------------------------------------------------------
# 5.5 phase S


def s7_k_offset(s: Session, ks=None, half=S7_HALF_EV, step=S7_STEP_EV, read_s=S7_READ_S,
                vernier_gain=None, centre=None, record=True, force=False, reason='') -> StepResult:
    import mfx.undulator_timing as ut
    d, p = s.dev, s.profile
    g = s.rec.guard('s7_k_offset')
    g.dccm_state(d.dccm_state(), 'IN')
    g.beam_mode(s.settings.beam_mode, 'sase')
    k_manual = not _lock_ok(s, 'k')
    if k_manual:
        g.require(False, "k lock closed (x.first_use_k()); force=True follows the K-manual rule")
    mon = p.throughput_monitors[s.settings.tput_mon if s.settings.tput_mon else p.throughput_default]
    rate = d.ca_rate(mon, 2.0)
    g.require(rate >= p.ca_min_updates_per_s, f"CA rate {mon} {rate:.1f}/s >= {p.ca_min_updates_per_s}")
    unmet = _guard_check(s, g, force, reason)
    if vernier_gain:
        s.print("NOTE vernier-gain check not in this build: vernier_gain = 1.0, not measured")
    if ks is None and KEEP_K:
        cur = _f(d.get(p.k_pv))
        if _fin(cur):
            ks = [float(cur)]
            try:
                s.engine.kreq.reached_from_below = float(cur)
            except Exception:
                pass
    if ks is None:
        lst = np.asarray(ut.acr_list(), float)
        ks = [float(lst[int(np.argmin(np.abs(lst - (XANES_K_CENTER_EV - PRIOR_K_OFFSET_EV))))])]
    ks = sorted(float(k) for k in ks)
    windows, runs, flags = [], [], []
    for k in ks:
        set1 = _f(d.get(p.vernier_pv))
        c0 = float(centre) if centre is not None else k + PRIOR_K_OFFSET_EV + (set1 - k)
        es = [round(c0 - half + i * step, 3) for i in range(int(round(2 * half / step)) + 1)]
        pts = [PointSpec(e_dccm=e, dwell_s=read_s, request='none') for e in es]
        plan = _plan(s, 's7_k_offset', pts, k_windows=[KWindow(k, k + PRIOR_K_OFFSET_EV, 0)],
                     record=record, forced=bool(unmet), k_manual=k_manual and bool(force),
                     k_manual_ask=s.ask, sidecar_extra=dict(s7_centre_guess=c0))
        # the K window check would test real energies only; DCCM points are not checked
        res = _run(s, plan, 's7')
        runs.append(_run_int(res))
        e = np.array([r['e_sp'] for r in res.dwell], float)
        t = np.array([r['ratio'] if r.get('ok') else np.nan for r in res.dwell], float)
        try:
            fit = fits.sase_center(e, t)
        except Exception as ex:
            fit = dict(ok=False, reason=f"{type(ex).__name__}: {ex}")
        cen, fw = _f(fit.get('center')), _f(fit.get('fwhm'))
        inside = bool(_fin(cen) and es[0] < cen < es[-1])
        kd = fits.k_offset_dccm(cen, k, set1) if _fin(cen) else float('nan')
        ok = bool(fit.get('ok')) and inside and S7_FWHM_OK_EV[0] <= fw <= S7_FWHM_OK_EV[1]
        if not ok:
            flags.append(f"K {k}: centre {cen:.1f}, FWHM {fw:.1f} ({fit.get('reason', '')})")
        if abs(set1 - k) > 5:
            s.print(f"WARNING |SET1 - K| = {abs(set1 - k):.1f} eV with the gain not measured")
        windows.append(dict(k_req_eV=k, approach='up', set1_eV=set1, vernier_offset_eV=set1 - k,
                            centre_dccm_eV=cen, k_offset_dccm_eV=kd, fwhm_eV=fw,
                            sigma=_f(fit.get('err'), None) if fit.get('err') is not None else None,
                            run=_run_int(res), centre_inside_scan=inside, ok=ok, status=res.status))
        s.dev.post(f"S7 K {k:.1f}: SASE centre {cen:.2f} eV (DCCM), FWHM {fw:.1f} eV, "
                   f"k_offset_dccm {kd:+.2f} eV", tag='s7', run=_run_int(res))
    passed = bool(windows) and all(w['ok'] for w in windows)
    if windows and _fin(windows[0]['k_offset_dccm_eV']):
        sig = windows[0].get('sigma')
        _propose(s, 'k_offset', windows[0]['k_offset_dccm_eV'], 'eV', sigma=sig if _fin(sig) else None,
                 sigma_reason=None if _fin(sig) else 'fit_peak error unavailable',
                 method=dict(kind='fit_peak', axis='dccm setpoint', half_eV=half, step_eV=step),
                 runs=[r for r in runs if r], windows=windows,
                 model=dict(deg=0, coef=[windows[0]['k_offset_dccm_eV']], ref_eV=windows[0]['k_req_eV']),
                 vernier_gain=1.0, vernier_gain_measured=False, dead_band_um=None, forced=bool(unmet))
    txt = '; '.join(f"K {w['k_req_eV']:.1f}: offset_dccm {w['k_offset_dccm_eV']:+.2f} eV FWHM "
                    f"{w['fwhm_eV']:.1f}" for w in windows)
    if not passed:
        txt += "; check SASE through the DCCM (seed out?), K reached? rerun with centre= if at an edge"
    return _done(s, 's7', passed, txt, run=runs[-1] if runs else None, values=dict(windows=windows),
                 flags=flags)


def s4_dccm_foil(s: Session, norm=None, segments=None, dwell=S4_DWELL_S, prior_offset_eV=None,
                 when='start', record=True, force=False, reason='') -> StepResult:
    d, p = s.dev, s.profile
    if when not in ('start', 'end'):
        raise StepError("when 'start' or 'end'")
    g = s.rec.guard('s4_dccm_foil')
    g.dccm_state(d.dccm_state(), 'IN')
    acc = s.rec.accepted('dccm_offset')
    if when == 'start':
        g.beam_mode(s.settings.beam_mode, 'sase')
    else:
        g.require(acc is not None, 'S4e needs an accepted dccm_offset of this shift')
        if s.settings.beam_mode == 'seeded':
            s.print("WARNING S4e with seeded beam: the in-passband line can bias the result by ~0.45 eV")
    unmet = _guard_check(s, g, force, reason)
    _require_profile(s, 's4')
    if norm is None:
        norm = (acc or {}).get('normalization_option') if when == 'end' else None
        norm = norm or 'xrt_line_over_hxx'
    if norm not in S4_NORM_OPTIONS:
        raise StepError(f"norm must be one of {S4_NORM_OPTIONS}")
    if when == 'end':
        c = _f(acc.get('inflection_dccm_eV'), REFERENCE_EDGE_EV - dccm_offset(s)[0])
        n = int(round(2 * S4E_HALF_EV / S4E_STEP_EV)) + 1
        es = [round(c - S4E_HALF_EV + i * S4E_STEP_EV, 3) for i in range(n)]
    else:
        po = 0.0 if prior_offset_eV is None else float(prior_offset_eV)
        segs = segments if segments is not None else tuple((a - po, b - po, st) for a, b, st in S4_SEGMENTS_DCCM)
        es = sc.segments_grid(segs)
    if not _xrt_parked(s):
        if _yes(s, f"XRT arm not at the E1 park: park at {p.xrt_park_eV} eV?"):
            _xrt_park(s, p.xrt_park_eV)
    if acc is None and s.rec.accepted('k_offset') is None:
        s.print("WARNING k_offset not accepted: predicted SASE centre unknown")
    fe, out_pos = p.xrt_fe_foil_position, p.xrt_foil_out_position
    data = []
    hxx = p.throughput_monitors['HXX']

    def read(eng, i, foil):
        rd = d.read_mean(hxx, p.gas_detector_pv, dwell)
        z = _zyla(s, 3)
        eng.row('dwell', point=i, subscan_index=0, t_dwell_start=rd['t_start'], t_dwell_end=rd['t_end'],
                tput_mean=rd['signal'], tput_n=rd['n_signal'], gd_mean_mJ=rd['norm'], gd_n=rd['n_norm'],
                tput_ratio=rd['ratio'] if rd['ok'] else None, xrt_foil=foil, xrt_total=z.get('total'),
                zyla_max_adu=z.get('max'), dccm_sp_eV=ctx_sp[0])
        return _f(z.get('total')) / _f(rd['signal']) if _f(rd['signal']) > 0 else float('nan')

    ctx_sp = [None]

    def hook(eng, i, spec, ctx):
        ctx_sp[0] = ctx['e_sp']
        rbv = ctx['move']['rbv_eV'] if ctx.get('move') else ctx['e_sp']
        if norm == 'xrt_line_over_hxx':
            if i == 0 and not eng.filter_move(fe, point=i):
                raise sc.ScanStop('event', f"filter not at {fe}")
            r = read(eng, i, 'in')
            data.append((ctx['e_sp'], rbv, -math.log(r) if r > 0 else float('nan')))
            if i == len(es) - 1:
                eng.filter_move(out_pos, point=i)
        else:
            eng.filter_move(out_pos, point=i)
            r_out = read(eng, i, 'out')
            eng.filter_move(fe, point=i)
            r_in = read(eng, i, 'in')
            mu = -math.log(r_in / r_out) if r_in > 0 and r_out > 0 else float('nan')
            data.append((ctx['e_sp'], rbv, mu))
            if i == len(es) - 1:
                eng.filter_move(out_pos, point=i)
        return {}

    pts = [PointSpec(e_dccm=e, dwell_s=dwell, request='none') for e in es]
    plan = _plan(s, 's4_dccm_foil', pts, point_hook=hook, record=record, when=when,
                 normalization_option=norm, forced=bool(unmet))
    res = _run(s, plan, 's4' if when == 'start' else 's4e')
    if not data:
        return _done(s, 's4' if when == 'start' else 's4e', False, f"no data ({res.stop_reason})",
                     run=res.run)
    e_rbv = [x[1] for x in data]
    mu = [x[2] for x in data]
    fit = fits.edge_inflection(e_rbv, mu=mu)
    infl, sig, off = fit['inflection_eV'], fit['sigma_eV'], fit['offset_eV']
    name = 's4' if when == 'start' else 's4e'
    if when == 'end':
        drift = off - _f(acc.get('offset_eV', acc.get('value')))
        for k, v in (('offset_eV_end', off), ('offset_end_sigma_eV', sig), ('offset_end_run', _run_int(res)),
                     ('offset_end_beam_mode', s.settings.beam_mode), ('offset_drift_eV', drift)):
            s.rec.set_block(('dccm', k), v)
        return _done(s, name, None if fit['ok'] else False,
                     f"S4e: DCCM offset end = {off:.2f} eV, drift {drift:+.2f} eV (record only)",
                     run=res.run, scan_id=res.scan_id, values=dict(fit=fit))
    passed = bool(fit['ok']) and abs(off) <= 5.0 and _fin(sig) and sig <= S4_SIGMA_FAIL_EV
    if fit['ok']:
        plc = {k: d.get(pv) for k, pv in zip(('angle_offset_1_deg', 'angle_offset_2_deg'), p.dccm_angle_offset_pvs)}
        _propose(s, 'dccm_offset', off, 'eV', sigma=sig if _fin(sig) else None,
                 sigma_reason=None if _fin(sig) else 'fit sigma unavailable',
                 method=dict(kind='edge_inflection', fit=fit['method'], norm=norm),
                 runs=[_run_int(res)] if _run_int(res) else [], offset_eV=off, inflection_dccm_eV=infl,
                 edge_jump=fit['edge_jump'], normalization_option=norm, **plc)
    txt = f"DCCM offset = {off:.2f} +- {sig:.2f} eV (inflection {infl:.2f} eV on the DCCM axis, {norm})"
    if not fit['ok']:
        txt += f"; {fit['reason']}: x.s4_dccm_foil(segments=((7070, 7160, 1.0),)) for the wide window"
    elif abs(off) > 5:
        txt += "; |offset| > 5 eV: alarm, PCDS check (x.dccm_test(move=False)), force to accept"
    elif not (sig <= S4_SIGMA_FAIL_EV):
        txt += "; sigma > 0.1 eV: rerun with norm='inout' or longer dwell"
    return _done(s, name, passed, txt, run=res.run, scan_id=res.scan_id, values=dict(fit=fit))


def _follow_plan(s: Session, kind, energies, dwell, hook=None, **kw):
    pts = [PointSpec(e_real=float(e), dwell_s=dwell) for e in energies]
    kws = dict(k_windows=[k_window(s)], point_hook=hook)
    if s.settings.beam_mode == 'seeded':
        kws['o_first'] = _o_first(s, float(energies[0]))
    kws.update(kw)
    return _plan(s, kind, pts, **kws)


def s6_spec_maps(s: Session, grid=S6_GRID_EV, dwell=S6_DWELL_S, record=True, force=False, reason='') -> StepResult:
    d, p = s.dev, s.profile
    g = s.rec.guard('s6_spec_maps')
    g.dccm_state(d.dccm_state(), 'IN')
    g.constant('dccm_offset').constant('k_offset')
    g.never_forceable(_lock_ok(s, 'vernier'), 'vernier lock closed (x.first_use_vernier())')
    unmet = _guard_check(s, g, force, reason)
    if s.settings.beam_mode == 'seeded':
        s.print("seeded beam: every point is dropped from the XRT and SEER fits (04 PA-S5/S6); this run "
                "makes no maps; rerun after S10 while SASE is still there, else in the SASE production "
                "filler (D77): x.beam_mode('sase') and rerun")
    if s.rec.step_status('s10') != 'pass':
        s.print("NOTE S10 not done: the SEER map of this run is flagged")
    if s.settings.sample != 'none':
        s.print(f"WARNING sample '{s.settings.sample}': the SEER no-sample reference wants the IP empty")
    if not _yes(s, "Kapton flag in and epix100 in the partition?"):
        raise StepError("not confirmed")
    pts = []

    def hook(eng, i, spec, ctx):
        rd = eng.dwell(spec.dwell_s, point=i, e_real_eV=spec.e_real, dccm_sp_eV=ctx['e_sp'])
        z = _zyla(s, 5)
        eng.row('xrt', point=i, xrt_total=z.get('total'), zyla_max_adu=z.get('max'),
                note=f"zyla px {z.get('px')}")
        rbv = ctx['move']['rbv_eV'] if ctx.get('move') else ctx['e_sp']
        pts.append(dict(e_dccm=rbv, px=_f(z.get('px')), max=_f(z.get('max')), ok=bool(z.get('ok')),
                        sase=s.settings.beam_mode == 'sase'))
        return {}

    res = _run(s, _follow_plan(s, 's6_spec_maps', grid, dwell, hook, record=record, forced=bool(unmet)), 's6')
    use = [q for q in pts if q['sase'] and q['ok'] and _fin(q['px'])]
    if len(use) < 8:
        return _done(s, 's6', False, f"no SASE points ({len(use)} usable): no XRT map", run=res.run,
                     scan_id=res.scan_id)
    m = fits.linear_map([q['px'] for q in use], [q['e_dccm'] for q in use])
    off, _ = dccm_offset(s)
    sat = any(q['max'] >= 0.95 * p.xrt_full_scale_adu for q in use if _fin(q['max']))
    c1 = _f(m.get('c1'))
    passed = bool(m.get('ok')) and _f(m.get('resid_rms_px')) < S6_RESID_PX_MAX and \
        S6_C1_RANGE[0] <= abs(c1) <= S6_C1_RANGE[1] and not sat
    px7111 = (REFERENCE_EDGE_EV - off - _f(m.get('c0'))) / c1 if c1 else None
    _propose(s, 'xrt_map', c1, 'eV/px', sigma_reason='linear fit; resid in the entry',
             method=dict(kind='linear_map', n=len(use)), runs=[_run_int(res)] if _run_int(res) else [],
             crystal=p.xrt_crystal, c0_dccm_eV=_f(m.get('c0')), c0_real_eV=_f(m.get('c0')) + off,
             c1_eV_per_px=c1, resid_rms_px=_f(m.get('resid_rms_px')), resid_rms_eV=_f(m.get('resid_rms_eV')),
             px_at_7111p2=px7111, target_col_px=p.xrt_npx / 2, arm_rbv=_xrt_rbv(s), tracking_mode='parked',
             beam_mode=s.settings.beam_mode, n_points_used=len(use), run=_run_int(res))
    return _done(s, 's6', passed, f"XRT map c1 {c1:.4f} eV/px, resid {_f(m.get('resid_rms_px')):.2f} px, "
                 f"{len(use)} SASE points{', SATURATED' if sat else ''}; SEER map from ARP",
                 run=res.run, scan_id=res.scan_id, values=dict(map=m))


def _dwell_chunks(eng, i, spec, ctx, total, chunk=1.0):
    vals = []
    n = max(1, int(round(total / chunk)))
    for _ in range(n):
        rd = eng.dwell(chunk, point=i, e_real_eV=spec.e_real, dccm_sp_eV=ctx['e_sp'])
        vals.append(_f(rd['ratio']) if rd['ok'] else float('nan'))
    return vals


def d1_sase(s: Session, energies=D1_ENERGIES_EV, dwell=D1_DWELL_S, record=True, force=False, reason='') -> StepResult:
    d = s.dev
    g = s.rec.guard('d1_sase')
    g.dccm_state(d.dccm_state(), 'IN')
    g.beam_mode(s.settings.beam_mode, 'sase')
    g.constant('k_offset').constant('dccm_offset')
    g.never_forceable(_lock_ok(s, 'vernier'), 'vernier lock closed (x.first_use_vernier())')
    unmet = _guard_check(s, g, force, reason)
    rows = []

    def hook(eng, i, spec, ctx):
        v = _dwell_chunks(eng, i, spec, ctx, dwell)
        a = np.array(v, float)
        good = a[np.isfinite(a)]
        rows.append(dict(e_real_eV=spec.e_real, t_sase=float(np.mean(good)) if good.size else float('nan'),
                         cv_sase=float(np.std(good) / np.mean(good)) if good.size > 1 else None,
                         n_valid=int(good.size), att_at2l0=d.at2l0_T()))
        return {}

    res = _run(s, _follow_plan(s, 'd1_sase', sorted(energies), dwell, hook, record=record,
                               forced=bool(unmet)), 'd1_sase')
    bad = [r['e_real_eV'] for r in rows if r['n_valid'] < 10]
    passed = res.status == 'complete' and not bad and len(rows) == len(energies)
    if rows:
        _propose(s, 'd1_sase', rows[len(rows) // 2]['t_sase'], 'tput/GD', sigma_reason='reference level',
                 method=dict(kind='dwell', dwell_s=dwell), runs=[_run_int(res)] if _run_int(res) else [],
                 d1=rows, run=_run_int(res))
    txt = ', '.join(f"{r['e_real_eV']:.0f} eV T {r['t_sase']:.3g} ({r['n_valid']} means)" for r in rows)
    if bad:
        txt += f"; fewer than 10 valid means at {bad}: rerun"
    elif passed:
        txt += "; tell ACR pure-SASE work is done: start seeding (D74)"
    return _done(s, 'd1_sase', passed, txt, run=res.run, scan_id=res.scan_id, values=dict(d1=rows))


# ---------------------------------------------------------------------------
# 5.6 phase W


def _need_in(s: Session, method):
    st = s.dev.dccm_state()
    if st != 'IN':
        raise StepError(f"{method} needs the DCCM IN (reads {st}; D26)")


def s1_crosshairs(s: Session, cams=('DG1', 'DG2', 'IP'), frames=50, record=True) -> StepResult:
    p, d = s.profile, s.dev
    _need_in(s, 's1_crosshairs')
    cams = tuple(c for c in cams if p.yag_cams.get(c))
    if dccm_offset(s)[1] is False:
        s.print("WARNING dccm_offset not accepted: DCCM axis used for 7122 eV")
    if _lenses_in(s):
        s.print(f"WARNING lenses in {_lenses_in(s)}: crosshairs are defined with lenses out")
    if not _lock_ok(s, 'vernier'):
        s.print("WARNING vernier lock closed: the DCCM moves alone (SASE centre sits at 7122 eV)")
    if not _yes(s, "YAG cameras: exposure/gain set for mono beam (no attenuator, D70)?"):
        raise StepError("not confirmed")
    yag, sets = {}, {}

    def hook(eng, i, spec, ctx):
        for c in cams:
            _enter(s, f"Put the {c} YAG in.")
            yag[c] = _grab(s, c, frames)
            sets[c] = _cam_settings(s, c)
            s.print(f"  {c}: centroid ({yag[c]['cx']:.1f}, {yag[c]['cy']:.1f}) px -> set the CamViewer crosshair")
        _enter(s, "All YAGs out (30 s monitor positions next).")
        eng.dwell(30.0, point=i, e_real_eV=spec.e_real, dccm_sp_eV=ctx['e_sp'])
        return {}

    req = 'auto' if _lock_ok(s, 'vernier') else 'none'
    plan = _one_point(s, 's1_crosshairs', XANES_K_CENTER_EV, 30.0, hook=hook, record=record,
                      request_mode=req)
    if req == 'none':
        plan.k_windows = []
    res = _run(s, plan, 's1')
    w8 = _wave8_mean(s, 5.0, 10)
    s.wave8_refs['s1'] = w8
    ok = res.status == 'complete' and len(yag) == len(cams)
    if ok:
        _propose(s, 'trajectory_s1', 'reference', '-', sigma_reason='camera centroids, 50 frames',
                 method=dict(kind='centroid', frames=frames), runs=[_run_int(res)] if _run_int(res) else [],
                 yag_px={c: [v['cx'], v['cy']] for c, v in yag.items()}, wave8_xy_mm=w8, dccm_state='IN',
                 lenses_in=[], camera_settings=sets, run=_run_int(res))
    return _done(s, 's1', ok, f"crosshairs {', '.join(f'{c} ({v['cx']:.0f},{v['cy']:.0f})' for c, v in yag.items())}"
                 f"; wave8 {w8}", run=res.run, scan_id=res.scan_id)


def s2_dccm_walk(s: Session, energies=S2_ENERGIES_EV, cam='DG2', frames=50, record=True,
                 force=False, reason='') -> StepResult:
    p, d = s.profile, s.dev
    g = s.rec.guard('s2_dccm_walk')
    g.dccm_state(d.dccm_state(), 'IN')
    g.constant('trajectory_s1').constant('dccm_offset').constant('k_offset')
    g.never_forceable(_lock_ok(s, 'vernier'), 'vernier lock closed (x.first_use_vernier())')
    unmet = _guard_check(s, g, force, reason)
    if _lenses_in(s):
        s.print("WARNING lenses in: S2 runs lenses out")
    if not _yes(s, f"{cam} YAG in, exposure/gain set (no attenuator)?"):
        raise StepError("not confirmed")
    s1 = s.rec.accepted('trajectory_s1') or {}
    ref = s1.get('wave8_xy_mm') or {}
    rows = []

    def hook(eng, i, spec, ctx):
        c = _grab(s, cam, frames)
        w = d.wave8_xy()
        eng.dwell(1.0, point=i, e_real_eV=spec.e_real, dccm_sp_eV=ctx['e_sp'], note=f"{cam} {c['cx']:.1f},{c['cy']:.1f}")
        rows.append(dict(e_real_eV=spec.e_real, px=[c['cx'], c['cy']], wave8=w))
        return {}

    pts = [PointSpec(e_real=float(e), dwell_s=1.0) for e in energies]          # order kept (D62)
    plan = _plan(s, 's2_dccm_walk', pts, point_hook=hook, k_windows=[k_window(s)], record=record,
                 o_first=_o_first(s, float(energies[0])), forced=bool(unmet))
    res = _run(s, plan, 's2')
    flags = []
    for r in rows:
        for mon, xy in r['wave8'].items():
            if mon in ref and any(abs(_f(a) - _f(b)) > S1_TOL_MM for a, b in zip(xy, ref[mon])):
                flags.append(f"{mon} at {r['e_real_eV']} eV off S1 by > {S1_TOL_MM} mm")
    pxs = np.array([r['px'] for r in rows], float) if rows else np.zeros((0, 2))
    walk_px = (pxs.max(0) - pxs.min(0)).tolist() if len(pxs) else None
    _propose(s, 'trajectory_s2', walk_px, 'px', sigma_reason='record only (D62)', method=dict(kind='walk', cam=cam),
             runs=[_run_int(res)] if _run_int(res) else [], s2_walk_ip_um=None, walk_px=walk_px,
             walk_rows=rows)
    return _done(s, 's2', None, f"walk {walk_px} px on {cam} over {list(energies)} eV (DCCM ends at "
                 f"{energies[-1]} eV)" + (f"; {flags}" if flags else ''), run=res.run, scan_id=res.scan_id,
                 flags=flags)


def s9_focus(s: Session, lenses=(4, 5, 6), z=None, energy=XANES_K_CENTER_EV) -> StepResult:
    p, d = s.profile, s.dev
    _need_in(s, 's9_focus')
    _require_no_prefocus(s, 's9_focus')
    _require_profile(s, 's9')
    lenses = tuple(int(n) for n in lenses)
    if sorted(_lenses_in(s)) != sorted(lenses):
        raise StepError(f"inserted lenses {_lenses_in(s)} differ from {lenses}")
    if not _yes(s, "IP camera exposure/gain set so the focused spot does not saturate (no attenuator)?"):
        raise StepError("not confirmed")
    from .profile import tfs_model_z
    zm = tfs_model_z(p, energy)
    stage = d.tfs.translation
    out_dir = s.shift_dir / 'tfs'
    out_dir.mkdir(parents=True, exist_ok=True)

    def zscan(zs):
        w, sat = [], False
        for zz in zs:
            stage.mv(float(zz), wait=True, timeout=60)
            c = _grab(s, 'IP', 10)
            w.append(0.5 * (c['fwhm_x'] + c['fwhm_y']))
            sat = sat or bool(c.get('saturated'))
        return list(w), sat

    coarse = np.arange(zm - 40.0, zm + 40.0 + 1e-6, 4.0) if z is None else np.asarray(z, float)
    wc, sat1 = zscan(coarse)
    f1 = fits.fit_waist(coarse, wc)
    if f1['edge']:
        return _done(s, 's9', False, f"waist at the {'low' if f1['edge'] < 0 else 'high'} end of the coarse "
                     f"scan: rerun with z= shifted 40 mm toward it")
    zc = f1['best_z'] if _fin(f1['best_z']) else coarse[int(np.argmin(wc))]
    fine = np.arange(zc - 12.0, zc + 12.0 + 1e-6, 1.5)
    wf, sat2 = zscan(fine)
    f2 = fits.fit_waist(fine, wf)
    best = f2['best_z'] if f2['ok'] else zc
    stage.mv(float(best), wait=True, timeout=60)
    ref = _grab(s, 'IP', 50)
    w8 = _wave8_mean(s, 5.0, 10)
    with open(out_dir / f"s9_zscan_{calib.utc_stamp(s.now())}.csv", 'w') as fh:
        fh.write('z_mm,fwhm_px,scan\n')
        for zz, ww in zip(coarse, wc):
            fh.write(f"{zz:.3f},{ww:.3f},coarse\n")
        for zz, ww in zip(fine, wf):
            fh.write(f"{zz:.3f},{ww:.3f},fine\n")
    um = p.yag_um_per_px.get('IP')
    off = best - zm
    _propose(s, 'focus', float(best), 'mm', sigma_reason='parabola vertex; no error model',
             method=dict(kind='fit_waist'), runs=[], lens_set=list(lenses), energy_eV=energy,
             best_z_mm=float(best), model_z_mm=zm, offset_mm=float(off), waist_fwhm_px=f2['w_min'],
             waist_fwhm_um=(f2['w_min'] * um) if um else None, saturated=sat1 or sat2,
             waist_inside_scan=bool(f2['ok']),
             ref_lenses_in=dict(ip_yag_px=[ref['cx'], ref['cy']], wave8_xy_mm=w8,
                                tfs_z_mm=float(best), e_real_eV=energy))
    txt = f"waist z {best:.1f} mm (model {zm:.1f}, offset {off:+.1f} mm), FWHM {f2['w_min']:.1f} px"
    if abs(off) > 15:
        txt += "; check the photon energy before trusting either number"
    if sat1 or sat2:
        txt += "; SATURATED: lower the IP camera exposure/gain 3x, rerun (never an attenuator)"
    return _done(s, 's9', bool(f2['ok']) and not (sat1 or sat2), txt)


def _seer_run_dwell(s: Session):
    def run_dwell(run_length=SEER_CHECK_S, sample='kapton', kind='seer_check', run_name='', energy=XANES_K_CENTER_EV,
                  record=True):
        plan = _one_point(s, 'seer_check', float(energy), float(run_length), record=record,
                          sample=sample, sidecar_extra=dict(daq_run_name=run_name))
        res = _run(s, plan, 'seer_check')
        return dict(run=res.run, status=res.status, scan_id=res.scan_id)
    return run_dwell


def seer_check(s: Session, run_length=SEER_CHECK_S, energy=XANES_K_CENTER_EV, record=True) -> StepResult:
    from . import seer
    g = s.rec.guard('seer_check')
    g.never_forceable(_lock_ok(s, 'vernier'), 'vernier lock closed (x.first_use_vernier())')
    g.check()
    out = seer.check(s.dev, s.shift_id, run_dwell=_seer_run_dwell(s), run_length=run_length,
                     energy=energy, record=record, printer=s.print)
    return StepResult('seer_check', out.get('passed'), out.get('run'), out, text=out.get('text', ''))


def seer_save(s: Session, tag=None) -> StepResult:
    from . import seer
    tag = tag or seer.tag_for(s.shift_id)
    rec = seer.save(s.dev, tag, s.shift_id, shift_dir=s.shift_dir, printer=s.print)
    return StepResult('seer_save', None, None, rec, text=f"DONE SEER positions saved as {tag}")


def seer_restore(s: Session, tag) -> StepResult:
    from . import seer
    out = seer.restore(s.dev, tag, s.shift_id, shift_dir=s.shift_dir, scan_running=s.engine.running,
                       ask=s.ask, printer=s.print)
    return StepResult('seer_restore', None, None, out,
                      text=('DONE SEER restored' if out.get('moved') else f"DONE not moved: {out.get('reason')}"))


def s10_seer_align(s: Session, done=False, run_length=SEER_CHECK_S) -> StepResult:
    from . import seer
    _need_in(s, 's10_seer_align')
    for st in ('s3', 's9'):
        if s.rec.step_status(st) is None:
            s.print(f"WARNING {st} not run: SEER is aligned on focused beam as in production (D46)")
    if not done:
        s.print(_PROC_S10)
        r = seer_check(s, run_length=run_length)
        return StepResult('s10_seer_align', None, r.run, r.values, text=r.text)
    tag = seer.tag_for(s.shift_id)
    rec = seer.save(s.dev, tag, s.shift_id, shift_dir=s.shift_dir, printer=s.print)
    _propose(s, 'seer_positions', tag, '-', sigma_reason='positions, no error', method=dict(kind='seer_save'),
             runs=[], tag=tag, rbv=rec.get('rbv'), files=rec.get('files'))
    return _done(s, 's10', None, f"SEER saved as {tag}; x.cal_accept('seer_positions') passes S10", tag='seer')


_PROC_S10 = """S10 SEER alignment (D46, 8b): Kapton flag IN (shutter 4, stays in to the end of the shift);
epix100 powered and in the partition; move the Parker stages by hand, <= 0.5 mm per step, one
x.seer_check() per step; no line anywhere: x.seer_restore('ge620') as a starting guess; crystal tilt only
by hand. When the elastic line is centred: x.s10_seer_align(done=True), then x.cal_accept('seer_positions')."""


def s5_xrt_position(s: Session, energies=S5_ENERGIES_EV, frames=5, force=False, reason='') -> StepResult:
    p, d = s.profile, s.dev
    g = s.rec.guard('s5_xrt_position')
    g.dccm_state(d.dccm_state(), 'IN')
    g.constant('dccm_offset').constant('k_offset')
    g.never_forceable(_lock_ok(s, 'vernier'), 'vernier lock closed (x.first_use_vernier())')
    unmet = _guard_check(s, g, force, reason)
    if not _xrt_parked(s) and _yes(s, f"XRT arm off the park: park at {p.xrt_park_eV} eV?"):
        _xrt_park(s, p.xrt_park_eV)
    rows = {}

    def hook(eng, i, spec, ctx):
        z = _zyla(s, frames)
        eng.dwell(1.0, point=i, e_real_eV=spec.e_real, dccm_sp_eV=ctx['e_sp'], xrt_total=z.get('total'),
                  zyla_max_adu=z.get('max'), note=f"zyla px {z.get('px')}")
        rows[spec.e_real] = dict(px=_f(z.get('px')), fwhm_px=_f(z.get('fwhm_px')), max=_f(z.get('max')),
                                 ok=bool(z.get('ok')))
        return {}

    res = _run(s, _follow_plan(s, 's6_spec_maps', energies, 1.0, hook, record=False, forced=bool(unmet)), 's5')
    n = p.xrt_npx
    inimg = all(r['ok'] and 50 <= r['px'] <= n - 50 and r['max'] < 0.95 * p.xrt_full_scale_adu
                for r in rows.values()) and len(rows) == len(energies)
    park = min(rows, key=lambda e: abs(e - p.xrt_park_eV)) if rows else None
    miss = rows[park]['px'] - n / 2 if park is not None else float('nan')
    passed = inimg and _fin(miss) and abs(miss) <= S6_TARGET_PX_TOL
    _propose(s, 'xrt_position', rows[park]['px'] if park else None, 'px', sigma_reason='centroid',
             method=dict(kind='zyla line'), runs=[], px={str(k): v for k, v in rows.items()},
             target_col_px=n / 2, arm_rbv=_xrt_rbv(s), line_in_image=inimg, target_miss_px=miss)
    txt = f"line px {[round(r['px']) for r in rows.values()]}, {miss:+.0f} px from the target column"
    if not passed and _fin(miss):
        c1 = 0.03
        txt += f"; crystal offset change ~ {miss * c1 / 7122 * 57.3 * 2:.4f} deg would centre it (asks before re-park)"
    return _done(s, 's5', passed, txt)


def s8_lag_test(s: Session, energy=S8_ENERGY_EV, run_s=S8_RUN_S, record=True, force=False, reason='') -> StepResult:
    p, d = s.profile, s.dev
    g = s.rec.guard('s8_lag_test')
    g.dccm_state(d.dccm_state(), 'IN')
    g.require(s.settings.sample == 'ip_foil', f"sample 'ip_foil' (is '{s.settings.sample}')")
    g.constant('dccm_offset')
    g.never_forceable(_lock_ok(s, 'vernier'), 'vernier lock closed (x.first_use_vernier())')
    unmet = _guard_check(s, g, force, reason)
    if not _yes(s, "BYKIK drops on (ACR, >= 3 per run)?"):
        raise StepError("not confirmed")
    gds = []

    def hook(eng, i, spec, ctx):
        for _ in range(int(round(run_s / 10.0))):
            rd = eng.dwell(10.0, point=i, e_real_eV=spec.e_real, dccm_sp_eV=ctx['e_sp'])
            gds.append(_f(rd['norm']))
        return {}

    plan = _one_point(s, 's8_lag_test', float(energy), float(run_s), hook=hook, record=record, forced=bool(unmet))
    res = _run(s, plan, 's8')
    frac = float(np.mean([g_ > p.gd_min_mJ for g_ in gds])) if gds else 0.0
    passed = res.status == 'complete' and frac >= 0.9
    return _done(s, 's8', passed, f"run {res.label} {res.status}, GD above {p.gd_min_mJ} mJ {frac:.0%} of the "
                 f"time; lag verdict from AMI A16 / ARP PA2 (lags arrive as an sd fragment)",
                 run=res.run, scan_id=res.scan_id)


# ---------------------------------------------------------------------------
# 5.8 phase D, acceptance, production


def s1_check(s: Session, cams=('DG1', 'DG2', 'IP'), frames=50) -> StepResult:
    p, d = s.profile, s.dev
    g = s.rec.guard('s1_check')
    g.dccm_state(d.dccm_state(), 'IN')
    g.beam_mode(s.settings.beam_mode, 'seeded')
    g.constant('trajectory_s1')
    g.check()
    s1 = s.rec.accepted('trajectory_s1')
    l3 = s.rec.accepted('lenses')
    f9 = s.rec.accepted('focus')
    r3 = (l3 or {}).get('ref_lenses_in') or {}
    r9 = (f9 or {}).get('ref_lenses_in') or {}
    if r3 and sorted(_lenses_in(s)) != sorted(r3.get('lens_set') or []):
        raise StepError(f"inserted lenses {_lenses_in(s)} differ from the S3 set {r3.get('lens_set')}")
    cams = tuple(c for c in cams if p.yag_cams.get(c))
    cen = {}
    for c in cams:
        _enter(s, f"Put the {c} YAG in.")
        cen[c] = _grab(s, c, frames)
    _enter(s, "All YAGs out.")
    w8 = _wave8_mean(s, 5.0, 10)
    refs = {'HXX': ('s1', s1['wave8_xy_mm'].get('HXX')), 'DG1': ('s1', s1['wave8_xy_mm'].get('DG1'))}
    refs['DG2'] = ('s3', (r3.get('wave8_xy_mm') or {}).get('DG2')) if r3 else ('none', None)
    diff, flags = {}, []
    for mon, (src, ref) in refs.items():
        if ref is None:
            flags.append(f"{mon}: no lenses-in reference")
            continue
        diff[mon] = [w8[mon][0] - ref[0], w8[mon][1] - ref[1]]
    dg2 = [cen['DG2']['cx'] - r3['dg2_yag_px'][0], cen['DG2']['cy'] - r3['dg2_yag_px'][1]] \
        if r3 and 'DG2' in cen else None
    ip = [cen['IP']['cx'] - r9['ip_yag_px'][0], cen['IP']['cy'] - r9['ip_yag_px'][1]] \
        if r9 and 'IP' in cen else None
    um = p.yag_um_per_px.get('IP')
    passed = all(abs(v) <= S1_TOL_MM for xy in diff.values() for v in xy)
    _propose(s, 'trajectory_s1_seeded', 'pass' if passed else 'fail', '-', sigma_reason='wave8 means',
             method=dict(kind='S1prime'), runs=[], s1_seeded_minus_ref_mm=diff, dg2_yag_minus_s3_px=dg2,
             ip_yag_minus_s9_px=ip, ip_yag_minus_s9_um=[v * um for v in ip] if (ip and um) else None,
             refs_used={k: v[0] for k, v in refs.items()} | {'IP': 's9'})
    txt = f"offsets mm {diff}; DG2 YAG {dg2} px; IP {ip} px" + (f"; {flags}" if flags else '')
    if not passed:
        txt += "; recheck crosshairs; no active steering for DCCM repointing (D26); the shift lead decides"
    return _done(s, 's1_check', passed, txt, flags=flags)


def _sub_settings(s: Session):
    return ss.SubscanSettings(subscan_level=_level(s) if _level(s) in (0, 1, 2) else 0,
                              tput_mon=s.settings.tput_mon, estimator=s.settings.estimator,
                              seed_ctrl=s.settings.seed_ctrl)


def d1_seeded(s: Session, energies=None, dwell=D1_DWELL_S, wide_half=3.0,
              record=True, force=False, reason='') -> StepResult:
    d = s.dev
    if energies is None:
        # PI 12-04: stay where the seeding is tuned: one energy = the present DCCM energy (+ offset), small search
        off, _ = dccm_offset(s)
        e_now = _f(d.dccm_rbv_eV()[0]) + off
        energies = (round(e_now, 2),)
        o_start = _f(d.get(s.profile.vernier_pv)) - _f(d.dccm_rbv_eV()[0])     # present SET1 - DCCM
        if not _fin(o_start):
            o_start = 0.0
        s.print(f"D1 at the present energy {e_now:.2f} eV only, SET1 search +-{wide_half:g} eV around the present "
                f"SET1 (offset {o_start:+.2f} eV)")
    else:
        o_start = 0.0
    g = calib.guard_d1_seeded(s.rec, now=s.now(), shifts=s.shifts)
    g.dccm_state(d.dccm_state(), 'IN')
    g.beam_mode(s.settings.beam_mode, 'seeded')
    g.constant('dccm_offset').constant('k_offset')
    g.never_forceable(_lock_ok(s, 'seed' if s.settings.seed_ctrl == 'independent' else 'vernier'),
                      'request lock closed (first use not passed)')
    unmet = _guard_check(s, g, force, reason)
    sase = s.rec.accepted('d1_sase')
    lvl = {round(r['e_real_eV'], 2): r['t_sase'] for r in (sase or {}).get('d1') or []}
    rows, flags = [], []
    o_prev = [None]
    win = k_window(s)

    def hook(eng, i, spec, ctx):
        sub = ss.Subscan(d, s.clock, _sub_settings(s), row=eng.row)
        if o_prev[0] is None:
            r = sub.wide_search(ctx['e_sp'], o_start, half=wide_half, point_index=i, e_real=spec.e_real,
                                k_centre=win.centre_eV)
        else:
            r = sub.run(ctx['e_sp'], o_prev[0], point_index=i, e_real=spec.e_real, k_centre=win.centre_eV)
        if r.ok:
            o_prev[0] = r.offset
        v = _dwell_chunks(eng, i, spec, ctx, dwell)
        a = np.array(v, float)
        good = a[np.isfinite(a)]
        t = float(np.mean(good)) if good.size else float('nan')
        ref = lvl.get(round(spec.e_real, 2))
        rows.append(dict(e_real_eV=spec.e_real, t_seeded=t, ratio=t / ref if ref else None,
                         cv_seeded=float(np.std(good) / np.mean(good)) if good.size > 1 else None,
                         subscan_offset_eV=r.offset if r.ok else None, subscan_ok=bool(r.ok), flag=r.flag))
        return {}

    pts = [PointSpec(e_real=float(e), dwell_s=dwell, request='none') for e in sorted(energies)]
    plan = _plan(s, 'd1_seeded', pts, point_hook=hook, k_windows=[win], record=record, forced=bool(unmet))
    res = _run(s, plan, 'd1_seeded')
    s.last_d1_offsets = [(r['e_real_eV'], r['subscan_offset_eV']) for r in rows if r['subscan_offset_eV'] is not None]
    low = [r['e_real_eV'] for r in rows if r['ratio'] is not None and r['ratio'] < D1_RATIO_MIN]
    nopk = [r['e_real_eV'] for r in rows if not r['subscan_ok'] or r['flag'] == 'edge_after_retry']
    passed = res.status == 'complete' and not low and not nopk and len(rows) == len(energies)
    if rows:
        _propose(s, 'd1_seeded', rows[len(rows) // 2]['ratio'], '-', sigma_reason='seeded/SASE ratio',
                 method=dict(kind='wide search + subscan + dwell', wide_half_eV=wide_half),
                 runs=[_run_int(res)] if _run_int(res) else [], d1=rows, run=_run_int(res))
    txt = ', '.join(f"{r['e_real_eV']:.0f} eV ratio {r['ratio'] if r['ratio'] is None else round(r['ratio'], 2)} "
                    f"offset {r['subscan_offset_eV']}" for r in rows)
    if low:
        txt += f"; ratio < {D1_RATIO_MIN} at {low}: call ACR (retune), rerun"
    if nopk:
        txt += f"; no subscan peak at {nopk}: seed line outside +-{wide_half} eV? ACR checks the seed energy"
    return _done(s, 'd1_seeded', passed, txt, run=res.run, scan_id=res.scan_id, values=dict(d1=rows))


def d3_subscan_map(s: Session, energies=D3_ENERGIES_EV, record=True, force=False, reason='') -> StepResult:
    d = s.dev
    g = s.rec.guard('d3_subscan_map')
    g.dccm_state(d.dccm_state(), 'IN')
    g.beam_mode(s.settings.beam_mode, 'seeded')
    g.constant('d1_seeded')
    g.require(_level(s) in (0, 1, 2), 'subscan level 0-2')
    g.never_forceable(_lock_ok(s, 'vernier'), 'request lock closed')
    unmet = _guard_check(s, g, force, reason)
    pts = [PointSpec(e_real=float(e), dwell_s=3.0, request='subscan') for e in sorted(energies)]
    plan = _plan(s, 'd3_subscan_map', pts, k_windows=[k_window(s)], o_first=_o_first(s, float(min(energies))),
                 record=record, forced=bool(unmet))
    res = _run(s, plan, 'd3')
    subs = [x for x in res.subscans if x.kind == 'subscan']
    off, _ = dccm_offset(s)
    rows = []
    for x, dw in zip(subs, res.dwell):
        rows.append(dict(e_dccm_eV=x.e_sp, e_real_eV=x.e_sp + off, offset_eV=x.offset if x.ok else None,
                         sigma=None, amp=_f(dw.get('ratio')), ok=bool(x.ok)))
    e = [r['e_real_eV'] for r in rows if r['ok']]
    o = [r['offset_eV'] for r in rows if r['ok']]
    model = fits.smooth_map(e, o) if len(e) >= 3 else None
    jumps = fits.neighbour_jumps(e, o)
    band = fits.usable_band([r['e_real_eV'] for r in rows], [r['amp'] for r in rows])
    passed = res.status == 'complete' and all(r['ok'] for r in rows) and not jumps
    if rows:
        _propose(s, 'subscan_map', len(e), 'points', sigma_reason='subscan offsets', method=dict(kind='D3'),
                 runs=[_run_int(res)] if _run_int(res) else [], d3=rows,
                 smooth_model=_jsonify(model), usable_band=[dict(k_window=0, lo_eV=band['lo_eV'],
                                                                 hi_eV=band['hi_eV'], asym=None)], map_id=None)
    txt = f"{len(e)}/{len(rows)} subscans ok, offsets {min(o) if o else 0:+.2f}..{max(o) if o else 0:+.2f} eV, " \
          f"band {band['lo_eV']}-{band['hi_eV']} eV" + (f"; jumps {jumps}: rerun those energies" if jumps else '')
    return _done(s, 'd3', passed, txt, run=res.run, scan_id=res.scan_id, values=dict(jumps=jumps))


def _jsonify(m):
    if m is None:
        return None
    out = {}
    for k, v in m.items():
        if isinstance(v, np.ndarray):
            out[k] = v.tolist()
        elif isinstance(v, (np.floating, np.integer)):
            out[k] = v.item()
        else:
            out[k] = v
    return out


def _refs_for_acceptance(s: Session):
    s1 = s.rec.accepted('trajectory_s1') or {}
    w = dict(s1.get('wave8_xy_mm') or {})
    l3 = s.rec.accepted('lenses')
    if l3 and (l3.get('ref_lenses_in') or {}).get('wave8_xy_mm', {}).get('DG2') is not None:
        w['DG2'] = l3['ref_lenses_in']['wave8_xy_mm']['DG2']
    return {k: tuple(v) for k, v in w.items() if v is not None}


def _xanes_plan(s: Session, kind, mode, when=None, k_request=None, forced=False, record=True, **kw):
    seeded = mode == 'seeded'
    win = k_window(s, k_request)
    bad = sc.check_k_window(sc.xanes_grid(), win.centre_eV)
    if bad:
        raise StepError(f"grid energies outside the K window of K {win.k_req_eV} (centre {win.centre_eV:.1f}): {bad}")
    map_fn = None
    rep = s.rec.accepted('repeatability')
    if seeded and s.settings.map_mode and rep and isinstance(rep.get('map'), dict):
        table = rep['map'].get('table')
        map_fn = lambda e: fits.map_lookup(table, e)          # noqa: E731
    pts = sc.xanes_points(subscan=seeded)
    st_beam = 'seeded' if seeded else 'sase'
    lvl = _level(s) if seeded else 4
    if seeded and lvl == 4:
        lvl = int(s.settings.remembered_level)
    if seeded and not s.settings.map_mode:
        lvl = min(lvl, 2) if lvl != 3 else 3
    return _plan(s, kind, pts, k_windows=[win], beam_mode=st_beam, level=lvl,
                 map_mode=bool(s.settings.map_mode and seeded and map_fn is not None),
                 map_fn=map_fn, o_first=_o_first(s, pts[0].e_real) if seeded else None,
                 when=when, mode=mode, forced=forced, record=record,
                 k_override=(dict(k_request_eV=float(k_request), computed_eV=k_window(s).k_req_eV)
                             if k_request is not None else None), **kw)


def acceptance(s: Session, mode=None, when='start', record=True, force=False, reason='') -> StepResult:
    from . import acceptance as acc
    d = s.dev
    mode = mode or s.settings.beam_mode
    if mode not in ('seeded', 'sase'):
        raise StepError("mode 'seeded' or 'sase'")
    if when not in ('start', 'end'):
        raise StepError("when 'start' or 'end'")
    if mode != s.settings.beam_mode:
        s.print(f"WARNING acceptance mode {mode} differs from beam_mode {s.settings.beam_mode}")
    g = calib.guard_acceptance(s.rec, s.settings, d.dccm_state(), mode, lock_ok=_lock_ok(s, 'vernier'))
    if mode == 'seeded' and s.rec.accepted('subscan_map') is None:
        s.print("WARNING no D3 map: subscan windows start from the D1 offsets")
    unmet = _guard_check(s, g, force, reason)
    name = 'acceptance' if mode == 'seeded' else 'acceptance_sase'
    pos0 = _wave8_mean(s, 2.0, 5)
    plan = _xanes_plan(s, 'acceptance', mode, when=when, forced=bool(unmet), record=record)
    if mode == 'seeded':
        plan.map_mode, plan.map_fn = False, None          # never map mode (5.8)
        if plan.level == 3:
            plan.level = 0
    res = _run(s, plan, 'acceptance')
    pos1 = _wave8_mean(s, 2.0, 5)
    rows = sc.read_points(res.points_csv) if res.points_csv else []
    d1e = s.rec.accepted('d1_seeded' if mode == 'seeded' else 'd1_sase')
    d1 = acc.d1_levels(d1e, 't_seeded' if mode == 'seeded' else 't_sase') if d1e else None
    first = [e for e in s.rec.ledger(name) if (e.get('when') or 'start') == 'start']
    pend = s.rec.pending(name)
    ref_id = (first[0].get('scan_id') if first else (pend.get('edge_jump_ref_scan_id') if pend else None)) \
        or res.scan_id
    ev = acc.evaluate(rows, mode=mode, d1=d1, status=res.status, positions={'start': pos0, 'end': pos1},
                      refs=_refs_for_acceptance(s),
                      s1_check_passed=(s.rec.accepted('trajectory_s1_seeded') is not None) if mode == 'seeded' else None)
    line = acc.verdict_line(ev)
    _propose(s, name, ev['verdict'], '-', sigma_reason='checks (02 8.6)', method=dict(kind='acceptance', mode=mode),
             runs=[_run_int(res)] if _run_int(res) else [], scan_id=res.scan_id, when=when, run=_run_int(res),
             checks=ev['checks'], verdict=ev['verdict'], edge_jump=None, edge_jump_sigma=None,
             edge_jump_ref_scan_id=ref_id, inflection_real_eV=None, forced=bool(unmet))
    failed = ev['verdict'] == 'fail'
    txt = f"{name} {res.scan_id} ({when}): {line}"
    if not failed and when == 'start':
        txt += f"; confirm the AMI/ARP checks, then x.cal_accept('{name}')"
    return _done(s, 'acceptance' if mode == 'seeded' else 'acceptance_sase',
                 (not failed) if when == 'start' else None, txt, run=res.run, scan_id=res.scan_id,
                 values=dict(verdict=ev['verdict'], failed=ev.get('failed'), scan_id=res.scan_id,
                             s_per_point=res.s_per_point_median))


def _offsets_from_csv(path):
    rows = sc.read_points(path)
    out = {}
    for r in rows:
        if r.get('kind') == 'set_center' and r.get('subscan_offset_eV') not in (None, ''):
            try:
                out[round(float(r['e_real_eV']), 3)] = (float(r['subscan_offset_eV']), float(r.get('t_settled') or r.get('t_move_start') or 'nan'))
            except (TypeError, ValueError):
                pass
    return out


def repeatability(s: Session, scan_a=None, scan_b=None) -> StepResult:
    scans = [x for x in s.rec.data.get('scans', []) if x.get('beam_mode') == 'seeded'
             and x.get('kind') in ('acceptance', 'xanes') and x.get('points_csv') and x.get('status') == 'complete']
    if scan_a is None or scan_b is None:
        acc_s = [x for x in scans if x.get('kind') == 'acceptance' and (x.get('when') or 'start') == 'start']
        if len(acc_s) < 2:
            raise StepError(f"need two seeded full-subscan acceptance scans of this shift (have {len(acc_s)})")
        a, b = acc_s[-2], acc_s[-1]
    else:
        by = {x['scan_id']: x for x in scans}
        if scan_a not in by or scan_b not in by:
            raise StepError(f"scans {scan_a}, {scan_b} not found among {list(by)}")
        a, b = by[scan_a], by[scan_b]
    oa, ob = _offsets_from_csv(a['points_csv']), _offsets_from_csv(b['points_csv'])
    es = sorted(set(oa) & set(ob))
    r = fits.repeatability(es, [oa[e][0] for e in es], [ob[e][0] for e in es],
                           [oa[e][1] for e in es], [ob[e][1] for e in es])
    fm = fits.freeze_map(es, [oa[e][0] for e in es], [ob[e][0] for e in es]) if r['passed'] else None
    _propose(s, 'repeatability', r['verdict'], '-', sigma_reason='D15 statistics', method=dict(kind='D15'),
             runs=[x for x in (a.get('run'), b.get('run')) if isinstance(x, int)],
             scan_ids=[a['scan_id'], b['scan_id']], rms_eV=r['rms_eV'], max_eV=r['max_eV'],
             rms_expected_eV=r['rms_expected_eV'], drift_eV_per_h=r['drift_eV_per_h'], verdict=r['verdict'],
             map_mode_allowed=bool(r['passed']), map_id=fm['map_id'] if fm else None, map=fm)
    txt = (f"{a['scan_id']} vs {b['scan_id']}: rms {r['rms_eV']:.3f} eV, max {r['max_eV']:.3f} eV, drift "
           f"{r['drift_eV_per_h']} eV/h -> {r['verdict']}" + (f" ({'; '.join(r['reasons'])})" if r['reasons'] else ''))
    if fm:
        txt += f"; map {fm['map_id']} frozen on accept (map mode stays off on 12/4, D15)"
    return _done(s, 'repeatability', bool(r['passed']), txt, values=r)


def _kapton_note(s: Session):
    pv = s.profile.seer_kapton_flag_pv
    if pv:
        s.print(f"Kapton flag {pv} = {s.dev.get(pv)} (recorded; must be IN for production, D46)")
    else:
        s.print("reminder: Kapton flag (shutter 4) IN for production (D46)")


def _scan_summary(s: Session, res, name):
    s.print(res.summary())
    return res


def xanes(s: Session, n=1, k_request=None, record=True, force=False, reason='') -> StepResult:
    d = s.dev
    g = calib.guard_xanes(s.rec, s.settings, d.dccm_state(),
                          lock_ok=_lock_ok(s, 'seed' if s.settings.seed_ctrl == 'independent' else 'vernier'))
    if k_request is not None:
        import mfx.undulator_timing as ut
        try:
            ut.check_on_list([float(k_request)])
        except ValueError as e:
            raise StepError(f"k_request refused: {e}")
        if s.settings.map_mode or _level(s) == 3:
            g.require(False, "map mode / level 3 with a K override (the map was measured at the computed K)")
    k_manual = not _lock_ok(s, 'k')
    unmet = _guard_check(s, g, force, reason)
    _kapton_note(s)
    out = []
    for i in range(int(n)):
        plan = _xanes_plan(s, 'xanes', 'seeded', k_request=k_request, forced=bool(unmet), record=record,
                           k_manual=k_manual and bool(force), k_manual_ask=s.ask)
        res = _run(s, plan, 'xanes')
        out.append(res)
        if res.map_mode_off and s.settings.map_mode:
            _setting(s, 'map_mode', False, res.map_mode_off)
        if res.status != 'complete':
            break
    ok = all(r.status == 'complete' for r in out)
    return _done(s, 'xanes', ok, f"{len(out)}/{n} scans: " + '; '.join(r.summary() for r in out),
                 run=out[-1].run if out else None, values=dict(scans=[r.scan_id for r in out],
                                                                s_per_point=[r.s_per_point_median for r in out]))


def sase_xanes(s: Session, n=1, record=True, force=False, reason='') -> StepResult:
    d = s.dev
    g = calib.guard_sase_xanes(s.rec, s.settings, d.dccm_state(), lock_ok=_lock_ok(s, 'vernier'))
    unmet = _guard_check(s, g, force, reason)
    _kapton_note(s)
    out = []
    for i in range(int(n)):
        res = _run(s, _xanes_plan(s, 'sase_xanes', 'sase', forced=bool(unmet), record=record), 'sase_xanes')
        out.append(res)
        if res.status != 'complete':
            break
    ok = all(r.status == 'complete' for r in out)
    return _done(s, 'sase_xanes', ok, f"{len(out)}/{n} scans: " + '; '.join(r.summary() for r in out),
                 run=out[-1].run if out else None, values=dict(scans=[r.scan_id for r in out],
                                                                s_per_point=[r.s_per_point_median for r in out]))


# ---------------------------------------------------------------------------
# 5.9 end of shift


def solvent_blank(s: Session, grid='production', record=True, force=False, reason='') -> StepResult:
    if s.rec.step_status('blank') is not None:
        s.print("WARNING solvent blank already run this shift (once per shift, D32)")
    if grid != 'production':
        s.print("NOTE grid='coarse' not in this build: production grid used")
    prev = s.settings.sample
    _setting(s, 'sample', 'blank', 'solvent_blank start')
    s.ami('solvent_blank start')
    _enter(s, "Paste the AMI constants file into every graph (between runs), then")
    try:
        if s.settings.beam_mode == 'seeded':
            r = xanes(s, n=1, record=record, force=force, reason=reason)
        else:
            r = sase_xanes(s, n=1, record=record, force=force, reason=reason)
    finally:
        _setting(s, 'sample', prev, 'solvent_blank end')
        s.ami('solvent_blank end')
    return _done(s, 'blank', r.passed, f"solvent blank: {r.text}; sample back to '{prev}' (paste the AMI file again)",
                 run=r.run)


def end_of_shift(s: Session) -> StepResult:
    for st, what in (('s4e', 'S4e (x.s4_dccm_foil(when=\'end\'))'),):
        if s.rec.step_status(st) is None:
            s.print(f"WARNING {what} missing from the registry")
    if not [e for e in s.rec.ledger('acceptance') + s.rec.ledger('acceptance_sase') if e.get('when') == 'end'] and \
            not any(x.get('kind') == 'acceptance' and x.get('when') == 'end' for x in s.rec.data.get('scans', [])):
        s.print("WARNING end-of-shift acceptance scan missing (x.acceptance(when='end'))")
    path, probs = s.rec.finalize()
    try:
        if s.results_root is not None:
            calib.update_first_use(s.results_root, s.rec.data)
    except Exception as e:
        s.print(f"WARNING first_use.json: {e!r}")
    try:
        s.profile.to_json(s.shift_dir / s.profile.hutch_json_name())
    except Exception as e:
        s.print(f"WARNING hutch json: {e!r}")
    scans = s.rec.data.get('scans', [])
    by = {}
    for x in scans:
        by.setdefault(x.get('kind'), []).append(x.get('s_per_point_median'))
    dc = s.rec.data.get('dccm') or {}
    steps = s.rec.data.get('steps') or {}
    summ = (f"END OF SHIFT {s.shift_id}: final {path} ({len(probs)} validator problems); DCCM offset start "
            f"{dc.get('offset_eV')} end {dc.get('offset_eV_end')} drift {dc.get('offset_drift_eV')}; steps "
            f"{sum(1 for v in steps.values() if v.get('status') == 'pass')} pass / "
            f"{sum(1 for v in steps.values() if v.get('status') == 'fail')} fail; scans "
            + ', '.join(f"{k} {len(v)}" for k, v in by.items()) + "; merged noise: pending ARP (PA-X5)")
    return _done(s, 'end_of_shift', not probs, summ, values=dict(final=str(path), problems=probs))


# ---------------------------------------------------------------------------
# dry run (5.1): the whole D74 sequence on simulated devices


def make_session(devices, shift_id: str, results_root, ask=input, printer=print, shifts=None,
                 code=None, extra_fragment_dirs=(), mirror=None, dry=False) -> Session:
    """Session on ``results_root/shift_<id>``: record opened, settings restored, AMI writer wired."""
    from . import amiconst
    shift_dir = Path(results_root) / f"shift_{shift_id}"
    shift_dir.mkdir(parents=True, exist_ok=True)
    rec = calib.CalibrationRecord.open(shift_dir, shift_id, clock=devices.clock.time, printer=printer,
                                       post=devices.post)
    rec.extra_fragment_dirs = [Path(x) for x in extra_fragment_dirs]
    settings = rec.restore_settings()
    s = Session(devices, rec, settings, shift_dir, shift_id, ask=ask, printer=printer, shifts=shifts,
                code=code, results_root=results_root, dry=dry)
    prof = devices.profile if mirror is None else devices.profile.with_changes(ami_constants_mirror=mirror)
    s.writer = amiconst.AmiConstWriter.for_profile(prof, lambda: s.rec, lambda: s.settings, printer=printer,
                                                   post=devices.post,
                                                   scan_running_fn=lambda: s.engine.running,
                                                   clock=devices.clock.time)
    s.engine.on_scan_end.append(lambda res: s.writer.scan_ended())
    rec.on_ami_trigger = s.writer.request
    try:
        prof.to_json(shift_dir / prof.hutch_json_name())
    except Exception as e:
        printer(f"WARNING {prof.hutch_json_name()} not written: {e!r}")
    return s


def _auto_accept(s: Session, names):
    for n in names:
        if s.rec.pending(n) is not None:
            try:
                s.rec.accept(n, by='dry_run', force=True, reason='dry run auto-accept')
            except Exception as e:
                s.print(f"  (dry run) {n} not accepted: {e}")


DRY_SEQUENCE = (
    # (label, step function name, kwargs, constants to auto-accept after it)
    ('phase P: E1', 'e1_pink_foil', {}, ()),
    ('set sample ip_foil', 'set_sample', {'name': 'ip_foil'}, ()),
    ('phase P: Rowland', 'rowland_align', {}, ('rowland',)),
    ('sim: pink attenuation 1e-2 for the DG2 YAG', '_sim_att', {'T': 1e-2}, ()),
    ('phase P: S3 pink test', 's3_crl_align', {'lenses': (4, 5, 6), 'test': True}, ()),
    ('first use: DCCM insert', 'first_use_dccm_insert', {}, ()),
    ('first use: dccm_test', 'dccm_test', {}, ()),
    ('first use: vernier', 'first_use_vernier', {}, ()),
    ('first use: K', 'first_use_k', {}, ()),
    ('phase S: dccm_in', 'dccm_in', {}, ()),
    ('phase S: S7', 's7_k_offset', {}, ('k_offset',)),
    ('phase S: S4', 's4_dccm_foil', {'dwell': 4.0}, ('dccm_offset',)),
    ('set sample none', 'set_sample', {'name': 'none'}, ()),
    ('phase S: S6', 's6_spec_maps', {}, ('xrt_map',)),
    ('phase S: D1-SASE', 'd1_sase', {}, ('d1_sase',)),
    ('phase W: S1', 's1_crosshairs', {}, ('trajectory_s1',)),
    ('phase W: S2', 's2_dccm_walk', {}, ('trajectory_s2',)),
    ('phase W: S3', 's3_crl_align', {'lenses': (4, 5, 6)}, ('lenses',)),
    ('phase W: S9', 's9_focus', {'lenses': (4, 5, 6)}, ('focus',)),
    ('phase W: S10 check', 's10_seer_align', {}, ()),
    ('phase W: S10 done', 's10_seer_align', {'done': True}, ('seer_positions',)),
    ('phase W: S5', 's5_xrt_position', {}, ('xrt_position',)),
    ('phase W: S6 again (SEER map)', 's6_spec_maps', {}, ('xrt_map',)),
    ('set sample ip_foil', 'set_sample', {'name': 'ip_foil'}, ()),
    ('phase W: S8', 's8_lag_test', {'run_s': 60.0}, ()),
    ('SASE: beam_mode sase', 'beam_mode', {'mode': 'sase'}, ()),
    ('SASE: acceptance', 'acceptance', {'mode': 'sase'}, ('acceptance_sase',)),
    ('SASE: sample ferricyanide', 'set_sample', {'name': 'ferricyanide'}, ()),
    ('SASE: sase_xanes', 'sase_xanes', {'n': 1}, ()),
    ('sim: seeded beam', '_sim_beam', {'mode': 'seeded'}, ()),
    ('phase D: first_use_seed', 'first_use_seed', {}, ()),
    ('phase D: beam_mode seeded', 'beam_mode', {'mode': 'seeded'}, ()),
    ('phase D: S1prime', 's1_check', {}, ('trajectory_s1_seeded',)),
    ('phase D: D1-seeded', 'd1_seeded', {}, ('d1_seeded',)),
    ('phase D: D3', 'd3_subscan_map', {}, ('subscan_map',)),
    ('phase D: sample ip_foil', 'set_sample', {'name': 'ip_foil'}, ()),
    ('phase D: acceptance 1', 'acceptance', {}, ('acceptance',)),
    ('phase D: acceptance 2', 'acceptance', {}, ('acceptance',)),
    ('phase D: repeatability', 'repeatability', {}, ('repeatability',)),
    ('phase D: sample ferricyanide', 'set_sample', {'name': 'ferricyanide'}, ()),
    ('phase D: xanes (full subscan)', 'xanes', {'n': 1}, ()),
    ('phase D: map mode on (forced: 12/4 is full subscan)', 'map_mode', {'on': True, 'reason': 'dry run', 'force': True}, ()),
    ('phase D: xanes (map mode)', 'xanes', {'n': 1}, ()),
    ('phase D: map mode off', 'map_mode', {'on': False, 'reason': 'dry run'}, ()),
    ('end: solvent blank', 'solvent_blank', {}, ()),
    ('end: sample ip_foil', 'set_sample', {'name': 'ip_foil'}, ()),
    ('end: acceptance end', 'acceptance', {'when': 'end'}, ()),
    ('end: S4e', 's4_dccm_foil', {'when': 'end'}, ()),
    ('end: end_of_shift', 'end_of_shift', {}, ()),
)

# steps whose FAIL in the dry run is a real failure (record-only steps may print DONE)
_DRY_MUST_NOT_FAIL = True


def dry_run(scenario='nominal', root=None, printer=print, code=None, quiet=True, seed=0) -> dict:
    """Run DRY_SEQUENCE on ``Devices.simulated(scenario)`` into a temp folder (never the results
    area). Prints PASS/FAIL per step with simulated duration; returns a dict with ``passed``,
    ``steps``, ``folder``."""
    import io
    import contextlib
    import mfx.undulator_timing as ut
    from .devices import Devices
    saved_ut = (ut.ACR_LIST_EV, ut.K_MAX_EV)
    root = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix='seeded_xas_dryrun_'))
    root.mkdir(parents=True, exist_ok=True)
    dev = Devices.simulated(scenario, dccm='OUT', att=1.0, seed=seed, results_home=str(root / 'home'))
    # sim tuning (not the code under test): XRT dispersion as measured on 11-16 (0.0593 eV/px, so
    # the Zyla spans the 7085-7160 eV grid), line at the image centre at the real park energy, and
    # a 0.5 eV subscan-offset swing over the grid (the 1 eV default makes 10 eV D3 steps jump
    # > 0.3 eV by construction)
    pw = dev.world.params
    pw['xrt_c1'] = 0.0593
    pw['xrt_px_park'] = dev.profile.xrt_npx / 2 + pw['dccm_offset'] / pw['xrt_c1']
    pw['o_amp'] = 0.5
    day = time.strftime('%Y%m%d', time.localtime(dev.clock.time()))
    sid = f"DRYRUN{day}"
    log = io.StringIO()
    out_print = (lambda *a, **k: print(*a, file=log, **k)) if quiet else printer
    s = make_session(dev, sid, root / 'results', ask=lambda prompt: 'yes', printer=out_print, code=code,
                     mirror=str(root / 'mirror' / 'ami_constants_current.json'), dry=True)
    results = []
    t_all = dev.clock.time()
    try:
        for label, fn, kw, acc in DRY_SEQUENCE:
            t0 = dev.clock.time()
            try:
                if fn == '_sim_att':
                    dev.world.att(kw['T'], source='operator')
                    r = StepResult(fn, None, text='DONE sim attenuator set by the operator')
                elif fn == '_sim_beam':
                    dev.world.set_beam(kw['mode'])
                    r = StepResult(fn, None, text=f"DONE sim beam {kw['mode']}")
                else:
                    with contextlib.redirect_stdout(log) if quiet else contextlib.nullcontext():
                        r = globals()[fn](s, **kw)
                with contextlib.redirect_stdout(log) if quiet else contextlib.nullcontext():
                    _auto_accept(s, acc)
                ok = r.passed is not False
                txt = r.text
            except Exception as e:
                ok, txt = False, f"FAIL {label}: {type(e).__name__}: {e}"
                import traceback
                log.write(traceback.format_exc())
            dt = dev.clock.time() - t0
            results.append(dict(label=label, step=fn, ok=ok, sim_s=dt, text=txt))
            printer(f"{'PASS' if ok else 'FAIL'} {label:45s} {dt / 60:6.1f} min  {txt[:150]}")
    finally:
        ut.ACR_LIST_EV, ut.K_MAX_EV = saved_ut
    try:
        (root / 'dry_run_log.txt').write_text(log.getvalue())
    except Exception:
        pass
    writes = dev.world.writes
    att_in = [w for w in writes if w.get('target') == dev.profile.att_mfx_rdes_pv and w.get('source') == 'code'
              and w.get('dccm_state') == 'IN']
    passed = all(r['ok'] for r in results) and not dev.world.forbidden and not dev.world.daq.step_calls
    printer(f"{'PASS' if passed else 'FAIL'} dry run '{scenario}': {sum(r['ok'] for r in results)}/{len(results)} "
            f"steps, simulated {(dev.clock.time() - t_all) / 3600:.1f} h; forbidden calls "
            f"{len(dev.world.forbidden)}, DAQ step calls {len(dev.world.daq.step_calls)}, attenuator writes "
            f"with the DCCM IN {len(att_in)} (only the D76 move to 1 is allowed); files in {s.shift_dir}")
    return dict(passed=passed, steps=results, folder=str(s.shift_dir), root=str(root), session=s,
                att_writes_in=att_in, log=str(root / 'dry_run_log.txt'))
