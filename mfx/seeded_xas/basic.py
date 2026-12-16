"""x.basic_xanes(): the 51-point XANES grid, any sample, beam mode or DCCM state; the only guard is the run length
(estimated, against the 8.5 min Jungfrau file limit, before anything moves).

DCCM OUT (pink, seeded or SASE): SET1 = grid energy at each point (coupled seed control moves the seed
crystal with it). DCCM IN: the DCCM goes to E - DCCM offset (accepted this shift, else 0) and SET1 = E
(no subscan). One free-running DAQ run; points CSV with host times; Ctrl-C ends the run and puts SET1 back.
The true energy comes offline from the XRT spectrometer: the SASE spectrum (DCCM out) or the mono line (DCCM in,
shot by shot through the quadratic XRT map), so the shots during the ~1.2-2 s moves between points are binned
by their XRT energy too; the DCCM offset gives the axis without the XRT.
"""
import csv
import math
import time

from .requests import VernierRequest
from .scan import DaqRun, xanes_points


def dccm_from_below(d, target, back=1.0, last=None):
    """DCCM to target always from below (hysteresis): via target - back unless the last setpoint is already
    below target. Returns the move_dccm dict of the final move."""
    if last is None or not (last < target - 1e-3):
        d.move_dccm(target - back)
    return d.move_dccm(target)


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


def xrt_tracker(x, track, e_ref, what='scan'):
    """Optional XRT spectrometer tracking for any scan: track=None (the default) = XRT parked; 'th' = the crystal
    angle follows the energy; 'all' = crystal, camera tth (2 dth) and camy. Relative to e_ref, the energy the XRT is
    aligned for now (XrtTracker). Returns the tracker or None (off, or the XRT locked by profile xrt_locked)."""
    if not track:
        return None
    if track not in ('th', 'all', True):
        raise ValueError("track must be None, 'th' or 'all'")
    if getattr(x.profile, 'xrt_locked', False):
        print(f"{what}: XRT locked (profile xrt_locked): no XRT tracking, the arm stays put")
        return None
    trk = XrtTracker(x.dev.xrt, 'th' if track is True else track, e_ref)
    print(f"{what}: XRT tracking '{trk.track}' from th {trk.th0:.4f} deg at {trk.e_ref:.1f} eV")
    return trk


def tfs_to(x, e_eV, back=None):
    """TFS stage to the tracked focus for e_eV (true eV; needs this shift's x.tfs_anchor), from below; returns z."""
    p = x.profile
    stage = x.dev.tfs.translation
    z = tfs_target(p, float(e_eV))
    lo, hi = p.tfs_stage_range_mm
    b = float(p.tfs_track_backlash_mm if back is None else back)
    if not lo + b <= z <= hi - b:
        raise ValueError(f"TFS target {z:.1f} mm for {float(e_eV):.1f} eV is outside the stage range {lo}-{hi} mm")
    if float(stage.position) >= z - 1e-3:
        stage.mv(z - b, wait=True, timeout=120)
    stage.mv(z, wait=True, timeout=120)
    return float(stage.position)


PICKER_BLADE_PV = 'MFX:DIA:MMS:07:READ_DF'     # pcdsdevices PulsePicker.blade: 0 OPEN, 1/2 CLOSED
MOTOR_MOVE_TIMEOUT_S = 120.0     # rowland_scan / seer_scan: one move (a stuck axis must not hang the scan forever)


class AmiReader:
    """Reads AMI PvExport PVs: Channel Access if it connects, else PV Access (p4p) directly to the AMI export host
    (profile ami_export_pva_hosts; the hutch CA search does not reach the DRP network, 12-11). mean(pvs, dwell):
    average of the exported values sampled every 0.2 s over dwell s (each export is already an N-shot mean)."""

    def __init__(self, x, test_pv):
        self.mode, self.ctx = None, None
        self.dev = getattr(x, 'dev', None)
        if getattr(self.dev, 'world', None) is not None:       # simulator: its AMI PVs live in the sim world
            self.mode = 'sim'
            return
        try:
            import epics
            if epics.caget(test_pv, timeout=1.5) is not None:
                self.mode = 'ca'
                self._ca = epics
                return
        except Exception:
            pass
        try:
            from p4p.client.thread import Context
            hosts = getattr(x.profile, 'ami_export_pva_hosts', 'drp-srcf-mon006')
            self.ctx = Context('pva', conf={'EPICS_PVA_ADDR_LIST': hosts, 'EPICS_PVA_AUTO_ADDR_LIST': 'NO'},
                               useenv=False)
            float(self.ctx.get(test_pv, timeout=3.0))
            self.mode = 'pva'
        except Exception as e:
            self.err = f"{type(e).__name__}: {e}"
            self.mode = None

    def get(self, pv):
        try:
            if self.mode == 'sim':
                return _f(self.dev.get(pv))
            if self.mode == 'ca':
                return _f(self._ca.caget(pv, timeout=1.0))
            if self.mode == 'pva':
                return _f(self.ctx.get(pv, timeout=1.0))
        except Exception:
            pass
        return float('nan')

    def mean(self, pvs, dwell):
        import numpy as np
        t_end = time.time() + float(dwell)
        acc = {pv: [] for pv in pvs}
        while True:
            for pv in pvs:
                v = self.get(pv)
                if v == v:
                    acc[pv].append(v)
            if time.time() >= t_end:
                break
            time.sleep(0.2)
        return {pv: (float(np.mean(v)) if v else float('nan'), len(v)) for pv, v in acc.items()}


def tfs_target(profile, e_eV, anchor=None):
    """TFS stage z (mm) that keeps the focus on the sample at e_eV: the model track (profile.tfs_track, lenses
    4, 5, 6, no prefocus, about -1.25 mm/eV) shifted to pass through the measured anchor (E, z)."""
    a = anchor or getattr(profile, 'tfs_focus_anchor', None)
    if not a:
        raise ValueError("no TFS focus anchor this shift: focus scan on the sample, then x.tfs_anchor(E, z)")
    e0, z0 = float(a[0]), float(a[1])
    return z0 + _model_z(profile, e_eV) - _model_z(profile, e0)


def _model_z(profile, e_eV):
    """Model stage z: the tabulated track inside its range; outside it the thin-lens law (focal length ~ E^2)
    continued from the nearest end with that end's slope (EXAFS energies beyond 7160 eV)."""
    from .profile import tfs_model_z
    pts = sorted(profile.optics.tfs_track)
    e = float(e_eV)
    (ea, za), (eb, zb) = pts[0], pts[1]
    (ey, zy), (ez, zz) = pts[-2], pts[-1]
    if e > ez:
        f = -(zz - zy) / (ez - ey) * ez / 2.0          # mm: dz/dE = -2 f / E
        return zz - f * ((e / ez) ** 2 - 1.0)
    if e < ea:
        f = -(zb - za) / (eb - ea) * ea / 2.0
        return za - f * ((e / ea) ** 2 - 1.0)
    return tfs_model_z(profile, e)


def defocus_um(dz_mm, w0_um=2.0, conv_mrad=0.175):
    """Expected FWHM (um) at dz_mm from the focus (12-06 report 3.1: 0.15-0.20 mrad convergence, ~2 um waist)."""
    return (w0_um ** 2 + (conv_mrad * dz_mm) ** 2) ** 0.5


class TfsTracker:
    """Moves the TFS translation stage with the energy during a scan (lenses never move), FLY style (PI 12-11):
    the stage goes to the first target once (waited for, approached in the scan's direction), then at every point
    the new target is sent WITHOUT waiting, at the same time as the DCCM/SET1 moves. The stage (2-4 mm/s) needs
    ~0.14 mm/s on the 0.5 eV grid, so it is always there before the dwell; nothing waits for it. All moves go one
    way (z falls as E rises), so no backlash moves. Depth of focus ~+-30 mm: a few 0.1 mm of lag is irrelevant.
    The readback at each dwell start goes to the points CSV. The stage goes back to its start position at the end.
    Picker / transmission are read at each point (no wait) and reported if changed."""

    def __init__(self, d, profile, grid, anchor=None, clamp=False):
        self.d, self.p = d, profile
        self.stage = d.tfs.translation
        self.anchor = anchor or profile.tfs_focus_anchor
        self.back = float(profile.tfs_track_backlash_mm)
        self.z0 = float(self.stage.position)
        raw = [tfs_target(profile, e, self.anchor) for e in grid]
        lo, hi = profile.tfs_stage_range_mm
        bad = [(e, z) for e, z in zip(grid, raw) if not (lo + self.back <= z <= hi - self.back)]
        self.clamped = []
        if bad and not clamp:
            raise ValueError(f"TFS track leaves the stage range {lo}-{hi} mm: "
                             + ', '.join(f"{e:.1f} eV -> {z:.1f} mm" for e, z in bad[:4]))
        self.targets = [min(max(z, lo + self.back), hi - self.back) for z in raw]
        for e, zr, zc in zip(grid, raw, self.targets):
            if abs(zr - zc) > 1e-6:
                self.clamped.append((e, zr, zc, defocus_um(zr - zc)))
        self.dead = 0.05                         # mm: below this no new command is sent
        self.down = self.targets[-1] <= self.targets[0]      # scan direction of the stage
        self.last = None
        self.n_moves = 0
        self.events = []
        self._pp0 = None

    def plan(self):
        n, last = 0, self.targets[0]
        for z in self.targets[1:]:
            if abs(z - last) > self.dead:
                n, last = n + 1, z
        return n

    def _mv(self, z):
        self.stage.mv(float(z), wait=True, timeout=120)

    def _send(self, z):
        """Non-blocking setpoint (new target replaces a move in progress)."""
        try:
            self.stage.move(float(z), wait=False)
        except TypeError:
            self.stage.move(float(z))
        except Exception:
            try:
                self.stage.user_setpoint.put(float(z), wait=False)
            except Exception as e:
                self.events.append(f"stage command {z:.1f} failed: {e!r}")

    def start(self):
        """Once, before the scan: to the first target, approached in the scan's direction, waited for."""
        z = self.targets[0]
        pre = z + self.back if self.down else z - self.back
        self._mv(pre)
        self._mv(z)
        self.last = z
        try:
            self._pp0 = self.d.pp_state()
        except Exception:
            self._pp0 = None

    def goto(self, e_eV, i):
        """Send point i's target (no wait). Returns the readback now (mm)."""
        if self.last is None:
            self.start()
        zt = self.targets[i]
        if abs(zt - self.last) > self.dead:
            self._send(zt)
            self.last = zt
            self.n_moves += 1
        return float(self.stage.position)

    def check(self, e_eV):
        """Cheap per-point check (no wait): pulse picker state change, low transmission."""
        d, p = self.d, self.p
        try:
            st = d.pp_state()
        except Exception:
            st = None
        if st is not None and str(st).upper() != 'OPEN' and str(self._pp0).upper() == 'OPEN':
            ok = d.pp_open(who='basic_xanes TFS tracking')
            self.events.append(f"{e_eV:.1f} eV: pulse picker read {st}, reopened {'OK' if ok else 'FAILED'}")
            print(f"\n\033[1;31mTFS tracking: pulse picker read {st} at {e_eV:.1f} eV; "
                  f"{'reopened' if ok else 'COULD NOT REOPEN'}\033[0m")
        try:
            t = float(d.att_T())
            if t < p.att_mfx_open_min:
                self.events.append(f"{e_eV:.1f} eV: transmission {t:.3f}")
        except Exception:
            pass

    def restore(self):
        cur = float(self.stage.position)
        if abs(cur - self.z0) > 0.01:
            if not (cur < self.z0 - 1e-3):
                self._mv(self.z0 - self.back)
            self._mv(self.z0)


