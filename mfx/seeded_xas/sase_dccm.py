"""SASE + DCCM scans of mfx102094427 (PLAN_mfx102094427 sections 5 and 8.2).

x.sase_scan(): the DCCM stepped over the top of the SASE with SET1 fixed, so the SASE spectrum is seen through the
~1 eV DCCM band; a Gaussian fit gives the SASE centre on the DCCM energy axis, and with it the SET1 follow offset
(SET1 = DCCM + offset) that keeps the SASE on the band in basic_xanes / goto. A SET1 "overlap" across a 15-25 eV
FWHM SASE is a plateau (12-11), so the DCCM is the axis that is scanned.
"""
import csv
import math
import time

from .basic import TfsTracker, beam_check, dccm_from_below, tfs_target, tfs_to, xrt_tracker
from .requests import KRequest, VernierRequest
from .scan import DaqRun

KACT_PV = 'USEG:UNDH:1850:KAct'     # undulator K readback: an ACR K change moves the SASE centre (12-11: +26..+28 eV)
SASE_PRIOR_EV = 0.0                 # SASE centre - SET1 without a measurement (12-11: +5.5, then -27; 12-12 about -10)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return float('nan')


def _track_pos(trk, e):
    """XRT to e if tracking (XrtTracker), then th, tth, camy as read (NaN when not tracking): the XRT energy map
    moves with them, so every tracked point logs all three."""
    if trk is None:
        return float('nan'), float('nan'), float('nan')
    trk.goto(e)
    return float(trk.h.th.position), float(trk.h.tth.position), float(trk.h.camy.position)


def dccm_offset(x):
    """DCCM offset (true - PLC, eV) set this shift (x.set_dccm_offset), else 0."""
    try:
        acc = x.rec.accepted('dccm_offset')
        return float(acc['value']) if acc else 0.0
    except Exception:
        return 0.0


