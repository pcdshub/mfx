# seeded_xas AMI node `dccm_e` (every graph that bins on the DCCM energy; worker, per event, scalars only).
# The one place E_dccm is made. Outputs sp (bin value, eV) and rbv (eV) such that |rbv - sp| is the
# "settled" test every downstream node already applies (prod_chain, subscan_est: < settle_tol_eV).
#   mode 'th1' (default, Dec 2026): inputs eventid, DCCM_th1 (SP1L0:DCCM:MMS:TH1.RBV, deg, epicsArch ~1 Hz).
#       E = hc / (2 d sin th1), Si(111) d = 3.13560 A (room temp), uncalibrated. sp = E rounded to bin_eV.
#       rbv = sp + (E now - E of the previous epicsArch sample): settled = stable between consecutive
#       samples. A value held for >= hold_samples/f_arch s counts as the next sample being equal.
#   mode 'sp': inputs eventid, DCCM setpoint, DCCM readback (keV if |x| < 100, e.g. CmdkeV, else eV).
#       sp = setpoint in eV (1 meV), rbv = readback in eV (missing readback -> NaN -> no settle cut).
import math

PARAMS = {'mode': 'th1', 'd_A': 3.1356, 'hc_eVA': 12398.4198, 'bin_eV': 0.05, 'f_arch_hz': 1.0,
          'hold_samples': 1.5}
NAN = float('nan')


def _f(v):
    try:
        v = float(v)
        return v if math.isfinite(v) else NAN
    except (TypeError, ValueError):
        return NAN


def th1_to_ev(th_deg, p=PARAMS):
    """Si(111) Bragg angle (deg) -> photon energy (eV). NaN when not a usable angle."""
    th = _f(th_deg)
    if not (th > 0.0 and th < 90.0):
        return NAN
    return p['hc_eVA'] / (2.0 * p['d_A'] * math.sin(math.radians(th)))


def to_ev(x):
    """keV (|x| < 100, CmdkeV) or eV -> eV."""
    x = _f(x)
    return x * 1000.0 if abs(x) < 100.0 else x


def bin_ev(e, step):
    if not math.isfinite(e):
        return NAN
    if step and step > 0:
        e = round(e / step) * step
    return round(e, 3)


def eid_seconds(eid):
    e = int(eid)
    return (e >> 32) + (e & 0xffffffff) * 1e-9


class SampleTracker:
    """E of the previous epicsArch sample, from the event stream (sample-and-hold values)."""

    def __init__(self, p=PARAMS):
        self.hold_s = p['hold_samples'] / p['f_arch_hz']
        self.reset()

    def reset(self):
        self.cur = None
        self.prev = None
        self.t_cur = None

    def update(self, t, e):
        if self.cur is None:
            self.cur, self.prev, self.t_cur = e, e, t
        elif e != self.cur:
            self.prev, self.cur, self.t_cur = self.cur, e, t
        elif t - self.t_cur >= self.hold_s:
            self.prev = e                    # the next sample came and was equal
        return self.prev


def energy(args, tracker, p=PARAMS):
    """args: (eventid, th1) in mode th1, (eventid, sp, rbv) in mode sp. Returns (sp, rbv) or (None, None)."""
    if p['mode'] == 'th1':
        e = th1_to_ev(args[1] if len(args) > 1 else None, p)
        if not math.isfinite(e):
            return None, None
        try:
            t = eid_seconds(args[0])
        except (TypeError, ValueError):
            return None, None
        prev = tracker.update(t, e)
        sp = bin_ev(e, p['bin_eV'])
        return sp, sp + (e - prev)
    sp = to_ev(args[1] if len(args) > 1 else None)
    if not math.isfinite(sp):
        return None, None
    return bin_ev(sp, 0), to_ev(args[2] if len(args) > 2 else None)


class EventProcessor():

    def __init__(self):
        self.tracker = SampleTracker()

    def begin_run(self):
        self.tracker.reset()

    def end_run(self):
        pass

    def begin_step(self, step):
        pass

    def end_step(self, step):
        pass

    def on_event(self, *args, **kwargs):
        return energy(args, self.tracker)
