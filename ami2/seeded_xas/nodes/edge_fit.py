# seeded_xas AMI node `edge_fit` (graph `cal`, step S4; global collector). Fe foil in the XRT branch,
# option 'xrt_line_over_hxx' (D72 default): XRT line integral through the foil / HxxDg1BmMon per DCCM
# setpoint. Reference edge = first inflection = 7111.2 eV by definition (D17); DCCM offset = 7111.2 - E_infl.
# The 'inout' fallback is not built in AMI (needs xrt_filter in epicsArch): read ARP PA-S4.
# Outputs: x (E_dccm), y (normalized absorbance -ln(ratio)), dy (derivative), summary (dict).
import numpy as np

PARAMS = {'e_ref': 7111.2, 'window': (7100.0, 7125.0), 'axis': 'E_dccm'}
NAN = float('nan')


def inflection(e, mu, p=PARAMS):
    e = np.asarray(e, float)
    mu = np.asarray(mu, float)
    g = np.isfinite(e) & np.isfinite(mu)
    e, mu = e[g], mu[g]
    o = np.argsort(e)
    e, mu = e[o], mu[o]
    if len(e) < 5:
        return NAN, np.zeros(len(e))
    de = np.gradient(mu, e)
    w = (e >= p['window'][0]) & (e <= p['window'][1])
    if w.sum() < 3:
        return NAN, de
    idx = np.nonzero(w)[0]
    k = idx[int(np.argmax(de[w]))]
    x = e[k]
    if 0 < k < len(e) - 1:
        y0, y1, y2 = de[k - 1], de[k], de[k + 1]
        den = y0 - 2 * y1 + y2
        if den < 0:
            x = e[k] + 0.5 * 0.5 * (e[k + 1] - e[k - 1]) * (y0 - y2) / den
    return float(x), de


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

    def on_event(self, bins, ratio, *args, **kwargs):
        e = np.asarray(bins, float)
        r = np.asarray(ratio, float)
        with np.errstate(divide='ignore', invalid='ignore'):
            mu = -np.log(np.where(r > 0, r, np.nan))
        o = np.argsort(e)
        e, mu = e[o], mu[o]
        x, de = inflection(e, mu)
        off = PARAMS['e_ref'] - x if np.isfinite(x) else NAN
        summ = {'norm': 'xrt_line_over_hxx', 'axis': PARAMS['axis'], 'first inflection (eV, axis)': x,
                'DCCM offset = 7111.2 - E_infl (eV)': off, 'points': int(len(e)),
                'note': 'value of record comes from hutch python / ARP (x.cal_accept), AMI is the live view'}
        return e, mu, np.asarray(de, float), summ
