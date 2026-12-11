"""
Calibration record (02 section 8): shift_id, pending/accept, validator,
guards, step registry, events, settings log, fragments.

Pure Python + stdlib (numpy not needed). No hardware import, so the
validator is shared with the offline code (P2 loader, P4 PA-SCH):

    from mfx.seeded_xas.calib import validate, validate_entry
    problems = validate(json.load(open(path)))      # [] = valid

One writer: CalibrationRecord is the only code that writes
``results/shift_<id>/calib/calib_<id>_latest.json`` (atomic temp + rename,
02 8.1), with a timestamped snapshot ``calib_<id>_<YYYYmmddTHHMMSSZ>.json``
on every accept. ARP writes fragments to ``calib/fragments/`` (same entry
schema, ``source='sd'``); this module reads them and never edits them.

D5: only constants of the session's shift_id are ever used. An entry or
fragment with another shift_id raises StaleCalibration, also with
force=True. ``prior_guesses()`` reads an earlier shift's final file for
starting guesses only, labelled ``prior``; nothing from it enters the
record.

Storage (deviation from the literal 8.2 listing, see INTERFACES_calib.md):
every entry ever accepted is kept in the top-level block ``ledger``
{name: [entries, oldest first]} with its status (accepted, superseded,
stale, rejected). The 8.2 blocks (``dccm``, ``k_offset``, ``trajectory``,
``seeding.d1``, ``acceptance.seeded[]``, ...) are views regenerated from the
ledger on every write, so readers find the values at the 8.4 JSON paths.

Python 3.9 compatible (D57 fallback): no PEP 604 unions at runtime, no
match, no zip(strict=).
"""
from __future__ import annotations

import copy
import datetime as _dt
import getpass
import glob
import json
import math
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

SCHEMA_VERSION = 'calib-1.0'
EXPERIMENT_PROPOSAL = '1020947'

# ---------------------------------------------------------------------------
# Shift identity (02 4.1, 8.3)
# ---------------------------------------------------------------------------

TZ_NAME = 'America/Los_Angeles'          # US/Pacific
# shift_id -> (start, end), local time US/Pacific. 12/4 night DECIDED (D73);
# day shifts 06:00-18:00 ASSUMED (D73). The experiment file passes its own
# SHIFTS table; this copy is the default for the module functions.
SHIFTS = {
    '20261204N': ('2026-12-04 18:00', '2026-12-05 06:00'),   # DECIDED (D73)
    '20261206D': ('2026-12-06 06:00', '2026-12-06 18:00'),   # ASSUMED
    '20261211D': ('2026-12-11 06:00', '2026-12-11 18:00'),   # ASSUMED
}
SEEDING_DEADLINE_H = 6.0                  # D31
AUTO_BEFORE_H = 2.0                       # current_shift: window from start - 2 h
AUTO_AFTER_H = 1.0                        # ... to end + 1 h (02 4.1)
TIME_GUARDS = False                       # PI 12-04: no refusals by time of day (shift window, deadline)
SEEDING_DEADLINE_ON = False               # PI 12-10: there is no seeding deadline (seeded no matter what)
SET_SHIFT_BEFORE_H = 6.0                  # x.set_shift: start - 6 h (ASSUMED, 5.1)
SET_SHIFT_AFTER_H = 2.0                   # ... to end + 2 h
HINT_WITHIN_H = 12.0                      # TEST id: print x.set_shift(...) if a window starts within 12 h

_SHIFT_RE = re.compile(r'^(\d{8})([ND])$')
_TEST_RE = re.compile(r'^(TEST|DRYRUN)(\d{8})$')


def _tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(TZ_NAME)
    except Exception:                       # pragma: no cover - no tzdata
        return _dt.timezone(_dt.timedelta(hours=-8), 'PST')


def to_local(now=None) -> _dt.datetime:
    """Aware local (US/Pacific) datetime from None (now), epoch seconds, or a
    datetime (naive = local time)."""
    tz = _tz()
    if now is None:
        return _dt.datetime.now(tz)
    if isinstance(now, (int, float)):
        return _dt.datetime.fromtimestamp(float(now), tz)
    if isinstance(now, str):
        now = _dt.datetime.strptime(now, '%Y-%m-%d %H:%M')
    if now.tzinfo is None:
        return now.replace(tzinfo=tz)
    return now.astimezone(tz)


def shift_window(shift_id: str, shifts=None) -> Tuple[_dt.datetime, _dt.datetime]:
    """(start, end) aware local datetimes of a SHIFTS entry."""
    shifts = SHIFTS if shifts is None else shifts
    a, b = shifts[shift_id]
    return to_local(a), to_local(b)


def seeding_deadline(shift_id: str, shifts=None) -> Optional[_dt.datetime]:
    """Shift end - SEEDING_DEADLINE_H (D31); None for TEST/DRYRUN ids."""
    shifts = SHIFTS if shifts is None else shifts
    if not SEEDING_DEADLINE_ON or shift_id not in shifts:
        return None
    return shift_window(shift_id, shifts)[1] - _dt.timedelta(hours=SEEDING_DEADLINE_H)


def current_shift(now=None, shifts=None) -> str:
    """shift_id whose window [start - 2 h, end + 1 h] holds ``now``, else
    ``'TEST' + YYYYMMDD`` (local date). 02 4.1."""
    shifts = SHIFTS if shifts is None else shifts
    t = to_local(now)
    for sid in sorted(shifts):
        a, b = shift_window(sid, shifts)
        if a - _dt.timedelta(hours=AUTO_BEFORE_H) <= t <= b + _dt.timedelta(hours=AUTO_AFTER_H):
            return sid
    return 'TEST' + t.strftime('%Y%m%d')


def is_test_id(shift_id: str) -> bool:
    return bool(_TEST_RE.match(shift_id or ''))


def is_dryrun_id(shift_id: str) -> bool:
    return (shift_id or '').startswith('DRYRUN')


def valid_shift_id(shift_id: str) -> bool:
    return bool(_SHIFT_RE.match(shift_id or '') or _TEST_RE.match(shift_id or ''))


def upcoming_shift_hint(now=None, shifts=None, within_h=HINT_WITHIN_H) -> Optional[str]:
    """``"x.set_shift('<id>')"`` when a SHIFTS window starts within ``within_h``
    hours of ``now`` (User() prints it as its last line under a TEST id)."""
    shifts = SHIFTS if shifts is None else shifts
    t = to_local(now)
    for sid in sorted(shifts):
        a, _ = shift_window(sid, shifts)
        if _dt.timedelta(0) <= a - t <= _dt.timedelta(hours=within_h):
            return "x.set_shift('%s')" % sid
    return None


def set_shift_problems(new_id: str, now=None, shifts=None, scan_running=False,
                       current_has_constants=False, current_id='') -> Tuple[List[str], List[str]]:
    """Checks of x.set_shift (02 5.1). Returns (hard, forceable): ``hard``
    refuses even with force (unknown id, scan running); ``forceable`` refuses
    unless force=True (outside [start - 6 h, end + 2 h]; a switch between two
    real ids while the current record holds accepted or pending constants)."""
    shifts = SHIFTS if shifts is None else shifts
    hard, soft = [], []
    if scan_running:
        hard.append('a scan is running')
    if new_id not in shifts:
        hard.append('%r is not a key of SHIFTS (%s)' % (new_id, ', '.join(sorted(shifts))))
        return hard, soft
    t = to_local(now)
    a, b = shift_window(new_id, shifts)
    lo = a - _dt.timedelta(hours=SET_SHIFT_BEFORE_H)
    hi = b + _dt.timedelta(hours=SET_SHIFT_AFTER_H)
    if TIME_GUARDS and not (lo <= t <= hi):
        soft.append('now %s is outside [%s, %s] of %s' % (
            t.strftime('%m-%d %H:%M'), lo.strftime('%m-%d %H:%M'), hi.strftime('%m-%d %H:%M'), new_id))
    if (current_id and not is_test_id(current_id) and current_id != new_id
            and current_has_constants):
        soft.append('current record %s holds accepted or pending constants (mid-shift switch)' % current_id)
    return hard, soft


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class CalibError(ValueError):
    """Validator or bounds refusal; nothing was written."""


class StaleCalibration(RuntimeError):
    """An entry whose shift_id differs from the session's (D5). Never forceable."""


class GuardError(RuntimeError):
    """Unmet hard needs of a method (02 5.0). ``.unmet`` lists them."""

    def __init__(self, method, unmet):
        self.method = method
        self.unmet = list(unmet)
        super().__init__('%s refused: %s' % (method, '; '.join(self.unmet)))


# ---------------------------------------------------------------------------
# Schema (02 8.2)
# ---------------------------------------------------------------------------

KNOWN_BLOCKS = (
    'schema_version', 'experiment', 'shift_id', 'created_utc', 'updated_utc',
    'hutch_profile', 'env', 'code', 'machine', 'events', 'settings_log', 'validity',
    'first_use', 'steps', 'pending', 'reference_edge', 'e_dccm_convention', 'dccm',
    'k_offset', 'vernier_follow_offset', 'xrt_position', 'xrt_map', 'seer', 'seer_map',
    'repointing', 'trajectory', 'lenses', 'lenses_track', 'lens_ab', 'monitors',
    'i0_recommendation', 'jungfrau', 'rowland', 'thresholds', 'seeding', 'subscan',
    'repeatability', 'acceptance', 'scans', 'sample', 'normalization', 'exafs',
    'energy_axis', 'timing', 'ami_exports',
    # accepted from the 04 draft (8.2, 04 7a)
    'clock', 'harmonic',
    # added by this build (INTERFACES_calib.md, deviation D-1)
    'ledger',
)

EVENT_TYPES = ('note', 'dark', 'lag_alarm', 'dccm_in', 'dccm_out', 'crl_align_test',
               'set_shift', 'beam_mode', 'retune', 'k_manual', 'hold', 'alert',
               # used by this module for x.cal_accept(force=True) etc.
               'forced', 'invalidate', 'accept')