def beam_check(x, what='scan'):
    """Before a recorded scan: the MFX pulse picker must read OPEN and the gas detector must show beam.
    12-06 run 51: a full basic_xanes ran with the picker closed after a TFS stage move (TFS code closes it, D75).
    Closed picker: asks 'open' (opens it with mfx_pulsepicker.open()), 'go' (scan anyway) or anything else (abort).
    Returns True to go on."""
    d, p = x.dev, x.profile
    msgs = []
    try:
        blade = d.get(PICKER_BLADE_PV)
    except Exception:
        blade = None
    closed = blade is not None and str(blade).strip().upper() not in ('0', '0.0', 'OPEN')
    try:
        gd = float(d.get(p.gas_detector_pv))
    except Exception:
        gd = float('nan')
    if gd == gd and gd < p.gd_min_mJ:
        msgs.append(f"gas detector {gd:.3f} mJ < {p.gd_min_mJ} mJ: no FEL beam")
    dg1 = float('nan')
    if not msgs and not closed:
        try:                                        # 12-06 notch runs: FEL on, DG1 at its pedestal (beam not in the hutch)
            rd = d.read_mean(p.throughput_monitors['DG1'], p.gas_detector_pv, 1.0)
            dg1 = float(rd.get('signal'))
        except Exception:
            dg1 = float('nan')
        lim = float(p.dg1_pedestal) + float(p.beam_min_above_pedestal)
        if dg1 == dg1 and dg1 < lim:
            msgs.append(f"DG1 reads {dg1:.0f} (pedestal ~{p.dg1_pedestal:.0f}, need > {lim:.0f}): the beam does not "
                        f"reach DG1. Check stoppers, the pulse picker, YAGs in (XRT-YAG1, DG1/DG2 YAG), attenuators, "
                        f"DCCM pointing")
    if closed:
        msgs.append(f"PULSE PICKER CLOSED ({PICKER_BLADE_PV} = {blade}); a TFS lens/stage move closes it (D75)")
    if not msgs:
        print(f"beam check: pulse picker {'OPEN' if blade is not None else 'unread'}, gas detector {gd:.3f} mJ"
              + (f", DG1 {dg1:.0f}" if dg1 == dg1 else ''))
        return True
    bar = '!' * 78
    print(f"\033[1;31m{bar}\n" + '\n'.join('!!! ' + m for m in msgs) + f"\n{bar}\033[0m")
    ask = getattr(x, '_ask', input)
    ans = str(ask(f"{what}: type 'open' to open the pulse picker, 'go' to run anyway, Enter to abort: ")).strip().lower()
    if ans == 'open' and closed:
        try:
            from mfx.db import mfx_pulsepicker
            mfx_pulsepicker.open(wait=True)
            print("pulse picker opened")
            return True
        except Exception as e:
            print(f"FAIL opening the pulse picker: {e!r}")
            return False
    return ans in ('go', 'open')


def basic_xanes(x, grid=None, dwell=3.0, settle=0.5, record=True, approach_eV=1.0, dccm=None,
                track=None, e_ref=None, seed_follow=True, check_beam=True, tfs=None, tfs_clamp=False, max_minutes=None):
    """dccm: None follows the DCCM state; True/False forces moving / not moving the DCCM.
    max_minutes: None = the Jungfrau run limit (sase_dccm.RUN_LIMIT_MIN, 8.5 min); a recorded run estimated longer
    is refused before anything moves (sase_dccm.xanes_time: dwell + measured step overheads + run start).
    track: None/False = XRT parked (no tracking); 'th' = crystal angle follows the energy; 'all' = crystal,
    camera angle and camera Y follow. Relative to where the XRT is now, which must be set for e_ref
    (default: the first grid energy). The XRT goes back to its start position at the end.
    tfs: None = profile.tfs_track_scans; True = the TFS stage keeps the focus on the sample (needs this shift's
    x.tfs_anchor(E, z)); False = stage fixed. The stage goes back to its start position at the end."""
    d = x.dev
    grid = [float(e) for e in (d29_grid() if grid is None else grid)]
    if isinstance(dwell, (list, tuple)):
        if len(dwell) != len(grid):
            raise ValueError(f"dwell list has {len(dwell)} entries for {len(grid)} points")
        dws = [float(v) for v in dwell]
        dstr = f"{min(dws):g}-{max(dws):g}"
    else:
        dws = [float(dwell)] * len(grid)
        dstr = f"{float(dwell):g}"
    st = d.dccm_state()
    move_dccm = (st == 'IN') if dccm is None else bool(dccm)
    off = 0.0
    try:
        acc = x.rec.accepted('dccm_offset')
        off = float(acc['value']) if acc else 0.0
    except Exception:
        off = 0.0
    so = float(getattr(x.profile, 'seed_offset_eV', 0.0) or 0.0) if (move_dccm and seed_follow) else (
        float(seed_follow) if (move_dccm and not isinstance(seed_follow, bool)) else 0.0)
    vr = VernierRequest(d, d.clock)
    set1_0 = vr.get()
    if move_dccm:
        print(f"  DCCM at E - {off:.2f} (DCCM offset), SET1 at DCCM + {so:+.2f} (seed offset), no subscan")
    print(f"basic XANES: {len(grid)} points {grid[0]:.1f}-{grid[-1]:.1f} eV, {dstr} s; DCCM {st}"
          + (f" (DCCM moves, offset {off:+.2f} eV)" if move_dccm else " (SET1 only)")
          + f"; sample {x.settings.sample}; beam {x.settings.beam_mode}; SET1 now {set1_0}")
    trk = None
    if track and getattr(x.profile, 'xrt_locked', False):
        print("basic XANES: XRT locked (profile xrt_locked): no XRT tracking, the arm stays put")
        track = None
    if track:
        if track not in ('th', 'all', True):
            raise ValueError("track must be None, 'th' or 'all'")
        trk = XrtTracker(d.xrt, 'th' if track is True else track, grid[0] if e_ref is None else e_ref)
        print(f"XRT tracking '{trk.track}' from th {trk.th0:.4f} deg at {trk.e_ref:.1f} eV "
              f"({(_f_th(grid[-1]) - _f_th(grid[0])):+.3f} deg over the grid)")
    tt = None
    if tfs is None:
        tfs = bool(getattr(x.profile, 'tfs_track_scans', False))
    from . import sase_dccm as _sd           # run-length guard (Jungfrau file limit), before anything moves
    est = _sd.xanes_time(grid, dws, tfs=bool(tfs))
    lim = _sd.RUN_LIMIT_MIN if max_minutes is None else float(max_minutes)
    if record and est > lim * 60:
        dmax = (lim * 60 - (est - sum(dws))) / len(grid)
        raise ValueError(f"basic_xanes: {len(grid)} points at {dstr} s take about {est / 60:.1f} min, over the "
                         f"{lim:g} min run limit: use dwell <= {max(dmax, 0):.1f} s or fewer points")
    if tfs:
        tt = TfsTracker(d, x.profile, grid, clamp=tfs_clamp)
        zs = tt.targets
        if tt.clamped:
            e1, zr1, zc1, w1 = tt.clamped[-1] if tt.clamped[-1][0] == grid[-1] else tt.clamped[0]
            print(f"TFS tracking: {len(tt.clamped)} points beyond the stage range, stage held at {zc1:.1f} mm "
                  f"(needed {zr1:.1f} at {e1:.1f} eV; expected beam about {w1:.0f} um there)")
        print(f"TFS tracking (fly): stage {zs[0]:.1f} -> {zs[-1]:.1f} mm over the grid (anchor "
              f"{tt.anchor[0]:.1f} eV at {tt.anchor[1]:.1f} mm; now {tt.z0:.1f} mm); {tt.plan()} non-blocking "
              f"commands, nothing waits for the stage")
    else:
        a = getattr(x.profile, 'tfs_focus_anchor', None)
        if a:
            zt = [tfs_target(x.profile, e, a) for e in (grid[0], grid[-1])]
            try:
                z = float(d.tfs.translation.position)
                print(f"TFS fixed at {z:.1f} mm: expected beam {defocus_um(z - zt[0]):.0f} um at {grid[0]:.0f} eV, "
                      f"{defocus_um(z - zt[-1]):.0f} um at {grid[-1]:.0f} eV (tfs=True to track)")
            except Exception:
                pass
    if check_beam and record and not beam_check(x, 'basic_xanes'):
        print("basic_xanes: not started (beam check)")
        return None
    daq = DaqRun(d, d.clock, printer=print)
    rows, run, status = [], None, 'failed'
    try:
        run = daq.begin(record)
        vr.write((grid[0] - off + so if move_dccm else grid[0]) - approach_eV, settle_s=0.0)
        last_sp = None
        mon_pv = x.profile.throughput_monitors.get(x.settings.tput_mon or x.profile.throughput_default)
        t_scan0 = time.time()
        print(f"  {'pt':>7}  {'E (eV)':>8}  {'DCCM rbv':>8}  {'SET1':>8}  {'DG1/GD':>8}  {'GD mJ':>6}  {'s/pt':>5}  ETA",
              flush=True)
        for i, e in enumerate(grid):
            print(f"  {i + 1:3d}/{len(grid):<3d}  {e:8.2f}  moving ...", end='\r', flush=True)
            if tt:
                tt.goto(e, i)                          # non-blocking: the stage moves while the DCCM moves
            m = dccm_from_below(d, e - off, back=approach_eV, last=last_sp) if move_dccm else {}
            last_sp = e - off
            e_set1 = (e - off + so) if move_dccm else e
            th = trk.goto(e) if trk else ''
            tth, cy = (float(trk.h.tth.position), float(trk.h.camy.position)) if trk else ('', '')

            w = vr.write(e_set1, settle_s=settle)
            t0 = time.time()
            tz = ''
            if tt:
                tz = round(float(tt.stage.position), 3)      # readback at dwell start
                tt.check(e)
            rd = {}
            try:                                   # dwell = a live CA mean of the monitor / gas detector
                rd = d.read_mean(mon_pv, x.profile.gas_detector_pv, dws[i]) if mon_pv else {}
            except Exception:
                rd = {}
            dt_left = dws[i] - (time.time() - t0)
            if dt_left > 0:
                time.sleep(dt_left)
            t1 = time.time()
            rows.append(dict(point=i, e_req_eV=e, set1_rbv_eV=vr.get(),
                             dccm_sp_eV=(e - off) if move_dccm else '',
                             dccm_rbv_eV=m.get('rbv_eV', '') if m else '',
                             t_write=w.get('t_move_start', ''), xrt_th_deg=th, xrt_tth_deg=tth, xrt_camy_mm=cy,
                             t_dwell_start=t0, t_dwell_end=t1,
                             tfs_z_mm=tz))
            per = (t1 - t_scan0) / (i + 1)
            eta = per * (len(grid) - i - 1)
            rb = m.get('rbv_eV') if m else None
            rbs = f"{rb:8.2f}" if isinstance(rb, (int, float)) else f"{'-':>8}"
            ratio, gdv = rd.get('ratio'), rd.get('norm')
            rs = f"{ratio:8.4g}" if isinstance(ratio, (int, float)) and ratio == ratio else f"{'-':>8}"
            gs = f"{gdv:6.3f}" if isinstance(gdv, (int, float)) and gdv == gdv else f"{'-':>6}"
            print(f"  {i + 1:3d}/{len(grid):<3d}  {e:8.2f}  {rbs}  {e_set1:8.2f}  {rs}  {gs}  {per:5.1f}  "
                  f"{int(eta // 60)}:{int(eta % 60):02d}", flush=True)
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
        if tt:
            try:
                tt.restore()
            except Exception as ex:
                print(f"WARNING TFS stage not returned to {tt.z0:.2f} mm: {ex!r}")
    name = f"run{run:04d}" if isinstance(run, int) else time.strftime('norec_%Y%m%dT%H%M%S')
    out = x.shift_dir / 'points' / f"basic_xanes_{name}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, 'w', newline='') as f:
        wr = csv.DictWriter(f, fieldnames=['point', 'e_req_eV', 'set1_rbv_eV', 'dccm_sp_eV', 'dccm_rbv_eV',
                                           't_write', 'xrt_th_deg', 'xrt_tth_deg', 'xrt_camy_mm', 't_dwell_start',
                                           't_dwell_end', 'tfs_z_mm'])
        wr.writeheader()
        wr.writerows(rows)
    msg = (f"basic XANES {name}: {status}; {len(rows)}/{len(grid)} points {grid[0]:.1f}-{grid[-1]:.1f} eV, "
           f"{dstr} s, DCCM {st}{' moved' if move_dccm else ''}, sample {x.settings.sample}, "
           f"beam {x.settings.beam_mode}, XRT {'tracking ' + trk.track if trk else 'parked'}, "
           + (f"TFS tracking {tt.targets[0]:.1f}->{tt.targets[-1]:.1f} mm ({tt.n_moves} moves, anchor "
              f"{tt.anchor[0]:.1f} eV / {tt.anchor[1]:.1f} mm)" + (f" [{'; '.join(tt.events)}]" if tt.events else '')
              if tt else "TFS fixed") + f"; points {out}")
    x.log(msg)
    return dict(run=run, status=status, csv=str(out), n=len(rows))


