"""P4 synthetic signals on top of P2's synth.make_smd: energy-dependent XRT foil transmission,
HERFD edge, SASE envelope in the throughput monitor. Truth: DCCM offset +1.3 eV
(E_real = E_dccm + 1.3), Fe reference edge inflection at 7111.2 eV real."""
import csv
import json
import math
from pathlib import Path

import h5py
import numpy as np

import synth

SAMPLES = Path('/sdf/home/l/lbgee/seeded_2026/build/samples/points')
DCCM_OFFSET = 1.3
EDGE_REAL = 7111.2


def foil_mu(e_real, width=1.0, jump=1.0, base=0.3):
    return base + jump * (0.5 + np.arctan((e_real - EDGE_REAL) / width) / math.pi)


def herfd(e_real, jump=1.0, e0=7124.0, width=2.0, pre=0.05, slope=0.0, t2g=0.0):
    from scipy.special import erf
    y = pre + slope * (e_real - 7100.0) + jump * 0.5 * (1 + erf((e_real - e0) / (width * math.sqrt(2))))
    if t2g:
        y = y + t2g * np.exp(-0.5 * ((e_real - 7113.0) / 0.8) ** 2)
    return y


def _host_energy(points_csv, t_host):
    rows = list(csv.DictReader(open(points_csv)))
    tl = synth.timelines(rows)
    return synth.value_at(tl['dccm_rbv'], t_host) * 1000.0, synth.value_at(tl['vern_set'], t_host), \
        synth.value_at(tl['k_set'], t_host)


def make(points_csv, out_h5, delta_s=0.03, seed=1, xrt=True, herfd_kw=None, herfd_scale=200.0,
         sase=None, **kw):
    """make_smd, then multiply signals by the energy dependences.
    sase: None or fn(e_dccm, vernier_request, k_request) -> relative throughput (applied to hxx, dg1, dg2, jf, xrt)."""
    synth.make_smd(points_csv, out_h5, delta_s=delta_s, seed=seed, **kw)
    rng = np.random.default_rng(seed + 100)
    with h5py.File(out_h5, 'r+') as h:
        ts = h['timestamp'][()]
        from seeded_xas_analysis import io as IO
        t_host = IO.daq_unix(ts) - delta_s
        e_dccm, vern, kset = _host_energy(points_csv, t_host)
        e_real = e_dccm + DCCM_OFFSET
        env = np.ones_like(e_dccm) if sase is None else sase(e_dccm, vern, kset)
        for k in ('HxxDg1BmMon', 'MfxDg1BmMon', 'MfxDg2BmMon'):
            a = h[k + '/totalIntensityJoules'][()]
            del h[k + '/totalIntensityJoules']
            h[k + '/totalIntensityJoules'] = a * env
        for k in ('jungfrau/water_sum',):
            a = h[k][()]
            del h[k]
            h[k] = a * env
        I = h['HxxDg1BmMon/totalIntensityJoules'][()] / 1e-6
        I = np.clip(np.nan_to_num(I), 0, None)
        if xrt:
            del h['feespec/integral']
            h['feespec/integral'] = 1e5 * I * np.exp(-foil_mu(e_real)) * (1 + rng.normal(0, 0.01, I.size))
        mu = herfd(e_real, **(herfd_kw or {}))
        del h['jungfrau/line_sum']
        h['jungfrau/line_sum'] = rng.poisson(herfd_scale * I * mu).astype(float)
    return dict(e_dccm=e_dccm, t_host=t_host, vern=vern, k=kset)


