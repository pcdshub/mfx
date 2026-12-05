"""Seeded XANES without the DCCM (pink seeded beam): step SET1 over a grid, one free-running DAQ run.

Coupled seed control: SET1 moves the electron energy and the seed crystal together, so each SET1
request is one seeded energy. No DCCM, no subscan, no K change. The true energy per shot comes from the
XRT spectrometer (Fe foil OUT on the XRT wheel); the signal is the Rowland epix100_0 ROI / I0.

In mfx3:
    exec(open('scripts/seeded_xas/pink_seeded_xanes.py').read())
    pink_seeded_xanes(x)                                  # D29 grid as SET1 requests, 3 s per point
    pink_seeded_xanes(x, grid=np.arange(7100, 7130.1, 1), dwell=5)
    pink_seeded_xanes(x, record=False)                    # dry pass, no DAQ recording

Writes results/shift_<id>/points/pink_xanes_run<NNNN>.csv: one row per point (SET1 request and readback,
dwell start/end host time), for assigning shots offline. Ctrl-C ends the DAQ run and puts SET1 back.
Needs the vernier lock (x.first_use_vernier() passed this shift).
"""
import csv
import time

import numpy as np

from mfx.seeded_xas.requests import VernierRequest
from mfx.seeded_xas.scan import DaqRun, xanes_points


def _d29_grid():
    try:
        return [float(p.e_real if p.e_real is not None else p.e_dccm) for p in xanes_points()]
    except Exception:
        return list(np.r_[np.arange(7085, 7100.1, 5), np.arange(7105, 7109.1, 1), np.arange(7110, 7117.1, 0.5),
                          np.arange(7118, 7140.1, 1), np.arange(7145, 7160.1, 5)])


def pink_seeded_xanes(x, grid=None, dwell=3.0, settle=0.5, record=True, approach_eV=1.0):
    d = x.dev
    grid = [float(e) for e in (_d29_grid() if grid is None else grid)]
    st = d.dccm_state()
    if st == 'IN':
        print("WARNING DCCM reads IN: this scan is meant for pink seeded beam (DCCM OUT)")
    vr = VernierRequest(d, d.clock)
    set1_0 = vr.get()
    print(f"pink seeded XANES: {len(grid)} points {grid[0]:.1f}-{grid[-1]:.1f} eV (SET1 requests), "
          f"{dwell:g} s each (~{len(grid) * (dwell + settle + 1.5) / 60:.1f} min); SET1 now {set1_0}; DCCM {st}")
    daq = DaqRun(d, d.clock, printer=print)
    rows, run = [], None
    try:
        run = daq.begin(record)
        vr.write(grid[0] - approach_eV, settle_s=settle)          # approach from below
        for i, e in enumerate(grid):
            w = vr.write(e, settle_s=settle)
            t0 = time.time()
            time.sleep(dwell)
            t1 = time.time()
            rows.append(dict(point=i, set1_req_eV=e, set1_rbv_eV=vr.get(), t_write=w.get('t_move_start', ''),
                             t_dwell_start=t0, t_dwell_end=t1))
            print(f"  {i + 1:2d}/{len(grid)}  SET1 {e:.2f} eV")
        status = 'complete'
    except KeyboardInterrupt:
        status = 'aborted (Ctrl-C)'
    except Exception as ex:
        status = f'failed: {type(ex).__name__}: {ex}'
    finally:
        try:
            daq.end()
        except Exception as ex:
            print(f"WARNING DAQ end: {ex!r}; end the run from the DAQ GUI")
        try:
            vr.write(set1_0, settle_s=0.0)
        except Exception as ex:
            print(f"WARNING SET1 not restored to {set1_0}: {ex!r}")
    name = f"run{run:04d}" if isinstance(run, int) else time.strftime('norec_%Y%m%dT%H%M%S')
    out = x.shift_dir / 'points' / f"pink_xanes_{name}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=['point', 'set1_req_eV', 'set1_rbv_eV', 't_write', 't_dwell_start',
                                          't_dwell_end'])
        w.writeheader()
        w.writerows(rows)
    msg = (f"pink seeded XANES {name}: {status}; {len(rows)}/{len(grid)} points, SET1 {grid[0]:.1f}-{grid[-1]:.1f} eV, "
           f"{dwell:g} s, DCCM {st}, sample {x.settings.sample}; points {out}")
    x.log(msg)
    return dict(run=run, status=status, csv=str(out), n=len(rows))