def sase_scan(x, half=30.0, step=2.0, read_s=1.0, centre=None, record=True, apply=False, recentre=1, backlash=1.0,
              check_beam=True, monitor=None, fwhm_range=(8.0, 30.0), track=None, tfs=None):
    """DCCM over the top of the SASE, DCCM IN: SET1 is not written; the DCCM steps from below over centre +- half
    (true eV; DCCM setpoint = E - DCCM offset), a read_s CA mean of (monitor - pedestal) / gas detector at each step,
    Gaussian + constant fit (energy_calib.fit_peak) -> SASE centre and FWHM. A peak at the window edge moves the
    window there and repeats (recentre times). centre: None = where the follow offset puts the SASE (SET1 - offset,
    or SET1 without one); give centre= when that is far off: SET1 + 2.5 eV (pink SASE - SET1), or the pink SASE read
    on the XRT before the DCCM went in (the XRT is downstream of the DCCM: DCCM in, it shows only the mono line,
    never the SASE). A fit counts only with the
    FWHM inside fwhm_range (8-30 eV: SASE through the ~1 eV band). Afterwards the DCCM sits at the SASE centre (from
    below), or back at its start when there is no fit; a Ctrl-C or an error also puts it back. apply=True sets the follow offset seed_offset_eV = SET1 - SASE centre (DCCM setpoint scale),
    used by basic_xanes / goto (SET1 = DCCM + offset), with SET1, SET2 and KAct of the measurement in the eLog.
    One recorded DAQ run (record=True) for all windows, points CSV, eLog line. Returns the fit and the offset.
    track='th' / 'all': the XRT follows the DCCM energy (default None: parked); tfs=True: the TFS stage keeps the
    focus with the DCCM energy (default profile tfs_track_scans, False). Both end at the SASE centre when the DCCM is
    left there, else back at their start."""
    import numpy as np
    from mfx.energy_calib import fit_peak
    d, p = x.dev, x.profile
    if d.dccm_state() != 'IN':
        print("sase_scan: the DCCM is not IN; this scan needs the mono band (x.dccm_in() first)")
        return None
    off = dccm_offset(x)
    vr = VernierRequest(d, d.clock)
    set1 = vr.get()
    try:
        set2 = _f(KRequest(d).get())
    except Exception:
        set2 = float('nan')
    kact = _f(d.get(KACT_PV))
    so = getattr(p, 'seed_offset_eV', None)
    if centre is not None:
        c = float(centre)
        why = 'centre='
    elif not math.isfinite(set1):
        print("sase_scan: SET1 not readable: give centre= (true eV)")
        return None
    elif so is not None:
        c = set1 - float(so) + off
        why = f"follow offset {float(so):+.2f} eV"
    else:
        c = set1 + SASE_PRIOR_EV + off
        why = f"no follow offset yet: SET1 {SASE_PRIOR_EV:+.0f} eV"
    mon_key = monitor or getattr(x.settings, 'tput_mon', None) or p.throughput_default
    mon = p.throughput_monitors[mon_key]
    ped = float(p.dg1_pedestal) if mon_key == 'DG1' else 0.0
    sp0 = _f(d.dccm_setpoint_eV())
    if not math.isfinite(sp0):
        sp0 = _f(d.dccm_rbv_eV()[0])
    n = int(round(2 * half / step)) + 1
    print(f"sase_scan: SET1 {set1:.2f} fixed, SET2 {set2:.2f}, KAct {kact:.4f}; DCCM {c - half:.1f} -> {c + half:.1f} eV "
          f"true ({why}; DCCM offset {off:+.2f}) in {step:g} eV, {n} points, {read_s:g} s each, "
          f"({mon_key} - {ped:g}) / GD; ~{n * (read_s + 0.6) / 60:.1f} min per window")
    if check_beam and not beam_check(x, 'sase_scan'):
        print("sase_scan: not started (beam check)")
        return None
    trk = xrt_tracker(x, track, (sp0 + off) if math.isfinite(sp0) else c, 'sase_scan')
    if tfs is None:
        tfs = bool(getattr(p, 'tfs_track_scans', False))
    if tfs:
        tfs_target(p, c)                        # no TFS anchor this shift: refuse before anything moves
    tt = None
    rows, fits, run, status = [], [], None, 'failed'
    daq = DaqRun(d, d.clock, printer=print) if record else None
    try:
        if daq is not None:
            run = daq.begin(True)
        for w in range(int(recentre) + 1):
            es = [round(c - half + i * step, 3) for i in range(n)]
            if tfs:
                z0 = tt.z0 if tt is not None else None
                tt = TfsTracker(d, p, es, clamp=True)
                if z0 is not None:
                    tt.z0 = z0                  # the stage goes back to where it was before the first window
                if tt.clamped:
                    print(f"sase_scan: TFS track held at the stage range for {len(tt.clamped)} points")
            win, last = [], None
            for j, e in enumerate(es):
                if tt is not None:
                    tt.goto(e, j)                  # non-blocking: the stage moves while the DCCM moves
                m = dccm_from_below(d, e - off, back=backlash, last=last)
                last = e - off
                th, tth, cy = _track_pos(trk, e)
                tz = float(tt.stage.position) if tt is not None else float('nan')
                if tt is not None:
                    tt.check(e)
                t0 = time.time()
                rd = d.read_mean(mon, p.gas_detector_pv, read_s) or {}
                sig, gd = _f(rd.get('signal')), _f(rd.get('norm'))
                v = (sig - ped) / gd if (sig == sig and gd == gd and gd > 0) else float('nan')
                pt = dict(window=w, e_true=e, dccm_sp=e - off, dccm_rbv=_f(m.get('rbv_eV')), signal=sig, gd_mJ=gd,
                          value=v, n_signal=rd.get('n_signal'), t_dwell_start=t0, t_dwell_end=time.time(),
                          xrt_th_deg=th, xrt_tth_deg=tth, xrt_camy_mm=cy, tfs_z_mm=tz)
                win.append(pt)
                rows.append(pt)                 # per point: an interrupted window keeps its points in the CSV
                print(f"  {len(win):3d}/{n}  {e:8.2f} eV  {v:10.4g}", end='\r', flush=True)
            print()
            fit = fit_peak([r['e_true'] for r in win], [r['value'] for r in win], fwhm_min=2.0 * step,
                           fwhm_max=float(fwhm_range[1]))
            fits.append(fit)
            if fit.get('edge') and w < int(recentre):
                vals = np.array([r['value'] for r in win], float)
                i = int(np.nanargmax(vals)) if np.isfinite(vals).any() else len(win) // 2
                c = win[i]['e_true'] + fit['edge'] * 0.5 * half
                print(f"sase_scan: {fit.get('reason')}: the window moves to {c:.1f} eV")
                continue
            break
        status = 'complete'
    except KeyboardInterrupt:
        status = 'aborted (Ctrl-C)'
    except Exception as ex:
        status = f"failed: {type(ex).__name__}: {ex}"
    finally:
        if daq is not None:
            try:
                daq.end()
            except BaseException as ex:      # a Ctrl-C here must not skip the DCCM restore
                print(f"WARNING DAQ end: {ex!r}; end the run from the DAQ GUI")
    fit = fits[-1] if fits else {}
    cen, fw = _f(fit.get('center')), _f(fit.get('fwhm'))
    ok = bool(status == 'complete' and fit.get('ok') and fwhm_range[0] <= fw <= fwhm_range[1])
    target = (cen - off) if ok else sp0
    moved = False
    if math.isfinite(target):
        try:
            dccm_from_below(d, target, back=backlash)
            moved = True
        except BaseException as ex:          # a Ctrl-C here must not skip the CSV and the eLog line
            print(f"WARNING DCCM not moved to {target:.2f} eV ({ex!r}): move it by hand (x.goto)")
    sp_now = _f(d.dccm_setpoint_eV())
    placed = moved and math.isfinite(sp_now) and abs(sp_now - target) <= 0.1
    trk_note = ''
    if trk is not None:
        try:
            if ok and placed:
                trk_note = f"; XRT th {trk.goto(cen):.4f} for the centre ({trk.track})"
            else:
                trk.restore()
                trk_note = f"; XRT back at th {trk.th0:.4f}"
        except BaseException as ex:
            print(f"WARNING XRT not moved after sase_scan ({ex!r}): check it")
            trk_note = '; XRT NOT placed: check it'
    if tt is not None:
        try:
            if ok and placed:
                trk_note += f"; TFS {tfs_to(x, cen):.1f} mm for the centre"
            else:
                tt.restore()
                trk_note += f"; TFS back at {tt.z0:.1f} mm"
        except BaseException as ex:
            print(f"WARNING TFS stage not placed after sase_scan ({ex!r}): x.tfs_where")
            trk_note += '; TFS NOT placed: check it'
    shown = [r for r in rows if r['window'] == (rows[-1]['window'] if rows else 0)]
    top = max([r['value'] for r in shown if r['value'] == r['value']] or [float('nan')])
    for r in shown:
        v = r['value']
        bar = '#' * int(40 * v / top) if (v == v and top == top and top > 0 and v > 0) else ''
        print(f"  DCCM {r['e_true']:8.2f}   {v:11.4g}   {bar}")
    offset = (set1 - (cen - off)) if (ok and math.isfinite(set1)) else None
    name = f"run{run:04d}" if isinstance(run, int) else time.strftime('norec_%Y%m%dT%H%M%S')
    out = x.shift_dir / 'points' / f"sase_scan_{name}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, 'w', newline='') as fh:
        wr = csv.DictWriter(fh, fieldnames=['window', 'e_true', 'dccm_sp', 'dccm_rbv', 'signal', 'gd_mJ', 'value',
                                            'n_signal', 't_dwell_start', 't_dwell_end', 'xrt_th_deg', 'xrt_tth_deg',
                                            'xrt_camy_mm', 'tfs_z_mm'])
        wr.writeheader()
        wr.writerows(rows)
    if ok:
        msg = (f"sase_scan {name}: SASE centre {cen:.2f} eV true (DCCM {cen - off:.2f}), FWHM {fw:.1f} eV at SET1 "
               f"{set1:.2f}, SET2 {set2:.2f}, KAct {kact:.4f}: follow offset SET1 - DCCM = "
               + (f"{offset:+.2f} eV" if offset is not None else "unknown (SET1 not readable)")
               + ("; DCCM left at the centre" if placed else "; DCCM NOT at the centre: check it"))
    else:
        msg = (f"sase_scan {name}: {status}; no SASE centre ({fit.get('reason') or 'no fit'}"
               + (f", FWHM {fw:.1f} eV outside {fwhm_range[0]:g}-{fwhm_range[1]:g}" if fw == fw and fit.get('ok') else '')
               + f") at SET1 {set1:.2f}; "
               + (f"DCCM back at {sp0:.2f}" if placed else f"DCCM NOT back at {sp0:.2f}: check it"))
    msg += f"{trk_note}; ({mon_key} - {ped:g}) / GD, {len(rows)} points; points {out}"
    if apply and offset is not None:
        x.profile_set(seed_offset_eV=round(float(offset), 2))
        msg += f"; follow offset seed_offset_eV -> {offset:+.2f} eV (basic_xanes / goto: SET1 = DCCM + offset)"
    elif apply:
        msg += "; follow offset NOT changed"
    x.log(msg)
    return dict(centre_eV=cen if ok else None, fwhm_eV=fw if ok else None, offset_eV=offset, set1_eV=set1,
                set2_eV=set2, kact=kact, ok=ok, status=status, run=run, csv=str(out), fit=fit)


