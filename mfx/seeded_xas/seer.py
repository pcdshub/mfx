"""
SEER utilities, Ge(620) only (02 8b; D45, D46). No crystal swap, no other
reflection, no swap tables.

Taken from pcdshub/mfx experiments/102095027.py@4beeab1: ``SEER_PARKER``
(67), ``SEER_SAVE`` (68), ``seer_save`` (548), ``seer_restore`` (572),
``seer_check`` (591); the coverage check from ``spec_window`` (template
385-408).

Device access goes through a duck-typed ``devices`` object, the
``mfx.seeded_xas.devices.Devices`` API:

    devices.get(pv, default=None)               read (``<motor>.RBV``)
    devices.put(pv, value, wait=True, timeout=) write (``<motor>.VAL``; restore only)
    devices.pp_state() -> 'OPEN' | 'CLOSED' | None
    devices.dccm_state() -> 'IN' | 'OUT' | None
    devices.post(msg, tag=None, run=None)       eLog (optional)
    devices.profile                             seer_parker, seer_crystal_motors, seer_detector,
                                                seer_kapton_flag_pv, seer (optional; MFX defaults here)
    devices.clock.sleep(s) / .time()            (optional)

The epix100 is read by the DAQ (D46): hutch python reads nothing from it
on shift. ``check(..., reader=...)`` accepts an optional reader callable
(an image or a 1D projection, e.g. from a sim or a psana/AMI replay) and
then also returns the elastic-line centroid; without one it only records
the run.
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

# 02 3.7 / 8b
SEER_CRYSTAL = 'Ge(620)'
SEER_RADIUS_MM = 250.0
GE_A = 5.6579                          # Ge lattice constant (A), 10-26 file
HC = 12398.42                          # eV A
GE620_D_A = GE_A / math.sqrt(6 ** 2 + 2 ** 2 + 0 ** 2)     # 0.8946 A
SEER_PARKER = {'z': 'MFX:USR:MMS:08', 'y': 'MFX:USR:MMS:09'}   # MMS:08 axis Z or X to confirm
SEER_SAVE = Path(os.path.expanduser('~/seer_positions'))
SEER_ROI_PX = (100, 620)               # epix100 ROI (10-26 values, to confirm)
SEER_ROTATION_DEG = -1.6
SEER_STEP_MAX_MM = 0.5                 # 02 4.5 SEER_STEP_MAX_MM
SEER_CHECK_S = 60.0
SEER_RESTORE_TIMEOUT_S = 120.0
SEER_WINDOW_EV = (7085.0, 7160.0)      # D29 grid; D46: SEER map must cover it
SEER_MARGIN = 0.05                     # 5 % margin (ASSUMED, 8b)
XANES_K_CENTER_EV = 7122.0
_FORBIDDEN_TAG_PARTS = ('660',)        # any other reflection tag (T2.31 greps the full names)


class SeerError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------

def bragg_deg(e_eV: float, d_A: float = GE620_D_A) -> float:
    """Bragg angle of Ge(620) at ``e_eV`` (76.6 deg at 7122 eV)."""
    return math.degrees(math.asin(HC / (2.0 * d_A * float(e_eV))))


def von_hamos_position_mm(e_eV: float, radius_mm: float = SEER_RADIUS_MM, d_A: float = GE620_D_A) -> float:
    """Detector position along the dispersion, 2R / tan(theta) (8b: ~106.5 mm at
    7085 eV, ~118.6 mm at 7122 eV, ~130.0 mm at 7160 eV)."""
    return 2.0 * radius_mm / math.tan(math.radians(bragg_deg(e_eV, d_A)))


def tag_for(shift_id: str) -> str:
    """Tag convention ``ge620_<shift_id>`` (13.1 P22e; 12/4: ``ge620_20261204N``)."""
    return 'ge620_%s' % shift_id


def _check_tag(tag: str):
    t = (tag or '').lower()
    if not t or any(x in t for x in _FORBIDDEN_TAG_PARTS):
        raise SeerError('tag %r refused: SEER stays on Ge(620) in December (D46); tags are ge620_<shift_id>' % tag)
    if '/' in tag or tag.startswith('.'):
        raise SeerError('tag %r is not a file name' % tag)


# ---------------------------------------------------------------------------
# profile access
# ---------------------------------------------------------------------------

def _prof(devices, name, default):
    p = getattr(devices, 'profile', None)
    v = getattr(p, name, None) if p is not None else None
    return default if v is None else v


def _parker(devices) -> Dict[str, str]:
    return dict(_prof(devices, 'seer_parker', SEER_PARKER))


def _crystal_motors(devices) -> Tuple[str, ...]:
    return tuple(_prof(devices, 'seer_crystal_motors', ()))


def _say(printer, msg):
    try:
        printer(msg)
    except Exception:
        pass


def _post(devices, msg, tag='seer', run=None, printer=print):
    post = getattr(devices, 'post', None)
    if post is None:
        _say(printer, msg)
        return
    try:
        post(msg, tag=tag, run=run)
    except Exception:
        _say(printer, msg)


def _read(devices, pv) -> Optional[float]:
    try:
        v = devices.get(pv)
    except TypeError:
        v = devices.get(pv)
    except Exception:
        return None
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# save / restore (8b)
# ---------------------------------------------------------------------------

def save(devices, tag: str, shift_id: str, shift_dir=None, home: Optional[Path] = None,
         extra_pvs: Sequence[str] = (), printer: Callable = print, t: Optional[float] = None) -> dict:
    """x.seer_save(tag): read ``<pv>.RBV`` of the Parker stages (and the crystal
    motors if any are listed, OPEN 11); write ``{tag, time, t_utc, shift_id,
    pvs, rbv}`` to ``<shift_dir>/seer/<tag>.json`` and ``~/seer_positions/
    <tag>.json``; post the positions (tag ``seer``). Writes no PV."""
    _check_tag(tag)
    pvs = _parker(devices)
    for pv in tuple(_crystal_motors(devices)) + tuple(extra_pvs):
        pvs.setdefault(pv, pv)
    rbv = dict((k, _read(devices, pv + '.RBV')) for k, pv in pvs.items())
    t = time.time() if t is None else float(t)
    from .calib import utc_iso
    rec = {'tag': tag, 'time': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t)), 't_utc': utc_iso(t),
           'shift_id': shift_id, 'crystal': SEER_CRYSTAL, 'pvs': pvs, 'rbv': rbv}
    written = []
    folders = [Path(home) if home is not None else SEER_SAVE]
    if shift_dir is not None:
        folders.insert(0, Path(shift_dir) / 'seer')
    for folder in folders:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            from .calib import atomic_write_json
            atomic_write_json(folder / ('%s.json' % tag), rec)
            written.append(str(folder / ('%s.json' % tag)))
        except OSError as e:
            _say(printer, 'WARNING cannot write %s: %s' % (folder, e))
    rec['files'] = written
    _post(devices, 'SEER positions saved as %s: %s' % (tag, ', '.join('%s=%s' % kv for kv in rbv.items())),
          printer=printer)
    return rec


def find_saved(tag: str, shift_dir=None, home: Optional[Path] = None) -> Optional[Path]:
    """``<shift_dir>/seer/<tag>.json``, then ``~/seer_positions/<tag>.json``."""
    for folder in ([Path(shift_dir) / 'seer'] if shift_dir is not None else []) + \
            [Path(home) if home is not None else SEER_SAVE]:
        p = folder / ('%s.json' % tag)
        if p.exists():
            return p
    return None


def load_saved(tag: str, shift_dir=None, home: Optional[Path] = None) -> dict:
    p = find_saved(tag, shift_dir, home)
    if p is None:
        raise SeerError('no saved SEER positions %r in %s or %s'
                        % (tag, (Path(shift_dir) / 'seer') if shift_dir else '-', home or SEER_SAVE))
    rec = json.loads(p.read_text())
    rec.setdefault('t_utc', None)          # 10-26 files have 'time' only
    rec.setdefault('shift_id', None)
    rec['file'] = str(p)
    return rec


def restore(devices, tag: str, shift_id: str, shift_dir=None, home: Optional[Path] = None,
            scan_running: bool = False, ask: Callable[[str], str] = input, printer: Callable = print,
            step_max_mm: float = SEER_STEP_MAX_MM, timeout: float = SEER_RESTORE_TIMEOUT_S) -> dict:
    """x.seer_restore(tag): print now vs saved for every motor; refuse while a
    scan runs or the beam is open (pulse picker must read CLOSED; with the
    DCCM IN the pulse picker is the only beam block, D70); after a typed
    ``yes`` move the Parker stages only (never crystal motors) in steps of
    at most ``step_max_mm`` (0.5 mm), each ``put(<pv>.VAL, wait=True)``;
    then ``save('<tag>_restored_<MMDD_HHMM>')``. A position from an earlier
    shift is a starting guess only (D5): step s10 stays not run.

    Returns {'moved': bool, 'reason', 'steps': [...], 'saved': rec}."""
    rec = load_saved(tag, shift_dir, home)
    if (rec.get('crystal') or SEER_CRYSTAL) != SEER_CRYSTAL:
        raise SeerError('saved set %r is for %s, not %s (D46)' % (tag, rec.get('crystal'), SEER_CRYSTAL))
    parker = _parker(devices)
    pv_by_axis = dict(rec.get('pvs') or {})
    crystal = set(_crystal_motors(devices))
    lines = []
    for k, pv in pv_by_axis.items():
        now = _read(devices, pv + '.RBV')
        lines.append('  %-6s %s: now %s, saved %s%s' % (
            k, pv, now, (rec.get('rbv') or {}).get(k),
            '' if pv in parker.values() else '  (not moved: not a Parker stage)'))
    _say(printer, 'SEER saved set %s (%s, shift %s):\n%s' % (tag, rec.get('time'), rec.get('shift_id') or '?',
                                                              '\n'.join(lines)))
    if rec.get('shift_id') != shift_id:
        _say(printer, 'NOTE: positions from shift %s are a starting guess only (D5); '
                      'step s10 passes only after x.s10_seer_align(done=True) this shift'
             % (rec.get('shift_id') or 'unknown (10-26 file)'))
    if scan_running:
        return {'moved': False, 'reason': 'refused: a scan is running (SEER does not move during a scan, D46)'}
    pp = None
    try:
        pp = devices.pp_state()
    except Exception:
        pp = None
    if str(pp).upper() != 'CLOSED':
        return {'moved': False, 'reason': 'refused: beam not closed (pulse picker reads %s; close it first)' % pp}
    ans = ''
    try:
        ans = (ask("Move SEER Parker stages to '%s'? yes/no: " % tag) or '').strip()
    except Exception:
        ans = ''
    if ans != 'yes':
        _say(printer, 'not moved')
        return {'moved': False, 'reason': 'operator did not type yes'}
    steps = []
    for k, pv in pv_by_axis.items():
        if pv not in parker.values() or pv in crystal or pv.startswith('MFX:HRA:MMS'):
            continue
        target = (rec.get('rbv') or {}).get(k)
        if target is None:
            continue
        target = float(target)
        cur = _read(devices, pv + '.RBV')
        if cur is None:
            _say(printer, 'FAIL %s.RBV unreadable: %s not moved' % (pv, k))
            continue
        for sp in _step_targets(cur, target, step_max_mm):
            devices.put(pv + '.VAL', sp, wait=True, timeout=timeout)
            steps.append({'axis': k, 'pv': pv, 'setpoint': sp})
    saved = save(devices, '%s_restored_%s' % (tag, time.strftime('%m%d_%H%M')), shift_id, shift_dir, home,
                 printer=printer)
    return {'moved': True, 'reason': '', 'steps': steps, 'saved': saved}


def _step_targets(cur: float, target: float, step: float) -> List[float]:
    """Setpoints from ``cur`` to ``target`` in steps of at most ``step``."""
    d = target - cur
    if abs(d) < 1e-9:
        return []
    n = int(math.ceil(abs(d) / float(step) - 1e-9))
    return [cur + d * (i + 1) / n for i in range(n)]


# ---------------------------------------------------------------------------
# elastic line, coverage
# ---------------------------------------------------------------------------

def projection(img, roi_px=SEER_ROI_PX, rotation_deg: float = SEER_ROTATION_DEG, axis: int = 1) -> np.ndarray:
    """1D projection along the dispersion: a 2D image is rotated by
    ``rotation_deg`` (nearest-pixel shear, small angles) and summed over
    ``axis`` of rows; a 1D input is returned as is. ``roi_px`` = (width
    across, length along) is informational here: pass the ROI crop."""
    a = np.asarray(img, dtype=float)
    if a.ndim == 1:
        return a
    if a.ndim != 2:
        raise ValueError('image must be 1D or 2D')
    if rotation_deg:
        sh = math.tan(math.radians(rotation_deg))
        ny, nx = a.shape
        out = np.zeros_like(a)
        for i in range(ny):
            s = int(round(sh * (i - ny / 2.0)))
            out[i] = np.roll(a[i], s)
        a = out
    return a.sum(axis=0) if axis == 1 else a.sum(axis=1)


def centroid(profile1d, background: Optional[float] = None, frac: float = 0.5) -> Dict[str, float]:
    """Elastic-line centroid of a 1D projection: background = median,
    centroid over the pixels above ``frac`` of the peak height. Returns
    {px, fwhm_px, peak, total, ok}."""
    y = np.asarray(profile1d, dtype=float)
    out = {'px': float('nan'), 'fwhm_px': float('nan'), 'peak': float('nan'), 'total': float('nan'), 'ok': False}
    if y.size < 3 or not np.isfinite(y).any():
        return out
    y = np.where(np.isfinite(y), y, 0.0)
    bg = float(np.median(y)) if background is None else float(background)
    s = y - bg
    pk = int(np.argmax(s))
    h = s[pk]
    out['peak'] = float(h)
    out['total'] = float(np.clip(s, 0, None).sum())
    if not h > 0:
        return out
    m = s >= frac * h
    lo, hi = pk, pk
    while lo > 0 and m[lo - 1]:
        lo -= 1
    while hi < len(s) - 1 and m[hi + 1]:
        hi += 1
    x = np.arange(lo, hi + 1, dtype=float)
    w = s[lo:hi + 1]
    out['px'] = float((x * w).sum() / w.sum())
    out['fwhm_px'] = float(hi - lo + 1)
    out['ok'] = True
    return out


def coverage(coef: Optional[Sequence[float]] = None, n_px: int = SEER_ROI_PX[1], p0_px: float = 0.0,
             two_points: Optional[Tuple[float, float, float, float]] = None,
             window: Tuple[float, float] = SEER_WINDOW_EV, margin: float = SEER_MARGIN) -> dict:
    """SEER coverage check (8b, D46): does ``window`` (7085-7160 eV) sit inside
    the ROI's energy span with ``margin`` (5 %) on each side? Either the
    ``seer_map`` quadratic ``coef`` = (a0, a1, a2) with E(px) = a0 + a1 (px -
    p0) + a2 (px - p0)^2 over px 0..n_px-1, or ``two_points`` = (px_a, e_a,
    px_b, e_b) as the template's spec_window. Returns {ok, lo_eV, hi_eV,
    margin_eV, ev_per_px, text}."""
    px = np.arange(int(n_px), dtype=float)
    if coef is not None:
        c = list(coef) + [0.0] * (3 - len(coef))
        e = c[0] + c[1] * (px - p0_px) + c[2] * (px - p0_px) ** 2
        mono = np.all(np.diff(e) > 0) or np.all(np.diff(e) < 0)
    elif two_points is not None:
        pa, ea, pb, eb = [float(v) for v in two_points]
        slope = (eb - ea) / (pb - pa)
        e = ea + slope * (px - pa)
        mono = True
    else:
        raise ValueError('coverage needs coef or two_points')
    lo, hi = float(np.min(e)), float(np.max(e))
    mg = margin * (hi - lo)
    ok = bool(mono) and lo + mg <= window[0] and window[1] <= hi - mg
    evpx = (hi - lo) / max(1, n_px - 1)
    txt = ('SEER ROI covers %.1f-%.1f eV (%.4f eV/px over %d px); window %.0f-%.0f eV: %s'
           % (lo, hi, evpx, n_px, window[0], window[1],
              'fits with %d %% margin' % int(100 * margin) if ok else 'DOES NOT FIT with %d %% margin' % int(100 * margin)))
    if not mono:
        txt += ' (map not monotonic over the ROI)'
    return {'ok': ok, 'lo_eV': lo, 'hi_eV': hi, 'margin_eV': mg, 'ev_per_px': evpx, 'monotonic': bool(mono),
            'text': txt}


def check(devices, shift_id: str = '', run_dwell: Optional[Callable[..., Any]] = None,
          reader: Optional[Callable[[], Any]] = None, run_length: float = SEER_CHECK_S,
          energy: float = XANES_K_CENTER_EV, record: bool = True, roi_px=None, rotation_deg=None,
          scan_id: Optional[str] = None, printer: Callable = print) -> dict:
    """x.seer_check core (8b). Pre (refuses): DCCM IN. Then one free-running
    dwell run through ``run_dwell(run_length=, sample='kapton', kind='seer_check',
    run_name=, energy=, record=)`` (the steps layer passes the scan engine's
    one-dwell runner, which moves the DCCM to ``energy`` with SET1 follow or
    one subscan; it returns a dict with at least ``run``). If ``reader`` is
    given (sim or replay; the live epix100 is DAQ-only, D46), the elastic
    line centroid of its image / projection is returned too, with whether it
    lies inside the ROI length with 5 % margin. Kapton flag state from
    ``seer_kapton_flag_pv`` when named, else a reminder."""
    st = None
    try:
        st = devices.dccm_state()
    except Exception:
        st = None
    if st != 'IN':
        return {'passed': False, 'text': 'FAIL seer_check refused: DCCM %s (needs IN; x.dccm_in())' % st}
    flag_pv = _prof(devices, 'seer_kapton_flag_pv', None)
    kapton = None
    if flag_pv:
        kapton = _read(devices, flag_pv)
    else:
        _say(printer, 'reminder: Kapton flag (shutter 4) IN; epix100 in the partition')
    name = 'kapton_seer_ge620_elastic_%s' % (scan_id or shift_id or 'nosid')
    run = None
    rinfo = {}
    if run_dwell is not None:
        rinfo = run_dwell(run_length=run_length, sample='kapton', kind='seer_check', run_name=name,
                          energy=energy, record=record) or {}
        run = rinfo.get('run') if isinstance(rinfo, dict) else None
    det = _prof(devices, 'seer_detector', {}) or {}
    roi = tuple(roi_px or det.get('roi_px') or SEER_ROI_PX)
    rot = rotation_deg if rotation_deg is not None else det.get('rotation_deg', SEER_ROTATION_DEG)
    line = None
    if reader is not None:
        try:
            prj = projection(reader(), roi, rot)
            line = centroid(prj)
            n = len(prj)
            mg = SEER_MARGIN * n
            line['in_roi'] = bool(line['ok'] and mg <= line['px'] <= n - 1 - mg)
        except Exception as e:
            line = {'ok': False, 'error': '%s: %s' % (type(e).__name__, e)}
    rbv = dict((k, _read(devices, pv + '.RBV')) for k, pv in _parker(devices).items())
    txt = 'DONE seer_check run %s at %.1f eV; Parker %s%s' % (
        run, energy, ', '.join('%s=%s' % kv for kv in rbv.items()),
        '' if line is None else '; elastic line %s px (fwhm %s px)%s' % (
            _fmt(line.get('px')), _fmt(line.get('fwhm_px')), '' if line.get('in_roi') else ' OFF the ROI'))
    _post(devices, txt, run=run, printer=printer)
    return {'passed': None, 'run': run, 'run_name': name, 'parker_rbv': rbv, 'kapton_flag': kapton,
            'line': line, 'run_info': rinfo, 'text': txt}


def _fmt(v):
    try:
        return '%.1f' % float(v)
    except (TypeError, ValueError):
        return str(v)
