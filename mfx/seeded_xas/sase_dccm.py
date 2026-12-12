"""SASE + DCCM scans of mfx102094427 (PLAN_mfx102094427 section 5).

x.sase_scan(): the DCCM stepped over the top of the SASE with SET1 fixed, so the SASE spectrum is seen through the
~1 eV DCCM band; a Gaussian fit gives the SASE centre on the DCCM energy axis, and with it the SET1 follow offset
(SET1 = DCCM + offset) that keeps the SASE on the band in basic_xanes / goto. A SET1 "overlap" across a 15-25 eV
FWHM SASE is a plateau (12-11), so the DCCM is the axis that is scanned.
"""
import csv
import math
import time

from .basic import beam_check, dccm_from_below
from .requests import KRequest, VernierRequest
from .scan import DaqRun

KACT_PV = 'USEG:UNDH:1850:KAct'     # undulator K readback: an ACR K change moves the SASE centre (12-11: +26..+28 eV)
SASE_PRIOR_EV = 0.0                 # SASE centre - SET1 without a measurement (12-11: +5.5, then -27; 12-12 about -10)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return float('nan')


def dccm_offset(x):
    """DCCM offset (true - PLC, eV) set this shift (x.set_dccm_offset), else 0."""
    try:
        acc = x.rec.accepted('dccm_offset')
        return float(acc['value']) if acc else 0.0
    except Exception:
        return 0.0


def sase_scan(x, half=30.0, step=2.0, read_s=1.0, centre=None, record=True, apply=False, recentre=1, backlash=1.0,
              check_beam=True, monitor=None, fwhm_range=(8.0, 30.0)):
    """DCCM over the top of the SASE, DCCM IN: SET1 is not written; the DCCM steps from below over centre +- half
    (true eV; DCCM setpoint = E - DCCM offset), a read_s CA mean of (monitor - pedestal) / gas detector at each step,
    Gaussian + constant fit (energy_calib.fit_peak) -> SASE centre and FWHM. A peak at the window edge moves the
    window there and repeats (recentre times). centre: None = where the follow offset puts the SASE (SET1 - offset,
    or SET1 without one); give centre= (e.g. the SASE seen on the XRT) when that is far off. A fit counts only with the
    FWHM inside fwhm_range (8-30 eV: SASE through the ~1 eV band). Afterwards the DCCM sits at the SASE centre (from
    below), or back at its start when there is no fit; a Ctrl-C or an error also puts it back. apply=True sets the follow offset seed_offset_eV = SET1 - SASE centre (DCCM setpoint scale),
    used by basic_xanes / goto (SET1 = DCCM + offset), with SET1, SET2 and KAct of the measurement in the eLog.
    One recorded DAQ run (record=True) for all windows, points CSV, eLog line. Returns the fit and the offset."""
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
    rows, fits, run, status = [], [], None, 'failed'
    daq = DaqRun(d, d.clock, printer=print) if record else None
    try:
        if daq is not None:
            run = daq.begin(True)
        for w in range(int(recentre) + 1):
            es = [round(c - half + i * step, 3) for i in range(n)]
            win, last = [], None
            for e in es:
                m = dccm_from_below(d, e - off, back=backlash, last=last)
                last = e - off
                t0 = time.time()
                rd = d.read_mean(mon, p.gas_detector_pv, read_s) or {}
                sig, gd = _f(rd.get('signal')), _f(rd.get('norm'))
                v = (sig - ped) / gd if (sig == sig and gd == gd and gd > 0) else float('nan')
                pt = dict(window=w, e_true=e, dccm_sp=e - off, dccm_rbv=_f(m.get('rbv_eV')), signal=sig, gd_mJ=gd,
                          value=v, n_signal=rd.get('n_signal'), t_dwell_start=t0, t_dwell_end=time.time())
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
                                            'n_signal', 't_dwell_start', 't_dwell_end'])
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
    msg += f"; ({mon_key} - {ped:g}) / GD, {len(rows)} points; points {out}"
    if apply and offset is not None:
        x.profile_set(seed_offset_eV=round(float(offset), 2))
        msg += f"; follow offset seed_offset_eV -> {offset:+.2f} eV (basic_xanes / goto: SET1 = DCCM + offset)"
    elif apply:
        msg += "; follow offset NOT changed"
    x.log(msg)
    return dict(centre_eV=cen if ok else None, fwhm_eV=fw if ok else None, offset_eV=offset, set1_eV=set1,
                set2_eV=set2, kact=kact, ok=ok, status=status, run=run, csv=str(out), fit=fit)
