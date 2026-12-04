# seeded_xas AMI node `map_fit` (graph `cal`, step S6; global collector). Line centroid (px) on the XRT Zyla
# or the SEER epix100 against the DCCM setpoint (E_dccm). Fit px -> E_dccm polynomial of degree PARAMS['deg']
# (XRT 1: c0, c1 in eV/px; SEER 2: a0, a1, a2). Only SASE points make maps (02 5.6): the constants key
# beam_mode_code must be 0, else the fit is shown and flagged "seeded beam: not a map".
# Outputs: x (E_dccm), y (centroid px), coef float64[deg+1] (lowest order first), summary.
import numpy as np

PARAMS = {'deg': 1, 'name': 'XRT', 'axis': 'E_dccm'}
NAN = float('nan')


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

    def on_event(self, bins, cen, k, *args, **kwargs):
        c = k.get('c', {}) if isinstance(k, dict) else {}
        e = np.asarray(bins, float)
        px = np.asarray(cen, float)
        g = np.isfinite(e) & np.isfinite(px)
        o = np.argsort(e)
        coef = np.full(PARAMS['deg'] + 1, NAN)
        rms = NAN
        if g.sum() > PARAMS['deg'] + 1:
            cf = np.polyfit(px[g], e[g], PARAMS['deg'])
            rms = float(np.std(e[g] - np.polyval(cf, px[g])))
            coef = cf[::-1].astype(float)
        seeded = c.get('beam_mode_code') == 1
        summ = {'map': PARAMS['name'], 'axis': PARAMS['axis'], 'coef (E_dccm = sum c_i px^i)': coef.tolist(), 'resid rms eV': rms,
                'points': int(g.sum()), 'beam': 'seeded beam: not a map (02 5.6)' if seeded else 'SASE'}
        return e[o], px[o], coef, summ
