# seeded_xas AMI node `prod_chain` (graph `prod`; worker, per event, scalars only).
# Shot chain (03 0.5, reduced, see README): complete event; DCCM settled |rbv - sp| < 0.05 eV; gas detector
# > gd_min_mJ (constants key, default 0.02 mJ); I0 above a floor (flux cut); throughput monitor > 0.
# Outputs the bin key (DCCM setpoint in eV, rounded to 1 meV) and the three per-shot values that
# MeanVsScan averages per bin: Rowland ROI, MfxDg2BmMon, MfxDg1BmMon (both I0s always, D24).
# A rejected shot returns None for every output, so it enters no bin.
import math

PARAMS = {'gd_min_mJ': 0.02, 'settle_tol_eV': 0.05, 'i0_min_J': 0.0, 'hxx_min_J': 0.0}


def _f(v, d=float('nan')):
    try:
        v = float(v)
        return v if math.isfinite(v) else d
    except (TypeError, ValueError):
        return d


def ev(x):
    x = float(x)
    return x * 1000.0 if abs(x) < 100.0 else x


def chain(roi, gd, hxx, dg1, dg2, sp, rbv, c, p=PARAMS):
    """Return (key, roi, dg2, dg1) or None."""
    try:
        vals = [float(v) for v in (roi, gd, hxx, dg1, dg2, sp)]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in vals):
        return None
    sp_ev = ev(sp)
    r = _f(rbv)
    if math.isfinite(r) and abs(ev(r) - sp_ev) >= p['settle_tol_eV']:
        return None
    if gd <= _f(c.get('gd_min_mJ'), p['gd_min_mJ']):
        return None
    if hxx <= p['hxx_min_J'] or dg2 <= p['i0_min_J'] or dg1 <= p['i0_min_J']:
        return None
    return round(sp_ev, 3), float(roi), float(dg2), float(dg1)


class EventProcessor():

    def __init__(self):
        pass

    def begin_run(self):
        pass

    def end_run(self):
        pass

    def begin_step(self, step):
        pass

    def end_step(self, step):
        pass

    def on_event(self, roi, gd, hxx, dg1, dg2, sp, rbv, k, *args, **kwargs):
        c = k.get('c', {}) if isinstance(k, dict) else {}
        r = chain(roi, gd, hxx, dg1, dg2, sp, rbv, c)
        if r is None:
            return None, None, None, None
        return r
