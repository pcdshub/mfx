# seeded_xas AMI node `lag` (graph `core`; global collector, once per heartbeat). Off-by-one check (A16, S8).
# Input: RollingBuffer of (eventid, dccm_sp, MfxDg1BmMon, MfxDg2BmMon, Rowland ROI) for events with a
# Rowland (epix100_0) frame. Values are mean-subtracted per DCCM setpoint (03 0.7) so an edge jump between points does
# not correlate at every lag. r(lag) pairs events whose DAQ times differ by lag pulses (120 Hz, +-2 ms).
# Outputs: lag_table float64[6] = (best lag DG1, r0 DG1, r(best) DG1, same for DG2), alarm_lag (int 0/1),
# summary. Alarm: r(0) < r_min while some |lag| <= 2 has r > r_min (flag only; production never stops, D55).
import numpy as np

PARAMS = {'lags': (-2, -1, 0, 1, 2), 'pulse_s': 1.0 / 120.0, 'tol_s': 0.002, 'r_min': 0.3, 'n_min': 200}
NAN = float('nan')


def eid_seconds(eid):
    e = np.asarray(eid).astype(np.uint64)
    return (e >> np.uint64(32)).astype(np.float64) + (e & np.uint64(0xffffffff)).astype(np.float64) * 1e-9


def demean(x, key):
    y = np.array(x, float)
    for k in np.unique(key):
        m = key == k
        y[m] -= np.nanmean(y[m])
    return y


def corr_at_lag(t, a, b, lag, p=PARAMS):
    """Pearson r of a(t) with b(t + lag pulses), over pairs found by DAQ time."""
    if lag == 0:
        x, y = a, b
    else:
        target = t + lag * p['pulse_s']
        j = np.searchsorted(t, target)
        j = np.clip(j, 0, len(t) - 1)
        jm = np.clip(j - 1, 0, len(t) - 1)
        jj = np.where(np.abs(t[jm] - target) < np.abs(t[j] - target), jm, j)
        ok = np.abs(t[jj] - target) < p['tol_s']
        x, y = a[ok], b[jj[ok]]
    g = np.isfinite(x) & np.isfinite(y)
    if g.sum() < p['n_min']:
        return NAN, int(g.sum())
    x, y = x[g], y[g]
    sx, sy = np.std(x), np.std(y)
    if sx == 0 or sy == 0:
        return NAN, int(g.sum())
    return float(np.mean((x - x.mean()) * (y - y.mean())) / (sx * sy)), int(g.sum())


def lag_table(buf, p=PARAMS):
    tab = np.full(6, NAN)
    info = {}
    if buf is None or len(buf) < p['n_min']:
        return tab, 0, {'note': 'too few Rowland ROI events (%d)' % (0 if buf is None else len(buf))}
    a = np.asarray(buf, dtype=object)
    eid = np.array([int(v) for v in a[:, 0]], dtype=np.uint64)
    o = np.argsort(eid)
    a = a[o]
    t = eid_seconds(eid[o])
    sp = np.round(np.array(a[:, 1], float), 6)
    roi = demean(np.array(a[:, 4], float), sp)
    alarm = 0
    for i, (col, name) in enumerate(((2, 'MfxDg1BmMon'), (3, 'MfxDg2BmMon'))):
        mon = demean(np.array(a[:, col], float), sp)
        rs = {lag: corr_at_lag(t, mon, roi, lag, p) for lag in p['lags']}
        finite = {k: v[0] for k, v in rs.items() if np.isfinite(v[0])}
        r0 = rs[0][0]
        if finite:
            best = max(finite, key=finite.get)
            tab[3 * i:3 * i + 3] = (best, r0, finite[best])
            if best != 0 and finite[best] > p['r_min'] and not (np.isfinite(r0) and r0 > p['r_min']):
                alarm = 1
        info[name] = {('lag %+d' % k): (round(v[0], 3) if np.isfinite(v[0]) else None, v[1])
                      for k, v in rs.items()}
    return tab, alarm, info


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

    def on_event(self, buf, *args, **kwargs):
        tab, alarm, info = lag_table(buf)
        info['ALARM'] = ('LAG: monitor not correlated with the Rowland (epix100_0) ROI at lag 0; '
                         "tag the run: x.log('LAG <monitor> <lag> run <n>')") if alarm else 'OK'
        info['events'] = 0 if buf is None else len(buf)
        return tab, int(alarm), info
