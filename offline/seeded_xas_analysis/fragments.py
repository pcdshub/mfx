"""P4: calibration fragments (02 8.2 entry schema, source='sd'), per-run sd results, summaries.

Fragments: <out_root>/shift_<id>/calib/fragments/run<NNNN>_<name>.json, validated with P1's
calib.validate_entry before writing (atomic temp + rename), chmod o+r.
sd results: <out_root>/shift_<id>/sd/run<NNNN>_<kind>.json (every value of the run).
Hutch python is the only writer of the calibration JSON; nothing here touches it.
"""
from __future__ import annotations

import json
import math
import os
import stat
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from . import io as IO

FRAGMENT_NAMES = ('rowland', 'k_offset', 'dccm_offset', 'd1_sase', 'trajectory_s1', 'trajectory_s2',
                  'trajectory_s1_seeded', 'lenses', 'focus', 'seer_positions', 'xrt_position', 'xrt_map',
                  'seer_map', 'lags', 'd1_seeded', 'subscan_map', 'repeatability', 'acceptance_sase',
                  'acceptance', 'vernier_follow_offset', 'lens_ab',
                  # record-only blocks (P1 calib.RECORD_ONLY_FRAGMENTS)
                  'repointing', 'seer_alignment', 'seer_transmission_ref', 'clock', 'harmonic')


class FragmentError(ValueError):
    pass


def jsonable(o):
    """numpy / NaN safe conversion (NaN and inf -> None)."""
    if isinstance(o, dict):
        return {str(k): jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(v) for v in o]
    if isinstance(o, np.ndarray):
        return [jsonable(v) for v in o.tolist()]
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        f = float(o)
        return f if math.isfinite(f) else None
    if isinstance(o, Path):
        return str(o)
    return o


def utc_iso(t: Optional[float] = None) -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() if t is None else t))


def shift_dir(out_root, shift_id) -> Path:
    return Path(out_root) / ('shift_%s' % shift_id if shift_id else 'sd_noshift')


def make_entry(name: str, value, unit: str, shift_id: str, run_number: int, sigma=None, sigma_reason: str = '',
               method: Optional[dict] = None, n: Optional[int] = None, conditions: Optional[dict] = None,
               inputs_sha256: str = '', **payload) -> Dict[str, Any]:
    """An 02 8.2 entry with source='sd', status 'pending'. Payload fields go to the top level."""
    e = dict(name=name, value=value, sigma=sigma, sigma_reason=sigma_reason or None, n=n, unit=unit,
             source='sd', status='pending', method=dict(method or {}), runs=[{'run': int(run_number)}],
             t_utc=utc_iso(), shift_id=shift_id, conditions=dict(conditions or {}),
             accepted_by=None, accepted_utc=None, forced=False, force_reason=None, plot=None,
             inputs_sha256=inputs_sha256 or None, supersedes=None)
    e.update(payload)
    e = jsonable(e)
    if e.get('sigma') is None and not e.get('sigma_reason'):
        e['sigma_reason'] = 'not computed'
    return e


def _validate(entry: dict, shift_id: str) -> List[str]:
    try:
        _, calib = IO.p1()
        return list(calib.validate_entry(entry, shift_id))
    except ImportError as ex:                      # pragma: no cover
        return ['P1 calib not importable: %s' % ex]


def _atomic_write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text)
        os.chmod(tmp, os.stat(tmp).st_mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    for d in (path.parent, path.parent.parent):
        try:
            os.chmod(d, os.stat(d).st_mode | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
        except OSError:
            pass


def fragment_path(out_root, shift_id, run, name) -> Path:
    return shift_dir(out_root, shift_id) / 'calib' / 'fragments' / ('run%04d_%s.json' % (int(run), name))


def write_fragment(out_root, entry: dict, run: int) -> Path:
    """Validate (P1 calib.validate_entry) and write atomically; FragmentError on refusal."""
    name = entry.get('name')
    if name not in FRAGMENT_NAMES:
        raise FragmentError('fragment name %r is not an 02 8.4 constant or record-only block' % name)
    sid = entry.get('shift_id')
    probs = _validate(entry, sid)
    if probs:
        raise FragmentError('; '.join(probs))
    p = fragment_path(out_root, sid, run, name)
    _atomic_write(p, json.dumps(entry, indent=1, sort_keys=False, allow_nan=False))
    return p


def write_sd(out_root, shift_id, run, kind, result: dict) -> Path:
    p = shift_dir(out_root, shift_id) / 'sd' / ('run%04d_%s.json' % (int(run), kind or 'unknown'))
    _atomic_write(p, json.dumps(jsonable(result), indent=1, allow_nan=False))
    return p


def write_text(out_root, shift_id, run, kind, text: str) -> Path:
    p = shift_dir(out_root, shift_id) / 'sd' / ('run%04d_%s_summary.txt' % (int(run), kind or 'unknown'))
    _atomic_write(p, text if text.endswith('\n') else text + '\n')
    return p


def list_sd(out_root, shift_id, kind) -> List[dict]:
    """This shift's sd results of one kind, ordered by run."""
    d = shift_dir(out_root, shift_id) / 'sd'
    out = []
    for p in sorted(d.glob('run*_%s.json' % kind)):
        try:
            r = json.loads(p.read_text())
            r['_file'] = str(p)
            out.append(r)
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda r: r.get('run') or 0)
