"""Synthetic 120 Hz event streams for the subscan node, built from the 02 6.2 / 6.5 timing.

The scan's request writes are a list of (t_write, request, dccm_sp_eV). epicsArch samples every 1/f_arch s
(sample-and-hold, random phase); every event carries the sampled values. Throughput follows a seeded line
of FWHM 1.1 eV on a 15 % SASE pedestal around the true offset, with 2 % shot noise.
"""
import math
import numpy as np

RATE = 120.0
LN2_4 = 4.0 * math.log(2.0)


def subscan_writes(t0, e_sp, c, level=0, approach_s=0.05, write_s=0.05, settle=0.5, wide=False,
                   true_off=None, dwell=3.0, retry_shift=0.0):
    """Request write history of one point (6.2): approach, 5 sub-steps, centre-1, centre, dwell.
    Returns (writes, t_end, window_requests, centre)."""
    read = 2.0 if level == 2 else 1.0
    w = []
    t = t0
    cc = c + retry_shift
    r = [e_sp + cc + (i - 2) for i in range(5)]
    w.append((t, r[0] - 1.0, e_sp))
    t += approach_s
    for ri in r:
        w.append((t, ri, e_sp))
        t += write_s + settle + read
    t_sub_end = t
    centre = e_sp + (true_off if true_off is not None else c) + 0.137
    if level == 2:
        t += 2.0                     # scan holds the 5th request while it polls AMI (02 6.5)
    w.append((t, centre - 1.0, e_sp))
    t += write_s
    w.append((t, centre, e_sp))
    t += write_s + settle + dwell
    return w, t, r, centre, t_sub_end


def stream(writes, t_end, true_off, f_arch=1.0, phase=0.3, seed=1, t_start=None, gd=1.0, rbv_noise=0.005,
           pedestal=0.15, fwhm=1.1, noise=0.02, sec0=1_100_000_000):
    """Events (eventid, request, dccm_sp_keV, dccm_rbv_keV, hxx, dg1, dg2, gd) at 120 Hz."""
    rng = np.random.default_rng(seed)
    t_start = writes[0][0] - 2.0 if t_start is None else t_start
    tw = np.array([x[0] for x in writes])
    req_w = np.array([x[1] for x in writes])
    sp_w = np.array([x[2] for x in writes])
    ts = np.arange(t_start, t_end, 1.0 / RATE)
    # epicsArch sample times and the values they carry
    samples = np.arange(t_start - 1.0 + phase / f_arch, t_end + 1.0, 1.0 / f_arch)
    out = []
    for t in ts:
        k = np.searchsorted(samples, t, side='right') - 1
        ts_s = samples[k]
        j = np.searchsorted(tw, ts_s, side='right') - 1
        req_lab = req_w[max(j, 0)]
        sp_lab = sp_w[max(j, 0)]
        jt = np.searchsorted(tw, t, side='right') - 1     # true request at t
        req_true, sp_true = req_w[max(jt, 0)], sp_w[max(jt, 0)]
        det = req_true - sp_true - true_off
        line = math.exp(-LN2_4 * (det / fwhm) ** 2)
        T = 0.03 * (pedestal + (1 - pedestal) * line)
        g = gd * (1 + 0.05 * rng.standard_normal())
        h = T * g * (1 + noise * rng.standard_normal())
        sec = int(sec0 + math.floor(t))
        ns = int((t - math.floor(t)) * 1e9)
        eid = (sec << 32) | ns
        rbv = (sp_lab + rbv_noise * rng.standard_normal()) / 1000.0
        out.append((eid, float(req_lab), sp_lab / 1000.0, rbv, h * 1e-3, h * 0.8e-3, h * 0.5e-3, g))
    return out


def point_stream(e_sp=7112.0, c=3.0, true_off=3.2, level=0, f_arch=1.0, phase=0.3, seed=1, approach_s=0.05,
                 prev_sp=None):
    """One production point preceded by a dwell at a previous setpoint (so the window is not at the
    buffer start)."""
    t0 = 1000.0
    pre = [(t0 - 5.0, e_sp - 1.0 + c, (prev_sp if prev_sp is not None else e_sp - 1.0))]
    w, t_end, r, centre, t_sub_end = subscan_writes(t0, e_sp, c, level=level, approach_s=approach_s,
                                                    true_off=true_off)
    ev = stream(pre + w, t_end, true_off, f_arch=f_arch, phase=phase, seed=seed, t_start=t0 - 4.0)
    return ev, r, centre, t_sub_end, t_end