def stochastic_set1(x, e_lo, e_hi, step, gain=1.0, offset=None):
    """SASE-centre targets (true eV) and their SET1 values: SET1 = E - offset at the middle of the range, then
    (E - middle) / gain; offset = SASE centre - SET1 (profile pink_sase_minus_set1_eV)."""
    off = offset if offset is not None else getattr(x.profile, 'pink_sase_minus_set1_eV', None)
    if off is None:
        raise ValueError("stochastic: SASE centre - SET1 in pink is not known: pass offset= (12-12: -10) or "
                         "x.profile_set(pink_sase_minus_set1_eV=...)")
    n = int(round((float(e_hi) - float(e_lo)) / float(step))) + 1
    es = [round(float(e_lo) + i * float(step), 3) for i in range(n)]
    mid = 0.5 * (es[0] + es[-1])
    s1 = [round(mid - float(off) + (e - mid) / float(gain), 3) for e in es]
    return es, s1, float(off)


def _pattern(n, order, k):
    """Index of the k-th point: 'triangle' 0..n-1..1 repeated, 'up' 0..n-1 repeated."""
    if n == 1:
        return 0
    if order == 'up':
        return k % n
    period = 2 * (n - 1)
    j = k % period
    return j if j < n else period - j


def stochastic(x, e_lo=7100.0, e_hi=7165.0, step=5.0, dwell=10.0, runs=1, minutes=8.0, order='triangle',
               gain=1.0, offset=None, label='', record=True, check_beam=True, monitor=None, track=None):
    """Stochastic XANES (DCCM OUT, pink SASE): SET1 walked through the XANES range so the SASE spectra (15-25 eV wide,
    each shot recorded by the XRT) sample it evenly. SASE-centre targets e_lo..e_hi in step (true eV) -> SET1
    (stochastic_set1: offset = SASE - SET1, profile pink_sase_minus_set1_eV; gain = SASE eV per SET1 eV), visited in
    a triangle (order='triangle', up and down) or 'up' pattern, dwell s each, back and forth for as long as each
    recorded DAQ run lasts: `runs` runs of `minutes` (< 8.5 min, Jungfrau file limit), bounded by that time, not by
    the number of points (dwell sets the sweep speed); the pattern carries on across runs. Per point: host-time
    window, SET1 target and readback, a CA mean of (monitor - pedestal) and GD over the dwell (points CSV per run,
    one eLog line per run). SET1 inside the ACR request range (profile acr_list_request). Ctrl-C or an error: the
    run is ended and SET1 goes back to its start. The attenuator is never written: the pink fluence is the
    operator's (PLAN 8.2: <= 5 % Fe excitation per pulse). track='th' / 'all': the XRT follows the SASE target of
    each point (default None: parked) and goes back with SET1."""
    d, p = x.dev, x.profile
    minutes = float(minutes)
    if minutes * 60 > 8.5 * 60:
        raise ValueError(f"minutes={minutes:g} is over the 8.5 min run limit (Jungfrau file limit); use runs=")
    if order not in ('triangle', 'up'):
        raise ValueError("order: 'triangle' or 'up'")
    if d.dccm_state() != 'OUT':
        print("stochastic: the DCCM is not OUT; stochastic XANES runs on the pink beam (x.dccm_out() first)")
        return None
    es, s1s, off = stochastic_set1(x, e_lo, e_hi, step, gain=gain, offset=offset)
    lo, hi = float(p.acr_list_request[0]), float(p.acr_list_request[1])
    bad = [v for v in s1s if not lo <= v <= hi]
    if bad:
        raise ValueError(f"stochastic: SET1 {min(s1s):.1f}..{max(s1s):.1f} leaves the ACR request range "
                         f"{lo:g}..{hi:g} eV")
    vr = VernierRequest(d, d.clock)
    set1_0 = vr.get()
    if not math.isfinite(set1_0):
        print("stochastic: SET1 not readable")
        return None
    mon_key = monitor or getattr(x.settings, 'tput_mon', None) or p.throughput_default
    mon = p.throughput_monitors[mon_key]
    ped = float(p.dg1_pedestal) if mon_key == 'DG1' else 0.0
    cyc = 2 * (len(es) - 1) if order == 'triangle' and len(es) > 1 else len(es)
    print(f"stochastic{(' [' + label + ']') if label else ''}: SASE centres {es[0]:.0f}..{es[-1]:.0f} eV in {step:g} "
          f"({len(es)} points; SET1 {s1s[0]:.1f}..{s1s[-1]:.1f}, SASE - SET1 {off:+.1f} eV, gain {gain:g}), {order}, "
          f"{dwell:g} s each ({cyc} points per up-and-down sweep): back and forth until {minutes:g} min of recording, "
          f"{int(runs)} run(s); SET1 now {set1_0:.2f}")
    if check_beam and not beam_check(x, 'stochastic'):
        print("stochastic: not started (beam check)")
        return None
    trk = xrt_tracker(x, track, set1_0 + off, 'stochastic')
    out, k, stop = [], 0, False
    for rr in range(int(runs)):
        rows, run, status = [], None, 'failed'
        daq = DaqRun(d, d.clock, printer=print) if record else None
        t_run0 = time.time()
        try:
            if daq is not None:
                run = daq.begin(True)
            print(f"stochastic run {rr + 1}/{int(runs)}: DAQ run {run}")
            while time.time() - t_run0 + float(dwell) <= minutes * 60:      # bounded by the recording time only
                i = _pattern(len(es), order, k)
                w = vr.write(s1s[i], settle_s=0.0)
                th, tth, cy = _track_pos(trk, es[i])
                t0 = time.time()
                rd = d.read_mean(mon, p.gas_detector_pv, float(dwell)) or {}
                sig, gd = _f(rd.get('signal')), _f(rd.get('norm'))
                rows.append(dict(point=len(rows), k=k, sase_target_eV=es[i], set1_sp=s1s[i], set1_rbv=_f(w.get('readback')),
                                 signal=sig, gd_mJ=gd, value=(sig - ped) / gd if (sig == sig and gd == gd and gd > 0) else float('nan'),
                                 n_signal=rd.get('n_signal'), t_dwell_start=t0, t_dwell_end=time.time(), xrt_th_deg=th,
                                 xrt_tth_deg=tth, xrt_camy_mm=cy))
                print(f"  {len(rows):4d}  {time.time() - t_run0:5.0f} / {minutes * 60:.0f} s  SASE {es[i]:7.1f}  SET1 {s1s[i]:8.2f}",
                      end='\r', flush=True)
                k += 1
            print()
            status = 'complete'
        except KeyboardInterrupt:
            status, stop = 'stopped (Ctrl-C)', True
        except Exception as ex:
            status, stop = f"failed: {type(ex).__name__}: {ex}", True
        finally:
            if daq is not None:
                try:
                    daq.end()
                except BaseException as ex:
                    print(f"WARNING DAQ end: {ex!r}; end the run from the DAQ GUI")
        name = f"run{run:04d}" if isinstance(run, int) else time.strftime('norec_%Y%m%dT%H%M%S')
        f = x.shift_dir / 'points' / f"stochastic_{name}.csv"
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, 'w', newline='') as fh:
            wr = csv.DictWriter(fh, fieldnames=['point', 'k', 'sase_target_eV', 'set1_sp', 'set1_rbv', 'signal', 'gd_mJ',
                                                'value', 'n_signal', 't_dwell_start', 't_dwell_end', 'xrt_th_deg',
                                                'xrt_tth_deg', 'xrt_camy_mm'])
            wr.writeheader()
            wr.writerows(rows)
        cover = sorted({r['sase_target_eV'] for r in rows})
        msg = (f"stochastic {name}{(' [' + label + ']') if label else ''}: {status}; {len(rows)} points in "
               f"{time.time() - t_run0:.0f} s, SASE targets {cover[0] if cover else float('nan'):.0f}..{cover[-1] if cover else float('nan'):.0f} eV "
               f"({len(cover)} of {len(es)}) by SET1 {min(s1s):.1f}..{max(s1s):.1f} (SASE - SET1 {off:+.1f}, gain {gain:g}, "
               f"{order}, {dwell:g} s); DCCM OUT; ({mon_key} - {ped:g}) / GD per point in {f}")
        x.log(msg)
        out.append(dict(run=run, status=status, csv=str(f), points=len(rows)))
        if stop:
            break
    try:
        vr.write(set1_0 - 1.0, settle_s=0.0)
        vr.write(set1_0, settle_s=0.3)
        print(f"stochastic: SET1 back at {set1_0:.2f}")
    except BaseException as ex:
        print(f"WARNING stochastic: SET1 NOT back at {set1_0:.2f} ({ex!r}): x.goto({set1_0:.2f}) with the DCCM out")
    if trk is not None:
        try:
            trk.restore()
            print(f"stochastic: XRT back at th {trk.th0:.4f}")
        except BaseException as ex:
            print(f"WARNING stochastic: XRT NOT back at th {trk.th0:.4f} ({ex!r}): check it")
    return out


