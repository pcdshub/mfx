# seeded_xas AMI node `cal_key` (graph `cal`; worker, per event, scalars only).
# T = HxxDg1BmMon / gasdet (as recorded); bin keys: key_e = DCCM setpoint (eV, 1 meV) for S4/S6, and
# key_k = round(K request x 10) x 1e7 + DCCM setpoint in meV, so S7 traces of different K requests stay apart.
import math

PARAMS = {'gd_min_mJ': 0.02}


def keys(sp, k_set, hxx, gd, p=PARAMS):
    try:
        sp, k_set, hxx, gd = float(sp), float(k_set), float(hxx), float(gd)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (sp, k_set, hxx, gd)) or gd <= p['gd_min_mJ']:
        return None
    e = sp * 1000.0 if abs(sp) < 100 else sp
    key_e = round(e, 3)
    key_k = float(round(k_set * 10.0)) * 1e7 + round(e * 1000.0)
    return key_k, key_e, hxx / gd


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

    def on_event(self, sp, k_set, hxx, gd, *args, **kwargs):
        r = keys(sp, k_set, hxx, gd)
        return (None, None, None) if r is None else r
