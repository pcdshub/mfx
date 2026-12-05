"""x.basic_xanes(): the 51-point XANES grid with no guards, any sample, beam mode or DCCM state.

DCCM OUT (pink, seeded or SASE): SET1 = grid energy at each point (coupled seed control moves the seed
crystal with it). DCCM IN: the DCCM goes to E - DCCM offset (accepted this shift, else 0) and SET1 = E
(no subscan). One free-running DAQ run; points CSV with host times; Ctrl-C ends the run and puts SET1 back.
The true energy comes offline from the XRT spectrometer (DCCM out) or the DCCM offset (DCCM in).
"""
import csv
import time

from .requests import VernierRequest
from .scan import DaqRun, xanes_points


def d29_grid():
    return [float(p.e_real if p.e_real is not None else p.e_dccm) for p in xanes_points()]


def _f_th(e_eV):
    """mfx/xrt_spec.py park formula without offset (deg); slope 6.69 deg/keV at 7.1 keV."""
    E = e_eV / 1000.0
    return 140.0 - 21.2 * E + 1.02 * E * E


class XrtTracker:
    """Relative XRT tracking: the axes move by the change of the park formula from e_ref (where the XRT is now),
    so the present alignment is kept. track='th' (crystal only), 'all' (th, tth = 2 dth, camy)."""

    def __init__(self, xrt, track, e_ref):
        self.h, self.track, self.e_ref = xrt.hxrsss, track, float(e_ref)
        self.th0, self.tth0, self.cy0 = self.h.th.position, self.h.tth.position, self.h.camy.position

    def goto(self, e_eV, timeout=60.0):
        dth = _f_th(e_eV) - _f_th(self.e_ref)
        sts = [self.h.th.move(self.th0 + dth, wait=False)]
        if self.track == 'all':
            sts.append(self.h.tth.move(self.tth0 + 2 * dth, wait=False))
            sts.append(self.h.camy.move(self.cy0 - 0.111 * (e_eV - self.e_ref) / 1000.0, wait=False))
        for st in sts:
            st.wait(timeout=timeout)
        return self.h.th.position

    def restore(self):
        sts = [self.h.th.move(self.th0, wait=False)]
        if self.track == 'all':
            sts += [self.h.tth.move(self.tth0, wait=False), self.h.camy.move(self.cy0, wait=False)]
        for st in sts:
            st.wait(timeout=120.0)


def basic_xanes(x, grid=None, dwell=3.0, settle=0.5, record=True, approach_eV=1.0, dccm=None,
                track=None, e_ref=None):
    """dccm: None follows the DCCM state; True/False forces moving / not moving the DCCM.
    track: None/False = XRT parked (no tracking); 'th' = crystal angle follows the energy; 'all' = crystal,
    camera angle and camera Y follow. Relative to where the XRT is now, which must be set for e_ref
    (default: the first grid energy). The XRT goes back to its start position at the end."""
    d = x.dev
    grid = [float(e) for e in (d29_grid() if grid is None else grid)]
    st = d.dccm_state()
    move_dccm = (st == 'IN') if dccm is None else bool(dccm)
    off = 0.0
    try:
        acc = x.rec.accepted('dccm_offset')
        off = float(acc['value']) if acc else 0.0
    except Exception:
        off = 0.0
    vr = VernierRequest(d, d.clock)
    set1_0 = vr.get()
    print(f"basic XANES: {len(grid)} points {grid[0]:.1f}-{grid[-1]:.1f} eV, {dwell:g} s; DCCM {st}"
          + (f" (DCCM moves, offset {off:+.2f} eV)" if move_dccm else " (SET1 only)")
          + f"; sample {x.settings.sample}; beam {x.settings.beam_mode}; SET1 now {set1_0}")
    trk = None
    if track:
        if track not in ('th', 'all', True):
            raise ValueError("track must be None, 'th' or 'all'")
        trk = XrtTracker(d.xrt, 'th' if track is True else track, grid[0] if e_ref is None else e_ref)
        print(f"XRT tracking '{trk.track}' from th {trk.th0:.4f} deg at {trk.e_ref:.1f} eV "
              f"({(_f_th(grid[-1]) - _f_th(grid[0])):+.3f} deg over the grid)")
    daq = DaqRun(d, d.clock, printer=print)
    rows, run, status = [], None, 'failed'
    try:
        run = daq.begin(record)
        vr.write(grid[0] - approach_eV, settle_s=0.0)
        for i, e in enumerate(grid):
            m = d.move_dccm(e - off) if move_dccm else {}
            th = trk.goto(e) if trk else ''

            w = vr.write(e, settle_s=settle)
            t0 = time.time()
            time.sleep(dwell)
            t1 = time.time()
            rows.append(dict(point=i, e_req_eV=e, set1_rbv_eV=vr.get(),
                             dccm_sp_eV=(e - off) if move_dccm else '',
                             dccm_rbv_eV=m.get('rbv_eV', '') if m else '',
                             t_write=w.get('t_move_start', ''), xrt_th_deg=th, t_dwell_start=t0, t_dwell_end=t1))
            print(f"  {i + 1:2d}/{len(grid)}  {e:.2f} eV")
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
        if trk:
            try:
                trk.restore()
            except Exception as ex:
                print(f"WARNING XRT not returned to th {trk.th0}: {ex!r}")
    name = f"run{run:04d}" if isinstance(run, int) else time.strftime('norec_%Y%m%dT%H%M%S')
    out = x.shift_dir / 'points' / f"basic_xanes_{name}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, 'w', newline='') as f:
        wr = csv.DictWriter(f, fieldnames=['point', 'e_req_eV', 'set1_rbv_eV', 'dccm_sp_eV', 'dccm_rbv_eV',
                                           't_write', 'xrt_th_deg', 't_dwell_start', 't_dwell_end'])
        wr.writeheader()
        wr.writerows(rows)
    msg = (f"basic XANES {name}: {status}; {len(rows)}/{len(grid)} points {grid[0]:.1f}-{grid[-1]:.1f} eV, "
           f"{dwell:g} s, DCCM {st}{' moved' if move_dccm else ''}, sample {x.settings.sample}, "
           f"beam {x.settings.beam_mode}, XRT {'tracking ' + trk.track if trk else 'parked'}; points {out}")
    x.log(msg)
    return dict(run=run, status=status, csv=str(out), n=len(rows))