ENTRY_STATUSES = ('pending', 'accepted', 'superseded', 'stale', 'rejected')
STEP_STATUSES = ('pass', 'fail', 'aborted', 'run')

# 8.4 constant names -> (view block path, kind). kind: 'obj' (the entry is the
# block / sub-block), 'list' (entries appended to a list), 'special'.
CONSTANTS = {
    'rowland':              (('rowland',), 'obj'),
    'k_offset':             (('k_offset',), 'obj'),
    'dccm_offset':          (('dccm',), 'obj'),
    'd1_sase':              (('seeding', 'd1'), 'special'),
    'trajectory_s1':        (('trajectory', 's1'), 'obj'),
    'trajectory_s2':        (('trajectory', 's2_walk_ip_um'), 'special'),
    'trajectory_s1_seeded': (('trajectory', 's1_seeded_minus_s1_um'), 'obj'),
    'lenses':               (('lenses',), 'list'),
    'focus':                (('lenses',), 'list'),
    'seer_positions':       (('seer',), 'obj'),
    'xrt_position':         (('xrt_position',), 'obj'),
    'xrt_map':              (('xrt_map',), 'obj'),
    'seer_map':             (('seer_map',), 'obj'),
    'lags':                 (('monitors',), 'special'),
    'd1_seeded':            (('seeding', 'd1'), 'special'),
    'subscan_map':          (('subscan',), 'special'),
    'repeatability':        (('repeatability',), 'obj'),
    'acceptance_sase':      (('acceptance', 'sase'), 'list'),
    'acceptance':           (('acceptance', 'seeded'), 'list'),
    'vernier_follow_offset': (('vernier_follow_offset',), 'obj'),
    'lens_ab':              (('lens_ab',), 'obj'),
}

# record-only ARP fragments (04 0.2 names, ASSUMED there): copied into the
# final file by finalize(), never accepted.
RECORD_ONLY_FRAGMENTS = {
    'repointing': ('repointing',),
    'seer_alignment': ('seer', 'alignment'),
    'seer_transmission_ref': ('seer', 'transmission_ref'),
    'clock': ('clock',),
    'harmonic': ('harmonic',),
}

# blocks rebuilt from the ledger on every save
_VIEW_BLOCKS = set(p[0] for p, _ in CONSTANTS.values()) | {'trajectory', 'lenses_track', 'jungfrau', 'subscan'}

ENVELOPE_KEYS = ('id', 'name', 'value', 'sigma', 'sigma_reason', 'n', 'unit', 'source',
                 'status', 'method', 'runs', 't_utc', 'shift_id', 'conditions',
                 'accepted_by', 'accepted_utc', 'forced', 'force_reason', 'plot',
                 'inputs_sha256', 'supersedes')

# Invalidation table (02 8.4)
ACCEPTANCE_NAMES = ('acceptance', 'acceptance_sase')

STALE_ON_RETUNE = ('d1_seeded', 'subscan_map', 'repeatability', 'acceptance')
STALE_ON_SEED_SWITCH = ('subscan_map', 'repeatability', 'acceptance')
STALE_ON_DCCM_REINSERT = ('trajectory_s1_seeded',)
RECHECK_ON_DCCM_REINSERT = ('xrt_map', 'xrt_position')
STALE_ON_XRT_ARM = ('xrt_position', 'xrt_map')
STALE_ON_LENS_CHANGE = ('lenses', 'focus')

# PA-Q limits for cal_show (02 5.1): name -> (limit, kind)
PAQ_LIMITS = {
    'dccm_offset': (0.05, 'abs'),
    'k_offset': (1.0, 'abs'),
    'd1_sase': (0.10, 'rel'),
    'd1_seeded': (0.10, 'rel'),
    'subscan_map': (0.1, 'abs'),
    'xrt_map': ((0.02, 0.1), 'xrt'),          # c1 2 % rel, c0 0.1 eV abs
}

_ISO_RE = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$')
_FRAG_RE = re.compile(r'^run(\d+)_(.+)\.json$')


