"""
Readers: points record (points-1.0) and sidecar, legacy 11-16 points CSV, calibration JSON
(calib-1.0, validated with P1's ``mfx.seeded_xas.calib.validate``), subscan log, smalldata h5.

Nothing here writes outside the caller's output folder. P1 code (``mfx.seeded_xas``) is imported,
not copied: ``KIND_BY_METHOD``, ``POINTS_COLUMNS``, ``ROW_KINDS``, ``calib.validate``. The mfx
checkout is found through ``$SEEDED_XAS_MFX_PATH`` or ``MFX_PATH_CANDIDATES``.
"""
from __future__ import annotations

import csv
import glob
import json
import os
import sys
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

EXPERIMENT = 'mfx102094727'                       # OPEN 1, D73: one config value
RESULTS_ROOT_FMT = '/sdf/data/lcls/ds/mfx/{exp}/results'
SMD_PATH_FMT = '/sdf/data/lcls/ds/mfx/{exp}/hdf5/smalldata/{exp}_Run{run:04d}.h5'
POINTS_SCHEMAS = ('points-1.0',)
PSANA_EPOCH_OFFSET_S = 631152000                  # 1990-01-01 -> 1970-01-01 (PA0)

MFX_PATH_CANDIDATES = (
    '/sdf/data/lcls/ds/mfx/{exp}/results/seeded_xas_analysis/mfx',
    '/sdf/home/l/lbgee/seeded_2026/build/mfx',
)


class SchemaError(ValueError):
    """A points record or calibration file the loader refuses (unknown schema, overlaps)."""


# --------------------------------------------------------------------------- P1 imports

_P1 = {}


def p1(exp: str = EXPERIMENT):
    """Return (scan_module, calib_module) of P1's mfx.seeded_xas (imported once)."""
    if _P1:
        return _P1['scan'], _P1['calib']
    paths = [os.environ.get('SEEDED_XAS_MFX_PATH', '')] + [p.format(exp=exp) for p in
                                                            MFX_PATH_CANDIDATES]
    err = None
    for p in [None] + [p for p in paths if p]:
        try:
            if p is not None:
                if not Path(p, 'mfx', 'seeded_xas', 'scan.py').exists():
                    continue
                if p in sys.path:
                    sys.path.remove(p)
                sys.path.insert(0, p)
                # an 'mfx' package without seeded_xas (e.g. a worktree in cwd) may be cached
                for m in [m for m in sys.modules if m == 'mfx' or m.startswith('mfx.')]:
                    del sys.modules[m]
            from mfx.seeded_xas import scan, calib    # noqa: F401
            _P1['scan'], _P1['calib'] = scan, calib
            _P1['path'] = str(Path(scan.__file__).parents[2])
            return scan, calib
        except Exception as e:                        # pragma: no cover
            err = e
            continue
    raise ImportError(f"mfx.seeded_xas not importable (set SEEDED_XAS_MFX_PATH): {err}")


def kind_by_method() -> Dict[str, str]:
    return dict(p1()[0].KIND_BY_METHOD)


# --------------------------------------------------------------------------- finding files

def results_root(exp: str = EXPERIMENT) -> Path:
    return Path(RESULTS_ROOT_FMT.format(exp=exp))


def find_points(run: int, root=None, exp: str = EXPERIMENT) -> Tuple[Optional[Path], Optional[Path], List[str]]:
    """Newest ``run<NNNN>_points.csv`` under ``root`` at any depth, with its sidecar.
    Returns (csv, json, warnings); (None, None, [...]) when none exists."""
    root = Path(root) if root else results_root(exp)
    name = f"run{int(run):04d}_points.csv"
    hits = [Path(p) for p in glob.glob(str(root / '**' / name), recursive=True)]
    warn = []
    if not hits:
        return None, None, [f"no {name} under {root}"]
    hits.sort(key=lambda p: p.stat().st_mtime)
    if len(hits) > 1:
        warn.append(f"{len(hits)} files named {name}; using newest {hits[-1]}")
    c = hits[-1]
    j = c.with_name(c.name.replace('_points.csv', '_points.json'))
    if not j.exists():
        warn.append(f"sidecar {j.name} missing")
        j = None
    return c, j, warn