def stochastic_fixed(x, seconds=480.0, runs=1, e=None, label='', record=True, check_beam=True, track=None):
    """Basic stochastic XANES, DCCM OUT, nothing moves: `runs` recorded runs of `seconds` (<= 8.5 min, Jungfrau
    limit) at the present SET1, or after SET1 is set (from below) for a SASE centre e (true eV; SET1 = e - (SASE -
    SET1), profile pink_sase_minus_set1_eV). The runs are x.static runs (points CSV and eLog line per run; Ctrl-C ends
    the current run) labelled with SET1 and the SASE-centre estimate. track='th' / 'all' with e=: the XRT moves to
    that SASE energy once (default None)."""
    from . import shift3
    d, p = x.dev, x.profile
    if float(seconds) > 8.5 * 60:
        raise ValueError(f"seconds={seconds:g} is over the 8.5 min run limit (Jungfrau file limit); use runs=")
    if d.dccm_state() != 'OUT':
        print("stochastic_fixed: the DCCM is not OUT; stochastic XANES runs on the pink beam (x.dccm_out() first)")
        return None
    vr = VernierRequest(d, d.clock)
    off = getattr(p, 'pink_sase_minus_set1_eV', None)
    if e is not None:
        _, s1s, off = stochastic_set1(x, e, e, 1.0)
        lo, hi = float(p.acr_list_request[0]), float(p.acr_list_request[1])
        if not lo <= s1s[0] <= hi:
            raise ValueError(f"stochastic_fixed: SET1 {s1s[0]:.1f} outside the ACR request range {lo:g}..{hi:g} eV")
        s_before = vr.get()
        vr.write(s1s[0] - 1.0, settle_s=0.0)
        vr.write(s1s[0], settle_s=0.3)
        trk = xrt_tracker(x, track, s_before + off, 'stochastic_fixed') if math.isfinite(s_before) else None
        if trk is not None:
            print(f"stochastic_fixed: XRT th {trk.goto(float(e)):.4f} for the SASE at {float(e):.1f} eV")
    elif track:
        print("stochastic_fixed: no e=, nothing moves: no XRT tracking")
    set1 = vr.get()
    est = (f"SASE ~{set1 + float(off):.0f} eV" if (off is not None and math.isfinite(set1))
           else "SASE - SET1 not known")
    if check_beam and not beam_check(x, 'stochastic_fixed'):
        print("stochastic_fixed: not started (beam check)")
        return None
    lab = f"stochastic fixed, SET1 {set1:.2f} ({est}){(', ' + label) if label else ''}"
    print(f"stochastic_fixed: {int(runs)} run(s) of {float(seconds):g} s, nothing moves; {lab}")
    return shift3.static(x, seconds=seconds, label=lab, n=runs, record=record)


