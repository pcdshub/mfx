# seeded_xas AMI node `xanes` (graph `prod`; global collector, once per heartbeat, downstream of MeanVsScan).
# mu(E) = <Rowland ROI> / <I0> per DCCM-setpoint bin (ratio of means = ratio of sums), I0 = MfxDg2BmMon or
# MfxDg1BmMon by the constants key i0_mon_code (DG2 default, D51); both always computed.
# Energy axis: E_real = setpoint + dccm_offset_eV of this shift; while the offset is missing the axis is
# E_dccm and the summary says so (03 0.3). Acceptance checks E1 (02 8.6, D53): HERFD jump rule and the
# point-to-point step rule; acc_checks float64[13] for PvExport (03 3.2). Checks AMI does not compute are NaN.
import math
import numpy as np

PARAMS = {'pre': (7085.0, 7109.0), 'post': (7140.0, 7160.0), 'e_jump': 7150.0, 'n_sigma': 10.0,
          'ref_frac': 0.5, 'step_sigma': 4.0, 'step_excl': (7108.0, 7125.0), 'infl': (7105.0, 7125.0),
          'noise': (7110.0, 7130.0), 'axis': 'E_dccm'}
NAN = float('nan')


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return NAN


def edge_checks(e, mu, ref_jump, p=PARAMS):
    """Return dict(jump, sigma, c6, c7, infl, infl_sigma, ratio, noise_frac, n_pre, n_post)."""
    out = dict(jump=NAN, sigma=NAN, c6=NAN, c7=NAN, infl=NAN, infl_sigma=NAN, ratio=NAN, noise_frac=NAN,
               n_pre=0, n_post=0)
    e = np.asarray(e, float)
    mu = np.asarray(mu, float)
    g = np.isfinite(e) & np.isfinite(mu)
    e, mu = e[g], mu[g]
    if len(e) < 4:
        return out
    o = np.argsort(e)
    e, mu = e[o], mu[o]
    pre = (e >= p['pre'][0]) & (e <= p['pre'][1])
    post = (e >= p['post'][0]) & (e <= p['post'][1])
    out['n_pre'], out['n_post'] = int(pre.sum()), int(post.sum())
    if pre.sum() >= 3 and post.sum() >= 1:
        cf = np.polyfit(e[pre], mu[pre], 1)
        res = mu[pre] - np.polyval(cf, e[pre])
        sig = float(np.sqrt(np.sum(res ** 2) / max(1, pre.sum() - 2)))
        jump = float(np.mean(mu[post]) - np.polyval(cf, p['e_jump']))
        out.update(jump=jump, sigma=sig)
        rj = _f(ref_jump)
        if np.isfinite(rj) and rj > 0:
            out['ratio'] = jump / rj
            out['c6'] = 1.0 if jump >= p['ref_frac'] * rj else 0.0
        else:                                     # no reference yet (D67): 10 sigma rule only
            out['c6'] = 1.0 if (sig > 0 and jump >= p['n_sigma'] * sig) else 0.0
        d = np.diff(mu)
        em = 0.5 * (e[1:] + e[:-1])
        outside = (em < p['step_excl'][0]) | (em > p['step_excl'][1])
        out['c7'] = 0.0 if np.any(np.abs(d[outside]) > p['step_sigma'] * sig) else 1.0
        nz = (e >= p['noise'][0]) & (e <= p['noise'][1])
        if nz.sum() >= 4 and jump > 0:
            dd = np.diff(mu[nz], 2)
            out['noise_frac'] = float(np.sqrt(np.mean(dd ** 2) / 6.0) / jump)
    w = (e >= p['infl'][0]) & (e <= p['infl'][1])
    if w.sum() >= 4:
        de = np.gradient(mu[w], e[w])
        k = int(np.argmax(de))
        out['infl'] = float(e[w][k])
        if 0 < k < w.sum() - 1:                   # parabola through the derivative maximum
            y0, y1, y2 = de[k - 1], de[k], de[k + 1]
            den = y0 - 2 * y1 + y2
            if den < 0:
                h = 0.5 * (e[w][k + 1] - e[w][k - 1])
                out['infl'] = float(e[w][k] + 0.5 * h * (y0 - y2) / den)
        out['infl_sigma'] = float(np.median(np.diff(e[w])) / 2.0)
    return out


def spectrum(bins, roi, dg2, dg1, c):
    bins = np.asarray(bins, float)
    roi, dg2, dg1 = (np.asarray(v, float) for v in (roi, dg2, dg1))
    with np.errstate(divide='ignore', invalid='ignore'):
        mu2 = np.where(dg2 > 0, roi / dg2, np.nan)
        mu1 = np.where(dg1 > 0, roi / dg1, np.nan)
    off = _f(c.get('dccm_offset_eV'))
    axis = '%s + DCCM offset %.3f eV (shift %s)' % (PARAMS['axis'], off, c.get('shift_id', '?')) \
        if np.isfinite(off) else '%s (DCCM offset missing: before S4)' % PARAMS['axis']
    e = bins + (off if np.isfinite(off) else 0.0)
    i0 = int(_f(c.get('i0_mon_code', 3))) if np.isfinite(_f(c.get('i0_mon_code', 3))) else 3
    prim, alt = (mu1, mu2) if i0 == 2 else (mu2, mu1)
    o = np.argsort(e)
    return e[o], prim[o], alt[o], axis, ('MfxDg1BmMon' if i0 == 2 else 'MfxDg2BmMon'), \
        ('MfxDg2BmMon' if i0 == 2 else 'MfxDg1BmMon')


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

    def on_event(self, bins, roi, dg2, dg1, k, *args, **kwargs):
        c = k.get('c', {}) if isinstance(k, dict) else {}
        e, mu, mu_alt, axis, prim, alt = spectrum(bins, roi, dg2, dg1, c)
        ref = _f(c.get('acceptance_ref_jump'))
        ck = edge_checks(e, mu, ref)
        acc = np.full(13, NAN)
        acc[5], acc[6] = ck['c6'], ck['c7']
        computed = [v for v in (ck['c6'], ck['c7']) if np.isfinite(v)]
        acc[7] = min(computed) if computed else NAN
        acc[8], acc[9], acc[10], acc[11], acc[12] = ck['infl'], ck['infl_sigma'], ck['jump'], ck['sigma'], \
            ck['ratio']
        summ = {'axis': axis, 'I0 (primary)': prim, 'I0 (other)': alt, 'points': int(len(e)),
                'jump': ck['jump'], 'sigma_pre': ck['sigma'],
                'jump/sigma': ck['jump'] / ck['sigma'] if ck['sigma'] and np.isfinite(ck['sigma']) else NAN,
                'ref_jump (acceptance_ref_jump)': ref if np.isfinite(ref) else 'NaN: 10 sigma rule only (D67)',
                'jump/ref': ck['ratio'], 'check6 edge jump': ck['c6'], 'check7 steps': ck['c7'],
                'inflection (record only, not a gate)': ck['infl'],
                'noise rms/jump 7110-7130 (target 0.01, readout)': ck['noise_frac'],
                'accepted_shift_id': c.get('accepted_shift_id', 'constants missing'),
                'sample': c.get('sample', 'constants missing')}
        if not c.get('accepted_shift_id') and c.get('sample_is_jet') == 1:
            summ['WARNING'] = 'NOT ACCEPTED this shift'
        return e, mu, mu_alt, acc, summ
