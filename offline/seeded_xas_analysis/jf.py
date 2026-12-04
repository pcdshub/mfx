"""
PA-JF: Jungfrau photonization, line-ROI finder from a run sum, pedestal provenance.

Line-ROI tool (for ROI v0 on phase P and v1 at S8)::

    python -m seeded_xas_analysis.jf find-roi <smalldata.h5 | sum.npy> [--key Sums/jungfrau_calib]
        [--modules 0,1,...] [--half-width 6] [--out roi.json]

prints the module subset, a line box per module and the ROI-table snippet for the producer config.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional

import numpy as np

PHOTON_EV = 6404.0            # Fe Ka1 (OPEN 4: Ka1 or Kb; Kb 7058 eV)
JF_ADU_PER_KEV = 1.0          # jungfrau calib is in keV in psana2 (ASSUMED; check on S8)
PHOTON_THRESHOLD = 0.5        # in photons


def adu_per_photon(photon_eV: float = PHOTON_EV, adu_per_keV: float = JF_ADU_PER_KEV) -> float:
    return photon_eV / 1000.0 * adu_per_keV


def photonize(calib_roi: np.ndarray, app: float, threshold: float = PHOTON_THRESHOLD) -> float:
    """Photon count in an ROI: pixels above ``threshold`` photons are rounded to integer photons
    (floor(x / app + 0.5)), pixels below count 0."""
    x = np.asarray(calib_roi, np.float32) / app
    x = x[x > threshold]
    return float(np.floor(x + 0.5).sum())


def find_line_roi(img: np.ndarray, modules: Optional[List[int]] = None, n_modules: int = 4,
                  half_width: int = 6, bkg_gap: int = 4) -> Dict[str, Any]:
    """Locate the Rowland emission line on a summed calib image (nseg, 512, 1024) or 2D.
    Brightest ``n_modules`` modules (or ``modules``), then per module the dispersive axis is the
    one along which the line extends (largest projected variance); the line centre is the peak
    of the projection across it. Returns {module_subset, rois {m: {axis, centre_px, line [[r0,r1],[c0,c1]],
    bkg [[...]], peak, snr}}, roi_table_entry}."""
    a = np.asarray(img, float)
    if a.ndim == 2:
        a = a[None]
    a = np.nan_to_num(a)
    flat = a.reshape(a.shape[0], -1)
    hi = np.percentile(flat, 99.9, axis=1)[:, None]
    tot = np.minimum(flat, np.where(hi > 0, hi, np.inf)).sum(1)   # hot pixels clipped
    if modules is None:
        modules = [int(i) for i in np.argsort(tot)[::-1][:n_modules] if tot[i] > 0]
    rois = {}
    for m in modules:
        im = a[m]
        hi = np.percentile(im, 99.9)
        im = np.minimum(im, hi) if hi > 0 else im           # hot pixels do not set the line
        prow, pcol = im.sum(1), im.sum(0)       # projections onto rows / columns
        # the line runs along one axis: the projection across it is peaked
        pk_r = (prow.max() - np.median(prow)) / (np.std(prow) + 1e-12)
        pk_c = (pcol.max() - np.median(pcol)) / (np.std(pcol) + 1e-12)
        if pk_r >= pk_c:     # line along columns at a fixed row band; dispersive axis = columns
            c = int(np.argmax(prow))
            lo, hi = max(0, c - half_width), min(im.shape[0], c + half_width + 1)
            line = [[lo, hi], [0, im.shape[1]]]
            blo = min(im.shape[0], hi + bkg_gap)
            bkg = [[blo, min(im.shape[0], blo + (hi - lo))], [0, im.shape[1]]]
            axis, snr = 'cols', float(pk_r)
        else:
            c = int(np.argmax(pcol))
            lo, hi = max(0, c - half_width), min(im.shape[1], c + half_width + 1)
            line = [[0, im.shape[0]], [lo, hi]]
            blo = min(im.shape[1], hi + bkg_gap)
            bkg = [[0, im.shape[0]], [blo, min(im.shape[1], blo + (hi - lo))]]
            axis, snr = 'rows', float(pk_c)
        rois[int(m)] = dict(dispersive_axis=axis, centre_px=c, line=line, bkg=bkg,
                            module_total=float(tot[m]), peak_snr=round(snr, 2))
    entry = dict(module_subset=[int(m) for m in modules],
                 line={int(m): r['line'] for m, r in rois.items()},
                 bkg={int(m): r['bkg'] for m, r in rois.items()})
    return dict(module_subset=[int(m) for m in modules], rois=rois, roi_table_entry=entry)


def pedestal_check(calib_rec: Optional[Dict[str, Any]], darks: Dict[str, int], run: int,
                   detector: str = 'jungfrau') -> Dict[str, Any]:
    """Pedestal provenance (PA-JF): a dark run of this shift must exist for the detector and be
    earlier than the run. Fails otherwise ('pedestal older than this shift' or missing)."""
    d = darks.get(detector)
    ok = d is not None and int(d) < int(run)
    reason = '' if ok else ('no dark run logged this shift' if d is None else
                            f'dark run {d} not before run {run}')
    return dict(detector=detector, pedestal_run=d, ok=bool(ok), reason=reason)


def _main(argv=None):
    p = argparse.ArgumentParser(prog='seeded_xas_analysis.jf')
    sub = p.add_subparsers(dest='cmd', required=True)
    f = sub.add_parser('find-roi')
    f.add_argument('path')
    f.add_argument('--key', default=None)
    f.add_argument('--modules', default=None)
    f.add_argument('--n-modules', type=int, default=4)
    f.add_argument('--half-width', type=int, default=6)
    f.add_argument('--out', default=None)
    a = p.parse_args(argv)
    if a.path.endswith('.npy'):
        img = np.load(a.path)
    else:
        import h5py
        with h5py.File(a.path, 'r') as h:
            keys = [a.key] if a.key else ['Sums/jungfrau_calib', 'jungfrau/run_sum',
                                          'Sums/jungfrau_calib_thresADU5', 'Sums/jungfrau_calib_max']
            k = next((k for k in keys if k in h), None)
            if k is None:
                print('FAIL no Jungfrau run sum in', a.path, '(tried', keys, ')')
                return 1
            img = h[k][()]
            print('using', k, img.shape)
    mods = [int(x) for x in a.modules.split(',')] if a.modules else None
    res = find_line_roi(img, modules=mods, n_modules=a.n_modules, half_width=a.half_width)
    txt = json.dumps(res, indent=1)
    print(txt)
    if a.out:
        with open(a.out, 'w') as fh:
            fh.write(txt)
    return 0


if __name__ == '__main__':
    sys.exit(_main())