def find_calib(shift_id: str, root=None, exp: str = EXPERIMENT) -> Optional[Path]:
    """Final ``calib_<id>.json`` if present, else ``calib_<id>_latest.json`` (02 8.1)."""
    root = Path(root) if root else results_root(exp)
    for sub in (root / f'shift_{shift_id}' / 'calib',):
        for n in (f'calib_{shift_id}.json', f'calib_{shift_id}_latest.json'):
            if (sub / n).exists():
                return sub / n
    hits = sorted(glob.glob(str(root / '**' / f'calib_{shift_id}_latest.json'), recursive=True))
    return Path(hits[-1]) if hits else None


def find_subscan_log(points_csv: Optional[Path], run: int) -> Optional[Path]:
    if points_csv is None:
        return None
    shift_dir = Path(points_csv).parent.parent
    for p in (shift_dir / 'subscan' / f'run{int(run):04d}_subscans.jsonl',
              Path(points_csv).with_name(f'run{int(run):04d}_subscans.jsonl')):
        if p.exists():
            return p
    return None


# --------------------------------------------------------------------------- points record

def _num(v: str):
    if v is None or v == '':
        return np.nan
    try:
        return float(v)
    except ValueError:
        return np.nan


def read_points_csv(path) -> List[Dict[str, Any]]:
    """Rows of a points-1.0 CSV as dicts. Numeric columns float (NaN for empty), text kept.
    Refuses an unknown schema_version."""
    scan, _ = p1()
    text_cols = {'schema_version', 'run', 'scan_id', 'shift_id', 'kind', 'subscan_flag',
                 'xrt_foil', 'beam_mode', 'seed_ctrl', 'estimator', 'tput_mon', 'i0_mon',
                 'sample', 'lens_set', 'note'}
    with open(path, newline='') as f:
        rd = csv.DictReader(f)
        header = tuple(rd.fieldnames or ())
        missing = [c for c in scan.POINTS_COLUMNS if c not in header]
        if 'schema_version' not in header:
            raise SchemaError(f"{path}: no schema_version column (legacy record? use read_legacy_points)")
        rows = []
        for r in rd:
            sv = r.get('schema_version', '')
            if sv not in POINTS_SCHEMAS:
                raise SchemaError(f"{path}: unknown schema_version {sv!r}")
            d = {}
            for c in header:
                v = r.get(c)
                d[c] = (v or '') if c in text_cols else _num(v)
            for c in missing:
                d[c] = '' if c in text_cols else np.nan
            rows.append(d)
    if missing:
        warnings.warn(f"{path}: columns missing {missing}")
    return rows


def read_sidecar(path) -> Dict[str, Any]:
    if path is None:
        return {}
    d = json.loads(Path(path).read_text())
    sv = d.get('schema_version')
    if sv not in POINTS_SCHEMAS:
        raise SchemaError(f"{path}: unknown sidecar schema_version {sv!r}")
    return d


LEGACY_COLUMNS = ('run', 'step', 'point', 'k_target_eV', 'dccm_eV', 'offset_eV', 't_k_write',
                  't_dccm_start', 't_dccm_done', 't_dwell_start', 't_dwell_end',
                  'done_at_dwell_start', 'done_at_dwell_end', 't_k_done')