PEAK_OVER_ENDS_REF = "12/4 1.9-2.6, 12/6 2.9-3.9; target >= 6"


def overlap(x, half=None, step=0.5, read_s=1.0, settle=0.3, centre=None, set_peak=True, monitor=None,
            record=True, update_offset=True, backlash=1.0, check_beam=True, min_contrast=1.2):
    """Overlap the seeded line with the DCCM: DCCM fixed, SET1 stepped from centre-half to centre+half (from below),
    a read_s channel-access mean of monitor / gas detector at each step, peak by the 3-point log-parabola around the
    maximum (argmax if that is invalid), SET1 left at the peak (from below) or put back. No DAQ run, no guards."""
    from .subscan import log_parabola
    import numpy as np
    sase = str(getattr(x.settings, 'beam_mode', '')).lower() == 'sase'
    if sase:
        print("\033[1;33moverlap: beam mode SASE: the scan shows the SASE band (10-30 eV wide) through the DCCM, not a seeded "
              "peak. SET1 is set to the band centre (midpoint of the half-maximum crossings) and the follow offset "
              "SET1 - DCCM is stored when both crossings are inside the scan; widen half= if they are not.\033[0m")
        if half is None:
            half, step = 20.0, max(float(step), 1.0)
    if half is None:
        known = 'seed_offset_eV' in (getattr(x, 'session_values', None) or {})
        if not known and centre is None:
            print("overlap: no seed offset measured this shift: wide scan +-10 eV in 0.5 eV first, then +-5 eV in 0.25 eV")
            w = overlap(x, half=10.0, step=0.5, read_s=read_s, settle=settle, centre=None, set_peak=True,
                        monitor=monitor, record=record, update_offset=False, backlash=backlash,
                        check_beam=check_beam, min_contrast=min_contrast)
            if not w or w.get('peak_set1_eV') is None:
                return w
            centre, check_beam, step = w['peak_set1_eV'], False, min(step, 0.25)
        half = 5.0
    d, p = x.dev, x.profile
    mon_key = str(monitor or x.settings.tput_mon or p.throughput_default).upper()      # 'dg1' (default), 'dg2', 'hxx'
    if mon_key not in p.throughput_monitors:
        print(f"overlap: monitor {monitor!r} unknown; use one of {', '.join(sorted(k.lower() for k in p.throughput_monitors))}")
        return None
    mon = p.throughput_monitors[mon_key]
    vr = VernierRequest(d, d.clock)
    set1_0 = vr.get()
    c = set1_0 if centre is None else float(centre)
    reqs = list(np.round(np.arange(c - half, c + half + 1e-9, step), 3))
    if backlash:
        sp = d.dccm_setpoint_eV()
        sp = d.dccm_rbv_eV()[0] if sp is None else float(sp)
        dccm_from_below(d, sp, back=float(backlash))      # same approach direction every time (hysteresis)
        print(f"overlap: DCCM backlash: {sp - backlash:.2f} -> {sp:.2f} eV; SET1 from {reqs[0] - 1.0:.2f} up")
    dccm = d.dccm_rbv_eV()[0]
    print(f"overlap: DCCM {dccm:.2f} eV fixed; SET1 {reqs[0]:.2f} -> {reqs[-1]:.2f} in {step:g} eV, {read_s:g} s each, "
          f"{mon_key} ({mon}) / GD")
    if check_beam and not beam_check(x, 'overlap'):
        print("overlap: not started (beam check)")
        return None
    rows, times, run = [], [], None
    daq = DaqRun(d, d.clock, printer=print) if record else None
    try:
        if daq is not None:
            run = daq.begin(True)
        vr.write(reqs[0] - 1.0, settle_s=0.0)
        for r in reqs:
            vr.write(r, settle_s=settle)
            t0 = time.time()
            rd = d.read_mean(mon, p.gas_detector_pv, read_s)
            t1 = time.time()
            t = rd['ratio'] if rd.get('ok') else float('nan')
            rows.append((r, t, rd.get('signal'), rd.get('norm')))
            times.append((t0, t1, rd.get('n_signal'), rd.get('n_norm')))
    except KeyboardInterrupt:
        print("ABORTED (Ctrl-C)")
    finally:
        if daq is not None:
            try:
                daq.end()
            except Exception as ex:
                print(f"WARNING DAQ end: {ex!r}; end the run from the DAQ GUI")
    t = np.array([q[1] for q in rows], float)
    ok = np.isfinite(t)
    top = np.nanmax(t) if ok.any() else float('nan')
    peak, edge = None, False
    # 12-06 run 56: DG1 read its pedestal the whole scan (no beam in the hutch) and the noise maximum was taken as
    # the peak (seed_offset -17.1 eV). No peak without contrast: max / median of the ratio must exceed min_contrast.
    med = np.nanmedian(t) if ok.any() else float('nan')
    contrast = (np.nanmax(t) / med) if (ok.any() and med and med > 0) else float('nan')
    fin = [v for v in t if np.isfinite(v)]
    ends = float(np.mean(fin[:2] + fin[-2:])) if len(fin) >= 4 else float('nan')
    poe = (top / ends) if (ends == ends and ends > 0) else float('nan')
    if not (contrast >= min_contrast):
        print(f"NO PEAK: contrast {contrast:.2f} < {min_contrast} (flat {mon_key}/GD: no beam on {mon_key}, or the "
              f"seed is outside the window); seed_offset_eV and SET1 not changed")
        ok = np.zeros_like(ok)
    band_fwhm = None
    if sase and ok.sum() >= 5:
        # SASE: the band centre from the half-maximum crossings of (ratio - scan ends), both inside the scan
        xs = np.array([q[0] for q in rows], float); base = ends if ends == ends else float(np.nanmin(t))
        lvl = base + 0.5 * (top - base); above = np.isfinite(t) & (t >= lvl)
        idx = np.nonzero(above)[0]
        if idx.size and idx[0] > 0 and idx[-1] < len(t) - 1:
            i0, i1 = idx[0], idx[-1]
            xl = xs[i0 - 1] + (lvl - t[i0 - 1]) / (t[i0] - t[i0 - 1]) * (xs[i0] - xs[i0 - 1])
            xr = xs[i1] + (lvl - t[i1]) / (t[i1 + 1] - t[i1]) * (xs[i1 + 1] - xs[i1])
            peak, band_fwhm = 0.5 * (xl + xr), xr - xl
            if not (8.0 <= band_fwhm <= 40.0):
                edge = True
                print(f"NOTE SASE band FWHM {band_fwhm:.1f} eV outside 8-40 eV: SET1 - DCCM not updated")
            print(f"  SASE band: centre SET1 {peak:.2f} eV, FWHM {band_fwhm:.1f} eV (half-maximum crossings {xl:.1f} and {xr:.1f})")
        else:
            peak, edge = rows[int(np.nanargmax(t))][0], True
            print("NOTE SASE band not inside the scan (a half-maximum crossing is missing): widen half= (SET1 - DCCM not updated)")
    elif ok.sum() >= 3:
        i = int(np.nanargmax(t))
        if 0 < i < len(t) - 1 and np.all(t[i - 1:i + 2] > 0):
            dlt, valid, _ = log_parabola(t[i - 1], t[i], t[i + 1])
            peak = rows[i][0] + (dlt * step if valid else 0.0)
        else:
            peak, edge = rows[i][0], True
            print("NOTE maximum at the scan edge: widen half= or move centre= (seed_offset_eV not updated)")
    # bar plot; '*' marks the step nearest to where SET1 is set (the peak), with the peak value
    jmark = int(np.argmin([abs(q[0] - peak) for q in rows])) if (peak is not None and set_peak and rows) else None
    for j, (r, v, sig, gd) in enumerate(rows):
        bar = '#' * int(40 * v / top) if (np.isfinite(v) and top > 0 and v > 0) else ''
        mark = f" *  <- SET1 set to {peak:.2f}" if j == jmark else ''
        print(f"  SET1 {r:9.2f}   T {v:11.4g}   {bar}{mark}")
    print(f"  seed line / off-band (peak / scan ends): {poe:.2f}   ({PEAK_OVER_ENDS_REF})")
    if peak is not None and set_peak:
        vr.write(peak - 1.0, settle_s=0.0)
        vr.write(peak, settle_s=settle)
        what = f"SASE band centre (FWHM {band_fwhm:.1f} eV)" if band_fwhm is not None else "peak"
        msg = f"overlap: {what} SET1 {peak:.2f} eV at DCCM {dccm:.2f} eV (SET1 - DCCM {peak - dccm:+.2f} eV, {mon_key}/GD); SET1 set there"
    else:
        vr.write(set1_0 - 1.0, settle_s=0.0)
        vr.write(set1_0, settle_s=settle)
        msg = (f"overlap: peak SET1 {peak:.2f} eV" if peak is not None else "overlap: no peak") + \
              f" at DCCM {dccm:.2f} eV; SET1 put back to {set1_0}"
    name = f"run{run:04d}" if isinstance(run, int) else time.strftime('norec_%Y%m%dT%H%M%S')
    out = x.shift_dir / 'points' / f"overlap_{name}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, 'w', newline='') as f:
        wr = csv.writer(f)
        wr.writerow(['step', 'set1_req_eV', 'dccm_rbv_eV', 'ratio', 'signal', 'gd_mJ', 'n_signal', 'n_gd',
                     't_start', 't_end', 'monitor'])
        for i, ((r, t, sig, gd), (t0, t1, ns, ng)) in enumerate(zip(rows, times)):
            wr.writerow([i, r, dccm, t, sig, gd, ns, ng, t0, t1, mon])
    msg += f"; peak/ends {poe:.2f}; {name}, points {out}"
    if update_offset and peak is not None and not edge:
        try:
            x.profile_set(seed_offset_eV=round(float(peak - dccm), 3))
            msg += f"; seed_offset_eV -> {peak - dccm:+.2f} (subscan start offset)"
        except Exception as ex:
            msg += f"; seed_offset_eV not updated: {ex!r}"
    x.log(msg)
    return dict(peak_set1_eV=peak, dccm_eV=dccm, offset_eV=(peak - dccm) if peak is not None else None, rows=rows,
                run=run, csv=str(out), peak_over_ends=poe, half=half, band_fwhm_eV=band_fwhm, monitor=mon_key, edge=edge)