# ---------------------------------------------------------------------------
# Mono XANES (PLAN 8.1): named grids, run-length guard, cycles

GRIDS = {
    # 42 points: pre-edge, the edge and the dichroic features in 1 eV, the post-edge in 2-5 eV (PLAN 8.1)
    'heme': ([7100.0, 7105.0, 7108.0] + [float(e) for e in range(7110, 7139)]
             + [7140.0, 7142.0, 7144.0, 7146.0, 7148.0, 7150.0, 7153.0, 7156.0, 7160.0, 7165.0]),
    # 16 points for low hit rates: pre-edge 7112-7114 and the dichroic features at 7130, 7137, 7160 (Arcovito 2007)
    'heme_dichroic': [7105.0, 7112.0, 7113.0, 7114.0, 7120.0, 7125.0, 7128.0, 7130.0, 7132.0, 7135.0, 7137.0,
                      7140.0, 7146.0, 7150.0, 7160.0, 7165.0],
    # ferric (aquomet) Mb, 12-12: three designs judged on an equal-beamtime Fisher model, then the pre-edge densified
    # at the PI's request: baseline 7095/7099 inside the 7085-7100 normalization window; 7109 and 0.5 eV over
    # 7110-7116 (1s->3d pre-edge, 14 points, as basic_xanes); 1 eV over 7117-7138 (rising edge, white line, both main
    # dichroic lobes); 4-5 eV over 7141-7160 (broad features, the 7160 lobe); 7170/7185 post-edge for the edge jump.
    # 45 points, 8.3 min modelled at 9 s with the TFS fixed (runs 63-65: the model is about 0.4 min long); use
    # centre=7132
    'metmb': ([7095.0, 7099.0, 7109.0] + [7110.0 + 0.5 * i for i in range(13)] + [float(e) for e in range(7117, 7139)]
              + [7141.0, 7145.0, 7150.0, 7155.0, 7160.0, 7170.0, 7185.0]),
    # Mb-CO, 12-15: 16 points that carry the MbCO-type dichroism information of the 12-12 ferric data (analysis_v2:
    # 7136 and 7138 eV alone carry 27 %; the plan's 'heme_dichroic' omits both): anchors 7105 (pre-edge), 7112/7114
    # (1s->3d), 7165 (post edge); 7126-7129 (first lobe, Mb-CO white line 7127), 7133-7138 (second lobe), 7156/7160
    # (third lobe). 2.35 x the information per unit time of 'heme' for that test; not a grid for the edge position.
    'mbco_dichroic': [7105.0, 7112.0, 7114.0, 7126.0, 7127.0, 7128.0, 7129.0, 7133.0, 7134.0, 7135.0, 7136.0, 7137.0,
                      7138.0, 7156.0, 7160.0, 7165.0],
    # 23-point subset for low hit rates, 0.5 eV over the pre-edge peak: run it at dwell=18 (8.0 min)
    'metmb_short': [7095.0, 7099.0, 7112.0, 7112.5, 7113.0, 7113.5, 7114.0, 7114.5, 7118.0, 7121.0, 7124.0, 7127.0,
                    7129.0, 7131.0, 7133.0, 7135.0, 7137.0, 7141.0, 7150.0, 7155.0, 7160.0, 7170.0, 7185.0],
}
# basic_xanes time between dwells against the step (12-11 points CSVs, 0.5 s settle); the run start (DAQ begin, the
# first DCCM approach) and the first TFS approach come on top
_STEP_S = ((0.5, 1.18), (1.0, 1.38), (2.0, 1.60), (3.0, 1.79), (4.0, 1.90), (5.0, 2.09))
RUN_START_S, TFS_START_S = 25.0, 20.0
RUN_LIMIT_MIN = 8.5                     # Jungfrau file limit per run (500 GiB at ~10.6 min)


