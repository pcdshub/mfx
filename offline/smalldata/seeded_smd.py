#!/usr/bin/env python
"""
Lean psana2 smalldata producer for mfx102094727 (PA0). One h5 per run with per-shot monitors,
event codes, epicsArch aliases, Jungfrau ROI sums on the Rowland-line modules, XRT Zyla projection
and SEER epix100 projection; per-run sums for ROI work. No lags or constants applied.

    mpirun -n 32 python seeded_smd.py --exp mfx102094727 --run 12 [--out DIR] [--max-events N]
        [--config prod_config_mfx102094727] [--no-jungfrau] [--runsum]

Output: <out>/<exp>_Run<NNNN>.h5 (default /sdf/data/lcls/ds/mfx/<exp>/hdf5/smalldata). Layout in
``seeded_xas_analysis/INTERFACES.md``. The config file's sha256 and ROI set ids go into
``seeded_xas/*``.
"""
import argparse
import glob
import hashlib
import importlib
import json
import os
import sys
import time
from pathlib import Path

# one thread per MPI rank (the Jungfrau calib and numpy would oversubscribe the node otherwise)
for _v in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
    os.environ.setdefault(_v, '1')

import numpy as np  # noqa: E402

HERE = Path(__file__).resolve().parent


def parse(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('--exp', default=None)
    p.add_argument('--run', type=int, required=True)
    p.add_argument('--out', default=None)
    p.add_argument('--max-events', type=int, default=0)
    p.add_argument('--config', default='prod_config_mfx102094727')
    p.add_argument('--no-jungfrau', action='store_true')
    p.add_argument('--no-seer', action='store_true')
    p.add_argument('--runsum', action='store_true', help='force the full Jungfrau run sum')
    p.add_argument('--batch', type=int, default=200)
    p.add_argument('--xtc-dir', default=None)
    p.add_argument('--all-streams', action='store_true', help='do not restrict DataSource detectors')
    return p.parse_args(argv)


def seer_index(roi, shape):
    """Pixel -> dispersive bin index for the rotated SEER ROI (precomputed once)."""
    r, c = np.indices(shape)
    rc, cc = roi['centre_rc']
    a = np.deg2rad(roi['rot_deg'])
    if roi.get('disp_axis', 'cols') == 'cols':
        du, dv = c - cc, r - rc
    else:
        du, dv = r - rc, c - cc
    u = du * np.cos(a) + dv * np.sin(a)
    v = -du * np.sin(a) + dv * np.cos(a)
    hn, ha = roi['n_disp'] / 2.0, roi['n_across'] / 2.0
    inroi = (np.abs(u) < hn) & (np.abs(v) < ha)
    inbkg = (np.abs(u) < hn) & (np.abs(v - roi['bkg_offset_px']) < ha)
    pix = np.nonzero(inroi.ravel())[0]
    b = np.floor(u.ravel()[pix] + hn).astype(np.int64)
    b = np.clip(b, 0, roi['n_disp'] - 1)
    return dict(pix=pix, bin=b, v=v.ravel()[pix], bkg=np.nonzero(inbkg.ravel())[0],
                n_disp=int(roi['n_disp']))


def box(img, bx):
    (r0, r1), (c0, c1) = bx
    return img[r0:r1, c0:c1]


def sidecar_kind(exp, run):
    hits = glob.glob(f'/sdf/data/lcls/ds/mfx/{exp}/results/shift_*/points/run{run:04d}_points.json')
    for h in sorted(hits, key=os.path.getmtime)[::-1]:
        try:
            return json.load(open(h)).get('kind')
        except Exception:
            pass
    return None


def main(argv=None):
    a = parse(argv)
    sys.path.insert(0, str(HERE))
    if a.config.endswith('.py') or '/' in a.config:
        cp = Path(a.config).resolve()
        sys.path.insert(0, str(cp.parent))
        cfg = importlib.import_module(cp.stem)
    else:
        cfg = importlib.import_module(a.config)
    cfg_path = Path(cfg.__file__)
    cfg_sha = hashlib.sha256(cfg_path.read_bytes()).hexdigest()
    exp = a.exp or cfg.EXPERIMENT
    os.environ.setdefault('PS_SRV_NODES', '2')     # smalldata needs >= 1 SRV core in MPI mode
    from psana import DataSource
    t_start = time.time()
    dsargs = dict(exp=exp, run=a.run, batch_size=a.batch)
    # read only the streams used (IO and calib-constant fetch dominate otherwise)
    want = [cfg.DETS['timing'], cfg.DETS['gasdet'], cfg.DETS['ebeam'], cfg.DETS['zyla'], *cfg.BLD]
    jroi = cfg.jf_rois(a.run)
    kind = sidecar_kind(exp, a.run)
    runsum_full = not a.no_jungfrau and (a.runsum or jroi is None or kind == 'rowland_align')
    if not a.no_jungfrau:
        if runsum_full or not getattr(cfg, 'JF_STREAM_SUBSET', False):
            want.append(cfg.DETS['jungfrau'])          # every module (ROI choice runs, default)
        else:
            # only the streams holding the Rowland-line modules (IO dominates: 1 MB/module/shot)
            want += [f"{cfg.DETS['jungfrau']}_{m}" for m in jroi['module_subset']]
    if not a.no_seer:
        want.append(cfg.DETS['seer'])
    want += ['epicsinfo', 'epics'] + sorted({c for v in cfg.EPICS.values() for c in v})
    if not a.all_streams:
        dsargs['detectors'] = want
    if a.max_events:
        dsargs['max_events'] = a.max_events
    if a.xtc_dir:
        dsargs['dir'] = a.xtc_dir
    ds = DataSource(**dsargs)
    out = Path(a.out or f'/sdf/data/lcls/ds/mfx/{exp}/hdf5/smalldata')
    fname = out / f'{exp}_Run{a.run:04d}.h5'
    smd = ds.smalldata(filename=str(fname), batch_size=a.batch)
    run = next(ds.runs(), None)
    if run is None or not hasattr(run, 'detnames'):      # SRV ranks get a NullRun
        smd.done()
        return
    names = set(run.detnames)

    def det(n):
        try:
            return run.Detector(n) if n in names else None
        except Exception as e:      # pragma: no cover
            print(f'WARN detector {n}: {e}')
            return None

    tim = det(cfg.DETS['timing'])
    bld = {b: det(b) for b in cfg.BLD}
    gas = det(cfg.DETS['gasdet'])
    gas_fields = [f for f in dir(gas.raw) if f.endswith('ENRC')] if gas is not None else []
    eb = det(cfg.DETS['ebeam'])
    jf = None if a.no_jungfrau else det(cfg.DETS['jungfrau'])
    seer = None if a.no_seer else det(cfg.DETS['seer'])
    zy = det(cfg.DETS['zyla'])
    # epicsArch aliases: canonical -> first present name
    ep_names = set()
    try:
        ep_names = {k[0] for k in run.epicsinfo}
    except Exception:
        pass
    epics, ep_map = {}, {}
    for canon, cands in cfg.EPICS.items():
        for c in cands:
            if c in ep_names:
                try:
                    d = run.Detector(c)
                except Exception as e:      # pragma: no cover
                    print(f'WARN epics {c}: {e}')
                    d = None
                if d is not None:
                    epics[canon] = d
                    ep_map[canon] = c
                break
    sroi = cfg.seer_roi(a.run)
    zd = cfg.zyla_dark(a.run)
    zdark = np.load(zd['path']).astype(np.float32) if zd else None
    runsum_full = runsum_full and jf is not None
    app = cfg.JF_PHOTON_EV / 1000.0 * cfg.JF_ADU_PER_KEV
    hb = np.arange(*cfg.JF_HIST_BINS)
    sidx = None
    seg_pos = None
    subset_streams = jf is not None and not runsum_full and getattr(cfg, 'JF_STREAM_SUBSET', False)
    jf_kwa = {'cversion': 0} if subset_streams else {}
    sums = {}
    n_local = 0
    n_zyla_missing = 0
    zyla_maxadu = 0.0
    dg2_ref = []
    t_loop = time.time()
    for evt in run.events():
        n_local += 1
        d = {}
        # timing / event codes
        if tim is not None:
            ec = tim.raw.eventcodes(evt)
            if ec is not None:
                d['timing'] = {f'ec{c}': np.uint8(ec[c]) for c in cfg.EVENT_CODES}
        # BLD
        for b, o in bld.items():
            if o is None:
                continue
            g = {}
            for f in cfg.BLD_FIELDS:
                try:
                    v = getattr(o.raw, f)(evt)
                except Exception:
                    v = None
                if f == 'peakAmplitude':
                    pa = np.full(16, np.nan) if v is None else np.asarray(v, np.float64).ravel()[:16]
                    g['peakAmplitude'] = pa
                    g['peakAmplitudeMax'] = float(np.nanmax(pa)) if np.isfinite(pa).any() else np.nan
                else:
                    g[f] = np.nan if v is None else float(v)
            d[b] = g
        if gas is not None:
            d['gasdet'] = {}
            for f in gas_fields:
                v = getattr(gas.raw, f)(evt)
                d['gasdet'][f] = np.nan if v is None else float(v)
        if eb is not None:
            d['ebeamh'] = {}
            for f in cfg.EBEAM_FIELDS:
                try:
                    v = getattr(eb.raw, f)(evt)
                except Exception:
                    v = None
                d['ebeamh'][f] = np.nan if v is None else float(v)
        # epicsArch (latest value)
        if epics:
            d['epics'] = {}
            for canon, o in epics.items():
                try:
                    v = o(evt)
                    d['epics'][canon] = np.nan if v is None else float(v)
                except (TypeError, ValueError):
                    d['epics'][canon] = np.nan
        # XRT Zyla
        if zy is not None:
            hp = zy.raw.hproj(evt)
            if hp is None:
                n_zyla_missing += 1
                d['xrt'] = {'integral': np.nan, 'max': np.nan, 'proj': np.full(2048, np.nan, np.float32)}
            else:
                hp = np.asarray(hp, np.float32)
                pr = hp - zdark if zdark is not None and zdark.shape == hp.shape else hp
                mx = float(hp.max())
                zyla_maxadu = max(zyla_maxadu, mx)
                d['xrt'] = {'integral': float(pr.sum()), 'max': mx, 'proj': pr.astype(np.float32)}
        # SEER epix100
        if seer is not None and sroi is not None:
            cal = seer.raw.calib(evt)
            if cal is None:
                d['seer'] = {'sum': np.nan, 'bkg': np.nan, 'max': np.nan, 'nsat': -1, 'nd_com': np.nan,
                             'proj': np.full(sroi['n_disp'], np.nan, np.float32)}
            else:
                img = np.asarray(cal, np.float32).reshape(cal.shape[-2:]) if cal.ndim == 3 else np.asarray(cal, np.float32)
                if sidx is None:
                    sidx = seer_index(sroi, img.shape)
                x = img.ravel()
                w = x[sidx['pix']]
                proj = np.bincount(sidx['bin'], weights=w, minlength=sidx['n_disp']).astype(np.float32)
                s = float(w.sum())
                d['seer'] = {'sum': s, 'bkg': float(x[sidx['bkg']].sum()), 'max': float(w.max()),
                             'nsat': int((w > cfg.SEER_NSAT_FRAC * cfg.SEER_FULL_SCALE_ADU).sum()),
                             'nd_com': float((w * sidx['v']).sum() / s) if s > 0 else np.nan,
                             'proj': proj}
                sums['seer_calib'] = sums.get('seer_calib', 0) + img
                dg2 = d.get('MfxDg2BmMon', {}).get('totalIntensityJoules', np.nan)
                if np.isfinite(dg2):
                    if len(dg2_ref) < 500:
                        dg2_ref.append(dg2)
                    if dg2 > np.median(dg2_ref):
                        sums['seer_calib_dg2_above_median'] = sums.get('seer_calib_dg2_above_median', 0) + img
        # Jungfrau
        if jf is not None:
            # with a segment subset the C++ v3 calib mis-shapes its gain mask (psana jungfrau.py
            # comment); the python per-panel path (cversion=0) handles partial segments
            cal = jf.raw.calib(evt, **jf_kwa)
            if cal is None:
                d['jungfrau'] = {'line_sum': np.nan, 'total': np.nan}
            else:
                if runsum_full and n_local % cfg.RUNSUM_EVERY == 1:
                    sums['jungfrau_calib'] = sums.get('jungfrau_calib', 0) + cal.astype(np.float32)
                    sums['jungfrau_n'] = sums.get('jungfrau_n', 0) + 1
                if jroi is not None:
                    g = {}
                    if seg_pos is None:
                        try:
                            segs = list(jf.raw._sorted_segment_inds)
                        except Exception:
                            segs = list(range(cal.shape[0]))
                        seg_pos = {int(sg): i for i, sg in enumerate(segs)}
                        if cal.shape[0] == 32:
                            seg_pos = {i: i for i in range(32)}
                    mods = [m for m in jroi['module_subset'] if m in seg_pos]
                    tot = 0.0
                    msum = []
                    ls = lph = lmx = lsat = 0.0
                    bk = wr = el = 0.0
                    projs = []
                    com_n = com_d = 0.0
                    ax = 0 if jroi.get('dispersive_axis', 'cols') == 'rows' else 1
                    for m in mods:
                        im = cal[seg_pos[m]]
                        s = float(im.sum())
                        msum.append(s)
                        tot += s
                        L = box(im, jroi['line'][m])
                        ls += float(L.sum())
                        lph += float(np.floor(L[L > cfg.JF_PHOTON_THRESHOLD * app] / app + 0.5).sum())
                        lmx = max(lmx, float(L.max()))
                        lsat += float((L > cfg.JF_SAT_KEV).sum())
                        pr = L.sum(axis=1 - ax)
                        projs.append(pr)
                        xs = np.arange(pr.size)
                        com_n += float((pr * xs).sum())
                        com_d += float(pr.sum())
                        for key, acc in (('bkg', 'bk'), ('water', 'wr'), ('elastic', 'el')):
                            if m in jroi.get(key, {}):
                                v = float(box(im, jroi[key][m]).sum())
                                if key == 'bkg':
                                    bk += v
                                elif key == 'water':
                                    wr += v
                                else:
                                    el += v
                        if n_local % cfg.JF_HIST_EVERY == 0:
                            h, _ = np.histogram(L, bins=hb)
                            sums['jungfrau_line_hist'] = sums.get('jungfrau_line_hist', 0) + h
                    g.update(line_sum=ls, line_phot=lph, line_max=lmx, line_nsat=lsat,
                             line_com=com_n / com_d if com_d > 0 else np.nan, bkg_sum=bk,
                             water_sum=wr if jroi.get('water') else np.nan,
                             elastic_sum=el if jroi.get('elastic') else np.nan, total=tot,
                             module_sums=np.array(msum), line_proj=np.concatenate(projs).astype(np.float32))
                    sums['jungfrau_subset_calib'] = sums.get('jungfrau_subset_calib', 0) + cal[[seg_pos[m] for m in mods]].astype(np.float32)
                    d['jungfrau'] = g
                else:
                    d['jungfrau'] = {'total': float(cal.sum()), 'line_sum': np.nan}
        smd.event(evt, d)
    t_evt = time.time() - t_loop
    # per-run sums and provenance
    red = {}

    def reduce(v, op='sum'):
        """Collective over the client ranks; every rank calls it (None = no data here)."""
        if v is not None and not isinstance(v, np.ndarray):
            v = np.asarray(v)
        try:
            return getattr(smd, op)(v)
        except Exception:          # no rank had data: same outcome on every rank
            return None

    for k in ('jungfrau_calib', 'jungfrau_n', 'jungfrau_subset_calib', 'jungfrau_line_hist',
              'seer_calib', 'seer_calib_dg2_above_median'):
        if smd.summary:
            red[k] = reduce(sums.get(k, None))
    if smd.summary:
        nz = reduce(np.array([n_zyla_missing, n_local]))
        zmax = reduce(np.array([zyla_maxadu]), 'max')
        prov = {
            'config_sha256': cfg_sha, 'config_version': cfg.CONFIG_VERSION, 'config_path': str(cfg_path),
            'producer': 'seeded_smd.py', 'jungfrau_roi_set_id': (jroi or {}).get('roi_set_id', 'none'),
            'jungfrau_module_subset': json.dumps((jroi or {}).get('module_subset', [])),
            'seer_roi_set_id': (sroi or {}).get('roi_set_id', 'none'), 'seer_roi': json.dumps(sroi),
            'zyla_dark_run': str((zd or {}).get('run', 'none')), 'epics_map': json.dumps(ep_map),
            'pedestal_runs': json.dumps(cfg.PEDESTAL_RUNS), 'sidecar_kind': str(kind),
            'jf_photon_eV': cfg.JF_PHOTON_EV, 'jf_adu_per_keV': cfg.JF_ADU_PER_KEV,
            'jf_photon_threshold': cfg.JF_PHOTON_THRESHOLD,
        }
        summ = {'seeded_xas': prov}
        if nz is not None:
            summ['seeded_xas']['zyla_missing'] = int(nz[0])
            summ['seeded_xas']['n_events_rank_total'] = int(nz[1])
        if zmax is not None:
            summ['seeded_xas']['zyla_max_adu_run'] = float(np.asarray(zmax).ravel()[0])
        sm = {k: v for k, v in red.items() if v is not None}
        if sm:
            summ['Sums'] = sm
        if 'jungfrau_line_hist' in sm:
            summ['Sums']['jungfrau_line_hist_edges'] = hb
        smd.save_summary(summ)
    smd.done()
    if smd.summary and ds.unique_user_rank():
        print(f'seeded_smd: run {a.run} -> {fname}; events loop {t_evt:.1f} s on this rank '
              f'({n_local} events); total {time.time() - t_start:.1f} s; epics {ep_map}')


if __name__ == '__main__':
    main()
