#!/usr/bin/env python
"""Tier 1 read-only PV checks for mfx102094727 (05 section 5; Step 0 live checks).

READ ONLY. The write guard (writeguard.py) is installed before anything else:
epics.caput, epics.ca.put, PV.put and ophyd EpicsSignal.put/set raise. A tripped
guard is reported as FAIL.

Run on mfx-control as mfxopr after ``source mfxenv``, from the checkout:

    python scripts/seeded_xas/tier1_readonly.py                # ~1 min (10 s rate window)
    python scripts/seeded_xas/tier1_readonly.py --rate-seconds 60
    python scripts/seeded_xas/tier1_readonly.py --mock         # fake CA, for tests on S3DF

Output: a table on stdout, JSON in ~/seeded_xas_tier1_<timestamp>.json (or --out),
and a PASS/WARN/FAIL summary with the subscan level-0 verdict (>= 5 updates/s on
the throughput monitor and the gas detector). Exit code 1 if any FAIL.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
import writeguard  # noqa: E402

GUARD_ENTRIES = writeguard.install()     # before any other import touches epics

import argparse  # noqa: E402
import datetime  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(_HERE))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

PASS, WARN, FAIL, INFO = 'PASS', 'WARN', 'FAIL', 'INFO'
LEVEL0_MIN_PER_S = 5.0          # profile monitors.ca_min_updates_per_s (OPEN 6, ASSUMED)

# ---------------------------------------------------------------------------
# curated checks (05 section 5 rows; step0_facts.md "Checks the PI must run live")
# each: (row, pv, rule, severity_if_rule_fails, note)
# rule: None (readable is enough), ('eq', v), ('ge', v), ('char', 'OUT'),
#       ('enum_has', ('IN','OUT')), 'absent' (must NOT connect), 'present_info'


def _motor(pv):
    return [f'{pv}.RBV', f'{pv}.EGU', f'{pv}.HLM', f'{pv}.LLM', f'{pv}.DMOV']


CURATED = []


def _add(row, pv, rule=None, sev=FAIL, note=''):
    CURATED.append({'row': row, 'pv': pv, 'rule': rule, 'sev': sev, 'note': note})


# 1.2 energy requests
_add('1.2', 'MFX:USER:MCC:EPHOT:SET1', None, FAIL, 'vernier request; record value')
_add('1.2', 'MFX:USER:MCC:EPHOT:SET2', None, FAIL,
     'K request; record value (hand-over K 7115.5 eV asked of ACR sets the Tier 5 row 4 target)')
_add('1.2', 'MFX:USER:MCC:EPHOT:REF1', None, WARN, 'never written')
_add('1.2', 'MFX:USER:MCC:EPHOT:REF2', None, WARN, 'never written')
_add('1.2', 'SIOC:SYS0:ML07:AO805', ('eq', 1), FAIL, 'K done flag; 1 = idle/done')
_add('1.2', 'MFX:USER:MCC:EPHOT:SET3', 'absent', FAIL,
     'must NOT connect (OPEN 2: SET3 does not exist; coupled seed control). '
     'Connects -> tell ACR before beam. Not connected does not prove absence for a later shift.')
# 1.1 DCCM (never written here)
_add('1.1', 'SP1L0:DCCM:MMS:STATE:GET_RBV', ('char', 'OUT'), FAIL,
     'DCCM must read OUT before beam (enum 0 UNKNOWN / 1 OUT / 2 IN)')
_add('1.1', 'SP1L0:DCCM:MMS:STATE:GET_RBV#enum', ('enum_has', ('IN', 'OUT')), FAIL,
     'profile dccm_state_in/out strings')
_add('1.1', 'SP1L0:DCCM:MMS:STATE:RESET_RBV', None, WARN, 'pcdsdevices >= 8.8 tx_state.reset_cmd read PV')
for _pv in ('SP1L0:DCCM:CTC:CRYS:01:EstEnergy_RBV', 'SP1L0:DCCM:CTC:CRYS:02:EstEnergy_RBV',
            'SP1L0:DCCM:CTC:CRYS:01:CmdkeV', 'SP1L0:DCCM:CTC:CRYS:01:CmdkeV_RBV',
            'SP1L0:DCCM:CTC:CRYS:01:Done_RBV', 'SP1L0:DCCM:CTC:CRYS:01:State_RBV',
            'SP1L0:DCCM:CTC:Coupled_RBV',
            'SP1L0:DCCM:CTC:CRYS:01:AngleOffset', 'SP1L0:DCCM:CTC:CRYS:02:AngleOffset',
            'SP1L0:DCCM:CTC:CRYS:01:EstEnergyDelta_RBV',
            'SP1L0:DCCM:MMS:TH1.RBV', 'SP1L0:DCCM:MMS:TH1.OFF',
            'SP1L0:DCCM:MMS:TH2.RBV', 'SP1L0:DCCM:MMS:TH2.OFF'):
    _add('1.1', _pv, None, FAIL, 'DCCM readback (record; D18: offsets never written)')
_add('1.1', 'SP1L0:DCCM:CTC:CRYS:01:Error_RBV', ('eq', 0), WARN, 'PLC error flag')
# 1.4 monitors (rates measured separately), record fields
for _pv in ('HXX:DG1:BMMON:SUM', 'GDET:FEE1:241:ENRC', 'MFX:DG1:W8:01:SUM', 'MFX:DG2:W8:01:SUM'):
    _add('1.4', _pv, None, FAIL if _pv in ('HXX:DG1:BMMON:SUM', 'GDET:FEE1:241:ENRC') else WARN,
         'monitor value')
    _add('1.4', f'{_pv}.SCAN', None, INFO, '')
    _add('1.4', f'{_pv}.MDEL', None, INFO, 'MDEL -1 expected (post every process)')
for _pv in ('HXX:DG1:BMMON:XPOS', 'HXX:DG1:BMMON:YPOS', 'MFX:DG1:W8:01:XPOS', 'MFX:DG1:W8:01:YPOS',
            'MFX:DG2:W8:01:XPOS', 'MFX:DG2:W8:01:YPOS'):
    _add('1.19', _pv, None, WARN, 'wave8_xy_pvs')
# 1.5 RESYNC (OPEN 7): record only
_add('1.5', 'HXX:DG1:BMMON:RESYNC', None, INFO, 'expected present (wave8 R4.3.0)')
for _pv in ('MFX:DG1:W8:01:RESYNC', 'MFX:DG2:W8:01:RESYNC', 'MFX:DG1:BMMON:RESYNC'):
    _add('1.5', _pv, None, INFO, 'expected absent (pgpWave8 R3.5.0 / old IOC disabled)')
# 1.6 BYKIK, 3.10 misc
for _pv in ('IOC:IN20:EV01:BYKIK_ABTPRD', 'IOC:IN20:EV01:BYKIK_ABTACT',
            'SIOC:SYS0:ML01:CALC034', 'SIOC:SYS0:ML01:AO151'):
    _add('1.6', _pv, None, WARN, 'record')
# 1.7 XRT spectrometer + Zyla
for _n in ('441', '442', '443', '444', '446', '447'):
    _add('1.7', f'STEP:XRT1:{_n}:MOTR.RBV', None, WARN, 'XRT arm RBV')
_add('1.7', 'XRT:HXS:TRNS.SEVR', None, WARN, 'XRT rollback severity')
_add('1.7', 'XRT:HXS:FILTER', None, WARN, 'existence UNKNOWN (Step 0 s.7); default is motor mode on '
     'STEP:XRT1:446:MOTR (xrt_filter_pv=None): fill xrt_fe_foil_position / xrt_foil_out_position in degrees; '
     'only if this PV connects may x.profile_set(xrt_filter_pv=...) select string mode')
for _s in ('Acquire', 'AcquireTime_RBV', 'Gain_RBV', 'ArrayCounter_RBV', 'Stats1:MaxValue_RBV',
           'Stats1:Total_RBV'):
    _add('1.7', f'XRT:ZYLA:CAM:01:{_s}', None, WARN, 'Zyla')
# 1.8 TFS
_add('1.8', 'MFX:LENS:BEAM:TFS_RADIUS', None, WARN, 'TFS radius (10000 um = no lens)')
for _pv in _motor('MFX:TFS:MMS:21'):
    _add('1.8', _pv, None, WARN, 'TFS stage; soft limits must include 120.9-215.3 mm')
_add('1.8', 'MFX:DIA:XFLS.VAL', None, WARN, 'prefocus state (OUT for 12/4, D28)')
for _n in range(2, 11):
    _add('1.8', f'MFX:LENS:TFS:{_n:02d}:STATE', None, WARN, 'lens state')
# 1.9 attenuators, pulse picker
_add('1.9', 'MFX:ATT:COM:R_CUR', ('ge', 0.99), WARN,
     'MFX attenuator transmission: must be 1 before mono work (D70). Step 0 saw 3.3e-20 (blades in). '
     'x.dccm_in()/first_use_dccm_insert() set it to 1 at IN (D76); otherwise ask MFX staff (go/no-go 3)')
_add('1.9', 'MFX:ATT:COM:R3_CUR', None, INFO, '3rd harmonic transmission')
_add('1.9', 'AT2L0:CALC:SYS:ActualTransmission_RBV', None, WARN, 'AT2L0 transmission: read only, never written (D58, D68)')
_add('1.9', 'MFX:DIA:MMS:07:READ_DF', None, WARN, 'pulse picker state')
# 1.10 Rowland = von Hamos crystal 6
for _m in ('MFX:SPEC:C6:X', 'MFX:SPEC:C6:ROT', 'MFX:SPEC:C6:TILT'):
    for _pv in _motor(_m):
        _add('1.10', _pv, ('eq', 1) if _pv.endswith('.DMOV') else None, WARN,
             "rowland_motors = {'x': 'MFX:SPEC:C6:X', 'rot': 'MFX:SPEC:C6:ROT', 'tilt': 'MFX:SPEC:C6:TILT'}")
# 1.11 SEER Parker; 1.13 Kapton flag, Kohzu (cainfo only, never moved)
for _m in ('MFX:USR:MMS:08', 'MFX:USR:MMS:09'):
    for _pv in _motor(_m) + [f'{_m}.DESC']:
        _add('1.11', _pv, ('eq', 1) if _pv.endswith('.DMOV') else None, WARN, 'SEER Parker (post RBVs, tag seer)')
_add('1.13', 'MFX:USR:ao1:4', None, WARN,
     'Kapton flag (shutter 4) Acromag OUTPUT: read only, never write; note which value means IN')
_add('1.13', 'MFX:USR:ao1:4.DESC', None, INFO, 'expect "SEER Spec Flipper"')
for _n in ('02', '03', '04'):
    _add('1.13', f'MFX:HRA:MMS:{_n}.RBV', None, INFO, 'Kohzu (OPEN 11), never moved (xlj_fast_*)')
# 1.15 / 1.18 cameras
for _s in ('ArrayCounter_RBV', 'ColorMode_RBV', 'AcquireTime_RBV', 'Gain_RBV', 'ArraySize0_RBV',
           'ArraySize1_RBV'):
    _add('1.18', f'MFX:ALV:09:{_s}', ('eq', 0) if _s == 'ColorMode_RBV' else None, WARN,
         "Inline_Alvium: yag_cams['IP'] = 'MFX:ALV:09' (ColorMode 0 = mono; nonzero needs F4)")
for _c in ('DG1', 'DG2'):
    for _s in ('ColorMode_RBV', 'AcquireTime_RBV', 'Gain_RBV'):
        _add('1.15', f'MFX:GIGE:{_c}:YAG:{_s}', ('eq', 0) if _s == 'ColorMode_RBV' else None, WARN,
             'YAG camera (exposure/gain are the only intensity controls with the DCCM in, D70)')

# update-rate PVs (row 1.4); level 0 needs the throughput monitor AND the gas detector
RATE_PVS = ['HXX:DG1:BMMON:SUM', 'GDET:FEE1:241:ENRC', 'MFX:DG1:W8:01:SUM', 'MFX:DG2:W8:01:SUM',
            'MFX:DG1:BMMON:SUM', 'MFX:DG2:BMMON:SUM']
STALE_PVS = {'MFX:DG1:BMMON:SUM', 'MFX:DG2:BMMON:SUM', 'MFX:DG1:BMMON:XPOS', 'MFX:DG1:BMMON:YPOS',
             'MFX:DG2:BMMON:XPOS', 'MFX:DG2:BMMON:YPOS', 'SP1L0:DCCM:energy:OphydReadback',
             'SIOC:SYS0:ML00:AO541'}

_PV_RE = re.compile(r'^[A-Z][A-Z0-9_]*(:[A-Za-z0-9_]+)+(\.[A-Z]+)?$')
_PREFIX_PROBES = ('.RBV', ':STATE', ':GET_RBV', ':ArrayCounter_RBV', ':SUM')
_SKIP_PATHS = ('pattern',)


def profile_pvs():
    """[(path, pv)] for every PV-looking string in MFX_PROFILE (walks to_dict())."""
    from mfx.seeded_xas.profile import MFX_PROFILE
    out = []

    def walk(obj, path):
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, f'{path}.{k}' if path else str(k))
        elif isinstance(obj, (list, tuple)):
            for i, v in enumerate(obj):
                walk(v, f'{path}[{i}]')
        elif isinstance(obj, str) and _PV_RE.match(obj):
            if not any(s in path for s in _SKIP_PATHS):
                out.append((path, obj))
    walk(MFX_PROFILE.to_dict(), '')
    return out


# ---------------------------------------------------------------------------
# CA backends

class RealCA:
    name = 'pyepics'

    def __init__(self):
        import epics
        self.epics = epics
        self._pvs = {}

    def connect(self, names, timeout):
        """Create all PVs at once, wait up to `timeout` s total. {name: bool}."""
        for n in names:
            if n not in self._pvs:
                self._pvs[n] = self.epics.PV(n, auto_monitor=False, connection_timeout=timeout)
        deadline = time.time() + timeout
        while time.time() < deadline and not all(self._pvs[n].connected for n in names):
            time.sleep(0.05)
        return {n: bool(self._pvs[n].connected) for n in names}

    def read(self, name):
        pv = self._pvs[name]
        cnt = pv.count or 1
        val = pv.get(timeout=3.0, use_monitor=False, count=min(cnt, 16))
        char = pv.get(timeout=3.0, use_monitor=False, as_string=True, count=min(cnt, 16))
        try:
            ctrl = pv.get_ctrlvars(timeout=3.0) or {}
        except Exception:
            ctrl = {}
        enum = ctrl.get('enum_strs') or ()
        return {'value': _plain(val), 'char_value': _plain(char), 'units': ctrl.get('units'),
                'enum_strs': [str(e) for e in enum if e], 'host': pv.host, 'type': pv.type,
                'count': cnt, 'read_access': pv.read_access, 'write_access': pv.write_access}

    def count_updates(self, names, seconds):
        counts = {n: 0 for n in names}
        started = {'t': None}
        lock = threading.Lock()

        def cb(pvname=None, **kw):
            if started['t'] is not None:
                with lock:
                    counts[pvname] = counts.get(pvname, 0) + 1
        pvs = [self.epics.PV(n, callback=cb, auto_monitor=True, connection_timeout=3.0) for n in names]
        t0 = time.time()
        while time.time() - t0 < 3.0 and not all(p.connected for p in pvs):
            time.sleep(0.05)
        connected = {p.pvname: bool(p.connected) for p in pvs}
        time.sleep(0.3)                       # let the initial-value callbacks pass
        started['t'] = time.time()
        time.sleep(seconds)
        with lock:
            snap = dict(counts)
        dt = time.time() - started['t']
        for p in pvs:
            try:
                p.clear_callbacks()
                p.disconnect()
            except Exception:
                pass
        return {n: {'connected': connected[n], 'updates': snap.get(n, 0), 'seconds': round(dt, 2),
                    'per_s': round(snap.get(n, 0) / dt, 2) if dt > 0 else 0.0} for n in names}


class MockCA:
    """Fake CA with the Step 0 picture (12-04 ~11:30): for --mock and tests only."""
    name = 'mock'
    ABSENT = {'MFX:USER:MCC:EPHOT:SET3', 'MFX:DG1:W8:01:RESYNC', 'MFX:DG2:W8:01:RESYNC',
              'MFX:DG1:BMMON:RESYNC', 'XRT:HXS:FILTER'}
    VALUES = {
        'MFX:USER:MCC:EPHOT:SET1': (7094.0, 'eV'), 'MFX:USER:MCC:EPHOT:SET2': (7065.0, 'eV'),
        'SIOC:SYS0:ML07:AO805': (1, ''),
        'SP1L0:DCCM:MMS:STATE:GET_RBV': (1, '', ('UNKNOWN', 'OUT', 'IN')),
        'SP1L0:DCCM:CTC:CRYS:01:EstEnergy_RBV': (9.0, 'keV'),
        'SP1L0:DCCM:CTC:CRYS:01:Error_RBV': (0, ''),
        'SP1L0:DCCM:CTC:Coupled_RBV': (1, '', ('FALSE', 'TRUE')),
        'MFX:ATT:COM:R_CUR': (3.3e-20, ''), 'AT2L0:CALC:SYS:ActualTransmission_RBV': (1.0, ''),
        'MFX:ALV:09:ColorMode_RBV': (0, '', ('Mono', 'Bayer', 'RGB1')),
        'MFX:USR:ao1:4.DESC': ('SEER Spec Flipper', ''),
    }
    RATES = {'HXX:DG1:BMMON:SUM': 120.0, 'GDET:FEE1:241:ENRC': 115.0, 'MFX:DG1:W8:01:SUM': 120.0,
             'MFX:DG2:W8:01:SUM': 120.0, 'MFX:DG1:BMMON:SUM': 0.0, 'MFX:DG2:BMMON:SUM': 0.0}

    def __init__(self, absent=None, values=None, rates=None):
        self.absent = set(self.ABSENT if absent is None else absent)
        self.values = dict(self.VALUES, **(values or {}))
        self.rates = dict(self.RATES, **(rates or {}))

    def connect(self, names, timeout):
        return {n: n not in self.absent and not any(n.startswith(a + '.') for a in self.absent)
                for n in names}

    def read(self, name):
        v = self.values.get(name)
        if v is None:
            v = (1 if name.endswith('.DMOV') else 0.0, '')
        enum = list(v[2]) if len(v) > 2 else []
        char = enum[v[0]] if enum else str(v[0])
        return {'value': v[0], 'char_value': char, 'units': v[1], 'enum_strs': enum, 'host': 'mock:5064',
                'type': 'enum' if enum else 'double', 'count': 1, 'read_access': True, 'write_access': False}

    def count_updates(self, names, seconds):
        time.sleep(min(seconds, 0.05))
        out = {}
        for n in names:
            c = n not in self.absent
            r = self.rates.get(n, 10.0) if c else 0.0
            out[n] = {'connected': c, 'updates': int(r * seconds), 'seconds': seconds, 'per_s': r}
        return out


def _plain(v):
    try:
        import numpy as np
        if isinstance(v, np.ndarray):
            return v.tolist()
        if isinstance(v, np.generic):
            return v.item()
    except ImportError:
        pass
    return v


# ---------------------------------------------------------------------------
# evaluation

def _rule_verdict(rule, rd, sev):
    if rule is None:
        return PASS, ''
    kind, arg = rule
    if kind == 'eq':
        try:
            ok = float(rd['value']) == float(arg)
        except (TypeError, ValueError):
            ok = str(rd['value']) == str(arg)
        return (PASS, '') if ok else (sev, f'expected {arg}')
    if kind == 'ge':
        try:
            ok = float(rd['value']) >= float(arg)
        except (TypeError, ValueError):
            ok = False
        return (PASS, '') if ok else (sev, f'expected >= {arg}')
    if kind == 'char':
        return (PASS, '') if str(rd['char_value']) == arg else (sev, f'expected {arg!r}')
    if kind == 'enum_has':
        missing = [s for s in arg if s not in rd['enum_strs']]
        return (PASS, '') if not missing else (sev, f'enum strings lack {missing}')
    return WARN, f'unknown rule {rule}'


def run(ca, rate_seconds=10.0, conn_timeout=3.0, use_profile=True, print_fn=print):
    t_start = time.time()
    rows = []
    # profile PVs
    prof, prof_err = [], None
    if use_profile:
        try:
            prof = profile_pvs()
        except Exception as e:                       # report, keep going
            prof_err = f'{type(e).__name__}: {e}'
    curated_names = []
    for c in CURATED:
        n = c['pv'].split('#')[0]
        if n not in curated_names:
            curated_names.append(n)
    prof_names = [pv for _, pv in prof if pv not in curated_names]
    all_names = list(dict.fromkeys(curated_names + prof_names))
    conn = ca.connect(all_names, conn_timeout)
    # prefix probes for profile names that did not connect
    probes = {}
    nc_prof = [n for n in dict.fromkeys(prof_names) if not conn.get(n)]
    probe_names = [n + s for n in nc_prof for s in _PREFIX_PROBES]
    if probe_names:
        pconn = ca.connect(probe_names, conn_timeout)
        for n in nc_prof:
            hit = [n + s for s in _PREFIX_PROBES if pconn.get(n + s)]
            if hit:
                probes[n] = hit[0]
    reads = {}
    for n in all_names:
        if conn.get(n):
            try:
                reads[n] = ca.read(n)
            except Exception as e:
                reads[n] = {'error': f'{type(e).__name__}: {e}'}

    for c in CURATED:
        name = c['pv'].split('#')[0]
        row = {'row': c['row'], 'pv': c['pv'], 'source': 'curated', 'connected': bool(conn.get(name)),
               'note': c['note']}
        rd = reads.get(name)
        if rd:
            row.update({k: rd.get(k) for k in ('value', 'char_value', 'units', 'enum_strs', 'host',
                                               'write_access', 'error')})
        if c['rule'] == 'absent':
            row['verdict'] = PASS if not row['connected'] else c['sev']
            row['why'] = 'not connected (expected)' if not row['connected'] else \
                'CONNECTS: tell ACR before beam'
        elif not row['connected']:
            if c['sev'] == INFO:
                row['verdict'], row['why'] = INFO, 'not connected'
            else:
                row['verdict'], row['why'] = c['sev'], 'not connected'
        elif rd and rd.get('error'):
            row['verdict'], row['why'] = c['sev'] if c['sev'] != INFO else INFO, rd['error']
        else:
            v, why = _rule_verdict(c['rule'], rd, c['sev'])
            if c['sev'] == INFO and v == PASS:
                v = INFO
            row['verdict'], row['why'] = v, why
        rows.append(row)

    seen = set()
    for path, pv in prof:
        if (path, pv) in seen:
            continue
        seen.add((path, pv))
        row = {'row': 'profile', 'pv': pv, 'source': f'profile.{path}', 'connected': bool(conn.get(pv))}
        rd = reads.get(pv)
        if rd:
            row.update({k: rd.get(k) for k in ('value', 'char_value', 'units', 'enum_strs', 'host',
                                               'write_access', 'error')})
        if path.endswith('seed_pv'):
            row['verdict'] = PASS if not row['connected'] else FAIL
            row['why'] = 'SET3 not connected (expected, OPEN 2)' if not row['connected'] else \
                'SET3 CONNECTS: tell ACR'
        elif pv in STALE_PVS:
            row['verdict'] = WARN
            row['why'] = 'profile names a stale/dead PV (Step 0 s.3): PI ruling on D24 (use MFX:DG?:W8:01:*)'
        elif row['connected']:
            row['verdict'], row['why'] = (PASS, '') if not (rd or {}).get('error') else (WARN, rd['error'])
        elif pv in probes:
            row['verdict'], row['why'] = PASS, f'prefix: {probes[pv]} connects'
        elif path.startswith('requests.ref_pvs_never_write') or 'never_use' in path:
            row['verdict'], row['why'] = INFO, 'not connected (never-use / never-write name)'
        else:
            row['verdict'], row['why'] = WARN, 'not connected: field to confirm, or step that needs it refuses'
        rows.append(row)

    # rates
    rate_names = list(dict.fromkeys(RATE_PVS + _profile_rate_pvs()))
    print_fn(f'measuring CA update rates over {rate_seconds:g} s: {", ".join(rate_names)}')
    rates = ca.count_updates(rate_names, rate_seconds)
    tp = _profile_get('monitors.throughput_monitors', {}).get(_profile_get('monitors.throughput_default', 'HXX'),
                                                              'HXX:DG1:BMMON:SUM')
    gd = _profile_get('monitors.gas_detector_pv', 'GDET:FEE1:241:ENRC')
    thr = _profile_get('monitors.ca_min_updates_per_s', LEVEL0_MIN_PER_S)
    tp_rate = rates.get(tp, {}).get('per_s', 0.0)
    gd_rate = rates.get(gd, {}).get('per_s', 0.0)
    level0 = tp_rate >= thr and gd_rate >= thr
    for n, r in rates.items():
        if n in (tp, gd):
            v = PASS if r['per_s'] >= thr else FAIL
        elif n in STALE_PVS:
            v = INFO
        else:
            v = PASS if r['per_s'] >= thr else WARN
        rows.append({'row': '1.4-rate', 'pv': n, 'source': 'rate', 'connected': r['connected'],
                     'value': r['per_s'], 'units': 'updates/s', 'verdict': v,
                     'why': f"{r['updates']} updates in {r['seconds']} s",
                     'note': 'level-0 input' if n in (tp, gd) else ('stale expected' if n in STALE_PVS else '')})
    level0_verdict = {
        'throughput_pv': tp, 'throughput_per_s': tp_rate, 'gas_detector_pv': gd, 'gas_detector_per_s': gd_rate,
        'threshold_per_s': thr, 'level0_viable': level0,
        'text': (f'subscan level 0 VIABLE: {tp} {tp_rate:.1f}/s, {gd} {gd_rate:.1f}/s (>= {thr:g}/s)' if level0 else
                 f'subscan level 0 NOT viable: {tp} {tp_rate:.1f}/s, {gd} {gd_rate:.1f}/s (< {thr:g}/s): '
                 'plan level 2 (AMI-driven) from shift start; repeat while an FEH hutch has beam '
                 '(a deadbanded record posts nothing while its input is constant)')}

    tr = writeguard.trips()
    rows.append({'row': 'guard', 'pv': '-', 'source': 'writeguard', 'connected': True,
                 'value': len(tr), 'verdict': PASS if not tr else FAIL,
                 'why': 'no write attempted' if not tr else f'{len(tr)} write attempt(s) refused: {tr}',
                 'note': ', '.join(writeguard.installed())})
    counts = {k: sum(1 for r in rows if r['verdict'] == k) for k in (PASS, WARN, FAIL, INFO)}
    return {'schema': 'seeded_xas_tier1-1.0', 'experiment': 'mfx102094727', 'backend': ca.name,
            'host': os.uname().nodename, 'user': os.environ.get('USER'),
            'time': datetime.datetime.now().isoformat(timespec='seconds'),
            'duration_s': round(time.time() - t_start, 1), 'rate_seconds': rate_seconds,
            'profile_error': prof_err, 'guard_entries': writeguard.installed(),
            'guard_trips': tr, 'level0': level0_verdict, 'counts': counts,
            'overall': FAIL if counts[FAIL] else (WARN if counts[WARN] else PASS), 'rows': rows}


def _profile_get(path, default):
    try:
        from mfx.seeded_xas.profile import MFX_PROFILE
        obj = MFX_PROFILE
        for p in path.split('.'):
            obj = getattr(obj, p)
        return obj
    except Exception:
        return default


def _profile_rate_pvs():
    tm = _profile_get('monitors.throughput_monitors', {}) or {}
    return [v for v in tm.values() if isinstance(v, str)] + [_profile_get('monitors.gas_detector_pv',
                                                                        'GDET:FEE1:241:ENRC')]


def _fmt(v, n=28):
    s = '' if v is None else (f'{v:.6g}' if isinstance(v, float) else str(v))
    return s if len(s) <= n else s[:n - 3] + '...'


def print_report(res, print_fn=print):
    print_fn(f"Tier 1 read-only checks  {res['time']}  host {res['host']}  backend {res['backend']}")
    if res['profile_error']:
        print_fn(f"WARN profile import failed: {res['profile_error']}")
    print_fn(f"{'row':8} {'verdict':7} {'C':1} {'PV':46} {'value':28} {'units':8} why / note")
    for r in res['rows']:
        val = r.get('char_value') if r.get('enum_strs') else r.get('value')
        print_fn(f"{r['row']:8} {r['verdict']:7} {'Y' if r['connected'] else 'n':1} {r['pv'][:46]:46} "
                 f"{_fmt(val):28} {_fmt(r.get('units'), 8):8} {r.get('why', '')}"
                 f"{' | ' + r['note'] if r.get('note') and r['verdict'] != PASS else ''}"
                 f"{' [' + r['source'] + ']' if r['source'].startswith('profile') else ''}")
    c = res['counts']
    print_fn('')
    print_fn(f"SUMMARY {res['overall']}: {c[PASS]} PASS, {c[WARN]} WARN, {c[FAIL]} FAIL, {c[INFO]} INFO "
             f"({res['duration_s']} s)")
    print_fn(res['level0']['text'])
    for r in res['rows']:
        if r['verdict'] == FAIL:
            print_fn(f"  FAIL {r['pv']}: {r.get('why', '')}  {r.get('note', '')}")
    print_fn("Reminder: rows 1.16/1.17 (DAQ partition, epicsArch aliases) are asked of DAQ staff; "
             "epicsArch lacks AO805, DCCM SP/RBV/state, AT2L0 T, SEER RBVs, Kapton flag (Step 0 s.2.2).")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--mock', action='store_true', help='fake CA (Step 0 picture); no network')
    ap.add_argument('--rate-seconds', type=float, default=10.0)
    ap.add_argument('--timeout', type=float, default=3.0, help='connection timeout, s (all PVs in parallel)')
    ap.add_argument('--no-profile', action='store_true', help='skip the MFX_PROFILE walk')
    ap.add_argument('--out', default=None, help='JSON path (default ~/seeded_xas_tier1_<timestamp>.json)')
    a = ap.parse_args(argv)
    if not writeguard.self_test():
        print('FAIL write guard self test: a write entry point is not guarded; refusing to run')
        return 2
    ca = MockCA() if a.mock else RealCA()
    res = run(ca, rate_seconds=a.rate_seconds, conn_timeout=a.timeout, use_profile=not a.no_profile)
    print_report(res)
    out = a.out or os.path.expanduser(
        f"~/seeded_xas_tier1_{datetime.datetime.now().strftime('%Y%m%dT%H%M%S')}{'_mock' if a.mock else ''}.json")
    with open(out, 'w') as f:
        json.dump(res, f, indent=1, default=str)
    print(f'JSON: {out}')
    return 1 if res['overall'] == FAIL else 0


if __name__ == '__main__':
    sys.exit(main())