def grid_points(grid):
    """A named grid ('heme', 'heme_dichroic', 'metmb', 'metmb_short', 'mbco_dichroic') or a list of true energies -> sorted unique list (eV)."""
    if isinstance(grid, str):
        if grid not in GRIDS:
            raise ValueError(f"unknown grid {grid!r}: {', '.join(GRIDS)} or a list of energies")
        g = GRIDS[grid]
    else:
        g = [float(e) for e in grid]
    return sorted(set(round(float(e), 3) for e in g))


def xanes_time(grid, dwell, tfs=False):
    """Estimated length (s) of one basic_xanes run over the grid: dwell per point, the measured step overheads,
    the run start and, with tfs, the first stage approach."""
    import numpy as np
    g = grid_points(grid)
    xs, ys = zip(*_STEP_S)
    steps = np.diff(g)
    ovh = sum(float(np.interp(s, xs, ys)) + max(0.0, s - xs[-1]) * (ys[-1] - ys[-2]) / (xs[-1] - xs[-2]) for s in steps)
    dw = sum(float(v) for v in dwell) if isinstance(dwell, (list, tuple)) else len(g) * float(dwell)
    return dw + ovh + RUN_START_S + (TFS_START_S if tfs else 0.0)


def grids(x=None, dwell=9.0):
    """The named grids: points, range, and the run length at `dwell` with and without TFS tracking."""
    out = {}
    for name, g in GRIDS.items():
        t0, t1 = xanes_time(g, dwell) / 60, xanes_time(g, dwell, tfs=True) / 60
        out[name] = dict(points=len(g), lo=min(g), hi=max(g), min_at_dwell=t0, min_at_dwell_tfs=t1)
        print(f"  {name:14s} {len(g):3d} points {min(g):.0f}-{max(g):.0f} eV: {t0:.1f} min at {dwell:g} s "
              f"({t1:.1f} min with tfs=True)")
    return out