def goto(x, e_eV, seed=True, backlash=1.0, track=None, tfs=False):
    """Move to a true photon energy: DCCM to E - dccm_offset (accepted this shift, else 0), from below; SET1 to
    DCCM + seed_offset_eV (seed=True; seed=False leaves SET1), from below. DCCM out: SET1 only, to E.
    track='th' / 'all': the XRT follows (from the energy it is aligned for now: the DCCM energy, or with the DCCM
    out the SASE = SET1 + pink_sase_minus_set1_eV); tfs=True: the TFS stage to the focus for the new energy. Both
    off by default."""
    d = x.dev
    po = getattr(x.profile, 'pink_sase_minus_set1_eV', None)
    try:
        if d.dccm_state() == 'IN':
            e_was = _f(d.dccm_setpoint_eV()) + _goto_offset(x)
        else:
            e_was = VernierRequest(d, d.clock).get() + (float(po) if po is not None else 0.0)
    except Exception:
        e_was = float('nan')
    off = 0.0
    try:
        acc = x.rec.accepted('dccm_offset')
        off = float(acc['value']) if acc else 0.0
    except Exception:
        off = 0.0
    so = float(getattr(x.profile, 'seed_offset_eV', 0.0) or 0.0)
    vr = VernierRequest(d, d.clock)
    st = d.dccm_state()
    if st == 'IN':
        sp = float(e_eV) - off
        try:
            last = d.dccm_setpoint_eV()
        except Exception:
            last = None
        m = dccm_from_below(d, sp, back=backlash, last=last)
        msg = f"goto {e_eV:.2f} eV: DCCM {sp:.2f} (offset {off:+.2f}, rbv {m.get('rbv_eV', float('nan')):.3f})"
        if seed:
            s1 = sp + so
            vr.write(s1 - backlash, settle_s=0.0)
            vr.write(s1, settle_s=0.3)
            msg += f", SET1 {s1:.2f} (seed offset {so:+.2f})"
    else:
        s1 = float(e_eV)
        vr.write(s1 - backlash, settle_s=0.0)
        vr.write(s1, settle_s=0.3)
        msg = f"goto {e_eV:.2f} eV: DCCM {st}, SET1 {s1:.2f}"
    e_now = float(e_eV) if st == 'IN' else float(e_eV) + (float(po) if po is not None else 0.0)
    if track:
        if not math.isfinite(e_was):
            print("goto: the previous energy is not known: XRT not tracked")
        else:
            trk = xrt_tracker(x, track, e_was, 'goto')
            if trk is not None:
                th = trk.goto(e_now)
                msg += f", XRT th {th:.4f} ({trk.track}, {e_was:.1f} -> {e_now:.1f} eV)"
    if tfs:
        z = tfs_to(x, e_now)
        msg += f", TFS {z:.2f} mm (focus for {e_now:.1f} eV)"
    print(msg)
    return msg


def _goto_offset(x):
    try:
        acc = x.rec.accepted('dccm_offset')
        return float(acc['value']) if acc else 0.0
    except Exception:
        return 0.0


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return float('nan')


def _peak_fit(pos, val, frac=0.5):
    """Peak of a scan: quadratic fit to the points >= frac x max around the maximum (contiguous); falls back to
    the argmax. Returns (peak, fwhm, edge, how)."""
    import numpy as np
    pos, val = np.asarray(pos, float), np.asarray(val, float)
    ok = np.isfinite(val)
    if ok.sum() < 3:
        return None, None, False, 'too few points'
    i = int(np.nanargmax(val))
    top = val[i]
    lo, hi = i, i
    while lo > 0 and np.isfinite(val[lo - 1]) and val[lo - 1] >= frac * top:
        lo -= 1
    while hi < len(val) - 1 and np.isfinite(val[hi + 1]) and val[hi + 1] >= frac * top:
        hi += 1
    edge = i == 0 or i == len(val) - 1
    # FWHM by linear interpolation of the half-maximum crossings
    half = 0.5 * top
    fw = None
    try:
        l = next(j for j in range(i, -1, -1) if val[j] < half)
        r = next(j for j in range(i, len(val)) if val[j] < half)
        xl = np.interp(half, [val[l], val[l + 1]], [pos[l], pos[l + 1]])
        xr = np.interp(half, [val[r], val[r - 1]], [pos[r], pos[r - 1]])
        fw = float(xr - xl)
    except (StopIteration, IndexError):
        pass
    if hi - lo >= 2 and not edge:
        c = np.polyfit(pos[lo:hi + 1], val[lo:hi + 1], 2)
        if c[0] < 0:
            p = -c[1] / (2 * c[0])
            if pos[lo] <= p <= pos[hi]:
                return float(p), fw, edge, f'quadratic over {hi - lo + 1} points >= {frac:g} x max'
    return float(pos[i]), fw, edge, 'argmax'


