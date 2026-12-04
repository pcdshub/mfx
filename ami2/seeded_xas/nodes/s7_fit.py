# seeded_xas AMI node `s7_fit` (graph `cal`, step S7; global collector). SASE centre against K request.
# Input: MeanVsScan over key_k (cal_key) of T. Per K request: SASE centre on the DCCM axis = centroid of
# T above half maximum (pedestal = minimum); K offset on the DCCM axis = centre - K request (02 5.5 with
# vernier = K; the real-axis value adds the DCCM offset of S4, which runs after S7 [D30]).
# Outputs: x (E_dccm, NaN between K traces), y (T), table float64[n x 3] flattened (K, centre, offset), summary.
import numpy as np

PARAMS = {'axis': 'E_dccm'}
NAN = float('nan')


def per_k(bins, vals):
    bins = np.asarray(bins, float)
    vals = np.asarray(vals, float)
    ks = np.floor(bins / 1e7) / 10.0
    es = (bins - np.floor(bins / 1e7) * 1e7) / 1000.0
    out = []
    for k in np.unique(ks):
        m = ks == k
        e, v = es[m], vals[m]
        o = np.argsort(e)
        e, v = e[o], v[o]
        c = NAN
        g = np.isfinite(v)
        if g.sum() >= 3:
            w = v - np.nanmin(v)
            w[w < 0.5 * np.nanmax(w)] = 0
            w = np.where(np.isfinite(w), w, 0)
            if w.sum() > 0:
                c = float((w * e).sum() / w.sum())
        out.append((float(k), c, c - k if np.isfinite(c) else NAN, e, v))
    return out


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

    def on_event(self, bins, vals, *args, **kwargs):
        res = per_k(bins, vals)
        xs, ys = [], []
        for k, c, off, e, v in res:
            xs += list(e) + [NAN]
            ys += list(v) + [NAN]
        tab = np.array([[k, c, off] for k, c, off, _, _ in res], float).ravel()
        summ = {'axis': PARAMS['axis'] + ' (S7 runs before S4)', 'traces': len(res),
                'K request -> SASE centre (DCCM axis), K offset': {('%.1f' % k): (round(c, 2), round(off, 2))
                                                                for k, c, off, _, _ in res}}
        return np.array(xs, float), np.array(ys, float), tab, summ