def read_legacy_points(path, run: Optional[int] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """11-16 ``runNNNN_points.csv`` (mfx/undulator_timing.py POINT_COLUMNS) as points-1.0-like rows:
    per point a ``k_request`` row (when the K target changes), a ``dccm_move`` row and a ``dwell``
    row. Returns (rows, sidecar) with sidecar kind ``legacy_1116`` (not in KIND_BY_METHOD)."""
    scan, _ = p1()
    with open(path, newline='') as f:
        raw = list(csv.DictReader(f))
    rows: List[Dict[str, Any]] = []
    text = {'schema_version', 'run', 'scan_id', 'shift_id', 'kind', 'subscan_flag', 'xrt_foil',
            'beam_mode', 'seed_ctrl', 'estimator', 'tput_mon', 'i0_mon', 'sample', 'lens_set',
            'note'}

    def blank():
        return {c: ('' if c in text else np.nan) for c in scan.POINTS_COLUMNS}

    k_prev = None
    for r in raw:
        p = int(float(r.get('point') or -1))
        k = _num(r.get('k_target_eV'))
        if np.isfinite(k) and k != k_prev and np.isfinite(_num(r.get('t_k_write'))):
            d = blank()
            d.update(kind='k_request', point=p, set2_eV=k, t_move_start=_num(r.get('t_k_write')),
                     t_settled=_num(r.get('t_k_done')))
            rows.append(d)
            k_prev = k
        d = blank()
        d.update(kind='dccm_move', point=p, dccm_sp_eV=_num(r.get('dccm_eV')), set2_eV=k,
                 t_move_start=_num(r.get('t_dccm_start')), t_settled=_num(r.get('t_dccm_done')))
        rows.append(d)
        d = blank()
        d.update(kind='dwell', point=p, dccm_sp_eV=_num(r.get('dccm_eV')), set2_eV=k,
                 subscan_index=0, t_dwell_start=_num(r.get('t_dwell_start')),
                 t_dwell_end=_num(r.get('t_dwell_end')), k_done=_num(r.get('done_at_dwell_end')),
                 note=f"done_at_dwell_start={r.get('done_at_dwell_start', '')}")
        rows.append(d)
    rr = run if run is not None else (int(float(raw[0]['run'])) if raw and raw[0].get('run') else None)
    for i, d in enumerate(rows):
        d['row'] = float(i)
        d['schema_version'] = 'legacy-1116'
        d['run'] = str(rr)
    side = {'schema_version': 'legacy-1116', 'run': rr, 'kind': 'legacy_1116', 'scan_id': '',
            'shift_id': '', 'status': 'complete', 'when': None, 'mode': None}
    return rows, side


def read_subscan_log(path) -> List[Dict[str, Any]]:
    if path is None:
        return []
    out = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                warnings.warn(f"{path}: bad JSON line skipped")
    return out


# --------------------------------------------------------------------------- calibration JSON

def load_calib(path) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """(record, problems). problems = ``calib.validate(record)`` (P1). Never edits the file."""
    if path is None:
        return None, ['no calibration JSON']
    try:
        rec = json.loads(Path(path).read_text())
    except Exception as e:
        return None, [f"cannot read {path}: {e}"]
    try:
        probs = list(p1()[1].validate(rec))
    except Exception as e:                            # validator crash must not stop the job
        probs = [f"calib.validate raised {e!r}"]
    return rec, probs


def calib_events_for_run(rec: Optional[Dict[str, Any]], run: int, t0: float = None,
                         t1: float = None) -> List[Dict[str, Any]]:
    """events[] entries naming this run (detail.run) or inside [t0, t1] (host UNIX s)."""
    if not rec:
        return []
    out = []
    for ev in rec.get('events', []) or []:
        det = ev.get('detail') or {}
        r = det.get('run') if isinstance(det, dict) else None
        hit = False
        try:
            hit = r is not None and int(r) == int(run)
        except (TypeError, ValueError):
            pass
        if not hit and t0 is not None and ev.get('t_utc'):
            t = iso_to_unix(ev['t_utc'])
            hit = t is not None and t0 <= t <= (t1 if t1 is not None else t0)
        if hit:
            out.append(ev)
    return out


def iso_to_unix(s: str) -> Optional[float]:
    from datetime import datetime, timezone
    try:
        s2 = s.replace('Z', '+00:00')
        dt = datetime.fromisoformat(s2)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def dark_runs(rec: Optional[Dict[str, Any]]) -> Dict[str, int]:
    """detector -> newest dark run of this record (events type 'dark'; jungfrau.pedestal_run)."""
    out: Dict[str, int] = {}
    if not rec:
        return out
    for ev in rec.get('events', []) or []:
        if ev.get('type') == 'dark':
            d = ev.get('detail') or {}
            try:
                out[str(d.get('detector', '')).lower()] = int(d.get('run'))
            except (TypeError, ValueError):
                pass
    jf = (rec.get('jungfrau') or {}).get('pedestal_run')
    if jf is not None and 'jungfrau' not in out:
        try:
            out['jungfrau'] = int(jf)
        except (TypeError, ValueError):
            pass
    return out


def lag_alarms(rec: Optional[Dict[str, Any]], run: int) -> List[Dict[str, Any]]:
    out = []
    for ev in (rec or {}).get('events', []) or []:
        if ev.get('type') == 'lag_alarm':
            d = ev.get('detail') or {}
            try:
                if int(d.get('run')) == int(run):
                    out.append(d)
            except (TypeError, ValueError):
                pass
    return out


# --------------------------------------------------------------------------- smalldata h5

# canonical name -> candidate h5 keys (first present wins). Producer here writes the first;
# the standard smalldata_tools layout is the fallback.
SMD_KEYS = {
    'timestamp': ['timestamp'],
    'hxx': ['HxxDg1BmMon/totalIntensityJoules'],
    'dg1': ['MfxDg1BmMon/totalIntensityJoules'],
    'dg2': ['MfxDg2BmMon/totalIntensityJoules'],
    'hxx_x': ['HxxDg1BmMon/xPositionMeters'], 'hxx_y': ['HxxDg1BmMon/yPositionMeters'],
    'dg1_x': ['MfxDg1BmMon/xPositionMeters'], 'dg1_y': ['MfxDg1BmMon/yPositionMeters'],
    'dg2_x': ['MfxDg2BmMon/xPositionMeters'], 'dg2_y': ['MfxDg2BmMon/yPositionMeters'],
    'hxx_pkmax': ['HxxDg1BmMon/peakAmplitudeMax', 'HxxDg1BmMon/peakAmplitude'],
    'dg1_pkmax': ['MfxDg1BmMon/peakAmplitudeMax', 'MfxDg1BmMon/peakAmplitude'],
    'dg2_pkmax': ['MfxDg2BmMon/peakAmplitudeMax', 'MfxDg2BmMon/peakAmplitude'],
    'gd': ['gasdet/f11ENRC'],                    # GDET:FEE1:241:ENRC = f11 (ASSUMED, AMI Q9)
    'ec162': ['timing/ec162', 'timing/eventcodes'],
    'jf_line': ['jungfrau/line_sum'], 'jf_line_phot': ['jungfrau/line_phot'],
    'jf_bkg': ['jungfrau/bkg_sum'], 'jf_water': ['jungfrau/water_sum'],
    'jf_elastic': ['jungfrau/elastic_sum'], 'jf_total': ['jungfrau/total'],
    'jf_line_nsat': ['jungfrau/line_nsat'], 'jf_modules': ['jungfrau/module_sums'],
    'xrt_int': ['xrt/integral', 'feespec/integral'], 'xrt_max': ['xrt/max'],
    'xrt_proj': ['xrt/proj', 'feespec/hproj'],
    'seer_sum': ['seer/sum'], 'seer_bkg': ['seer/bkg'], 'seer_proj': ['seer/proj'],
    'l3': ['ebeamh/ebeamL3Energy'], 'charge': ['ebeamh/ebeamCharge'],
    'ipk': ['ebeamh/ebeamPkCurrBC2'],
}
EPICS_GROUPS = ('epics', 'epicsUser', 'epicsAll')
BLD_FULL = {'hxx': ('HxxDg1BmMon', 'HXX:DG1:BMMON'), 'dg1': ('MfxDg1BmMon', 'MFX:DG1:BMMON'),
            'dg2': ('MfxDg2BmMon', 'MFX:DG2:BMMON'), 'gd': ('gasdet', 'GDET:FEE1:241:ENRC'),
            'xrt_int': ('feespec', 'XRT:ZYLA:CAM:01'), 'seer_sum': ('epix100_1', 'SEER epix100'),
            'jf_line': ('jungfrau', 'Jungfrau 16M line ROI'),
            'jf_total': ('jungfrau', 'Jungfrau 16M module subset')}
# large per-shot arrays are read only on request
HEAVY = ('xrt_proj', 'seer_proj', 'jf_modules')


def daq_unix(ts) -> np.ndarray:
    """psana2 event time (upper 32 bits s since 1990, lower 32 bits ns) -> UNIX s (float64)."""
    ts = np.asarray(ts).astype(np.uint64)
    sec = (ts >> np.uint64(32)).astype(np.float64)
    ns = (ts & np.uint64(0xFFFFFFFF)).astype(np.float64)
    return sec + PSANA_EPOCH_OFFSET_S + ns * 1e-9


def read_smd(path, heavy: bool = False, keys: Dict[str, List[str]] = None) -> Dict[str, Any]:
    """Per-shot arrays with canonical names (``SMD_KEYS``), sorted by time.
    ``out['epics']`` = {alias: float array}; ``out['meta']`` = attributes / UserDataCfg strings;
    ``out['t_daq']`` UNIX s. Missing fields are absent from the dict."""
    import h5py
    keys = keys or SMD_KEYS
    out: Dict[str, Any] = {'epics': {}, 'meta': {}, 'path': str(path)}
    with h5py.File(path, 'r') as h:
        for name, cands in keys.items():
            if name in HEAVY and not heavy:
                continue
            for k in cands:
                if k in h:
                    a = h[k][()]
                    if name == 'ec162' and k.endswith('eventcodes'):
                        a = a[:, 162] if a.ndim == 2 and a.shape[1] > 162 else None
                    elif name.endswith('_pkmax') and a is not None and a.ndim == 2:
                        a = np.nanmax(a, axis=1)
                    if a is not None:
                        out[name] = a
                        out['meta'][f'key_{name}'] = k
                    break
        gd_keys = [k for k in (h['gasdet'].keys() if 'gasdet' in h else []) if k.endswith('ENRC')]
        out['meta']['gasdet_channels'] = sorted(gd_keys)
        for g in EPICS_GROUPS:
            if g in h and isinstance(h[g], h5py.Group):
                for a, ds in h[g].items():
                    if isinstance(ds, h5py.Dataset) and ds.ndim == 1 and a not in out['epics']:
                        try:
                            out['epics'][a] = ds[()].astype(np.float64)
                        except (TypeError, ValueError):
                            pass
        if 'seeded_xas' in h:                            # producer provenance (PA0 outputs)
            for k, v in h['seeded_xas'].attrs.items():
                out['meta'][k] = v.decode() if isinstance(v, bytes) else v
            for k, ds in h['seeded_xas'].items():
                if isinstance(ds, h5py.Dataset) and ds.shape == ():
                    v = ds[()]
                    out['meta'][k] = v.decode() if isinstance(v, bytes) else (
                        v.item() if hasattr(v, 'item') else v)
        for k, v in h.attrs.items():
            out['meta'].setdefault(k, v.decode() if isinstance(v, bytes) else v)
    if 'timestamp' not in out:
        raise SchemaError(f"{path}: no timestamp dataset")
    out['t_daq'] = daq_unix(out['timestamp'])
    order = np.argsort(out['t_daq'], kind='stable')
    if np.any(order != np.arange(order.size)):
        n = order.size
        for k, v in list(out.items()):
            if isinstance(v, np.ndarray) and v.shape[:1] == (n,):
                out[k] = v[order]
        for a, v in out['epics'].items():
            if v.shape[:1] == (n,):
                out['epics'][a] = v[order]
    out['n'] = int(out['t_daq'].size)
    return out