def rowland_scan(x, half=1.0, step=0.05, dwell=1.0, settle=0.5, centre=None, motor=None, backlash=0.2,
                 signal='roi', export=None, roi_pv=None, dg1_pv=None, record=True, set_peak=True, check_beam=True,
                 window='profile', min_contrast=1.5, prefix='rowland', label='rowland_scan', cols='profile',
                 roi_rows=None, det=None, every=1, user=None):
    """Rowland crystal pitch scan (C6 TILT by default), relative to the present position: centre +- half in step
    (approached from below, backlash first), dwell s of the AMI-exported Rowland ROI sum / DG1 at each point,
    peak by a quadratic fit over the points above half maximum, motor left at the peak (from below) or put back.
    One free-running DAQ run (record=True) and a points CSV (points/rowland_scan_runNNNN.csv), so the scan can
    also be analysed offline (offline/rowland_scan_offline.py). AMI: mfx_rowland_align.fc (its PvExport nodes
    rowland_roi / rowland_dg1); the PV names are profile ami_rowland_roi_pv / ami_rowland_dg1_pv or roi_pv=/dg1_pv=.
    Without them the scan still runs and records, and prints the offline command.
    window: absolute (lo, hi) for the present position, the scan centre and the position the scan leaves (the scan
    travel itself is bounded by the soft limits); 'profile' = profile rowland_pitch_window for the C6 TILT (12-11:
    two failed scans left the pitch at 6.11 deg), None = no window. A peak outside the window is not set.
    min_contrast: no peak is set unless max / median of the signal reaches it; on a zero median only a line of >= 3
    points (or a maximum at the scan edge) counts (no line: the motor goes back).
    Ctrl-C or any error: the motor goes back to its start (from below), the DAQ run is ended, CSV and eLog written.
    prefix / label: AMI export names <export>:<prefix>_roi, _frame, _dg1, _row, _col and the scan name in the
    printout, the CSV and the eLog line (x.seer_scan() uses prefix='seer').
    cols=(c0, c1) (default: profile <prefix>_scan_cols; None = AMI): NO AMI. The scan records its DAQ run, then
    offline/rowland_scan_offline.py analyses it on S3DF over ssh (user=, profile s3df_user, else asked; as
    mfx/vernier.py does): det (default epix100_0; seer_scan epix100_1) raw-frame rows x cols (roi_rows=, default
    profile <prefix>_scan_rows), pixels >= 2 keV, / (DG1 - 20), every every-th shot; then the same peak rules.
    Without the analysis the command is printed and the motor goes back: x.rowland_set(<pitch>) sets a peak."""
    import numpy as np
    from pcdsdevices.epics_motor import EpicsMotorInterface
    d, p = x.dev, x.profile
    mpv = motor or p.rowland_motors['tilt']
    lab = 'pitch' if mpv == p.rowland_motors['tilt'] else 'pos'
    if isinstance(cols, str) and cols == 'profile':
        cols = getattr(p, f'{prefix}_scan_cols', None)
    offline = cols is not None
    if offline:
        if not record:
            raise ValueError(f"{label}: cols= analyses the recorded DAQ run: record=True")
        rr_ = tuple(roi_rows or getattr(p, f'{prefix}_scan_rows', None) or (0, 704))
        roi = (int(rr_[0]), int(rr_[1]), int(cols[0]), int(cols[1]))
        if not (0 <= roi[0] < roi[1] and 0 <= roi[2] < roi[3]):
            raise ValueError(f"{label}: ROI rows {roi[0]}-{roi[1]} x cols {roi[2]}-{roi[3]} is empty")
        det = det or ('epix100_1' if prefix == 'seer' else p.rowland_det)
    # signal: 'roi' = the alignment box of mfx_rowland_align.fc (open in Y: all rows, cols 240-345; the line moves
    # along Y with the pitch) or 'frame' = the whole filtered frame. Centroid row/col read at every point.
    base = (export or getattr(p, 'ami_rowland_export', None) or '').rstrip(':')
    if '<' in base:                          # a placeholder left in the profile: use the MFX default name
        base = 'ami:ana:graph:data'
    name = {'roi': f'{prefix}_roi', 'frame': f'{prefix}_frame'}[signal]
    own = prefix == 'rowland'                # profile PV fallbacks exist only for the Rowland exports
    roi_pv = roi_pv or (f"{base}:{name}" if base else (getattr(p, 'ami_rowland_roi_pv', None) if own and signal == 'roi' else None))
    dg1_pv = dg1_pv or (f"{base}:{prefix}_dg1" if base else (getattr(p, 'ami_rowland_dg1_pv', None) if own else None))
    row_pv, col_pv = (f"{base}:{prefix}_row", f"{base}:{prefix}_col") if base else (None, None)
    m = EpicsMotorInterface(mpv, name='rowland_scan_motor')
    m.wait_for_connection(timeout=5.0)
    p0 = float(m.position)
    c = p0 if centre is None else float(centre)
    pos = list(np.round(np.arange(c - half, c + half + 1e-9, step), 4))
    lo_lim, hi_lim = m.limits if hasattr(m, 'limits') else (0, 0)
    if lo_lim < hi_lim and (pos[0] - backlash < lo_lim or pos[-1] > hi_lim):
        raise ValueError(f"scan {pos[0] - backlash:.3f}..{pos[-1]:.3f} outside the soft limits {lo_lim}..{hi_lim}")
    if window == 'profile':
        window = getattr(p, 'rowland_pitch_window', None) if mpv == p.rowland_motors['tilt'] else None
    if window is not None:
        w0, w1 = float(window[0]), float(window[1])
        bad = [f"{what} {v:.3f}" for what, v in (('present position', p0), ('scan centre', c)) if not w0 <= v <= w1]
        if bad:
            raise ValueError(f"{label}: {' and '.join(bad)} outside the allowed window {w0:g}..{w1:g} of {mpv}: set it "
                             f"by hand into the window (window=None only if the spectrometer was moved on purpose)")
    try:
        desc = ' '.join(str(d.get(mpv + s, as_string=True) or '') for s in ('.DESC', '.EGU')).strip()
    except Exception:
        desc = ''
    live = bool(roi_pv) and not offline
    rdr = None
    if live:
        rdr = AmiReader(x, roi_pv)
        if rdr.mode is None:
            print(f"{label}: AMI export {roi_pv} not readable by CA or PVA ({getattr(rdr, 'err', '')}): is "
                  f"the AMI graph that exports it loaded and applied?")
            live = False
        else:
            print(f"{label}: AMI export read by {rdr.mode.upper()}")
    sigtxt = (f"{det} rows {roi[0]}-{roi[1]} x cols {roi[2]}-{roi[3]} (>= 2 keV) / DG1 from the recorded run, "
              f"analysed on S3DF after the scan (no AMI)" if offline else
              ('AMI ' + roi_pv + (' / ' + dg1_pv if dg1_pv else '') if live else 'NONE (record only; offline analysis)'))
    print(f"{label}: {mpv}{' (' + desc + ')' if desc else ''} {pos[0]:.3f} -> {pos[-1]:.3f} in {step:g} "
          f"({len(pos)} points, {dwell:g} s each), start {p0:.3f}; signal {sigtxt}")
    if not live and not offline:
        print("\033[1;31m!!! no live AMI signal: the scan records but cannot find the peak live.\n"
              f"!!! Load and apply the AMI graph that exports {roi_pv or name} (and {prefix}_dg1)\033[0m")
        ask = getattr(x, '_ask', input)
        if str(ask(f"{label} without live signal? type 'go' to record anyway, Enter to stop: ")).strip().lower() != 'go':
            print(f"{label}: not started")
            return None
    if check_beam and not beam_check(x, label):
        print(f"{label}: not started (beam check)")
        return None
    rows, run, aborted = [], None, False
    daq = DaqRun(d, d.clock, printer=print) if record else None
    if daq is not None:
        try:
            run = daq.begin(True)          # one free-running, recorded run for the whole scan
        except BaseException as ex:        # a Ctrl-C while the DAQ starts included: never leave it recording
            try:
                daq.end()
            except BaseException as ex2:
                print(f"WARNING DAQ end: {ex2!r}; end the run from the DAQ GUI")
            if isinstance(ex, KeyboardInterrupt):
                raise
            raise RuntimeError(f"DAQ run did not start ({type(ex).__name__}: {ex}); nothing moved. "
                               f"Fix the DAQ or use record=False") from ex
        print(f"{label}: DAQ recording, run {run if run is not None else '?'}")
    try:
        m.mv(pos[0] - backlash, wait=True, timeout=MOTOR_MOVE_TIMEOUT_S)
        for q in pos:
            m.mv(q, wait=True, timeout=MOTOR_MOVE_TIMEOUT_S)
            time.sleep(settle)
            t0 = time.time()
            if live:
                rd = rdr.mean([roi_pv] + ([dg1_pv] if dg1_pv else []), dwell)
                sig, n = rd[roi_pv]
                nrm = rd[dg1_pv][0] if dg1_pv else float('nan')
                v = (sig / nrm) if (dg1_pv and nrm and np.isfinite(nrm) and nrm > 0) else sig
            else:
                time.sleep(dwell)
                sig = nrm = v = float('nan')
                n = 0
            rr = rdr.get(row_pv) if (row_pv and rdr is not None and live) else float('nan')
            cc = rdr.get(col_pv) if (col_pv and rdr is not None and live) else float('nan')
            rows.append(dict(pos=q, rbv=float(m.position), value=v, roi=sig, dg1=nrm, n=n, row=rr, col=cc,
                             t0=t0, t1=time.time()))
    except KeyboardInterrupt:
        aborted = True
        print(f"ABORTED (Ctrl-C): {mpv} goes back to the start {p0:.3f}")
    except BaseException as ex:
        # 12-11: a failed AMI read stopped two scans at their first point and left the pitch 1 deg low each time.
        # Any error: end the run, put the motor back to its start (from below), then raise.
        print(f"{label}: stopped by {type(ex).__name__}: {ex}; moving {mpv} back to the start {p0:.3f}")
        if daq is not None:
            try:
                daq.end()
            except BaseException as ex2:     # a Ctrl-C here must not skip the motor restore below
                print(f"WARNING DAQ end: {ex2!r}; end the run from the DAQ GUI")
            daq = None
        try:
            m.mv(p0 - backlash, wait=True, timeout=MOTOR_MOVE_TIMEOUT_S)
            m.mv(p0, wait=True, timeout=MOTOR_MOVE_TIMEOUT_S)
            print(f"{label}: {mpv} back at {float(m.position):.3f}")
        except BaseException as ex3:
            print(f"\033[1;31m{label}: COULD NOT move {mpv} back to {p0:.3f} ({ex3!r}): do it by hand\033[0m")
        raise
    finally:
        if daq is not None:
            try:
                daq.end()
            except BaseException as ex:      # a Ctrl-C here must not skip the CSV, the placement and the eLog
                print(f"WARNING DAQ end: {ex!r}; end the run from the DAQ GUI")
    name = f"run{run:04d}" if isinstance(run, int) else time.strftime('norec_%Y%m%dT%H%M%S')
    out = x.shift_dir / 'points' / f"{label}_{name}.csv"
    if offline:
        _write_scan_csv(out, rows, mpv, f"{det}:{roi[0]}-{roi[1]}x{roi[2]}-{roi[3]}")
        res, analysed = None, False
        if not aborted and rows and isinstance(run, int):
            try:
                res = remote_scan_values(x, run, out, roi, det, every=every, user=user)
            except KeyboardInterrupt:
                print(f"{label}: analysis stopped (Ctrl-C): {mpv} goes back to the start {p0:.3f}")
        if res and len(res.get('value') or []) == len(rows):
            for r, v, n, rr, cc in zip(rows, res['value'], res['n'], res['row'], res['col']):
                r.update(value=_f(v), roi=_f(v), dg1=float('nan'), n=n, row=_f(rr), col=_f(cc))
            live = analysed = True           # the peak rules below apply to the analysed values
        elif res:
            print(f"{label}: the analysis returned {len(res.get('value') or [])} points for {len(rows)}: not used")
    val = np.array([r['value'] for r in rows], float)
    top = np.nanmax(val) if np.isfinite(val).any() else float('nan')
    for r in rows:
        v = r['value']
        bar = '#' * int(40 * v / top) if (np.isfinite(v) and top > 0 and v > 0) else ''
        print(f"  {lab} {r['pos']:8.3f}   {v:11.4g}   row {r['row']:6.1f} col {r['col']:6.1f}   {bar}")
    peak, fwhm, edge, how = (_peak_fit([r['pos'] for r in rows], val) if live else
                             (None, None, False, 'not analysed' if offline else 'no signal'))
    fin = val[np.isfinite(val)]
    med = float(np.median(fin)) if fin.size else float('nan')
    if not fin.size or not np.isfinite(top) or top <= 0:
        contrast = float('nan')
    elif med > 0:
        contrast = float(top) / med
    else:
        # zero median (>= 2 keV sums read exactly 0 off the line): a single stray photon would give inf; on a zero
        # background accept only a line (>= 3 points above half max: the quadratic fit) or an edge maximum
        contrast = float('inf') if (edge or str(how).startswith('quadratic')) else float('nan')
    if peak is not None and min_contrast and not contrast >= min_contrast:
        peak, fwhm, edge, how = None, None, False, (f"no line: max / median {contrast:.2f} < {min_contrast:g}" if med > 0
                                                    else "no line: zero background and a one-point maximum")
    outside = peak is not None and window is not None and not w0 <= peak <= w1
    _write_scan_csv(out, rows, mpv, f"{det}:{roi[0]}-{roi[1]}x{roi[2]}-{roi[3]}" if offline else roi_pv)
    target = peak if (peak is not None and set_peak and not edge and not aborted and not outside) else p0
    try:
        m.mv(target - backlash, wait=True, timeout=MOTOR_MOVE_TIMEOUT_S)
        m.mv(target, wait=True, timeout=MOTOR_MOVE_TIMEOUT_S)
    except BaseException as ex:
        print(f"\033[1;31m{label}: COULD NOT move {mpv} to {target:.3f} ({ex!r}): do it by hand\033[0m")
        raise
    left = float(m.position)
    if abs(left - target) > max(0.5 * step, 1e-3):
        print(f"\033[1;31m{label}: {mpv} reads {left:.3f}, not {target:.3f} (limit or stall?): check it\033[0m")
    if peak is None:
        msg = f"{label} {name}: no {'' if offline else 'live '}peak ({how}); motor back at {p0:.3f}"
    else:
        msg = (f"{label} {name}: peak {mpv} = {peak:.3f} ({how}; FWHM "
               f"{'%.3f' % fwhm if fwhm else '?'}){' AT THE SCAN EDGE: widen half= or move centre=' if edge else ''}"
               f"{' OUTSIDE THE WINDOW %g..%g: not set' % (w0, w1) if outside else ''}"
               f"{' (scan stopped by Ctrl-C)' if aborted else ''}; "
               f"motor {'at the peak' if target == peak else 'back at %.3f' % p0}")
    if peak is not None and rows:
        k = int(np.argmin([abs(r['pos'] - peak) for r in rows]))
        rc = [(r['row'], r['col']) for r in rows if np.isfinite(r['value']) and r['value'] >= 0.5 * top]
        if np.isfinite(rows[k]['row']):
            msg += (f"; line centroid at the peak row {rows[k]['row']:.0f} col {rows[k]['col']:.0f}"
                    + (f" (moved row {min(q[0] for q in rc):.0f}-{max(q[0] for q in rc):.0f}, col "
                       f"{min(q[1] for q in rc):.0f}-{max(q[1] for q in rc):.0f} over the half-max points)" if rc else '')
                    + "; set the production ROI around it")
    msg += f"; points {out}"
    if offline:
        msg += f"; signal {det} rows {roi[0]}-{roi[1]} x cols {roi[2]}-{roi[3]} >= 2 keV / (DG1 - 20) from the run"
        if analysed and not np.isfinite(val).any():
            msg += " (no usable shot: beam, DG1 - 20 > 40, the detector in the run?)"
        elif not analysed and not aborted:
            msg += (f"; NOT analysed: on S3DF "
                    f"{offline_cmd(x, run if isinstance(run, int) else '<run>', out, roi, det, every)}, "
                    f"then x.rowland_set(<peak>)" + ('' if prefix == 'rowland' else ', motor=...'))
        if not isinstance(run, int):
            msg += "; WARNING DAQ run number not read: check the DAQ run table"
    elif record and isinstance(run, int):
        if prefix == 'rowland':
            msg += (f"; offline: python offline/rowland_scan_offline.py {run} --points {out} "
                    f"--exp {getattr(p, 'experiment', '')}")
    elif record:
        msg += "; WARNING DAQ run number not read: check the DAQ run table"
    else:
        msg += "; NOT recorded (record=False)"
    table = '\n'.join(f"  {lab} {r['pos']:8.3f}  {r['value']:11.4g}  {signal} {r['roi']:10.4g}  dg1 {r['dg1']:9.4g}"
                      f"  row {r['row']:6.1f}  col {r['col']:6.1f}" for r in rows)
    note = f"{msg}\n{mpv} scan, {len(rows)} points, {dwell:g} s each, start {p0:.3f}\n{table}"
    # record + eLog (x.log posts with the current DAQ run = this scan's run, the run has ended)
    err = None
    try:
        x.log(note)
    except Exception as ex:
        err = ex
    if err is not None or not hasattr(x, 'log'):
        print(f"WARNING eLog/record note failed ({err!r}): {msg}")
    return dict(peak=peak, fwhm=fwhm, edge=edge, rows=rows, run=run, csv=str(out), contrast=contrast,
                target=target, start=p0, aborted=aborted, outside=outside, motor=mpv, how=how)


