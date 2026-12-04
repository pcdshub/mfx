"""Tier 3 on archived mfx102095027 smalldata made by seeded_smd.py (not a pytest file; run by hand).

    python offline/tests/tier3_archived.py <smd.h5> [<smd.h5> ...]

Per file: PA0 fields (T3.1), run_common timing per stage, PA2 on the real data, then T3.3:
a synthetic +1-event shift on DG1 must be flagged; DG1 and DG2 shifted by the same lag flag the JF.
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

import h5py
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seeded_xas_analysis.common import run_common  # noqa: E402


def shift_ds(h, key, lag):
    a = h[key][()]
    out = np.full(a.shape, np.nan)
    out[lag:] = a[:-lag]
    h[key][...] = out


def summarize(rd):
    m = {d['bld_name']: (d['r0'], d['best_lag'], d['alarm'], d['lag_shots'], d['bykik_drops'])
         for d in rd.lags.get('monitors', [])}
    return dict(n=rd.pa0['n_events'], complete=rd.pa0['complete_frac'], missing=rd.pa0['missing'],
                seer_frac=rd.pa0['seer_frac'], n_ec162=rd.pa0['n_ec162'],
                epics=rd.pa0['epics_aliases'], gasdet=rd.pa0['gasdet_channels'], lags=m,
                jf_off=rd.lags.get('jf_off'), tags=rd.tags, timing=rd.timing)


def main(paths):
    out = {}
    for p in paths:
        p = Path(p)
        run = int(p.stem.split('Run')[1][:4])
        exp = p.stem.split('_Run')[0]
        tmp = Path(tempfile.mkdtemp(dir='/lscratch/lbgee/tmp/opencode'))
        t = time.time()
        rd = run_common(exp, run, smd_path=p, results_root=tmp / 'none', out_dir=tmp / 'out')
        res = {'real': summarize(rd), 'wall_s': round(time.time() - t, 2)}
        jfk = 'jungfrau/line_sum'
        with h5py.File(p) as h:
            has_jf = jfk in h and np.isfinite(h[jfk][()]).any()
        if has_jf:
            for name, keys in (('dg1_plus1', ['MfxDg1BmMon/totalIntensityJoules']),
                               ('dg1_dg2_plus1', ['MfxDg1BmMon/totalIntensityJoules',
                                                  'MfxDg2BmMon/totalIntensityJoules'])):
                q = tmp / f'{name}.h5'
                # copy the joined file and its parts (virtual datasets) -> materialize instead
                with h5py.File(p) as src, h5py.File(q, 'w') as dst:
                    def cp(n, o):
                        if isinstance(o, h5py.Dataset):
                            dst.create_dataset(n, data=o[()])
                    src.visititems(cp)
                with h5py.File(q, 'r+') as h:
                    for k in keys:
                        shift_ds(h, k, 1)
                rd2 = run_common(exp, run, smd_path=q, results_root=tmp / 'none', write=False)
                res[name] = summarize(rd2)
        out[str(p)] = res
        shutil.rmtree(tmp, ignore_errors=True)
    for k, v in out.items():
        print(k)
        for kk, vv in v.items():
            print("  ", kk, json.dumps(vv, default=str))


if __name__ == '__main__':
    main(sys.argv[1:])
