"""Synthetic per-shot smalldata built from a points-1.0 record (02 6.2 timing as the simulator
writes it): 120 Hz shots, epicsArch sampled at ~1 Hz with random phase, a known host-to-DAQ
clock offset, BYKIK drops, optional per-monitor event lags."""
import csv
from pathlib import Path

import h5py
import numpy as np

EPOCH = 631152000


def to_psana_ts(t_unix):
    t = np.asarray(t_unix, float) - EPOCH
    sec = np.floor(t).astype(np.uint64)
    ns = np.round((t - np.floor(t)) * 1e9).astype(np.uint64)
    ns = np.minimum(ns, np.uint64(999999999))
    return ((sec << np.uint64(32)) | ns).astype(np.int64)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return np.nan


def timelines(rows):
    """alias -> list of (t_host, value in EPICS units) step changes."""
    tl = {a: [] for a in ('dccm_sp', 'dccm_rbv', 'vern_set', 'k_set', 'k_done')}
    r0 = rows[0]
    tl['dccm_sp'].append((-1e18, _f(r0['dccm_rbv_eV']) / 1000))
    tl['dccm_rbv'].append((-1e18, _f(r0['dccm_rbv_eV']) / 1000))
    tl['vern_set'].append((-1e18, _f(r0['set1_eV'])))
    tl['k_set'].append((-1e18, _f(r0['set2_eV'])))
    tl['k_done'].append((-1e18, 1.0))
    for r in rows:
        k = r['kind']
        t = _f(r['t_move_start'])
        if k == 'dccm_move':
            tl['dccm_sp'].append((t, _f(r['dccm_sp_eV']) / 1000))
            tl['dccm_rbv'].append((_f(r['t_settled']) - 0.05, _f(r['dccm_rbv_eV']) / 1000))
        elif k == 'k_request':
            tl['k_set'].append((t, _f(r['set2_eV'])))
            tl['k_done'].append((t + 0.3, 0.0))
            tl['k_done'].append((_f(r['t_settled']) - 0.05, 1.0))
        elif k in ('approach', 'subscan_step', 'request', 'sentinel_step', 'set_center', 'sentinel_center'):
            if k in ('set_center', 'sentinel_center'):
                tl['vern_set'].append((t, _f(r['request_eV']) - 1.0))
                t = t + 0.35
            tl['vern_set'].append((t, _f(r['request_eV'])))
    return {a: sorted(v) for a, v in tl.items()}


def value_at(tl, t):
    ts = np.array([x[0] for x in tl])
    vs = np.array([x[1] for x in tl])
    i = np.searchsorted(ts, t, 'right') - 1
    return vs[np.clip(i, 0, None)]


def make_smd(points_csv, out_h5, delta_s=0.03, epics_period=1.0, seed=1, lag=None,
             rate=120.0, bykik_every=120, drop_aliases=(), extra_shift_all=0):
    """Write a synthetic smalldata h5 for the record; returns dict(n, delta_s)."""
    rng = np.random.default_rng(seed)
    rows = list(csv.DictReader(open(points_csv)))
    t_a = _f(rows[0]['t_move_start'])
    t_b = max(_f(r[c]) for r in rows for c in ('t_move_start', 't_dwell_end', 't_step_end', 't_settled')
              if np.isfinite(_f(r[c])))
    t_host = np.arange(t_a + 0.5, t_b + 1.0, 1.0 / rate)
    n = t_host.size
    t_daq = t_host + delta_s
    # epicsArch: sample times on the DAQ clock, values of the host-time truth
    tl = timelines(rows)
    phase = rng.uniform(0, epics_period)
    ts = np.arange(t_daq[0] - epics_period + phase, t_daq[-1] + epics_period, epics_period)
    epics = {}
    for a, line in tl.items():
        if a in drop_aliases:
            continue
        sv = value_at(line, ts - delta_s)
        j = np.searchsorted(ts, t_daq, 'right') - 1
        epics[a] = np.where(j >= 0, sv[np.clip(j, 0, None)], np.nan)
    # beam: common SASE-like fluctuation
    I = rng.gamma(4.0, 0.25, n)
    drops = np.zeros(n, bool)
    if bykik_every:
        drops[np.arange(bykik_every // 2, n, bykik_every)] = True
    I[drops] = 0.0
    gd = 2.0 * (0.7 + 0.3 * I) + rng.normal(0, 0.02, n)
    hxx = 1e-6 * I * (1 + rng.normal(0, 0.03, n)) + rng.normal(0, 1e-9, n)
    dg1 = 0.9e-6 * I * (1 + rng.normal(0, 0.03, n)) + 2e-9
    dg2 = 0.8e-6 * I * (1 + rng.normal(0, 0.03, n)) + 3e-9
    jf = rng.poisson(200 * I).astype(float)
    water = rng.poisson(500 * I).astype(float)
    sig = dict(hxx=hxx, dg1=dg1, dg2=dg2, gd=gd)
    for m, L in (lag or {}).items():
        a = sig[m]
        out = np.full(n, np.nan)
        if L > 0:
            out[L:] = a[:-L]           # value of shot i recorded at i + L
        else:
            out[:L] = a[-L:]
        sig[m] = out
    Path(out_h5).parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(out_h5, 'w') as h:
        h['timestamp'] = to_psana_ts(t_daq)
        for m, b in (('hxx', 'HxxDg1BmMon'), ('dg1', 'MfxDg1BmMon'), ('dg2', 'MfxDg2BmMon')):
            h[f'{b}/totalIntensityJoules'] = sig[m]
            h[f'{b}/xPositionMeters'] = rng.normal(0, 1e-6, n)
            h[f'{b}/yPositionMeters'] = rng.normal(0, 1e-6, n)
            h[f'{b}/peakAmplitudeMax'] = 3000 * I
        h['gasdet/f11ENRC'] = sig['gd']
        h['gasdet/f12ENRC'] = sig['gd'] * 1.01
        h['timing/ec162'] = drops.astype(np.uint8)
        h['jungfrau/line_sum'] = jf
        h['jungfrau/total'] = jf + water
        h['jungfrau/water_sum'] = water
        h['feespec/integral'] = 1e5 * I
        for a, v in epics.items():
            h[f'epics/{a}'] = v
        g = h.create_group('seeded_xas')
        g.attrs['producer'] = 'synthetic'
        g.attrs['jungfrau_roi_set_id'] = 'v1_test'
    return dict(n=n, delta_s=delta_s)