def write_s7_record(dst_dir, run=101, shift_id='20261204N', ks=(7114.5,), set1=7122.5,
                    half=40.0, step=2.0, dwell=3.0, t0=1796443200.0):
    """A points-1.0 S7 record: per K a k_request row, then DCCM steps over K + 6 + v +- half with
    SET1 fixed (read, never written). Returns (csv, json)."""
    from seeded_xas_analysis import io as IO
    scan, _ = IO.p1()
    cols = list(scan.POINTS_COLUMNS)
    sid = '%s_s7_k_offset_001' % shift_id
    rows = []
    t = t0

    def row(kind, **kw):
        r = {c: '' for c in cols}
        r.update(schema_version='points-1.0', run=run, scan_id=sid, shift_id=shift_id, row=len(rows), kind=kind,
                 beam_mode='sase', seed_ctrl='coupled', subscan_mode=4, map_mode=0, estimator='logparabola',
                 tput_mon='HXX:DG1:BMMON:SUM', i0_mon='MFX:DG2:BMMON:SUM', sample='none', att_trans=1,
                 att_at2l0=1, forced=0)
        r.update(kw)
        rows.append(r)
    e_now = ks[0] + 6.0 + (set1 - ks[0]) - half - 4
    row('run_start', t_move_start='%.6f' % t, dccm_rbv_eV=e_now, set1_eV=set1, set2_eV=ks[0], k_done=1, note='DAQ')
    p = 0
    for k in ks:
        row('k_request', t_move_start='%.6f' % t, t_settled='%.6f' % (t + 10), set2_eV=k, set1_eV=set1,
            request_eV=k, k_done=1, dccm_rbv_eV=e_now)
        t += 10.5
        c = k + 6.0 + (set1 - k)
        for e in np.arange(c - half, c + half + 1e-9, step):
            row('dccm_move', point=p, t_move_start='%.6f' % t, t_settled='%.6f' % (t + 1.0), dccm_sp_eV=e,
                dccm_rbv_eV=e, set1_eV=set1, set2_eV=k, k_done=1)
            t += 1.05
            row('dwell', point=p, t_dwell_start='%.6f' % t, t_dwell_end='%.6f' % (t + dwell), dccm_sp_eV=e,
                dccm_rbv_eV=e, set1_eV=set1, set2_eV=k, k_done=1, subscan_index=0)
            t += dwell + 0.05
            e_now = e
            p += 1
    row('run_end', t_move_start='%.6f' % t, dccm_rbv_eV=e_now, set1_eV=set1, set2_eV=ks[-1], k_done=1)
    pdir = Path(dst_dir) / ('shift_%s' % shift_id) / 'points'
    pdir.mkdir(parents=True, exist_ok=True)
    cp = pdir / ('run%04d_points.csv' % run)
    with open(cp, 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    side = json.loads((SAMPLES / 's4_dccm_foil_end' / 'run0101_points.json').read_text())
    side.update(kind='s7_k_offset', when=None, mode=None, shift_id=shift_id, scan_id=sid, run=run,
                t_start=t0, t_end=t, sample='none')
    jp = pdir / ('run%04d_points.json' % run)
    jp.write_text(json.dumps(side))
    return cp, jp


def s7_env(k_offset=6.0, gain=1.05, fwhm=20.0, set1=7122.5):
    """SASE envelope through the DCCM: centre = K + k_offset + gain (SET1 - K) on the DCCM axis."""
    s = fwhm / 2.3548

    def f(e_dccm, vern, kset):
        c = kset + k_offset + gain * (vern - kset)
        return 0.05 + np.exp(-0.5 * ((e_dccm - c) / s) ** 2)
    return f


def add_projections(points_csv, h5, delta_s=0.03, xrt_c0=7078.0, xrt_c1=0.03, xrt_npx=2800, xrt_sig=3.0,
                    seer_coef=(7070.0, 0.15, 1e-5), seer_npx=620, seer_sig=2.0, seed=5):
    """xrt/proj (DCCM axis: px = (E_dccm - c0)/c1) and seer/proj (E_real(px) quadratic) per shot, float32."""
    from seeded_xas_analysis import io as IO
    rng = np.random.default_rng(seed)
    with h5py.File(h5, 'r+') as h:
        t_host = IO.daq_unix(h['timestamp'][()]) - delta_s
        e_dccm, _, _ = _host_energy(points_csv, t_host)
        e_real = e_dccm + DCCM_OFFSET
        I = np.clip(np.nan_to_num(h['HxxDg1BmMon/totalIntensityJoules'][()] / 1e-6), 0, None)
        n = I.size
        px = np.arange(xrt_npx, dtype=np.float32)
        cx = ((e_dccm - xrt_c0) / xrt_c1).astype(np.float32)
        xp = (100 * I[:, None] * np.exp(-0.5 * ((px[None, :] - cx[:, None]) / xrt_sig) ** 2)).astype(np.float32)
        xp += rng.normal(0, 1.0, xp.shape).astype(np.float32)
        h['xrt/proj'] = xp
        h['xrt/max'] = xp.max(axis=1)
        a0, a1, a2 = seer_coef
        # invert E(px) = a0 + a1 px + a2 px^2
        cs = (-a1 + np.sqrt(a1 ** 2 + 4 * a2 * (e_real - a0))) / (2 * a2)
        ps = np.arange(seer_npx, dtype=np.float32)
        sp = (50 * I[:, None] * np.exp(-0.5 * ((ps[None, :] - cs[:, None].astype(np.float32)) / seer_sig) ** 2))
        sp = (sp + rng.normal(0, 0.5, sp.shape)).astype(np.float32)
        h['seer/proj'] = sp
        h['seer/sum'] = sp.sum(axis=1) + 10.0
        h['seer/bkg'] = np.full(n, 10.0)
