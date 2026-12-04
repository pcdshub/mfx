"""
AMI constants file (02 8.8; D59, D63, D67, D68).

``render(record, settings, ref_fragment) -> str`` is pure (no I/O): the
text of an AMI-II PythonEditor node, class ``EventProcessor`` whose
``on_event`` returns ``{'c': constants, 'shift_of': {key: shift_id}}``.

``write(record, settings, folder, trigger) -> Path`` writes
``results/shift_<id>/ami/ami_constants_<id>.py`` atomically, a timestamped
snapshot, the CSV side files, the JSON twin ``ami_constants_<id>.json``
(lead override 4) and, when a mirror path is given, an atomic copy of that
JSON there (``ami_constants_current.json``), then prints
``AMI constants <path> (<trigger>): paste into core, subscan, cal, prod, trouble``.

``AmiConstWriter`` adds the 02 N18 deferral: a write requested while a scan
runs happens when the scan ends. ``RefJumpWatch`` is the D67 fragment poll
(daemon thread, 30 s, never raises into the session).

Rules (02 8.8): a constant not accepted this shift is ``float('nan')`` or
an empty float array (str keys ``''``) and its ``shift_of`` entry is ``''``
(AMI shows "missing", never "stale", D68); never a value of another shift
(D5). ``shift_id`` and the settings keys have no ``shift_of`` entry.

Stdlib + numpy only. Python 3.9 compatible.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import calib as _calib

try:                                            # version string, if P1-core-A's __init__ exists
    from . import SEEDED_XAS_VERSION as _VERSION    # type: ignore
except Exception:                               # pragma: no cover
    _VERSION = 'dev'

GRAPHS = ('core', 'subscan', 'cal', 'prod', 'trouble')
REF_JUMP_POLL_S = 30.0                          # 02 8.8 (ASSUMED)
JUMP_MIN_SIGMA = 10.0                           # D53 reference rule (same as acceptance.ACC_EDGE_JUMP_MIN_SIGMA)

MON_CODES = {'HXX': 1, 'DG1': 2, 'DG2': 3}      # AMI 3.3 `mon` code
MON_BLD = {'HXX': 'HxxDg1BmMon', 'DG1': 'MfxDg1BmMon', 'DG2': 'MfxDg2BmMon'}   # profile bld_names (3.4)
BEAM_CODES = {'sase': 0, 'seeded': 1}
SEED_CODES = {'coupled': 0, 'independent': 1}
EST_CODES = {'logparabola': 0, 'argmax': 1}
GD_MIN_MJ = 0.02                                # profile gd_min_mJ (3.4)

NAN = float('nan')

# Key table of 02 8.8, in order: (key, type, source). type: 'str', 'int',
# 'float', 'array'. source: 'session', 'settings', or a constant / block
# name (calibration record) -> that key gets a shift_of entry.
KEYS = (
    ('shift_id', 'str', 'session'),
    ('accepted_shift_id', 'str', 'acceptance'),
    ('accepted_sase_shift_id', 'str', 'acceptance_sase'),
    ('beam_mode', 'str', 'settings'),
    ('beam_mode_code', 'int', 'settings'),
    ('seed_ctrl', 'str', 'settings'),
    ('seed_ctrl_code', 'int', 'settings'),
    ('i0_mon', 'str', 'settings'),
    ('i0_mon_code', 'int', 'settings'),
    ('tput_mon', 'str', 'settings'),
    ('tput_mon_code', 'int', 'settings'),
    ('sample', 'str', 'settings'),
    ('sample_is_jet', 'int', 'settings'),
    ('subscan_mode', 'int', 'settings'),
    ('map_mode', 'int', 'settings'),
    ('estimator', 'str', 'settings'),
    ('estimator_code', 'int', 'settings'),
    ('dccm_offset_eV', 'float', 'dccm_offset'),
    ('dccm_offset_sigma_eV', 'float', 'dccm_offset'),
    ('k_req_eV', 'array', 'k_offset'),
    ('k_offset_dccm_eV', 'array', 'k_offset'),
    ('k_offset_real_eV', 'array', 'k_offset'),
    ('s1_ref_xy_mm', 'array', 'trajectory_s1'),
    ('ref_lenses_in_dg2_xy_mm', 'array', 'lenses'),
    ('ref_lenses_in_ip_px', 'array', 'focus'),
    ('s6_hxx_xy_mm', 'array', 'xrt_map'),
    ('s6_dg2_xy_mm', 'array', 'seer_map'),
    ('s6_xrt_arm_rbv', 'array', 'xrt_map'),
    ('s6_seer_zy_mm', 'array', 'seer_positions'),
    ('s6_kapton_in', 'int', 'seer_positions'),
    ('xrt_c0_dccm_eV', 'float', 'xrt_map'),
    ('xrt_c1_eV_per_px', 'float', 'xrt_map'),
    ('xrt_target_col_px', 'float', 'xrt_position'),
    ('seer_coef', 'array', 'seer_map'),
    ('seer_p0_px', 'float', 'seer_map'),
    ('s3_t_meas', 'float', 'lenses'),
    ('s3_t_model', 'float', 'lenses'),
    ('d1_e_real_eV', 'array', 'd1_sase'),
    ('d1_t_sase', 'array', 'd1_sase'),
    ('d1_t_seeded', 'array', 'd1_seeded'),
    ('d1_att_at2l0', 'array', 'd1_sase'),
    ('d3_fixed_fwhm_eV', 'float', 'subscan_map'),
    ('map_id', 'str', 'repeatability'),
    ('jf_module_subset', 'array', 'jungfrau'),
    ('jf_roi_set_id', 'str', 'jungfrau'),
    ('jf_dark_run', 'int', 'events'),
    ('gd_min_mJ', 'float', 'thresholds'),
    ('chain_thresholds', 'array', 'thresholds'),
    ('acceptance_ref_jump', 'float', 'fragment'),
)
ORDER = tuple(k for k, _, _ in KEYS)
TYPES = dict((k, t) for k, t, _ in KEYS)
SETTINGS_KEYS = tuple(k for k, _, s in KEYS if s in ('session', 'settings'))
RECORD_KEYS = tuple(k for k, _, s in KEYS if s not in ('session', 'settings'))


# ---------------------------------------------------------------------------
# value extraction
# ---------------------------------------------------------------------------

def _data(record) -> dict:
    return record.data if hasattr(record, 'data') else (record or {})


def _f(x) -> float:
    try:
        v = float(x)
        return v
    except (TypeError, ValueError):
        return NAN


def _arr(xs) -> list:
    """List of floats (NaN for bad items); nested lists kept as nested."""
    out = []
    for x in xs or []:
        if isinstance(x, (list, tuple)):
            out.append(_arr(x))
        else:
            out.append(_f(x))
    return out


def _xy(v) -> list:
    """(x, y) from [x, y] / {'x':, 'y':} / None -> [nan, nan]."""
    if isinstance(v, dict):
        return [_f(v.get('x')), _f(v.get('y'))]
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        return [_f(v[0]), _f(v[1])]
    return [NAN, NAN]


class _Src:
    """Current accepted (not stale) entries of this shift, from a record
    dict (ledger) or a CalibrationRecord."""

    def __init__(self, record):
        self.d = _data(record)
        self.sid = self.d.get('shift_id', '')

    def entry(self, name) -> Optional[dict]:
        lst = (self.d.get('ledger') or {}).get(name) or []
        if name in _calib.ACCEPTANCE_NAMES:          # the start-of-shift scan is the one of record
            lst = [e for e in lst if (e.get('when') or 'start') == 'start']
        for e in reversed(lst):
            st = e.get('status')
            if st == 'accepted':
                if e.get('shift_id') != self.sid:
                    return None              # never another shift's value (D5)
                return e
            if st == 'stale':
                return None
        return None


def compute(record, settings, ref_fragment: Optional[dict] = None,
            bld_names: Optional[dict] = None) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """(c, shift_of) as plain Python (floats, ints, strs, nested lists for
    arrays). Pure."""
    src = _Src(record)
    sid = src.sid
    bld = dict(MON_BLD)
    if bld_names:
        bld.update(bld_names)
    S = lambda n, dflt=None: _calib._s(settings, n, dflt)      # noqa: E731
    c, so = {}, {}

    def put(key, val, ent_sid=None):
        c[key] = val
        if key not in SETTINGS_KEYS:
            so[key] = ent_sid or ''

    put_sid = lambda e: sid if e is not None else ''              # noqa: E731

    c['shift_id'] = sid
    acc = src.entry('acceptance')
    put('accepted_shift_id', put_sid(acc), put_sid(acc))
    accs = src.entry('acceptance_sase')
    put('accepted_sase_shift_id', put_sid(accs), put_sid(accs))

    bm = S('beam_mode', 'sase')
    c['beam_mode'] = bm
    c['beam_mode_code'] = BEAM_CODES.get(bm, -1)
    sc = S('seed_ctrl', 'coupled')
    c['seed_ctrl'] = sc
    c['seed_ctrl_code'] = SEED_CODES.get(sc, -1)
    i0 = S('i0_mon', 'DG2')
    c['i0_mon'] = bld.get(i0, str(i0))
    c['i0_mon_code'] = MON_CODES.get(i0, -1)
    tp = S('tput_mon', 'HXX')
    c['tput_mon'] = bld.get(tp, str(tp))
    c['tput_mon_code'] = MON_CODES.get(tp, -1)
    smp = S('sample', 'none')
    c['sample'] = smp
    c['sample_is_jet'] = int(_calib.sample_is_jet(smp))
    c['subscan_mode'] = int(S('subscan_mode', 4))
    c['map_mode'] = int(bool(S('map_mode', False)))
    est = S('estimator', 'logparabola')
    c['estimator'] = est
    c['estimator_code'] = EST_CODES.get(est, -1)

    e = src.entry('dccm_offset')
    put('dccm_offset_eV', _f(e.get('offset_eV', e.get('value'))) if e else NAN, put_sid(e))
    put('dccm_offset_sigma_eV', _f(e.get('sigma')) if e else NAN, put_sid(e))

    e = src.entry('k_offset')
    ws = (e or {}).get('windows') or []
    put('k_req_eV', [_f(w.get('k_req_eV')) for w in ws], put_sid(e))
    put('k_offset_dccm_eV', [_f(w.get('k_offset_dccm_eV')) for w in ws], put_sid(e))
    put('k_offset_real_eV', [_f(w.get('k_offset_real_eV')) for w in ws], put_sid(e))

    e = src.entry('trajectory_s1')
    w8 = (e or {}).get('wave8_xy_mm') or {}
    put('s1_ref_xy_mm', [_xy(w8.get(m)) for m in ('HXX', 'DG1', 'DG2')] if e else [], put_sid(e))

    e = src.entry('lenses')
    r = (e or {}).get('ref_lenses_in') or {}
    v = (r.get('wave8_xy_mm') or {}).get('DG2')
    put('ref_lenses_in_dg2_xy_mm', _xy(v) if (e and v is not None) else [], put_sid(e) if v is not None else '')
    ef = src.entry('focus')
    rf = (ef or {}).get('ref_lenses_in') or {}
    v = rf.get('ip_yag_px')
    put('ref_lenses_in_ip_px', _xy(v) if (ef and v is not None) else [], put_sid(ef) if v is not None else '')

    ex = src.entry('xrt_map')
    v = (ex or {}).get('hxx_ref_xy_mm')
    put('s6_hxx_xy_mm', _xy(v) if v is not None else [], put_sid(ex) if v is not None else '')
    es = src.entry('seer_map')
    v = (es or {}).get('dg2_ref_xy_mm')
    put('s6_dg2_xy_mm', _xy(v) if v is not None else [], put_sid(es) if v is not None else '')
    arm = (ex or {}).get('arm_rbv')
    if isinstance(arm, dict):
        put('s6_xrt_arm_rbv', [_f(arm.get(k)) for k in ('th', 'tth', 'dist', 'camy')], put_sid(ex))
    elif isinstance(arm, (list, tuple)):
        put('s6_xrt_arm_rbv', _arr(arm), put_sid(ex))
    else:
        put('s6_xrt_arm_rbv', [], '')
    ep = src.entry('seer_positions')
    pr = (ep or {}).get('parker_rbv')
    if isinstance(pr, dict):
        put('s6_seer_zy_mm', [_f(pr.get('z')), _f(pr.get('y'))], put_sid(ep))
    elif isinstance(pr, (list, tuple)):
        put('s6_seer_zy_mm', _arr(pr)[:2], put_sid(ep))
    else:
        put('s6_seer_zy_mm', [], '')
    kf = (ep or {}).get('kapton_flag')
    if ep is not None and kf is not None:
        kin = 1 if (kf is True or str(kf).lower() in ('in', '1', 'true', 'yes')) else 0
        put('s6_kapton_in', kin, put_sid(ep))
    else:
        put('s6_kapton_in', NAN, '')

    put('xrt_c0_dccm_eV', _f(ex.get('c0_dccm_eV')) if ex else NAN, put_sid(ex))
    put('xrt_c1_eV_per_px', _f(ex.get('c1_eV_per_px')) if ex else NAN, put_sid(ex))
    epos = src.entry('xrt_position')
    if epos is not None and epos.get('target_col_px') is not None:
        put('xrt_target_col_px', _f(epos.get('target_col_px')), sid)
    elif ex is not None and ex.get('target_col_px') is not None:
        put('xrt_target_col_px', _f(ex.get('target_col_px')), sid)
    else:
        put('xrt_target_col_px', NAN, '')

    coef = (es or {}).get('coef')
    put('seer_coef', _arr(coef) if (es and coef) else [], put_sid(es) if coef else '')
    if es is not None and coef:
        put('seer_p0_px', _f(es.get('p0_px', 0.0)), sid)
    else:
        put('seer_p0_px', NAN, '')

    el = src.entry('lenses')
    put('s3_t_meas', _f(el.get('t_meas')) if el else NAN, put_sid(el))
    put('s3_t_model', _f(el.get('t_model')) if el else NAN, put_sid(el))

    e1 = src.entry('d1_sase')
    e2 = src.entry('d1_seeded')
    rows1 = (e1 or {}).get('d1') or []
    rows2 = (e2 or {}).get('d1') or []
    energies = [_f(r.get('e_real_eV')) for r in (rows1 or rows2)]
    put('d1_e_real_eV', energies, put_sid(e1 or e2))
    put('d1_t_sase', [_f(r.get('t_sase')) for r in rows1], put_sid(e1))
    by_e = dict((round(_f(r.get('e_real_eV')), 3), r) for r in rows2)
    if e2 is not None:
        t2 = [_f((by_e.get(round(E, 3)) or {}).get('t_seeded')) for E in energies] if rows1 else \
             [_f(r.get('t_seeded')) for r in rows2]
    else:
        t2 = []
    put('d1_t_seeded', t2, put_sid(e2))
    put('d1_att_at2l0', [_f(r.get('att_at2l0')) for r in rows1], put_sid(e1))

    em = src.entry('subscan_map')
    put('d3_fixed_fwhm_eV', _f((em or {}).get('fixed_fwhm_eV')) if em and em.get('fixed_fwhm_eV') is not None
        else NAN, put_sid(em) if em and em.get('fixed_fwhm_eV') is not None else '')
    er = src.entry('repeatability')
    mid = ''
    if er is not None:
        mid = er.get('map_id') or (er.get('map') or {}).get('map_id') or ''
    if not mid and em is not None:
        mid = em.get('map_id') or ''
    put('map_id', str(mid), sid if mid else '')

    jf = _data(record).get('jungfrau') or {}
    ms = jf.get('module_subset')
    ms_ok = ms is not None and jf.get('module_shift_id', sid) == sid
    put('jf_module_subset', _arr(ms) if ms_ok else [], sid if ms_ok else '')
    rid = jf.get('roi_set_id')
    rid_ok = rid not in (None, '') and jf.get('roi_shift_id', sid) == sid
    put('jf_roi_set_id', str(rid) if rid_ok else '', sid if rid_ok else '')
    darks = [ev.get('detail', {}).get('run') for ev in (_data(record).get('events') or [])
             if ev.get('type') == 'dark' and _calib._is_jungfrau(ev.get('detail', {}).get('detector'))]
    put('jf_dark_run', int(darks[-1]) if darks else NAN, sid if darks else '')

    th = _data(record).get('thresholds') or {}
    gd = th.get('gd_min_mJ')
    if _calib._finite(gd):
        put('gd_min_mJ', float(gd), sid)
    else:
        put('gd_min_mJ', GD_MIN_MJ, sid)          # profile constant, not a calibration (ASSUMED)
    ch = th.get('chain_v1')
    put('chain_thresholds', _arr(ch) if isinstance(ch, (list, tuple)) and ch else [],
        sid if isinstance(ch, (list, tuple)) and ch else '')

    rj = NAN
    rj_sid = ''
    if ref_fragment is not None and ref_fragment.get('shift_id') == sid:
        rj = _f(ref_fragment.get('edge_jump'))
        rj_sid = sid if math.isfinite(rj) else ''
    put('acceptance_ref_jump', rj, rj_sid)

    c = dict((k, c[k]) for k in ORDER)
    so = dict((k, so[k]) for k in ORDER if k in so)
    return c, so


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------

def _py(v, typ) -> str:
    """Python source for one value."""
    if typ == 'array':
        return 'np.array(%s, dtype=float)' % _py_list(v)
    if typ == 'str':
        return repr(str(v))
    if isinstance(v, float) and not math.isfinite(v):
        return "float('nan')"
    if typ == 'int':
        return repr(int(v))
    return repr(float(v))


def _py_list(v) -> str:
    if isinstance(v, (list, tuple)):
        return '[' + ', '.join(_py_list(x) for x in v) + ']'
    f = float(v)
    return "float('nan')" if not math.isfinite(f) else repr(f)


def render(record, settings, ref_fragment: Optional[dict] = None, trigger: str = '',
           t_utc: Optional[str] = None, bld_names: Optional[dict] = None) -> str:
    """Node source text (02 8.8). Pure: no I/O, no clock unless ``t_utc``
    is None (then the current UTC time is printed in the header)."""
    c, so = compute(record, settings, ref_fragment, bld_names)
    sid = c['shift_id']
    upd = _data(record).get('updated_utc', '?')
    t_utc = t_utc or _calib.utc_iso()
    w = max(len(k) for k in ORDER) + 3
    lines = [
        "# ami_constants_%s.py  AMI-II 'constants' node, generated by seeded_xas %s" % (sid, _VERSION),
        '# written %s after %s; record calib_%s_latest.json updated %s' % (t_utc, trigger or '-', sid, upd),
        '# paste into: %s; between runs only, never during a scan (03 0.10). Do not edit by hand.'
        % ', '.join(GRAPHS),
        "# shift_of[key] == '' : constant missing (not accepted this shift), never 'stale' (D68).",
        'import numpy as np',
        '',
        '',
        'class EventProcessor():',
        '',
        '    def __init__(self):',
        '        self.c = {',
    ]
    for k in ORDER:
        lines.append('            %-*s %s,' % (w, repr(k) + ':', _py(c[k], TYPES[k])))
    lines.append('        }')
    lines.append('        self.order = (')
    for i in range(0, len(ORDER), 4):
        lines.append('            ' + ' '.join(repr(k) + ',' for k in ORDER[i:i + 4]))
    lines.append('        )')
    lines.append('        self.shift_of = {')
    for k, v in so.items():
        lines.append('            %-*s %r,' % (w, repr(k) + ':', v))
    lines.append('        }')
    lines += [
        '',
        '    def begin_run(self):',
        '        pass',
        '',
        '    def end_run(self):',
        '        pass',
        '',
        '    def begin_step(self, step):',
        '        pass',
        '',
        '    def end_step(self, step):',
        '        pass',
        '',
        '    def on_event(self, *args, **kwargs):',
        "        return {'c': self.c, 'shift_of': self.shift_of}",
        '',
    ]
    return '\n'.join(lines)


def to_json_obj(record, settings, ref_fragment: Optional[dict] = None, trigger: str = '',
                t_utc: Optional[str] = None, bld_names: Optional[dict] = None) -> dict:
    """The JSON twin (lead override 4): same keys, values and shift_of.
    Arrays are lists, NaN is the JSON token ``NaN`` (Python json reads it);
    ``types`` tells the loader which keys become float arrays."""
    c, so = compute(record, settings, ref_fragment, bld_names)
    return {
        'schema': 'ami-constants-1.0',
        'shift_id': c['shift_id'],
        'written_utc': t_utc or _calib.utc_iso(),
        'trigger': trigger,
        'record_updated_utc': _data(record).get('updated_utc'),
        'seeded_xas_version': _VERSION,
        'order': list(ORDER),
        'types': dict(TYPES),
        'c': c,
        'shift_of': so,
    }


def show_keys(record, settings, ref_fragment: Optional[dict] = None) -> str:
    """x.cal_show(ami=True): keys and values in node order, each with its
    shift_of, for typing Constant nodes by hand (03 0.10 fallback)."""
    if ref_fragment is None and hasattr(record, 'fragments_dir'):
        try:
            ref_fragment = find_ref_fragment(record.fragment_dirs() if hasattr(record, 'fragment_dirs')
                                             else record.fragments_dir, record.shift_id)
        except Exception:
            ref_fragment = None
    c, so = compute(record, settings, ref_fragment)
    out = ['AMI constants (node order) for shift %s' % c['shift_id']]
    for k in ORDER:
        tag = ''
        if k in so:
            tag = '  [shift_of %s]' % (so[k] if so[k] else "'' missing")
        v = c[k]
        if TYPES[k] == 'array':
            v = 'np.array(%s, dtype=float)' % _py_list(v)
        out.append('  %-26s %s%s' % (k, v, tag))
    return '\n'.join(out)


# ---------------------------------------------------------------------------
# reference fragment (D53, D67)
# ---------------------------------------------------------------------------

def find_ref_fragment(fragments_dir, shift_id: str) -> Optional[dict]:
    """The reference acceptance scan's ARP fragment of this shift: among
    ``acceptance`` and ``acceptance_sase`` fragments, oldest run first, the
    first whose edge_jump >= 10 x edge_jump_sigma (8.6). A fragment that
    names itself (``edge_jump_ref_scan_id == scan_id``) with a finite jump
    also qualifies when it carries no sigma. Later scans never replace it."""
    cands = []
    for nm in ('acceptance', 'acceptance_sase'):
        cands += _calib.list_fragments(fragments_dir, shift_id, name=nm)
    cands.sort(key=lambda f: (f.get('_run', 0), f.get('_mtime', 0.0)))
    seen = set()
    for fr in cands:
        sc = fr.get('scan_id') or ('run%s' % fr.get('_run'))
        if sc in seen:
            continue
        j, s = _f(fr.get('edge_jump')), _f(fr.get('edge_jump_sigma', fr.get('sigma_jump')))
        if not math.isfinite(j):
            continue
        seen.add(sc)
        if math.isfinite(s) and s > 0:
            if j >= JUMP_MIN_SIGMA * s:
                return fr
        elif fr.get('edge_jump_ref_scan_id') and fr.get('edge_jump_ref_scan_id') == fr.get('scan_id'):
            return fr
    return None


# ---------------------------------------------------------------------------
# files
# ---------------------------------------------------------------------------

def _dirs(folder, shift_id) -> Tuple[Path, Path]:
    """(ami_dir, shift_dir) from either ``results/shift_<id>`` or its
    ``ami`` subfolder."""
    f = Path(folder)
    if f.name == 'ami':
        return f, f.parent
    return f / 'ami', f


def _csv_side_files(record, ami_dir: Path, shift_dir: Path, sid: str) -> List[Path]:
    out = []
    src = _Src(record)
    em = src.entry('subscan_map')
    if em is not None and em.get('d3'):
        rows = ['e_real_eV,offset_eV,amp,fwhm_eV,ok']
        for d in sorted(em['d3'], key=lambda r: _f(r.get('e_real_eV'))):
            vals = [_f(d.get('e_real_eV')), _f(d.get('offset_eV')), _f(d.get('amp')), _f(d.get('fwhm_eV'))]
            rows.append(','.join('' if not math.isfinite(v) else repr(v) for v in vals)
                        + ',%d' % int(bool(d.get('ok', True))))
        p = ami_dir / ('d3_map_%s.csv' % sid)
        _calib.atomic_write_text(p, '\n'.join(rows) + '\n')
        out.append(p)
    frs = _calib.list_fragments(shift_dir / 'calib' / 'fragments', sid, name='seer_transmission_ref')
    if frs:
        fr = frs[-1]
        tr = fr.get('transmission_ref', fr.get('value'))
        pairs = []
        if isinstance(tr, dict) and 'e_real_eV' in tr:
            pairs = list(zip(tr.get('e_real_eV') or [], tr.get('t_ref') or []))
        elif isinstance(tr, list):
            pairs = [(r.get('e_real_eV'), r.get('t_ref')) for r in tr if isinstance(r, dict)]
        if pairs:
            rows = ['e_real_eV,t_ref'] + ['%r,%r' % (_f(a), _f(b)) for a, b in pairs]
            p = ami_dir / ('seer_tx_ref_%s.csv' % sid)
            _calib.atomic_write_text(p, '\n'.join(rows) + '\n')
            out.append(p)
    return out


def write(record, settings, folder, trigger: str, ref_fragment: Optional[dict] = 'auto',
          mirror: Optional[str] = None, printer: Callable = print, post: Optional[Callable] = None,
          bld_names: Optional[dict] = None, t: Optional[float] = None) -> Path:
    """Write the AMI constants file and its companions now (02 8.8).

    ``folder``: ``results/shift_<id>`` or its ``ami`` subfolder.
    ``ref_fragment='auto'`` looks the reference fragment up in
    ``<shift_dir>/calib/fragments``. ``mirror``: path of the fixed-name JSON
    mirror (profile ``ami_constants_mirror``; also read from
    ``settings.ami_constants_mirror`` when not given); None = no mirror.
    Returns the path of the ``.py`` file."""
    sid = _data(record).get('shift_id', '')
    ami_dir, shift_dir = _dirs(folder, sid)
    if ref_fragment == 'auto':
        dirs = record.fragment_dirs() if hasattr(record, 'fragment_dirs') else shift_dir / 'calib' / 'fragments'
        ref_fragment = find_ref_fragment(dirs, sid)
    t = time.time() if t is None else t
    t_iso = _calib.utc_iso(t)
    text = render(record, settings, ref_fragment, trigger=trigger, t_utc=t_iso, bld_names=bld_names)
    py = ami_dir / ('ami_constants_%s.py' % sid)
    _calib.atomic_write_text(py, text)
    snap = _calib.unique_path(ami_dir / ('ami_constants_%s_%s.py' % (sid, _calib.utc_stamp(t))))
    _calib.atomic_write_text(snap, text)
    obj = to_json_obj(record, settings, ref_fragment, trigger=trigger, t_utc=t_iso, bld_names=bld_names)
    js_text = json.dumps(obj, indent=1) + '\n'
    _calib.atomic_write_text(ami_dir / ('ami_constants_%s.json' % sid), js_text)
    _csv_side_files(record, ami_dir, shift_dir, sid)
    if mirror is None:
        mirror = _calib._s(settings, 'ami_constants_mirror', None) if not isinstance(settings, dict) \
            else settings.get('ami_constants_mirror')
    if mirror:
        try:
            _calib.atomic_write_text(os.path.expanduser(str(mirror)), js_text)
        except Exception as e:
            printer('WARNING AMI constants mirror %s not written: %s: %s' % (mirror, type(e).__name__, e))
    line = 'AMI constants %s (%s): paste into %s' % (py, trigger, ', '.join(GRAPHS))
    printer(line)
    if post is not None:
        try:
            post(line, tag='ami')
        except Exception:
            pass
    return py


def last_write_info(folder, shift_id: str, now: Optional[float] = None) -> Optional[dict]:
    """Age and trigger of the last file (x.status(), 02 8.8)."""
    ami_dir, _ = _dirs(folder, shift_id)
    p = ami_dir / ('ami_constants_%s.json' % shift_id)
    if not p.exists():
        return None
    try:
        obj = json.loads(p.read_text())
    except Exception:
        return None
    now = time.time() if now is None else now
    return {'path': str(ami_dir / ('ami_constants_%s.py' % shift_id)), 'trigger': obj.get('trigger'),
            'written_utc': obj.get('written_utc'), 'age_s': now - p.stat().st_mtime}


class AmiConstWriter:
    """Writes the AMI constants file for a live session, with the 02 N18
    deferral: ``request(trigger)`` writes at once, or, while a scan runs
    (``scan_started()`` ... ``scan_ended()``, or ``with writer.scan():``),
    queues the trigger and writes once when the scan ends.

    ``record_fn`` / ``settings_fn``: callables returning the current
    CalibrationRecord and Settings (so a set_shift that replaces the record
    is seen). ``folder_fn`` returns the shift folder. ``scan_running_fn``
    (optional, e.g. ``lambda: engine.running``) is OR-ed with the explicit
    scan_started/scan_ended state; wire ``engine.on_scan_end.append(lambda
    res: writer.scan_ended())`` so queued triggers flush at scan end.
    ``AmiConstWriter.for_profile(profile, ...)`` takes the mirror path and
    BLD names from the hutch profile. Thread-safe; never raises from
    ``request`` (prints ``FAIL ...``)."""

    def __init__(self, record_fn: Callable, settings_fn: Callable, folder_fn: Optional[Callable] = None,
                 mirror: Optional[str] = None, printer: Callable = print, post: Optional[Callable] = None,
                 bld_names: Optional[dict] = None, clock: Optional[Callable[[], float]] = None,
                 scan_running_fn: Optional[Callable[[], bool]] = None):
        self.record_fn = record_fn
        self.settings_fn = settings_fn
        self.folder_fn = folder_fn or (lambda: self.record_fn().shift_dir)
        self.mirror = mirror
        self.print = printer
        self.post = post
        self.bld_names = bld_names
        self.clock = clock or time.time
        self.scan_running_fn = scan_running_fn
        self.lock = threading.RLock()
        self._scan = False
        self.deferred = []             # type: List[str]
        self.last = None               # type: Optional[dict]

    @classmethod
    def for_profile(cls, profile, record_fn: Callable, settings_fn: Callable, **kw) -> 'AmiConstWriter':
        kw.setdefault('mirror', getattr(profile, 'ami_constants_mirror', None))
        kw.setdefault('bld_names', getattr(profile, 'bld_names', None))
        return cls(record_fn, settings_fn, **kw)

    @property
    def scan_running(self) -> bool:
        if self._scan:
            return True
        fn = self.scan_running_fn
        if fn is None:
            return False
        try:
            return bool(fn())
        except Exception:
            return False

    def scan_started(self):
        with self.lock:
            self._scan = True

    def scan_ended(self) -> Optional[Path]:
        with self.lock:
            self._scan = False
            trig = self.deferred
            self.deferred = []
        if trig:
            return self._write('; '.join(_dedup(trig)) + ' (deferred to scan end)')
        return None

    def scan(self):
        w = self

        class _Ctx:
            def __enter__(self_):
                w.scan_started()
                return w

            def __exit__(self_, *exc):
                w.scan_ended()
                return False
        return _Ctx()

    def request(self, trigger: str, post: bool = False) -> Optional[Path]:
        with self.lock:
            if self.scan_running:
                self.deferred.append(trigger)
                self.print('AMI constants write (%s) deferred to the end of the running scan' % trigger)
                return None
        return self._write(trigger, post=post)

    def _write(self, trigger: str, post: bool = False) -> Optional[Path]:
        try:
            with self.lock:
                rec = self.record_fn()
                lock = getattr(rec, 'lock', None)
                if lock is not None:
                    with lock:
                        p = write(rec, self.settings_fn(), self.folder_fn(), trigger, mirror=self.mirror,
                                  printer=self.print, post=self.post if post else None,
                                  bld_names=self.bld_names, t=self.clock())
                else:
                    p = write(rec, self.settings_fn(), self.folder_fn(), trigger, mirror=self.mirror,
                              printer=self.print, post=self.post if post else None,
                              bld_names=self.bld_names, t=self.clock())
                self.last = {'path': str(p), 'trigger': trigger, 't': self.clock()}
                return p
        except Exception as e:
            self.print('FAIL AMI constants file not written (%s): %s: %s' % (trigger, type(e).__name__, e))
            return None


def _dedup(xs):
    out = []
    for x in xs:
        if x not in out:
            out.append(x)
    return out


class RefJumpWatch:
    """D67 fragment poll: a daemon thread that lists ``calib/fragments/``
    every ``period`` s (30 s), and when the shift's reference acceptance
    fragment first appears (or changes scan), calls
    ``writer.request('ref_jump <scan_id>', post=True)``. Reads only this
    shift's ``acceptance``/``acceptance_sase`` fragments; never edits a
    fragment, writes no PV, never raises into the session.

    ``fragments_fn`` / ``shift_fn``: callables (the record may be replaced
    by x.set_shift). ``poll_once()`` is public for tests. ``stop()`` ends
    the thread (``join`` with timeout)."""

    def __init__(self, writer, fragments_fn: Callable, shift_fn: Callable, period: float = REF_JUMP_POLL_S,
                 printer: Callable = print, sleep_event: Optional[threading.Event] = None):
        self.writer = writer
        self.fragments_fn = fragments_fn
        self.shift_fn = shift_fn
        self.period = float(period)
        self.print = printer
        self._stop = sleep_event or threading.Event()
        self._thread = None            # type: Optional[threading.Thread]
        self.ref_scan = {}             # shift_id -> scan_id already written
        self.errors = 0
        self.polls = 0

    @classmethod
    def for_record(cls, writer: AmiConstWriter, **kw) -> 'RefJumpWatch':
        def dirs():
            rec = writer.record_fn()
            return rec.fragment_dirs() if hasattr(rec, 'fragment_dirs') else rec.fragments_dir
        return cls(writer, dirs, lambda: writer.record_fn().shift_id, **kw)

    def poll_once(self) -> Optional[str]:
        """One poll; returns the scan_id it triggered a write for, or None."""
        try:
            self.polls += 1
            sid = self.shift_fn()
            fr = find_ref_fragment(self.fragments_fn(), sid)
            if fr is None:
                return None
            sc = fr.get('scan_id') or ('run%s' % fr.get('_run'))
            if self.ref_scan.get(sid) == sc:
                return None
            self.ref_scan[sid] = sc
            self.writer.request('ref_jump %s' % sc, post=True)
            return sc
        except Exception as e:
            self.errors += 1
            if self.errors <= 3 or self.errors % 100 == 0:
                try:
                    self.print('WARNING RefJumpWatch poll failed (%d): %s: %s' % (self.errors, type(e).__name__, e))
                except Exception:
                    pass
            return None

    def _run(self):
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(self.period)

    def start(self) -> 'RefJumpWatch':
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='RefJumpWatch', daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 5.0):
        self._stop.set()
        t = self._thread
        if t is not None:
            t.join(timeout)

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


def exec_node(text: str) -> dict:
    """Exec node text and return ``EventProcessor().on_event(None)``
    (tests, T3.5 offline parity)."""
    ns = {}
    exec(compile(text, '<ami_constants>', 'exec'), ns)
    ep = ns['EventProcessor']()
    ep.begin_run()
    return ep.on_event(None)