def utc_iso(t: Optional[float] = None) -> str:
    """ISO 8601 UTC with Z, seconds resolution plus milliseconds."""
    t = time.time() if t is None else float(t)
    d = _dt.datetime.fromtimestamp(t, _dt.timezone.utc)
    return d.strftime('%Y-%m-%dT%H:%M:%S.') + '%03dZ' % (d.microsecond // 1000)


def utc_stamp(t: Optional[float] = None) -> str:
    """YYYYmmddTHHMMSSZ (file-name stamp of 02 8.1)."""
    t = time.time() if t is None else float(t)
    return _dt.datetime.fromtimestamp(t, _dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def is_iso_utc(s) -> bool:
    return isinstance(s, str) and bool(_ISO_RE.match(s))


def _finite(x) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def validate_entry(entry: dict, shift_id: Optional[str] = None, where: str = '') -> List[str]:
    """Problems with one constant entry (02 8.2). ``shift_id``: the file's
    (or session's) shift_id the entry must carry. Pure; used for pending
    entries, ledger entries and ARP fragments."""
    p = []
    w = (where + ': ') if where else ''
    if not isinstance(entry, dict):
        return [w + 'entry is not an object']
    nm = entry.get('name')
    if not nm:
        p.append(w + 'no name')
    sid = entry.get('shift_id')
    if not sid:
        p.append(w + 'no shift_id')
    elif shift_id is not None and sid != shift_id:
        p.append(w + 'shift_id %s differs from %s' % (sid, shift_id))
    if 'unit' not in entry or entry.get('unit') is None or not isinstance(entry.get('unit'), str):
        p.append(w + 'no unit')
    if 'value' not in entry or entry.get('value') is None:
        p.append(w + 'no value')
    if entry.get('sigma') is None and not entry.get('sigma_reason'):
        p.append(w + 'no sigma and no sigma_reason')
    if not isinstance(entry.get('method'), dict):
        p.append(w + 'no method')
    if not isinstance(entry.get('runs'), list):
        p.append(w + 'no runs')
    if not is_iso_utc(entry.get('t_utc')):
        p.append(w + 't_utc %r is not ISO 8601 UTC' % (entry.get('t_utc'),))
    st = entry.get('status')
    if st is not None and st not in ENTRY_STATUSES:
        p.append(w + 'unknown status %r' % (st,))
    src = entry.get('source')
    if src is not None and src not in ('live', 'sd'):
        p.append(w + 'unknown source %r' % (src,))
    for k in ('accepted_utc',):
        if entry.get(k) is not None and not is_iso_utc(entry.get(k)):
            p.append(w + '%s not ISO 8601 UTC' % k)
    return p


def validate(record: dict) -> List[str]:
    """Validator of the calibration JSON ``calib-1.0`` (02 8.2), shared with
    PA-SCH. Empty list = valid. Pure."""
    p = []
    if not isinstance(record, dict):
        return ['record is not an object']
    if record.get('schema_version') != SCHEMA_VERSION:
        p.append('schema_version %r is not %r' % (record.get('schema_version'), SCHEMA_VERSION))
    unknown = [k for k in record if k not in KNOWN_BLOCKS]
    if unknown:
        p.append('unknown block(s): %s' % ', '.join(sorted(unknown)))
    sid = record.get('shift_id')
    if not isinstance(sid, str) or not valid_shift_id(sid):
        p.append('shift_id %r invalid' % (sid,))
        sid = None
    for k in ('created_utc', 'updated_utc'):
        if k in record and not is_iso_utc(record[k]):
            p.append('%s not ISO 8601 UTC' % k)
    for name, ent in (record.get('pending') or {}).items():
        p += validate_entry(ent, sid, 'pending.%s' % name)
        if isinstance(ent, dict) and ent.get('name') not in (None, name):
            p.append('pending.%s: entry name %r' % (name, ent.get('name')))
    for name, lst in (record.get('ledger') or {}).items():
        if name not in CONSTANTS:
            p.append('ledger: unknown constant %r' % name)
        if not isinstance(lst, list):
            p.append('ledger.%s is not a list' % name)
            continue
        for i, ent in enumerate(lst):
            p += validate_entry(ent, sid, 'ledger.%s[%d]' % (name, i))
    for i, ev in enumerate(record.get('events') or []):
        if not isinstance(ev, dict):
            p.append('events[%d] not an object' % i)
            continue
        if ev.get('type') not in EVENT_TYPES:
            p.append('events[%d]: unknown type %r' % (i, ev.get('type')))
        if not is_iso_utc(ev.get('t_utc')):
            p.append('events[%d]: t_utc not ISO 8601 UTC' % i)
    for i, row in enumerate(record.get('settings_log') or []):
        if not isinstance(row, dict) or 'setting' not in row or not is_iso_utc(row.get('t_utc')):
            p.append('settings_log[%d] malformed' % i)
    for nm, st in (record.get('steps') or {}).items():
        if not isinstance(st, dict) or st.get('status') not in STEP_STATUSES:
            p.append('steps.%s: status %r' % (nm, (st or {}).get('status') if isinstance(st, dict) else st))
    for i, ax in enumerate(record.get('ami_exports') or []):
        if not isinstance(ax, dict) or 'constant' not in ax or 'shift_id' not in ax:
            p.append('ami_exports[%d] malformed' % i)
        elif sid and ax.get('shift_id') not in (sid, ''):
            p.append('ami_exports[%d]: shift_id %s differs from %s' % (i, ax.get('shift_id'), sid))
    return p


# ---------------------------------------------------------------------------
# Bounds (02 8.4)
# ---------------------------------------------------------------------------

def _num(x, default=float('nan')):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def bounds(name: str, entry: dict) -> Tuple[List[str], List[str]]:
    """(refusals, warnings) of the 8.4 refusal bounds. Refusals are
    forceable (force=True logged). Missing fields are not judged."""
    bad, warn = [], []
    v = entry.get('value')
    if name == 'dccm_offset':
        off = _num(entry.get('offset_eV', v))
        if _finite(off) and abs(off) > 5.0:
            bad.append('|offset| %.2f eV > 5 eV' % off)
        s = _num(entry.get('sigma'))
        if _finite(s) and s > 0.1:
            bad.append('sigma %.3f eV > 0.1 eV' % s)
    elif name == 'k_offset':
        for w in entry.get('windows') or []:
            f = _num(w.get('fwhm_eV'))
            if _finite(f) and not (8.0 <= f <= 30.0):
                bad.append('K %s: FWHM %.1f eV outside 8-30 eV' % (w.get('k_req_eV'), f))
            if w.get('centre_inside_scan') is False:
                bad.append('K %s: centre outside the scanned range' % w.get('k_req_eV'))
        g = _num(entry.get('vernier_gain'))
        if entry.get('vernier_gain_measured') and _finite(g) and not (0.9 <= g <= 1.1):
            warn.append('vernier gain %.3f outside 0.9-1.1 (flagged, used as measured)' % g)
    elif name == 'd1_sase':
        for d in entry.get('d1') or []:
            if not _finite(d.get('t_sase')):
                bad.append('D1-SASE energy %s not measured' % d.get('e_real_eV'))
    elif name == 'd1_seeded':
        for d in entry.get('d1') or []:
            r = _num(d.get('ratio'))
            if _finite(r) and r < 1.5:
                bad.append('D1 ratio %.2f < 1.5 at %s eV' % (r, d.get('e_real_eV')))
    elif name == 'trajectory_s1':
        st = entry.get('dccm_state') or (entry.get('conditions') or {}).get('dccm_state')
        if st is not None and st != 'IN':
            bad.append('DCCM state %s at measurement (needs IN)' % st)
    elif name == 'trajectory_s1_seeded':
        for mon, xy in (entry.get('s1_seeded_minus_ref_mm') or {}).items():
            for c in (xy or []):
                if _finite(c) and abs(float(c)) > 0.1:
                    bad.append('%s moved %.3f mm (> 0.1 mm)' % (mon, float(c)))
    elif name == 'lenses':
        tm, tmod = _num(entry.get('t_meas')), _num(entry.get('t_model'))
        if _finite(tm) and _finite(tmod) and tmod > 0 and abs(tm / tmod - 1) > 0.10:
            bad.append('T_meas/T_model = %.2f (flag 10 %%)' % (tm / tmod))
    elif name == 'focus':
        if entry.get('waist_inside_scan') is False:
            bad.append('waist outside the z scan')
    elif name == 'xrt_position':
        if entry.get('line_in_image') is False:
            bad.append('XRT line not in the image')
        d = _num(entry.get('target_miss_px'))
        if _finite(d) and abs(d) > 10:
            bad.append('line %.0f px from the target column (> 10 px)' % d)
    elif name == 'xrt_map':
        r = _num(entry.get('resid_rms_px'))
        if _finite(r) and r >= 2.0:
            bad.append('residual %.2f px >= 2 px' % r)
        c1 = _num(entry.get('c1_eV_per_px'))
        if _finite(c1) and not (0.015 <= abs(c1) <= 0.07):
            bad.append('c1 %.4f eV/px outside 0.015-0.07' % c1)
    elif name == 'seer_map':
        lo, hi = _num(entry.get('e_lo_eV')), _num(entry.get('e_hi_eV'))
        if _finite(lo) and _finite(hi) and not (lo <= 7085.0 and hi >= 7160.0):
            bad.append('SEER map %.1f-%.1f eV does not cover 7085-7160 eV' % (lo, hi))
    elif name == 'subscan_map':
        d3 = sorted([d for d in (entry.get('d3') or []) if _finite(d.get('offset_eV'))],
                    key=lambda d: _num(d.get('e_real_eV', d.get('e_dccm_eV'))))
        for a, b in zip(d3, d3[1:]):
            j = abs(float(b['offset_eV']) - float(a['offset_eV']))
            if j > 0.3:
                bad.append('neighbour jump %.2f eV at %s eV' % (j, b.get('e_real_eV')))
    elif name == 'repeatability':
        if entry.get('verdict') == 'fail':
            bad.append('repeatability verdict fail')
        for k, lim in (('rms_eV', 0.15), ('max_eV', 0.3), ('drift_eV_per_h', 0.2)):
            x = _num(entry.get(k))
            if not _finite(x):
                continue
            over = abs(x) >= lim if k == 'drift_eV_per_h' else abs(x) > lim   # drift "< 0.2 eV/h"
            if over:
                bad.append('%s %.3f beyond %.2f (D15)' % (k, x, lim))
    elif name in ('acceptance', 'acceptance_sase'):
        if entry.get('verdict') == 'fail' or v == 'fail':
            failed = [k for k, c in (entry.get('checks') or {}).items()
                      if isinstance(c, dict) and c.get('verdict') == 'fail']
            bad.append('acceptance verdict fail (%s)' % ', '.join(failed))
    elif name == 'vernier_follow_offset':
        if not _finite(v):
            bad.append('value not finite')
    return bad, warn


# ---------------------------------------------------------------------------
# x.log parsing (02 5.1)
# ---------------------------------------------------------------------------

_DARK_RE = re.compile(r'^\s*DARK\s+(\S+)\s+run\s+(\d+)\b', re.I)
_LAG_RE = re.compile(r'^\s*LAG\s+(\S+)\s+([+-]?\d+)\s+run\s+(\d+)\b', re.I)


def parse_log_note(note: str) -> Tuple[str, dict]:
    """``'DARK <detector> run <n>'`` -> ('dark', {detector, run});
    ``'LAG <monitor> <lag> run <n>'`` -> ('lag_alarm', {monitor, lag, run});
    anything else -> ('note', {}). The note text goes in ``detail.text``."""
    m = _DARK_RE.match(note or '')
    if m:
        return 'dark', {'detector': m.group(1), 'run': int(m.group(2))}
    m = _LAG_RE.match(note or '')
    if m:
        return 'lag_alarm', {'monitor': m.group(1), 'lag': int(m.group(2)), 'run': int(m.group(3))}
    return 'note', {}


def _is_jungfrau(det: str) -> bool:
    d = (det or '').lower().replace('_', '').replace('-', '')
    return d.startswith('jungfrau') or d in ('jf', 'jf16m', 'jungfrau16m')


# ---------------------------------------------------------------------------
# Settings (02 5.3)
# ---------------------------------------------------------------------------

@dataclass
class Settings:
    """User.settings (02 5.3). Defaults on a new shift_id."""
    beam_mode: str = 'sase'            # 'sase' | 'seeded'
    seed_ctrl: str = 'coupled'         # 'coupled' | 'independent'
    subscan_mode: int = 4              # level 0-4 (D14); 4 while SASE
    remembered_level: int = 0          # level restored by beam_mode('seeded')
    tput_mon: str = 'DG1'              # key of throughput_monitors (PI 12-04: HXX target problem)
    i0_mon: str = 'DG2'                # D51
    map_mode: bool = False
    sample: str = 'none'
    estimator: str = 'logparabola'

    def to_dict(self) -> dict:
        return asdict(self)


SETTING_NAMES = tuple(Settings().to_dict())
NON_JET_SAMPLES = ('ip_foil', 'yag', 'kapton', 'none')


def sample_is_jet(name: str) -> bool:
    return (name or 'none') not in NON_JET_SAMPLES


def sample_problem(name: str) -> Optional[str]:
    """Refusal text for x.set_sample (02 5.3): any name with 'foil' other
    than 'ip_foil'."""
    if 'foil' in (name or '').lower() and name != 'ip_foil':
        return ("sample %r refused: the IP foil must be labelled exactly 'ip_foil' "
                "(any other foil name counts as a jet sample)" % name)
    return None


# ---------------------------------------------------------------------------
# Atomic file helpers
# ---------------------------------------------------------------------------

def _json_default(o):
    try:
        import numpy as np
        if isinstance(o, np.ndarray):
            return o.tolist()
        if isinstance(o, np.generic):
            return o.item()
    except Exception:                      # pragma: no cover
        pass
    if isinstance(o, Path):
        return str(o)
    if isinstance(o, (set, tuple)):
        return list(o)
    raise TypeError('not JSON serializable: %r' % type(o))


def atomic_write_text(path, text: str) -> Path:
    """Write ``text`` to ``path`` atomically (temp file in the same folder,
    fsync, os.replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '.', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def atomic_write_json(path, obj) -> Path:
    return atomic_write_text(path, json.dumps(obj, indent=1, default=_json_default, sort_keys=False) + '\n')


def unique_path(path) -> Path:
    """``path`` or ``<stem>_1<suffix>``, ... if it exists (two snapshots in
    the same second)."""
    path = Path(path)
    if not path.exists():
        return path
    i = 1
    while True:
        q = path.with_name('%s_%d%s' % (path.stem, i, path.suffix))
        if not q.exists():
            return q
        i += 1


def shift_folder(results_root, shift_id: str, home_fallback: str = '~/shift_{shift_id}') -> Tuple[Path, bool]:
    """``results_root/shift_<id>`` if writable, else the home fallback
    (flagged red in x.status()). Returns (folder, is_fallback)."""
    d = Path(str(results_root)) / ('shift_%s' % shift_id)
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / '.write_probe'
        probe.write_text('ok')
        probe.unlink()
        return d, False
    except OSError:
        h = Path(os.path.expanduser(home_fallback.format(shift_id=shift_id)))
        h.mkdir(parents=True, exist_ok=True)
        return h, True


# ---------------------------------------------------------------------------
# Record
# ---------------------------------------------------------------------------

def new_record(shift_id: str, t: Optional[float] = None) -> dict:
    now = utc_iso(t)
    return {
        'schema_version': SCHEMA_VERSION,
        'experiment': EXPERIMENT_PROPOSAL,
        'shift_id': shift_id,
        'created_utc': now,
        'updated_utc': now,
        'hutch_profile': {},
        'env': {},
        'code': {},
        'machine': {},
        'events': [],
        'settings_log': [],
        'validity': {'from_utc': now, 'to_utc': None, 'invalidated': []},
        'first_use': {},
        'steps': {},
        'pending': {},
        'ledger': {},
        'reference_edge': {'foil': 'Fe', 'location': 'XRT filter wheel STEP:XRT1',
                           'thickness_um': None,
                           'definition': 'first inflection, Gaussian + linear on dmu/dE, +-3 eV',
                           'value_real_eV': 7111.2},
        'e_dccm_convention': ('DCCM setpoint for offsets; CRYS:01 EstEnergy_RBV recorded; '
                              '|CRYS:01-CRYS:02| > 0.1 eV flagged'),
        'ami_exports': [],
    }


class CalibrationRecord:
    """The shift's calibration record and its single writer.

    ``CalibrationRecord.open(shift_dir, shift_id)`` loads
    ``shift_dir/calib/calib_<id>_latest.json`` if it exists (a restart in
    the same shift) and refuses a file of another shift_id; otherwise it
    creates a new record. ``shift_dir`` is ``results/shift_<shift_id>``
    (see ``shift_folder()``).

    Thread safety: every mutation and write holds ``self.lock`` (an RLock),
    so RefJumpWatch and the console can call in concurrently.

    Hook: ``self.on_ami_trigger`` (callable(trigger: str) or None) is called
    after every accept, settings change, DARK note and invalidation, so
    the User can rewrite the AMI constants file in one place. Exceptions in
    the hook are caught and printed.
    """

    def __init__(self, shift_dir, shift_id: str, data: Optional[dict] = None,
                 clock: Optional[Callable[[], float]] = None, printer: Callable = print,
                 post: Optional[Callable] = None, write: bool = True):
        if not valid_shift_id(shift_id):
            raise ValueError('invalid shift_id %r' % shift_id)
        self.shift_dir = Path(shift_dir)
        self.shift_id = shift_id
        self.clock = clock or time.time
        self.print = printer
        self.post = post                    # callable(msg, tag=...) for the eLog, optional
        self.lock = threading.RLock()
        self.on_ami_trigger = None          # type: Optional[Callable[[str], Any]]
        self.do_write = write
        self.data = data if data is not None else new_record(shift_id, self.clock())
        self.data.setdefault('ledger', {})
        self.data.setdefault('pending', {})
        self._counter = 0
        # more fragment folders to read (profile fragments_roots: ARP writes to the
        # experiment results dir when the session's own folder is elsewhere)
        self.extra_fragment_dirs = []       # type: List[Path]

    # ---- files -----------------------------------------------------------

    @property
    def calib_dir(self) -> Path:
        return self.shift_dir / 'calib'

    @property
    def fragments_dir(self) -> Path:
        return self.calib_dir / 'fragments'

    def fragment_dirs(self) -> List[Path]:
        """Own ``calib/fragments`` plus ``extra_fragment_dirs`` (deduplicated)."""
        return _dedup_dirs([self.fragments_dir] + [Path(d) for d in self.extra_fragment_dirs])

    @property
    def latest_path(self) -> Path:
        return self.calib_dir / ('calib_%s_latest.json' % self.shift_id)

    @property
    def final_path(self) -> Path:
        return self.calib_dir / ('calib_%s.json' % self.shift_id)

    @classmethod
    def open(cls, shift_dir, shift_id: str, **kw) -> 'CalibrationRecord':
        """Load this shift's ``_latest`` file or create a new record. Only
        ``calib_<shift_id>_latest.json`` is ever loaded (T2.7, D5)."""
        shift_dir = Path(shift_dir)
        path = shift_dir / 'calib' / ('calib_%s_latest.json' % shift_id)
        data = None
        if path.exists():
            data = json.loads(path.read_text())
            if data.get('shift_id') != shift_id:
                raise StaleCalibration('%s holds shift_id %s, not %s' % (path, data.get('shift_id'), shift_id))
            probs = validate(data)
            if probs:
                kw.get('printer', print)('WARNING %s: %d validator problem(s): %s'
                                         % (path.name, len(probs), '; '.join(probs[:5])))
        rec = cls(shift_dir, shift_id, data=data, **kw)
        if data is None:
            rec.save()
        return rec

    def save(self, snapshot: bool = False) -> Optional[Path]:
        """Regenerate views, validate and write ``_latest`` atomically (plus a
        timestamped snapshot when ``snapshot``). A validator refusal raises
        CalibError and writes nothing."""
        with self.lock:
            self.data['updated_utc'] = utc_iso(self.clock())
            self._rebuild_views()
            probs = validate(self.data)
            if probs:
                raise CalibError('calibration record invalid, not written: ' + '; '.join(probs))
            if not self.do_write:
                return None
            p = atomic_write_json(self.latest_path, self.data)
            if snapshot:
                snap = unique_path(self.calib_dir / ('calib_%s_%s.json' % (self.shift_id, utc_stamp(self.clock()))))
                atomic_write_json(snap, self.data)
            return p

    # ---- small helpers ---------------------------------------------------

    def _now(self) -> str:
        return utc_iso(self.clock())

    def _say(self, msg):
        try:
            self.print(msg)
        except Exception:
            pass

    def _elog(self, msg, tag='calib'):
        if self.post is not None:
            try:
                self.post(msg, tag=tag)
            except Exception as e:     # never raise into the session for an eLog post
                self._say('eLog post failed (%s): %s' % (type(e).__name__, msg))

    def _fire(self, trigger: str):
        hook = self.on_ami_trigger
        if hook is None:
            return
        try:
            hook(trigger)
        except Exception as e:
            self._say('FAIL AMI constants write after %s: %s: %s' % (trigger, type(e).__name__, e))

    def _new_id(self, name) -> str:
        self._counter += 1
        return '%s-%s-%s-%d' % (name, self.shift_id, utc_stamp(self.clock()), self._counter)

    # ---- events, steps, settings ----------------------------------------

    def event(self, type_: str, save: bool = True, **detail) -> dict:
        """Append ``{t_utc, type, detail}`` to events[] (02 8.2 types)."""
        if type_ not in EVENT_TYPES:
            raise ValueError('unknown event type %r (one of %s)' % (type_, ', '.join(EVENT_TYPES)))
        ev = {'t_utc': self._now(), 'type': type_, 'detail': detail}
        with self.lock:
            self.data.setdefault('events', []).append(ev)
            if save:
                self.save()
        return ev

    def events(self, type_: Optional[str] = None) -> List[dict]:
        return [e for e in self.data.get('events', []) if type_ is None or e.get('type') == type_]

    def log_note(self, note: str, run: Optional[int] = None) -> dict:
        """x.log(note): parse DARK / LAG prefixes (02 5.1), append the event,
        fill jungfrau.pedestal_run for a Jungfrau dark, fire the AMI trigger
        for a DARK entry. Returns the event."""
        typ, det = parse_log_note(note)
        det = dict(det)
        det['text'] = note
        if run is not None and typ == 'note':
            det['run'] = run
        with self.lock:
            ev = self.event(typ, save=False, **det)
            if typ == 'dark' and _is_jungfrau(det['detector']):
                jf = self.data.setdefault('jungfrau', {})
                jf['pedestal_run'] = det['run']
                jf['pedestal_shift_id'] = self.shift_id
            self.save()
        if typ == 'dark':
            self._fire('dark %s run %d' % (det['detector'], det['run']))
        return ev

    def dark_run(self, detector: str = 'jungfrau') -> Optional[int]:
        """Latest dark run of ``detector`` this shift (events[] type dark)."""
        runs = [e['detail'].get('run') for e in self.events('dark')
                if (_is_jungfrau(e['detail'].get('detector')) if _is_jungfrau(detector)
                    else e['detail'].get('detector', '').lower() == detector.lower())]
        return runs[-1] if runs else None

    def lag_alarms(self) -> List[dict]:
        return [e['detail'] for e in self.events('lag_alarm')]

    def step(self, name: str, status: str, run: Optional[int] = None, scan_id: Optional[str] = None,
             detail: Any = None, save: bool = True) -> dict:
        """Step registry entry (02 8.2 ``steps``)."""
        if status not in STEP_STATUSES:
            raise ValueError('step status %r not in %s' % (status, STEP_STATUSES))
        ent = {'status': status, 't_utc': self._now(), 'run': run, 'scan_id': scan_id, 'detail': detail}
        with self.lock:
            steps = self.data.setdefault('steps', {})
            old = steps.get(name)
            if old is not None:
                hist = list(old.get('history', []))
                hist.append({k: old.get(k) for k in ('status', 't_utc', 'run', 'scan_id')})
                ent['history'] = hist[-20:]
            steps[name] = ent
            if save:
                self.save()
        return ent

    def step_status(self, name: str) -> Optional[str]:
        st = self.data.get('steps', {}).get(name)
        return None if st is None else st.get('status')

    def steps_passed(self) -> List[str]:
        return sorted(n for n, s in self.data.get('steps', {}).items() if s.get('status') == 'pass')

    def settings_change(self, setting: str, old, new, reason: str = '', forced: bool = False,
                        fire: bool = True) -> dict:
        """Append a settings_log row (02 5.3) and fire the AMI trigger."""
        row = {'t_utc': self._now(), 'setting': setting, 'old': old, 'new': new,
               'reason': reason, 'forced': bool(forced)}
        with self.lock:
            self.data.setdefault('settings_log', []).append(row)
            self.save()
        if fire and setting in SETTING_NAMES:
            self._fire('setting %s=%s' % (setting, new))
        return row

    def restore_settings(self) -> Settings:
        """Settings of this shift: 5.3 defaults, then the last value of each
        setting from settings_log (a restart within the same shift_id)."""
        s = Settings()
        for row in self.data.get('settings_log', []):
            nm = row.get('setting')
            if nm in SETTING_NAMES:
                try:
                    typ = type(getattr(Settings(), nm))
                    val = row.get('new')
                    setattr(s, nm, typ(val) if not isinstance(val, typ) else val)
                except Exception:
                    pass
        return s

    def note_forced(self, method: str, unmet: Iterable[str], reason: str) -> dict:
        """settings_log row for a forced guard (02 5.0)."""
        return self.settings_change('forced:%s' % method, None, '; '.join(unmet), reason=reason,
                                    forced=True, fire=False)

    def add_scan(self, summary: dict) -> dict:
        """Append a ``scans[]`` summary {scan_id, run, kind, sample, beam_mode,
        level, map_mode, n_points, n_ok, n_retry, n_flag, s_per_point}."""
        with self.lock:
            self.data.setdefault('scans', []).append(dict(summary))
            self.save()
        return summary

    def set_first_use(self, path: str, passed, run=None, detail=None) -> dict:
        ent = {'passed': passed, 't_utc': self._now(), 'run': run, 'detail': detail}
        with self.lock:
            self.data.setdefault('first_use', {})[path] = ent
            self.save()
        return ent

    def set_block(self, path: Tuple[str, ...], value, save: bool = True):
        """Write a record-only value directly at a block path (e.g. S4e:
        ``('dccm', 'offset_eV_end')``, 02 5.5, D56; ``('machine',
        'acr_list_eV')``; ``('env',)``). No pending entry, no accept. A path
        into an 8.4 view block is kept across view rebuilds (merged)."""
        if path[0] not in KNOWN_BLOCKS or path[0] in ('ledger', 'pending'):
            raise ValueError('block %r not writable directly' % (path[0],))
        with self.lock:
            d = self.data
            for k in path[:-1]:
                d = d.setdefault(k, {})
            d[path[-1]] = value
            if path[0] in _VIEW_BLOCKS:
                self.data.setdefault('validity', {}).setdefault('direct', {})['.'.join(path)] = value
            if save:
                self.save()

    # ---- constants: propose / accept ------------------------------------

    def make_entry(self, name: str, value, unit: str, sigma=None, sigma_reason: Optional[str] = None,
                   method: Optional[dict] = None, runs: Optional[list] = None,
                   conditions: Optional[dict] = None, source: str = 'live', **fields) -> dict:
        """Build an entry in the 02 8.2 schema (status 'pending')."""
        if name not in CONSTANTS:
            raise CalibError('unknown constant %r (02 8.4: %s)' % (name, ', '.join(CONSTANTS)))
        ent = {
            'id': self._new_id(name), 'name': name, 'value': value, 'sigma': sigma,
            'sigma_reason': sigma_reason, 'n': fields.pop('n', None), 'unit': unit, 'source': source,
            'status': 'pending', 'method': method if method is not None else {},
            'runs': runs if runs is not None else [], 't_utc': self._now(), 'shift_id': self.shift_id,
            'conditions': conditions or {}, 'accepted_by': None, 'accepted_utc': None,
            'forced': False, 'force_reason': None, 'plot': fields.pop('plot', None),
            'inputs_sha256': fields.pop('inputs_sha256', None), 'supersedes': None,
        }
        for k, v in fields.items():
            if k in ENVELOPE_KEYS:
                raise CalibError('field %r is an envelope key' % k)
            ent[k] = v
        return ent

    def propose(self, name: str, value, unit: str, **kw) -> dict:
        """A step writes ``pending.<name>`` (02 8.5 step 1) and prints the
        accept call. Same keywords as ``make_entry``. A validator refusal
        raises CalibError and writes nothing."""
        ent = self.make_entry(name, value, unit, **kw)
        probs = validate_entry(ent, self.shift_id, 'pending.%s' % name)
        if probs:
            raise CalibError('; '.join(probs))
        with self.lock:
            old = self.data['pending'].get(name)
            self.data['pending'][name] = ent
            try:
                self.save()
            except Exception:
                if old is None:
                    self.data['pending'].pop(name, None)
                else:
                    self.data['pending'][name] = old
                raise
        self._say("pending %s = %s %s; next: x.cal_accept('%s')" % (name, _short(value), unit, name))
        return ent

    def pending(self, name: str) -> Optional[dict]:
        return self.data.get('pending', {}).get(name)

    def ledger(self, name: str) -> List[dict]:
        return self.data.get('ledger', {}).get(name, [])

    def accepted(self, name: str, allow_stale: bool = False, when: Optional[str] = None) -> Optional[dict]:
        """The accepted entry of ``name`` of this shift (not stale unless
        ``allow_stale``), else None. For the acceptance names, ``when``
        defaults to 'start': the end-of-shift scan never acts on a guard
        (02 5.8); pass ``when='end'`` or ``when='any'`` to read it. An
        accepted entry with another shift_id raises StaleCalibration (D5;
        cannot happen with files written here)."""
        if name in ACCEPTANCE_NAMES and when is None:
            when = 'start'
        for ent in reversed(self.ledger(name)):
            if when not in (None, 'any') and (ent.get('when') or 'start') != when:
                continue
            st = ent.get('status')
            if st == 'accepted' or (allow_stale and st == 'stale'):
                if ent.get('shift_id') != self.shift_id:
                    raise StaleCalibration('%s accepted on %s, session is %s (D5)'
                                           % (name, ent.get('shift_id'), self.shift_id))
                return ent
            if st == 'stale' and not allow_stale:
                return None
        return None

    def accepted_list(self, name: str) -> List[dict]:
        return [e for e in self.ledger(name) if e.get('status') == 'accepted']

    def use(self, name: str) -> dict:
        """Entry for a step to use: accepted, this shift, not stale. Raises
        StaleCalibration (other shift) or GuardError (missing or stale)."""
        ent = self.accepted(name)
        if ent is None:
            stale = self.accepted(name, allow_stale=True)
            raise GuardError('use', ['%s %s this shift' % (name, 'stale' if stale else 'not accepted')])
        return ent

    def has_constants(self) -> bool:
        """Any pending or accepted constant (x.set_shift mid-shift rule)."""
        if self.data.get('pending'):
            return True
        return any(e.get('status') == 'accepted' for lst in self.data.get('ledger', {}).values() for e in lst)

    def accept(self, name: str, source: str = 'live', by: Optional[str] = None, force: bool = False,
               reason: str = '', fragment: Optional[dict] = None) -> dict:
        """x.cal_accept (02 5.1, 8.5). ``source='live'`` takes ``pending.<name>``;
        ``source='sd'`` takes the newest ARP fragment of this shift (or the
        given ``fragment``). Refuses (raises): stale shift_id (StaleCalibration,
        always), schema problems (CalibError, never forceable), bounds
        (CalibError unless force=True, logged). On success writes ``_latest``
        plus a snapshot, posts ``ACCEPTED ...`` and fires the AMI trigger."""
        with self.lock:
            if source == 'live':
                src = self.pending(name)
                if src is None:
                    raise CalibError('no pending %s of shift %s' % (name, self.shift_id))
            elif source == 'sd':
                src = fragment if fragment is not None else self.latest_fragment(name)
                if src is None:
                    raise CalibError('no sd fragment for %s in %s' % (name, self.fragments_dir))
            else:
                raise CalibError("source must be 'live' or 'sd'")
            if src.get('shift_id') != self.shift_id:
                raise StaleCalibration('%s is from shift %s, session is %s: never used (D5)'
                                       % (name, src.get('shift_id'), self.shift_id))
            ent = copy.deepcopy(src)
            ent.setdefault('name', name)
            if ent.get('name') != name:
                raise CalibError('entry name %r is not %r' % (ent.get('name'), name))
            if source == 'sd':
                ent['source'] = 'sd'
                ent.setdefault('id', self._new_id(name))
                ent['fragment_file'] = src.get('_file')
                for k in [k for k in ent if k.startswith('_')]:
                    ent.pop(k, None)
            probs = validate_entry(ent, self.shift_id, name)
            if probs:
                raise CalibError('%s refused: %s' % (name, '; '.join(probs)))
            bad, warn = bounds(name, ent)
            for w in warn:
                self._say('WARNING %s: %s' % (name, w))
            if bad and not force:
                raise CalibError('%s out of bounds: %s (x.cal_accept(%r, force=True, reason=...) logs it)'
                                 % (name, '; '.join(bad), name))
            now = self._now()
            ent['status'] = 'accepted'
            ent['accepted_by'] = by or _user()
            ent['accepted_utc'] = now
            if bad:
                ent['forced'] = True
                ent['force_reason'] = reason or '(no reason given)'
                ent['bounds_failed'] = bad
            led = self.data['ledger'].setdefault(name, [])
            prev = [e for e in led if e.get('status') == 'accepted' and
                    (name not in ACCEPTANCE_NAMES or (e.get('when') or 'start') == (ent.get('when') or 'start'))]
            for p in prev:
                p['status'] = 'superseded'
            if prev:
                ent['supersedes'] = prev[-1].get('id')
            led.append(ent)
            if source == 'live':
                self.data['pending'].pop(name, None)
            if bad:
                self.data.setdefault('settings_log', []).append(
                    {'t_utc': now, 'setting': 'forced:cal_accept', 'old': None, 'new': name,
                     'reason': reason, 'forced': True, 'bounds': bad})
            self._derive(name)
            try:
                self.save(snapshot=True)
            except Exception:
                led.pop()
                for p in prev:
                    p['status'] = 'accepted'
                if source == 'live':
                    self.data['pending'][name] = src
                raise
        msg = 'ACCEPTED %s = %s +- %s %s (%s, run %s) by %s%s' % (
            name, _short(ent.get('value')), _short(ent.get('sigma')), ent.get('unit'), ent.get('source'),
            ','.join(str(r.get('run') if isinstance(r, dict) else r) for r in ent.get('runs') or []) or '-',
            ent['accepted_by'], (' FORCED: %s' % reason) if bad else '')
        self._say(msg)
        self._elog(msg)
        self._fire('cal_accept %s' % name)
        return ent

    def reject(self, name: str, reason: str = '') -> Optional[dict]:
        """Drop ``pending.<name>`` into the ledger as 'rejected'."""
        with self.lock:
            ent = self.data['pending'].pop(name, None)
            if ent is None:
                return None
            ent['status'] = 'rejected'
            ent['force_reason'] = reason or None
            self.data['ledger'].setdefault(name, []).append(ent)
            self.save()
        return ent

    def _derive(self, name: str):
        """Derived values (02 8.4): k_offset_real_eV = k_offset_dccm_eV +
        offset_eV after either is accepted."""
        if name not in ('dccm_offset', 'k_offset'):
            return
        d = self.accepted('dccm_offset')
        k = self.accepted('k_offset')
        if d is None or k is None:
            return
        off = _num(d.get('offset_eV', d.get('value')))
        for w in k.get('windows') or []:
            if _finite(w.get('k_offset_dccm_eV')) and _finite(off):
                w['k_offset_real_eV'] = float(w['k_offset_dccm_eV']) + off
        k['derived_from_dccm_offset'] = d.get('id')
        self._say('derived k_offset_real_eV with DCCM offset %.3f eV' % off)

    # ---- invalidation (02 8.4) ------------------------------------------

    def invalidate(self, names: Iterable[str], reason: str, recheck: Iterable[str] = ()) -> List[str]:
        """Mark the accepted entries of ``names`` stale; flag ``recheck``.
        Returns the names marked."""
        done = []
        with self.lock:
            now = self._now()
            for n in names:
                ents = [e for e in self.ledger(n) if e.get('status') == 'accepted']
                for ent in ents:
                    ent['status'] = 'stale'
                    ent['stale_reason'] = reason
                    ent['stale_utc'] = now
                if ents:
                    self.data['validity'].setdefault('invalidated', []).append(
                        {'constant': n, 't_utc': now, 'reason': reason})
                    done.append(n)
            for n in recheck:
                ent = self.accepted(n)
                if ent is not None:
                    ent['recheck'] = reason
            if done or recheck:
                self.save()
        if done:
            self._say('STALE: %s (%s)' % (', '.join(done), reason))
            self._fire('invalidate %s' % ','.join(done))
        return done

    def on_retune(self, reason: str) -> List[str]:
        return self.invalidate(STALE_ON_RETUNE, reason)

    def on_seed_control_switch(self, reason: str) -> List[str]:
        return self.invalidate(STALE_ON_SEED_SWITCH, reason)

    def on_dccm_reinsert(self, reason: str = 'DCCM out and in again') -> List[str]:
        return self.invalidate(STALE_ON_DCCM_REINSERT, reason, recheck=RECHECK_ON_DCCM_REINSERT)

    def on_xrt_arm_moved(self, reason: str = 'XRT arm moved') -> List[str]:
        done = self.invalidate(STALE_ON_XRT_ARM, reason)
        with self.lock:
            e1 = self.data.get('repointing', {}).get('e1')
            if isinstance(e1, dict):
                e1['valid'] = False
                self.save()
        return done

    def on_lens_change(self, reason: str = 'lens set changed') -> List[str]:
        return self.invalidate(STALE_ON_LENS_CHANGE, reason)

    # ---- fragments ------------------------------------------------------

    def fragments(self, name: Optional[str] = None, warn: bool = True) -> List[dict]:
        """This shift's ARP fragments ``calib/fragments/run<NNNN>_<name>.json``,
        oldest first (run number, then mtime). Each dict gets ``_file`` and
        ``_run``. Fragments of another shift_id are skipped (warning)."""
        return list_fragments(self.fragment_dirs(), self.shift_id, name=name,
                              printer=self._say if warn else None)

    def latest_fragment(self, name: str) -> Optional[dict]:
        fr = self.fragments(name)
        return fr[-1] if fr else None

    # ---- guards ---------------------------------------------------------

    def guard(self, method: str) -> 'Guard':
        return Guard(self, method)

    # ---- views (02 8.2 blocks from the ledger) --------------------------

    def _rebuild_views(self):
        d = self.data
        led = d.get('ledger', {})

        def cur(n):
            lst = led.get(n) or []
            for e in reversed(lst):
                if e.get('status') in ('accepted', 'stale'):
                    return e
            return None

        for n, (path, kind) in CONSTANTS.items():
            if kind != 'obj':
                continue
            e = cur(n)
            if e is None:
                continue
            blk = d
            for k in path[:-1]:
                blk = blk.setdefault(k, {})
            blk[path[-1]] = copy.deepcopy(e)
        dc = cur('dccm_offset')
        if dc is not None and 'offset_eV' not in dc:
            d['dccm']['offset_eV'] = dc.get('value')
        # lists
        lens = [copy.deepcopy(e) for n in ('lenses', 'focus') for e in led.get(n, [])
                if e.get('status') in ('accepted', 'stale')]
        if lens:
            d['lenses'] = sorted(lens, key=lambda e: e.get('accepted_utc') or '')
        for n, sub in (('acceptance', 'seeded'), ('acceptance_sase', 'sase')):
            lst = [copy.deepcopy(e) for e in led.get(n, []) if e.get('status') in ('accepted', 'stale', 'superseded')]
            if lst:
                d.setdefault('acceptance', {})[sub] = lst
        # trajectory
        tr = None
        for n, key in (('lenses', 's3'), ('focus', 's9')):
            e = cur(n)
            if e is not None and isinstance(e.get('ref_lenses_in'), dict):
                tr = d.setdefault('trajectory', {})
                tr.setdefault('ref_lenses_in', {})[key] = copy.deepcopy(e['ref_lenses_in'])
        e = cur('focus')
        if e is not None and _finite(e.get('offset_mm')):
            d.setdefault('lenses_track', {})['offset_mm'] = e.get('offset_mm')
        e = cur('trajectory_s2')
        if e is not None:
            d.setdefault('trajectory', {})['s2_walk_ip_um'] = copy.deepcopy(
                e.get('s2_walk_ip_um', e.get('value')))
        # seeding.d1 merged per energy
        es, ed = cur('d1_sase'), cur('d1_seeded')
        if es is not None or ed is not None:
            rows = {}
            for ent, col in ((es, 'sase'), (ed, 'seeded')):
                for r in (ent or {}).get('d1') or []:
                    key = round(_num(r.get('e_real_eV')), 3)
                    rows.setdefault(key, {'e_real_eV': r.get('e_real_eV')}).update(copy.deepcopy(r))
            d.setdefault('seeding', {})['d1'] = [rows[k] for k in sorted(rows)]
        # subscan
        e = cur('subscan_map')
        if e is not None:
            sb = d.setdefault('subscan', {})
            for k in ('d3', 'smooth_model', 'fixed_fwhm_eV', 'usable_band', 'k_partition'):
                if k in e:
                    sb[k] = copy.deepcopy(e[k])
            sb['entry_id'] = e.get('id')
        e = cur('repeatability')
        if e is not None and isinstance(e.get('map'), dict):
            d.setdefault('subscan', {})['map'] = copy.deepcopy(e['map'])
        # monitors
        e = cur('lags')
        if e is not None:
            mons = e.get('monitors', e.get('value'))
            if isinstance(mons, list):
                d['monitors'] = [dict(m, entry_id=e.get('id'), shift_id=e.get('shift_id'), status=e.get('status'))
                                 if isinstance(m, dict) else m for m in mons]
            if isinstance(e.get('jungfrau'), dict):
                d.setdefault('jungfrau', {}).update(copy.deepcopy(e['jungfrau']))
                d['jungfrau']['roi_shift_id'] = e.get('shift_id')
        e = cur('rowland')
        if e is not None and isinstance(e.get('jungfrau'), dict):
            d.setdefault('jungfrau', {}).update(copy.deepcopy(e['jungfrau']))
            d['jungfrau']['module_shift_id'] = e.get('shift_id')
        # ami_exports: one row per accepted constant
        ax = []
        for n in CONSTANTS:
            e = cur(n)
            if e is not None and e.get('status') == 'accepted':
                ax.append({'constant': n, 'value': _export_value(e), 'unit': e.get('unit'),
                           'ami_node': 'constants', 'shift_id': e.get('shift_id'), 'entry_id': e.get('id')})
        d['ami_exports'] = ax
        # record-only values written with set_block() into view blocks (S4e)
        for key, val in (d.get('validity', {}).get('direct') or {}).items():
            path = key.split('.')
            blk = d
            for k in path[:-1]:
                if not isinstance(blk.get(k), dict):
                    blk[k] = {}
                blk = blk[k]
            blk[path[-1]] = copy.deepcopy(val)

    # ---- display ---------------------------------------------------------

    def show(self, name: Optional[str] = None, ami: bool = False, settings=None,
             printer: Optional[Callable] = None) -> str:
        """x.cal_show (02 5.1). Returns the text and prints it. ``ami=True``
        prints the AMI constants keys in node order (needs ``settings``)."""
        out = printer or self._say
        if ami:
            from . import amiconst
            txt = amiconst.show_keys(self, settings)
            out(txt)
            return txt
        lines = ['calibration record %s  (%s)' % (self.shift_id, self.latest_path)]
        names = [name] if name else list(CONSTANTS)
        now = self.clock()
        for n in names:
            e = self.accepted(n, allow_stale=True)
            pe = self.pending(n)
            fr = self.latest_fragment(n)
            if e is not None:
                lines.append('  %-22s %s +- %s %s  [%s, %s, shift %s, run %s, age %s%s]' % (
                    n, _short(e.get('value')), _short(e.get('sigma')), e.get('unit'), e.get('source'),
                    e.get('status'), e.get('shift_id'), _runs(e), _age(e.get('accepted_utc'), now),
                    ', FORCED' if e.get('forced') else ''))
                if e.get('recheck'):
                    lines.append('  %-22s   recheck: %s' % ('', e['recheck']))
            else:
                lines.append('  %-22s missing (not accepted this shift)' % n)
            if pe is not None:
                bad, warn = bounds(n, pe)
                lines.append('  %-22s   pending %s +- %s %s (run %s) bounds: %s' % (
                    '', _short(pe.get('value')), _short(pe.get('sigma')), pe.get('unit'), _runs(pe),
                    'OK' if not bad else 'FAIL ' + '; '.join(bad)))
            if fr is not None:
                lines.append('  %-22s   sd fragment %s: %s +- %s %s%s' % (
                    '', Path(fr.get('_file', '?')).name, _short(fr.get('value')), _short(fr.get('sigma')),
                    fr.get('unit'), _paq(n, e or pe, fr)))
                extra = [k for k in fr if k not in ENVELOPE_KEYS and not k.startswith('_')]
                if extra:
                    lines.append('  %-22s     fragment fields: %s' % ('', ', '.join(extra[:12])))
        if not names or name is None:
            lines.append('  steps passed: %s' % (', '.join(self.steps_passed()) or 'none'))
        txt = '\n'.join(lines)
        out(txt)
        return txt

    # ---- end of shift ---------------------------------------------------

    def finalize(self) -> Tuple[Path, List[str]]:
        """Final ``calib_<id>.json`` (x.end_of_shift, 02 5.9): record-only
        fragments copied into their blocks (newest per name), validator run.
        Returns (path, problems)."""
        with self.lock:
            final = copy.deepcopy(self.data)
            merged = []
            for nm, path in RECORD_ONLY_FRAGMENTS.items():
                fr = self.latest_fragment(nm)
                if fr is None:
                    continue
                val = {k: v for k, v in fr.items() if not k.startswith('_')}
                payload = val.get(path[-1], val)
                blk = final
                for k in path[:-1]:
                    blk = blk.setdefault(k, {})
                if isinstance(blk.get(path[-1]), dict) and isinstance(payload, dict):
                    blk[path[-1]].update(payload)
                else:
                    blk[path[-1]] = payload
                merged.append(nm)
            final['validity']['to_utc'] = self._now()
            final['validity']['merged_fragments'] = merged
            probs = validate(final)
            if self.do_write:
                atomic_write_json(self.final_path, final)
        return self.final_path, probs


# ---------------------------------------------------------------------------
# Guards (02 5.0, 8.7)
# ---------------------------------------------------------------------------

class Guard:
    """Collects the hard needs of one method call.

        g = rec.guard('xanes')
        g.constant('acceptance')
        g.require(dccm_state == 'IN', 'DCCM IN (reads %s)' % dccm_state)
        g.check(force=force, reason=reason)

    ``constant()`` raises StaleCalibration at once for another shift's
    entry (never forceable, D5). ``check()`` raises GuardError with the
    unmet list unless force=True; with force it logs ``FORCED <method>:
    <unmet>; reason: <reason>`` (settings_log + eLog) and returns the list
    (the caller tags the run ``forced=1``). ``never_forceable()`` items
    refuse even with force (write locks, RP flag)."""

    def __init__(self, record: Optional[CalibrationRecord], method: str):
        self.rec = record
        self.method = method
        self.unmet = []                    # type: List[str]
        self.hard = []                     # type: List[str]
        self.warnings = []                 # type: List[str]

    def require(self, ok: bool, text: str) -> 'Guard':
        if not ok:
            self.unmet.append(text)
        return self

    def never_forceable(self, ok: bool, text: str) -> 'Guard':
        if not ok:
            self.hard.append(text)
        return self

    def warn(self, ok: bool, text: str) -> 'Guard':
        if not ok:
            self.warnings.append(text)
        return self

    def constant(self, name: str, text: Optional[str] = None) -> 'Guard':
        """Accepted, not stale, this shift."""
        if self.rec is None:
            self.unmet.append(text or '%s accepted this shift' % name)
            return self
        e = self.rec.accepted(name)           # raises StaleCalibration for another shift
        if e is None:
            st = self.rec.accepted(name, allow_stale=True)
            self.unmet.append(text or ('%s %s' % (name, 'stale (rerun and accept)' if st else 'not accepted this shift')))
        return self

    def dccm_state(self, actual: Optional[str], want: str = 'IN') -> 'Guard':
        if actual is None:
            self.unmet.append('DCCM state unreadable (needs %s)' % want)
        elif actual != want:
            self.unmet.append('DCCM %s (reads %s)' % (want, actual))
        return self

    def beam_mode(self, actual: str, want: str) -> 'Guard':
        return self.require(actual == want, "beam_mode '%s' (is '%s')" % (want, actual))

    def not_test_shift(self) -> 'Guard':
        if self.rec is not None and is_test_id(self.rec.shift_id) and not is_dryrun_id(self.rec.shift_id):
            self.unmet.append('shift_id %s is a TEST id (x.set_shift(...))' % self.rec.shift_id)
        return self

    def before_deadline(self, now=None, shifts=None) -> 'Guard':
        if self.rec is None:
            return self
        dl = seeding_deadline(self.rec.shift_id, shifts)
        if TIME_GUARDS and dl is not None and to_local(now) > dl:
            self.unmet.append('seeding deadline %s passed (D31: rest of the shift is SASE production)'
                              % dl.strftime('%H:%M'))
        return self

    def check(self, force: bool = False, reason: str = '') -> List[str]:
        if self.hard:
            raise GuardError(self.method, self.hard + self.unmet)
        if not self.unmet:
            return []
        if not force:
            raise GuardError(self.method, self.unmet)
        msg = 'FORCED %s: %s; reason: %s' % (self.method, '; '.join(self.unmet), reason or '(none)')
        if self.rec is not None:
            self.rec.note_forced(self.method, self.unmet, reason)
            self.rec._say(msg)
            self.rec._elog(msg, tag='forced')
        return list(self.unmet)


def guard_xanes(rec, settings, dccm_state, lock_ok: bool, level_ok_map: Optional[bool] = None) -> Guard:
    """02 8.7 x.xanes: seeded acceptance accepted and not stale (D39); beam
    seeded; jet sample; DCCM IN; request lock (never forceable); dccm_offset,
    k_offset; level 3 needs the map; map mode needs repeatability."""
    g = Guard(rec, 'xanes')
    g.constant('acceptance', "x.xanes() refuses ferricyanide until the acceptance scan has passed this shift "
                             "(x.acceptance(), x.cal_accept('acceptance'))")
    g.beam_mode(_s(settings, 'beam_mode'), 'seeded')
    g.require(sample_is_jet(_s(settings, 'sample')), "jet sample (is '%s')" % _s(settings, 'sample'))
    g.require(int(_s(settings, 'subscan_mode', 0)) in (0, 1, 2, 3), 'subscan level 0-3')
    g.dccm_state(dccm_state, 'IN')
    g.never_forceable(lock_ok, 'request write lock closed (first use not passed)')
    g.constant('dccm_offset').constant('k_offset')
    if int(_s(settings, 'subscan_mode', 0)) == 3:
        g.constant('subscan_map', 'level 3 needs an accepted subscan map')
    if _s(settings, 'map_mode', False):
        g.constant('repeatability', 'map mode needs a passed repeatability test')
    g.not_test_shift()
    return g


def guard_sase_xanes(rec, settings, dccm_state, lock_ok: bool) -> Guard:
    g = Guard(rec, 'sase_xanes')
    g.constant('acceptance_sase', "x.sase_xanes() refuses until x.acceptance(mode='sase') passed this shift")
    g.beam_mode(_s(settings, 'beam_mode'), 'sase')
    g.require(sample_is_jet(_s(settings, 'sample')), "jet sample (is '%s')" % _s(settings, 'sample'))
    g.dccm_state(dccm_state, 'IN')
    g.never_forceable(lock_ok, 'vernier write lock closed (x.first_use_vernier())')
    g.constant('dccm_offset').constant('k_offset')
    g.not_test_shift()
    return g


def guard_acceptance(rec, settings, dccm_state, mode: str, lock_ok: bool = True) -> Guard:
    g = Guard(rec, 'acceptance')
    g.require(_s(settings, 'sample') == 'ip_foil', "sample 'ip_foil' (is '%s')" % _s(settings, 'sample'))
    g.dccm_state(dccm_state, 'IN')
    g.never_forceable(lock_ok, 'vernier write lock closed (x.first_use_vernier())')
    g.constant('dccm_offset').constant('k_offset').constant('trajectory_s1')
    if mode == 'seeded':
        g.constant('d1_seeded')
        g.require(int(_s(settings, 'subscan_mode', 0)) in (0, 1, 2), 'subscan level 0-2')
    else:
        g.constant('d1_sase')
    return g


def guard_map_mode(rec, settings, shift_id: str, full_only_shifts=('20261204N',)) -> Guard:
    g = Guard(rec, 'map_mode')
    g.constant('repeatability')
    rep = rec.accepted('repeatability') if rec is not None else None
    g.require(bool(rep and rep.get('map_mode_allowed')), 'repeatability with map_mode_allowed')
    g.require(bool(rep and (rep.get('map_id') or (rep.get('map') or {}).get('map_id'))), 'frozen subscan map (map_id)')
    g.require(int(_s(settings, 'subscan_mode', 0)) in (0, 1, 2), 'subscan level 0-2 (sentinels need subscans)')
    g.beam_mode(_s(settings, 'beam_mode'), 'seeded')
    g.require(shift_id not in tuple(full_only_shifts),
              'shift %s runs full subscan on every scan (D15, FULL_SUBSCAN_ONLY_SHIFTS)' % shift_id)
    return g


def guard_d1_seeded(rec, now=None, shifts=None) -> Guard:
    g = Guard(rec, 'd1_seeded')
    g.before_deadline(now, shifts)
    g.constant('d1_sase')
    return g


# ---------------------------------------------------------------------------
# Fragments, prior guesses, first_use.json
# ---------------------------------------------------------------------------

def fragment_path(shift_dir, run: int, name: str) -> Path:
    """Where ARP writes a fragment: ``calib/fragments/run<NNNN>_<name>.json``."""
    return Path(shift_dir) / 'calib' / 'fragments' / ('run%04d_%s.json' % (int(run), name))


def list_fragments(fragments_dir, shift_id: Optional[str], name: Optional[str] = None,
                   printer: Optional[Callable] = None) -> List[dict]:
    """Read fragments, oldest first; skip other shifts and unreadable files.
    Pure read; never edits a fragment. ``fragments_dir`` may be a list of
    folders (a file name seen in an earlier folder is not read again)."""
    out = []
    if isinstance(fragments_dir, (list, tuple)):
        dirs = _dedup_dirs([Path(x) for x in fragments_dir])
    else:
        dirs = [Path(fragments_dir)]
    paths, seen = [], set()
    for d in dirs:
        try:
            if not d.is_dir():
                continue
            for p in d.iterdir():
                if p.name not in seen:
                    seen.add(p.name)
                    paths.append(p)
        except OSError:
            continue
    for p in paths:
        m = _FRAG_RE.match(p.name)
        if not m:
            continue
        if name is not None and m.group(2) != name:
            continue
        try:
            fr = json.loads(p.read_text())
        except Exception as e:
            if printer:
                printer('WARNING fragment %s unreadable: %s' % (p.name, e))
            continue
        if not isinstance(fr, dict):
            continue
        if shift_id is not None and fr.get('shift_id') != shift_id:
            if printer:
                printer('WARNING fragment %s holds shift_id %s, not %s: ignored (D5)'
                        % (p.name, fr.get('shift_id'), shift_id))
            continue
        fr['_file'] = str(p)
        fr['_run'] = int(m.group(1))
        fr['_frag_name'] = m.group(2)
        try:
            fr['_mtime'] = p.stat().st_mtime
        except OSError:
            fr['_mtime'] = 0.0
        out.append(fr)
    out.sort(key=lambda f: (f['_run'], f['_mtime']))
    return out


def _dedup_dirs(dirs) -> List[Path]:
    out, seen = [], set()
    for d in dirs:
        try:
            key = str(Path(d).resolve())
        except Exception:
            key = str(d)
        if key not in seen:
            seen.add(key)
            out.append(Path(d))
    return out


def prior_guesses(results_root, shift_id: str, shifts=None) -> dict:
    """Starting guesses from the previous shift's final ``calib_<id>.json``
    (02 4.2), labelled ``prior``. Never a constant (D5): the caller uses them
    only to place a first window. Empty dict when no earlier final file."""
    shifts = SHIFTS if shifts is None else shifts
    earlier = [s for s in sorted(shifts) if s < shift_id]
    for sid in reversed(earlier):
        p = Path(str(results_root)) / ('shift_%s' % sid) / 'calib' / ('calib_%s.json' % sid)
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text())
        except Exception:
            continue
        g = {'label': 'prior', 'from_shift': sid, 'file': str(p)}
        dc = d.get('dccm') or {}
        if _finite(dc.get('offset_eV', dc.get('value'))):
            g['dccm_offset_eV'] = float(dc.get('offset_eV', dc.get('value')))
        ws = (d.get('k_offset') or {}).get('windows') or []
        if ws:
            g['k_offset_windows'] = [{k: w.get(k) for k in ('k_req_eV', 'k_offset_dccm_eV', 'k_offset_real_eV')}
                                     for w in ws]
        tab = ((d.get('subscan') or {}).get('map') or {}).get('table') or []
        if tab:
            g['subscan_offsets'] = tab
        if d.get('seer'):
            g['seer_positions_tag'] = d['seer'].get('positions_tag')
        return g
    return {}


def update_first_use(results_root, record: dict) -> Path:
    """Merge ``first_use`` of a shift record into ``results/first_use.json``
    (opens the write interlock on later shifts, 02 5.0). A path that passed
    on any shift stays recorded with its shift_id."""
    path = Path(str(results_root)) / 'first_use.json'
    cur = {}
    if path.exists():
        try:
            cur = json.loads(path.read_text())
        except Exception:
            cur = {}
    for k, v in (record.get('first_use') or {}).items():
        if not isinstance(v, dict):
            continue
        old = cur.get(k)
        if old is None or (v.get('passed') and not old.get('passed')):
            cur[k] = dict(v, shift_id=record.get('shift_id'))
    atomic_write_json(path, cur)
    return path


def switch_shift(current: Optional[CalibrationRecord], new_id: str, new_shift_dir, now=None, shifts=None,
                 scan_running: bool = False, force: bool = False, reason: str = '',
                 **record_kw) -> CalibrationRecord:
    """x.set_shift core (02 5.1): checks, closes the current record as it
    stands (a TEST record stays in its own folder), opens or creates the new
    shift's record, appends the ``set_shift`` event to it. Nothing moves
    between shifts. Raises GuardError on refusal. The caller restores
    settings (``new.restore_settings()``), writes hutch_mfx.json, makes
    ``new`` its current record and then writes the AMI constants file
    (``writer.request('set_shift <id>')``); the hook is carried over to
    ``new`` but not fired here."""
    cur_id = current.shift_id if current is not None else ''
    hard, soft = set_shift_problems(new_id, now, shifts, scan_running,
                                    current.has_constants() if current is not None else False, cur_id)
    if hard or (soft and not force):
        raise GuardError('set_shift', hard + soft)
    if current is not None:
        try:
            current.save()
        except Exception as e:
            current._say('WARNING closing %s: %s' % (cur_id, e))
    new = CalibrationRecord.open(new_shift_dir, new_id, **record_kw)
    if current is not None:
        new.on_ami_trigger = current.on_ami_trigger
    new.event('set_shift', old=cur_id, new=new_id, reason=reason, forced=bool(soft), unmet=soft)
    msg = 'SHIFT ID %s -> %s: %s' % (cur_id or '-', new_id, reason)
    new._say(msg)
    new._elog(msg, tag='shift')
    if soft:
        new.settings_change('forced:set_shift', cur_id, new_id, reason=reason, forced=True, fire=False)
    # The AMI hook is NOT fired here: the caller first makes ``new`` its
    # current record, then requests the write ('set_shift <id>').
    return new


# ---------------------------------------------------------------------------
# misc helpers
# ---------------------------------------------------------------------------

def _s(settings, name, default=None):
    if settings is None:
        return getattr(Settings(), name, default)
    if isinstance(settings, dict):
        return settings.get(name, getattr(Settings(), name, default))
    return getattr(settings, name, getattr(Settings(), name, default))


def _user() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return 'unknown'


def _short(v) -> str:
    if v is None:
        return '-'
    if isinstance(v, float):
        return '%.4g' % v
    if isinstance(v, (dict, list)):
        s = json.dumps(v, default=_json_default)
        return s if len(s) <= 60 else s[:57] + '...'
    return str(v)


def _runs(e) -> str:
    rs = []
    for r in e.get('runs') or []:
        rs.append(str(r.get('run') if isinstance(r, dict) else r))
    return ','.join(rs) or '-'


def _age(iso, now) -> str:
    if not is_iso_utc(iso):
        return '?'
    t = _dt.datetime.strptime(iso.split('.')[0].rstrip('Z'), '%Y-%m-%dT%H:%M:%S').replace(
        tzinfo=_dt.timezone.utc).timestamp()
    m = max(0.0, (now - t) / 60.0)
    return '%.0f min' % m if m < 120 else '%.1f h' % (m / 60)


def _export_value(e):
    v = e.get('value')
    if isinstance(v, (int, float, str)) or v is None:
        return v
    return _short(v)


def _paq(name, live, fr) -> str:
    lim = PAQ_LIMITS.get(name)
    if lim is None or live is None:
        return ''
    try:
        if lim[1] == 'xrt':
            d1 = abs(float(fr['c1_eV_per_px']) / float(live['c1_eV_per_px']) - 1)
            d0 = abs(float(fr['c0_dccm_eV']) - float(live['c0_dccm_eV']))
            flag = d1 > lim[0][0] or d0 > lim[0][1]
            return '  (c1 %.1f %%, c0 %.3f eV; PA-Q 2 %%, 0.1 eV%s)' % (100 * d1, d0, ' EXCEEDED' if flag else '')
        if name == 'k_offset':
            a = float(live['windows'][0]['k_offset_dccm_eV'])
            b = float(fr['windows'][0]['k_offset_dccm_eV'])
        elif name in ('d1_sase', 'd1_seeded'):
            col = 't_sase' if name == 'd1_sase' else 't_seeded'
            ra = [float(r[col]) for r in live['d1']]
            rb = [float(r[col]) for r in fr['d1']]
            d = max(abs(y / x - 1) for x, y in zip(ra, rb))
            return '  (max %.1f %%; PA-Q %.0f %%%s)' % (100 * d, 100 * lim[0], ' EXCEEDED' if d > lim[0] else '')
        elif name == 'subscan_map':
            oa = [float(r['offset_eV']) for r in live['d3']]
            ob = [float(r['offset_eV']) for r in fr['d3']]
            d = max(abs(x - y) for x, y in zip(oa, ob))
            return '  (max %.3f eV; PA-Q %.2f eV%s)' % (d, lim[0], ' EXCEEDED' if d > lim[0] else '')
        else:
            a, b = float(live.get('value')), float(fr.get('value'))
        d = b - a
        return '  (sd - live %+.3f; PA-Q %.2f%s)' % (d, lim[0], ' EXCEEDED' if abs(d) > lim[0] else '')
    except Exception:
        return ''