def seer_scan(x, axis='y', half=1.0, step=0.1, dwell=2.0, centre=None, motor=None, backlash=0.1, signal='frame',
              record=True, set_peak=True, check_beam=True, min_contrast=1.5, export=None, window=None, **kw):
    """SEER (Ge(620) + epix100_1) alignment scan: x.rowland_scan on a SEER stage, relative to the present position.
    axis 'y' / 'z' = profile seer_parker (MFX:USR:MMS:09 / :08; the axis label of :08 is to confirm); motor= any
    other motor PV. Signal: the AMI exports <export>:seer_frame (epix100_1 >= 2 keV full-frame sum; 'roi' = the SEER
    ROI box) / seer_dg1, line centroid seer_row / seer_col, from mfx_jet_min_seer.fc (make_jet_min.py --seer
    epix100_1). Peak set from below, or the stage goes back (also on any error); one recorded DAQ run, CSV, eLog.
    The SEER energy map is invalid after any SEER move: take a new one afterwards (DCCM-in lines)."""
    mpv = motor or x.profile.seer_parker[axis]
    kw.pop('prefix', None)
    kw.pop('label', None)
    return rowland_scan(x, half=half, step=step, dwell=dwell, centre=centre, motor=mpv, backlash=backlash,
                        signal=signal, export=export, record=record, set_peak=set_peak, check_beam=check_beam,
                        window=window, min_contrast=min_contrast, prefix='seer', label='seer_scan', **kw)