def xanes(x, grid='heme', dwell=9.0, cycles=1, tfs=False, track=None, e_ref=None, sase_every=0, centre=None,
          check_beam=True, max_minutes=RUN_LIMIT_MIN):
    """Mono XANES (DCCM IN): `cycles` recorded runs over a named grid ('heme': 42 points 7100-7165 eV;
    'heme_dichroic': 16 points; x.grids() lists them) or a list of true energies. Each run is one basic_xanes: DCCM
    (DCCM offset) + SET1 (follow offset), the TFS stage with tfs=True, the XRT with track='th' / 'all' (e_ref: the
    energy the XRT is aligned for, default the grid centre). A run whose estimated length exceeds max_minutes (8.5,
    Jungfrau file limit) is refused before anything moves; the message gives the longest dwell that fits.
    sase_every=k: x.sase_scan(centre, apply=True) before every k-th cycle after the first (re-measures the follow
    offset). Without a follow offset it asks before scanning. Stops at a failed or Ctrl-C'd run. At the end the DCCM
    and SET1 go to the grid centre (basic_xanes leaves the DCCM at the last point). Returns the run dicts."""
    from . import basic
    d, p = x.dev, x.profile
    g = grid_points(grid)
    name = grid if isinstance(grid, str) else f"{len(g)}-point list"
    if d.dccm_state() != 'IN':
        print("xanes: the DCCM is not IN; mono XANES needs the DCCM band (x.dccm_in(E) first; pink: x.stochastic)")
        return None
    tfs = bool(tfs)                         # TFS tracking only on request (PI 12-12)
    est = xanes_time(g, dwell, tfs)
    if est > float(max_minutes) * 60:
        dmax = (float(max_minutes) * 60 - (est - len(g) * float(dwell))) / len(g)
        raise ValueError(f"xanes: one run over '{name}' at {float(dwell):g} s takes about {est / 60:.1f} min, over the "
                         f"{float(max_minutes):g} min run limit: use dwell <= {max(dmax, 0):.1f} s or a shorter grid")
    c = float(centre) if centre is not None else float(g[len(g) // 2])
    smp = _sample(x)
    if smp is None:
        print(f"\033[1;33mxanes: sample NOT set: {SAMPLE_HINT} (the scan runs anyway)\033[0m")
    else:
        print(f"xanes: sample '{smp}'. When the sample changes: {SAMPLE_HINT}")
    if getattr(p, 'seed_offset_eV', None) is None:
        print("\033[1;31mxanes: no follow offset this shift (SET1 would equal the DCCM setpoint): x.sase_scan(centre="
              f"{c:.0f}, apply=True) or x.set_follow(offset)\033[0m")
        if str(getattr(x, '_ask', input)("xanes: type 'go' to scan anyway, Enter to stop: ")).strip().lower() != 'go':
            print("xanes: not started")
            return None
    print(f"xanes '{name}' on '{smp or 'no sample set'}': {len(g)} points {g[0]:.1f}-{g[-1]:.1f} eV, {float(dwell):g} s, about {est / 60:.1f} min per "
          f"run, {int(cycles)} cycle(s); follow offset {getattr(p, 'seed_offset_eV', None)}, DCCM offset "
          f"{dccm_offset(x):+.2f} eV, TFS {'tracking' if tfs else 'fixed'}, XRT {track or 'parked'}")
    runs = []
    for k in range(int(cycles)):
        if sase_every and k and k % int(sase_every) == 0:
            sr = sase_scan(x, centre=c, apply=True, check_beam=check_beam)
            print(f"xanes cycle {k + 1}: follow offset {'%+.2f eV' % sr['offset_eV'] if sr and sr.get('offset_eV') is not None else 'NOT updated'}")
        print(f"--- xanes cycle {k + 1}/{int(cycles)} ---")
        r = basic.basic_xanes(x, grid=g, dwell=dwell, tfs=tfs, track=track, e_ref=(c if e_ref is None else e_ref),
                              check_beam=check_beam, max_minutes=max_minutes)
        runs.append(r)
        if not r or r.get('status') != 'complete':
            print(f"xanes: stopped after cycle {k + 1} ({(r or {}).get('status', 'not started')})")
            break
    try:
        basic.goto(x, c)
    except Exception as ex:
        print(f"WARNING xanes: DCCM/SET1 not parked at {c:.1f} eV ({ex!r}): x.goto({c:.0f})")
    done = [r for r in runs if r and r.get('status') == 'complete']
    x.log(f"xanes '{name}' on sample {smp or 'NOT SET'} ({len(g)} points {g[0]:.0f}-{g[-1]:.0f} eV, {float(dwell):g} s, TFS {'tracking' if tfs else 'fixed'}, "
          f"XRT {track or 'parked'}): {len(done)} of {int(cycles)} runs complete: "
          + ', '.join(str(r.get('run')) for r in runs if r) + f"; parked at {c:.1f} eV")
    print(f"xanes: done on sample '{smp or 'not set'}'. Next sample? {SAMPLE_HINT} before the next x.xanes")
    return runs


SAMPLE_HINT = "x.set_sample('<label>'), e.g. 'mb_eq_xtal', 'mbco_xtal', 'cytc_xtal', 'ml_blank'"


def _sample(x):
    """The sample label set with x.set_sample this shift, or None."""
    smp = str(getattr(getattr(x, 'settings', None), 'sample', '') or '').strip()
    return None if smp.lower() in ('', 'none', 'unknown', 'not set') else smp