def _write_scan_csv(out, rows, mpv, source):
    """Points CSV of rowland_scan / seer_scan (the offline analysis reads t_dwell_start/end and pitch_sp)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, 'w', newline='') as f:
        wr = csv.writer(f)
        wr.writerow(['point', 'pitch_sp', 'pitch_rbv', 'value', 'signal', 'dg1', 'n_signal', 'centroid_row',
                     'centroid_col', 't_dwell_start', 't_dwell_end', 'motor', 'signal_pv'])
        for i, r in enumerate(rows):
            wr.writerow([i, r['pos'], r['rbv'], r['value'], r['roi'], r['dg1'], r['n'], r['row'], r['col'],
                         r['t0'], r['t1'], mpv, source])


def offline_cmd(x, run, csv_path, roi, det, every=1):
    """The S3DF shell command that analyses a recorded rowland_scan / seer_scan run for a detector ROI."""
    p = x.profile
    return (f"source {p.s3df_psana_env} && python {p.rowland_offline_script} {run} --points {csv_path} --roi "
            f"{roi[0]} {roi[1]} {roi[2]} {roi[3]} --exp {p.experiment} --det {det} --every {int(every)} --json")


def remote_scan_values(x, run, csv_path, roi, det, every=1, user=None):
    """Run offline/rowland_scan_offline.py for a recorded scan on S3DF over ssh (<user>@psana.sdf, as mfx/vernier.py
    does; it may ask for the password), the points CSV sent on stdin; return its RESULT dict (per point value / n /
    row / col, peak), else None with the command to run by hand printed. user: profile s3df_user, else asked
    (Enter: print the command only)."""
    import json
    import subprocess
    from pathlib import Path
    p = x.profile
    cmd = offline_cmd(x, run, csv_path, roi, det, every)
    remote = offline_cmd(x, run, '-', roi, det, every)       # the hutch file may not be visible yet on S3DF
    user = user or getattr(p, 's3df_user', None)
    if not user:
        user = str(getattr(x, '_ask', input)("S3DF user for the scan analysis (ssh <user>@psana.sdf; Enter: print the "
                                             "command instead): ")).strip()
    if not user or user.lower() in ('yes', 'no'):
        print(f"on S3DF: {cmd}")
        return None
    print(f"analysing run {run} on S3DF as {user} ({det} rows {roi[0]}-{roi[1]} x cols {roi[2]}-{roi[3]}); "
          f"ssh may ask for the password; Ctrl-C stops it")
    try:
        r = subprocess.run(['ssh', f'{user}@psana.sdf', remote], input=Path(csv_path).read_text(),
                           stdout=subprocess.PIPE, text=True, timeout=float(p.remote_timeout_s))
    except (subprocess.TimeoutExpired, OSError) as e:
        print(f"analysis on S3DF failed ({type(e).__name__}: {e}); on S3DF: {cmd}")
        return None
    lines = (r.stdout or '').splitlines()
    for ln in lines:
        if not ln.startswith('RESULT '):
            print(ln)
    res = next((ln for ln in reversed(lines) if ln.startswith('RESULT ')), None)
    if res is None:
        print(f"analysis on S3DF gave no result (exit {r.returncode}); on S3DF: {cmd}")
        return None
    return json.loads(res[len('RESULT '):])


def rowland_set(x, pitch, motor=None, backlash=0.2, window='profile'):
    """Rowland C6 pitch (motor= any other motor) to `pitch` from below, e.g. the peak of an analysis run by hand; the
    pitch window applies to the C6 TILT (window=None: none). Logged."""
    from pcdsdevices.epics_motor import EpicsMotorInterface
    p = x.profile
    mpv = motor or p.rowland_motors['tilt']
    if window == 'profile':
        window = getattr(p, 'rowland_pitch_window', None) if mpv == p.rowland_motors['tilt'] else None
    q = float(pitch)
    if window is not None and not float(window[0]) <= q <= float(window[1]):
        raise ValueError(f"rowland_set: {q:.3f} outside the allowed window {window[0]:g}..{window[1]:g} of {mpv}")
    m = EpicsMotorInterface(mpv, name='rowland_set_motor')
    m.wait_for_connection(timeout=5.0)
    q0 = float(m.position)
    m.mv(q - backlash, wait=True, timeout=MOTOR_MOVE_TIMEOUT_S)
    m.mv(q, wait=True, timeout=MOTOR_MOVE_TIMEOUT_S)
    now = float(m.position)
    x.log(f"rowland_set: {mpv} {q0:.3f} -> {now:.3f} (asked {q:.3f}, from below)")
    return now


# ---------------------------------------------------------------------------
# XRT spectrometer: reference position, centring at an energy, pixel -> energy map (PI 12-06)
#
# Reference = a position the operator centred by hand (spatially and spectrally) at a known energy. Any other
# centre energy is reached by the park-formula *changes* from it (dth = f(E) - f(E_ref), dtth = 2 dth,
# dcamy = -0.111 mm/keV dE), the same relative rule as basic_xanes(track='all'), which held the seeded spike at
# px 547 +- 2 over 33 eV on 12-04 (run 13). The map E(px) = e0 + disp (px - px0) holds only at the geometry it
# was measured at (stored with it); xrt_energy() warns when the arm has moved since.

def _xrt_axes(x):
    h = x.dev.xrt.hxrsss
    return h, dict(th=float(h.th.position), tth=float(h.tth.position), camy=float(h.camy.position))


XRT_TH_PX_PER_DEG = 125.0     # line shift per degree of crystal th at fixed camera tth (12-11); the map follows tth


def _xrt_map_moved(p, pos):
    """'' if the XRT sits where the map was measured; else the warning: a camera (tth) move invalidates the map, a
    crystal (th) move only shifts the line by about XRT_TH_PX_PER_DEG px/deg (12-12: map at th 38.8843, used at
    39.0263, about 18 px = 1 eV)."""
    dtth = abs(pos['tth'] - p.xrt_map_tth)
    dth = abs(pos['th'] - p.xrt_map_th)
    if dtth >= 0.002:
        return f"  !! CAMERA tth MOVED {dtth:.4f} deg since the map: map invalid"
    if dth >= 0.002:
        sh = dth * XRT_TH_PX_PER_DEG
        return (f"  !! crystal th moved {dth:.4f} deg since the map (camera tth unchanged): energies uncertain by about "
                f"{sh:.0f} px = {sh * p.xrt_map_disp:.1f} eV; check with a DCCM-in line")
    return ''


def xrt_where(x, quiet=False):
    """Present XRT axes; with a reference, the centre energy they correspond to; with a map, the map check."""
    import numpy as np
    p = x.profile
    _, pos = _xrt_axes(x)
    lines = [f"XRT now: th {pos['th']:.4f}  tth {pos['tth']:.4f}  camy {pos['camy']:.4f}"]
    e_c = None
    if p.xrt_ref_eV is not None:
        # invert f(E) - f(E_ref) = th - th_ref near E_ref (f is smooth; 3 Newton steps)
        e = float(p.xrt_ref_eV)
        for _ in range(3):
            g = _f_th(e) - _f_th(p.xrt_ref_eV) - (pos['th'] - p.xrt_ref_th)
            e -= g / ((_f_th(e + 0.5) - _f_th(e - 0.5)) / 1.0)
        e_c = e
        tth_exp = p.xrt_ref_tth + 2 * (pos['th'] - p.xrt_ref_th)
        lines.append(f"reference {p.xrt_ref_eV:.2f} eV at th {p.xrt_ref_th:.4f} tth {p.xrt_ref_tth:.4f}: centre now "
                     f"~{e_c:.1f} eV (tth {'consistent' if abs(pos['tth'] - tth_exp) < 0.01 else 'OFF by %+.3f deg' % (pos['tth'] - tth_exp)})")
    else:
        lines.append("no reference: x.xrt_set_reference(E) after centring by hand")
    if p.xrt_map_px0 is not None:
        lines.append(f"map E = {p.xrt_map_e0:.2f} + {p.xrt_map_disp:.5f} (px - {p.xrt_map_px0:.1f}) eV, measured at th "
                     f"{p.xrt_map_th:.4f} tth {p.xrt_map_tth:.4f}" + _xrt_map_moved(p, pos))
    if not quiet:
        print('\n'.join(lines))
    return dict(pos=pos, centre_eV=e_c, lines=lines)


def xrt_set_reference(x, e_eV, reason='centred by hand'):
    """Store the present XRT position as the reference: centred (spatially and spectrally) at e_eV (true eV)."""
    _, pos = _xrt_axes(x)
    x.profile_set(xrt_ref_eV=float(e_eV), xrt_ref_th=pos['th'], xrt_ref_tth=pos['tth'], xrt_ref_camy=pos['camy'])
    msg = (f"XRT reference: {float(e_eV):.2f} eV at th {pos['th']:.4f}, tth {pos['tth']:.4f}, camy {pos['camy']:.4f} "
           f"({reason})")
    x.log(msg)
    return pos


def xrt_targets(x, e_eV):
    """Axis targets that centre e_eV, relative to the reference (no motion)."""
    p = x.profile
    if p.xrt_ref_eV is None:
        raise ValueError("no XRT reference: centre by hand, then x.xrt_set_reference(E)")
    dth = _f_th(float(e_eV)) - _f_th(float(p.xrt_ref_eV))
    return dict(th=p.xrt_ref_th + dth, tth=p.xrt_ref_tth + 2 * dth,
                camy=p.xrt_ref_camy - 0.111 * (float(e_eV) - float(p.xrt_ref_eV)) / 1000.0)


def xrt_center(x, e_eV, move=True, camy=False, backlash=0.05, timeout=120.0):
    """Centre the XRT on e_eV (true eV) from the reference. Crystal first, then the camera arm; each from below
    (backlash deg). camy=True also moves camera Y (the change is < 0.01 mm within +-50 eV, so off by default).
    move=False only prints. Explicit operator call: allowed with xrt_locked (the lock stops automatic moves)."""
    h, pos = _xrt_axes(x)
    t = xrt_targets(x, e_eV)
    print(f"XRT centre {float(e_eV):.2f} eV: th {pos['th']:.4f} -> {t['th']:.4f} ({t['th'] - pos['th']:+.4f}), "
          f"tth {pos['tth']:.4f} -> {t['tth']:.4f} ({t['tth'] - pos['tth']:+.4f}), camy {pos['camy']:.4f} -> "
          f"{t['camy']:.4f}{'' if camy else ' (not moved)'}")
    if not move:
        return t
    for ax, key in ((h.th, 'th'), (h.tth, 'tth')) + (((h.camy, 'camy'),) if camy else ()):
        b = backlash if key != 'camy' else 0.01
        ax.move(t[key] - b, wait=True, timeout=timeout)
        ax.move(t[key], wait=True, timeout=timeout)
    _, now = _xrt_axes(x)
    x.log(f"XRT centred for {float(e_eV):.2f} eV (from reference {x.profile.xrt_ref_eV:.2f}): th {now['th']:.4f}, "
          f"tth {now['tth']:.4f}, camy {now['camy']:.4f}; the pixel map must be re-anchored at this position "
          f"(x.xrt_set_map) unless it was measured here")
    return now


def xrt_set_map(x, e0_eV, px0, disp=0.05793, source=''):
    """Store the pixel map E = e0 + disp (px - px0) for the PRESENT XRT position (e.g. Fe edge px = 7111.2 eV)."""
    _, pos = _xrt_axes(x)
    x.profile_set(xrt_map_e0=float(e0_eV), xrt_map_px0=float(px0), xrt_map_disp=float(disp),
                  xrt_map_th=pos['th'], xrt_map_tth=pos['tth'])
    x.log(f"XRT map: E = {float(e0_eV):.2f} + {float(disp):.5f} (px - {float(px0):.1f}) eV at th {pos['th']:.4f}, "
          f"tth {pos['tth']:.4f} ({source}); AMI xrt_energy PARAMS e0={float(e0_eV)}, px0={float(px0)}, "
          f"disp={float(disp)}, th0={pos['th']:.4f}")


def xrt_energy(x, px):
    """True energy of XRT pixel(s) from the stored map; warns if the arm moved since the map was measured."""
    import numpy as np
    p = x.profile
    if p.xrt_map_px0 is None:
        raise ValueError("no XRT map: x.xrt_set_map(e0, px0) at this position (Fe edge pixel = 7111.2 eV)")
    _, pos = _xrt_axes(x)
    e = p.xrt_map_e0 + p.xrt_map_disp * (np.asarray(px, float) - p.xrt_map_px0)
    warn = _xrt_map_moved(p, pos)
    if warn:
        print(f"WARNING{warn}")
    for a, b in zip(np.atleast_1d(px), np.atleast_1d(e)):
        print(f"  px {float(a):7.1f} -> {float(b):.2f} eV")
    return e


def _xrt_filter(x, pos, timeout=480.0):
    """Move the XRT filter wheel (STEP:XRT1:446, deg) and wait: it arrives 2.5-6 min after a request (12-11)."""
    from pcdsdevices.epics_motor import EpicsMotorInterface
    if x.dev.world is not None:
        x.dev.world.put(x.profile.xrt_filter_motor + ':MOTR', float(pos))
        return
    m = EpicsMotorInterface(x.profile.xrt_filter_motor + ':MOTR', name='xrt_filter_wheel')
    m.wait_for_connection(timeout=5.0)
    print(f"XRT filter wheel -> {float(pos):g} deg (2.5-6 min; waiting up to {timeout:.0f} s)")
    m.mv(float(pos), wait=True, timeout=timeout)
    print(f"XRT filter wheel at {m.position:.2f} deg")


def xrt_foil_scan(x, grid=None, dwell=2.0, order=('out', 'in'), check_beam=False, tfs=None):
    """XRT Fe-foil fine scan, DCCM IN, mono beam on the XRT (usable during a hutch access: the XRT is upstream of
    the hutch, so the MFX pulse picker / stopper may be closed; the beam check is off by default).
    One basic_xanes run per foil state on the same grid (default 7100-7125 eV in 0.5 eV, 51 points, 2 s: ~5 min
    each, under the 9 min DAQ limit): foil OUT (reference) then foil IN, then the foil goes back OUT.
    The XRT is not moved (it is the calibration: no XRT tracking); tfs=True moves the TFS stage with the energy
    (basic_xanes tfs). Offline: offline/xrt_foil_fine.py --out <run> --in <run> gives the Fe edge
    on dccm_E_plc (-> DCCM offset) and the XRT pixel map at this XRT position (-> x.xrt_set_map)."""
    import numpy as np
    p = x.profile
    if x.dev.dccm_state() != 'IN':
        raise RuntimeError("xrt_foil_scan needs the DCCM IN (mono line on the XRT)")
    g = [float(e) for e in (np.arange(7100.0, 7125.01, 0.5) if grid is None else grid)]
    pos = {'out': p.xrt_foil_out_position, 'in': p.xrt_fe_foil_position}
    runs = {}
    try:
        for state in order:
            print(f"--- XRT Fe foil {state.upper()} ---")
            _xrt_filter(x, pos[state])
            r = basic_xanes(x, grid=g, dwell=dwell, check_beam=check_beam, tfs=tfs) or {}
            runs[state] = r.get('run')
            if r.get('status') != 'complete':
                print(f"STOP: foil {state} run {r.get('run')} {r.get('status')}")
                break
    finally:
        try:
            _xrt_filter(x, pos['out'])
        except Exception as ex:
            print(f"WARNING XRT foil not taken out ({ex!r}): move STEP:XRT1:446 to {pos['out']} by hand")
    cmd = (f"python offline/xrt_foil_fine.py --out {runs.get('out')} --in {runs.get('in')} "
           f"--exp {getattr(p, 'experiment', '')}"
           if runs.get('out') and runs.get('in') else 'incomplete')
    x.log(f"XRT Fe-foil fine scan {g[0]:.1f}-{g[-1]:.1f} eV ({len(g)} points, {dwell:g} s): foil out run "
          f"{runs.get('out')}, foil in run {runs.get('in')}; XRT th {x.dev.xrt.hxrsss.th.position:.4f}; analysis: {cmd}")
    return runs


def fine_grids():
    """Ferricyanide fine grids (true eV; 12-04 smalldata: pre-edge ~7113, rising edge 7117-7124, half height
    7126.3, white line 7131.0, minimum ~7137). A and B overlap at 7120-7125 eV for merging; 0.5 eV steps (the
    Si(111) DCCM band is ~1 eV). Each run is < 6 min at 4 s, under the 9 min DAQ limit."""
    import numpy as np
    fa = [7100.0, 7104.0, 7107.0] + [float(e) for e in np.round(np.arange(7108.0, 7125.01, 0.5), 2)]
    fb = [float(e) for e in np.round(np.arange(7120.0, 7138.01, 0.5), 2)] + [7140.0, 7143.0, 7146.0, 7150.0,
                                                                          7155.0, 7160.0]
    return {'A': fa, 'B': fb}


FINE_RUN_MAX_MIN = 8.5          # one DAQ run must stay under 9 min (Jungfrau 500 GiB file limit at ~10.6 min)
FINE_S_PER_POINT_OVERHEAD = 0.6   # measured 12-11 run 94: about 0.5 s per point for the DCCM/SET1 moves


def fine_xanes(x, cycles=6, dwell=4.0, overlap=True, e_overlap=7120.0, grids=None, tfs=None, combine=True,
               overlap_record=False):
    """Fine XANES loop. combine=True (default, PI 12-11): per cycle one x.goto(e_overlap) + x.overlap (re-peaks the
    seed; no DAQ run of its own unless overlap_record=True), then ONE basic_xanes run over grid A and B together
    (sorted, duplicates once: ~70 points, ~5.5 min at 4 s). If that run would exceed FINE_RUN_MAX_MIN it falls
    back to one run per grid. combine=False: the old two runs per cycle, each after its own overlap.
    Stops on Ctrl-C, on an overlap with no peak, or on a scan that is not complete. One eLog line per scan and a
    summary at the end. Returns the list of (cycle, grid, run, status)."""
    gr = dict(grids or fine_grids())
    if overlap and str(getattr(x.settings, 'beam_mode', '')).lower() == 'sase':
        print(f"fine XANES: beam mode SASE: no overlap (SASE is too broad to peak on); SET1 = DCCM + "
              f"{float(getattr(x.profile, 'seed_offset_eV', 0.0) or 0.0):+.1f} eV (x.profile_set(seed_offset_eV=...))")
        overlap = False
    if combine:
        allg = sorted(set(round(float(e), 3) for g in gr.values() for e in g))
        est = len(allg) * (dwell + FINE_S_PER_POINT_OVERHEAD) / 60.0
        if est <= FINE_RUN_MAX_MIN:
            gr = {'AB': allg}
        else:
            print(f"fine XANES: A+B together would take ~{est:.1f} min > {FINE_RUN_MAX_MIN} min (Jungfrau file "
                  f"limit): one run per grid instead")
    done = []
    n_pts = {k: len(v) for k, v in gr.items()}
    per = sum(n * (dwell + FINE_S_PER_POINT_OVERHEAD) for n in n_pts.values()) / 60 + (0.7 * len(gr) if overlap else 0)
    print(f"fine XANES: {cycles} cycles x {', '.join(f'grid {k} ({n} pts, ~{n * (dwell + FINE_S_PER_POINT_OVERHEAD) / 60:.1f} min)' for k, n in n_pts.items())}, "
          f"{dwell:g} s; ~{per:.0f} min per cycle, ~{per * int(cycles) / 60:.1f} h total; Ctrl-C to stop")
    try:
        for c in range(int(cycles)):
            for name, g in gr.items():
                print(f"\n=== fine XANES cycle {c + 1}/{int(cycles)}, grid {name} ({len(g)} points "
                      f"{g[0]:.1f}-{g[-1]:.1f} eV) ===", flush=True)
                if overlap:
                    goto(x, e_overlap)
                    ov = globals()['overlap'](x, read_s=3.0, record=overlap_record)
                    if not ov or ov.get('peak_set1_eV') is None:
                        print(f"STOP: overlap before cycle {c} grid {name} found no peak (DG1 beam? seeding?)")
                        raise StopIteration
                r = basic_xanes(x, grid=g, dwell=dwell, tfs=tfs) or {}
                done.append((c, name, r.get('run'), r.get('status')))
                x.log(f"fine XANES cycle {c} grid {name}: run {r.get('run')} {r.get('status')}")
                if r.get('status') != 'complete':
                    print(f"STOP: cycle {c} grid {name}: {r.get('status')}")
                    raise StopIteration
    except (KeyboardInterrupt, StopIteration):
        pass
    runs = ', '.join(f"{c}{n}:{rn}" for c, n, rn, st in done)
    x.log(f"fine XANES summary: {len(done)} scans ({runs or 'none'})")
    return done


SAMPLE_EMIT_EV = {'ferricyanide': 7131.0, 'ip_foil': 7135.0}   # strong Fe K-alpha emission (true eV)


def sample_change(x, name, emit_eV=None, rowland=True, half=0.5, step=0.025, dwell=1.0, overlap_after=True,
                  e_overlap=7120.0):
    """After putting in a new sample: set it, go to an energy with strong K-alpha emission (ferricyanide: white
    line 7131; IP foil 7135; or emit_eV), maximise K-alpha with a fine Rowland pitch scan around the present pitch
    (x.rowland_scan, peak set, recorded, eLog), then back to e_overlap and re-peak the seed (x.overlap).
    The scan reads the AMI exports of mfx_jet_min.fc (or mfx_rowland_align.fc):
    x.profile_set(ami_rowland_export='<prefix>:ana:jet_min:data') once."""
    x.set_sample(name)
    e = float(emit_eV) if emit_eV is not None else SAMPLE_EMIT_EV.get(str(name), 7131.0)
    out = dict(sample=name, emit_eV=e)
    goto(x, e)
    if rowland:
        r = rowland_scan(x, half=half, step=step, dwell=dwell) or {}
        out['rowland'] = {k: r.get(k) for k in ('peak', 'fwhm', 'edge', 'run')}
        if r.get('edge'):
            print("Rowland peak at the scan edge: x.rowland_scan(half=1.0, step=0.05) to widen, then re-run")
    if overlap_after:
        goto(x, e_overlap)
        ov = globals()['overlap'](x, read_s=3.0) or {}
        out['seed_offset_eV'] = ov.get('offset_eV')
    x.log(f"sample change -> {name}: emission at {e:.1f} eV; Rowland "
          f"{'peak %.3f (FWHM %s, run %s)' % (out['rowland']['peak'], out['rowland']['fwhm'], out['rowland']['run']) if rowland and out.get('rowland', {}).get('peak') is not None else 'not changed'}; "
          f"seed offset {out.get('seed_offset_eV')}")
    return out


def tfs_anchor(x, e_eV, z_mm=None):
    """Record this shift's best focus on the sample: (e_eV, z_mm); z_mm None = the stage readback now. Sets
    profile tfs_focus_anchor (logged, eLog) and prints the track over the XANES grid."""
    d = x.dev
    z = float(d.tfs.translation.position) if z_mm is None else float(z_mm)
    x.profile_set(tfs_focus_anchor=(float(e_eV), z))
    from .profile import tfs_model_z
    off = z - tfs_model_z(x.profile, e_eV)
    lo, hi = x.profile.tfs_stage_range_mm
    pts = [7085.0, 7100.0, 7120.0, 7140.0, 7160.0]
    trk = ', '.join(f"{e:.0f}:{tfs_target(x.profile, e):.1f}" for e in pts)
    print(f"TFS anchor {e_eV:.1f} eV at {z:.1f} mm (model offset {off:+.1f} mm); track eV:mm {trk}; stage range {lo}-{hi}")
    x.log(f"TFS focus anchor: best focus on the sample at {e_eV:.1f} eV with the stage at {z:.2f} mm "
          f"(model offset {off:+.1f} mm); track {trk}")
    return dict(e_eV=float(e_eV), z_mm=z, offset_mm=off)


def tfs_where(x, e_eV=None):
    """TFS stage now, the tracked target at e_eV (default: SET1 now) and the expected beam FWHM."""
    d = x.dev
    z = float(d.tfs.translation.position)
    a = getattr(x.profile, 'tfs_focus_anchor', None)
    if e_eV is None:
        try:
            e_eV = float(VernierRequest(d, d.clock).get())
        except Exception:
            e_eV = None
    if not a or e_eV is None:
        print(f"TFS stage {z:.2f} mm; " + ("no anchor this shift (x.tfs_anchor)" if not a else "energy unknown"))
        return dict(z_mm=z)
    zt = tfs_target(x.profile, e_eV)
    print(f"TFS stage {z:.2f} mm; target at {e_eV:.1f} eV {zt:.2f} mm (focus {z - zt:+.1f} mm off, expected FWHM "
          f"{defocus_um(z - zt):.1f} um); anchor {a[0]:.1f} eV / {a[1]:.1f} mm; tracking in scans "
          f"{'ON' if x.profile.tfs_track_scans else 'OFF'}")
    return dict(z_mm=z, target_mm=zt, fwhm_um=defocus_um(z - zt))
