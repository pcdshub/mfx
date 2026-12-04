# seeded_xas AMI node `core_stats` (graph `core`; global collector, once per heartbeat).
# Input: RollingBuffer of (eventid, gasdet mJ, HxxDg1BmMon J, MfxDg1BmMon J, MfxDg2BmMon J), newest ~10 s.
# Outputs (one value per heartbeat, so the ScalarPlot strip charts downstream are decimated to 1 point/s):
# gd (mJ), hxx, dg1, dg2 (1 s means of the BLD totalIntensityJoules field; the archived values are not in J,
# so they are shown as recorded, 'a.u.'), tput = HXX/GD (1 s), tput_10s (A9 export), t_last_event (UNIX time of
# the newest event from the DAQ eventid, EPICS epoch + 631152000 s; A23 export), summary.
import numpy as np

PARAMS = {'mean_s': 1.0, 'long_s': 10.0}
EPICS_TO_UNIX = 631152000.0
NAN = float('nan')


def eid_seconds(eid):
    e = np.asarray(eid).astype(np.uint64)
    return (e >> np.uint64(32)).astype(np.float64) + (e & np.uint64(0xffffffff)).astype(np.float64) * 1e-9


def stats(buf, p=PARAMS):
    if buf is None or len(buf) == 0:
        return dict(gd=NAN, hxx=NAN, dg1=NAN, dg2=NAN, tput=NAN, tput10=NAN, t_last=NAN, n=0, rate=NAN)
    a = np.asarray(buf, dtype=object)
    t = eid_seconds(np.array([int(v) for v in a[:, 0]], dtype=np.uint64))
    v = np.array(a[:, 1:5], dtype=float)
    tl = float(np.max(t))
    m1 = t > tl - p['mean_s']
    m10 = t > tl - p['long_s']

    def mean(col, m):
        x = v[m, col]
        x = x[np.isfinite(x)]
        return float(np.mean(x)) if len(x) else NAN
    gd1, gd10 = mean(0, m1), mean(0, m10)
    out = dict(gd=gd1, hxx=mean(1, m1), dg1=mean(2, m1), dg2=mean(3, m1), t_last=tl + EPICS_TO_UNIX,
               n=int(len(t)), rate=float(m1.sum() / p['mean_s']))
    out['tput'] = mean(1, m1) / gd1 if gd1 > 0 else NAN
    out['tput10'] = mean(1, m10) / gd10 if gd10 > 0 else NAN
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

    def on_event(self, buf, *args, **kwargs):
        s = stats(buf)
        summ = {'events/s seen by AMI (last 1 s)': s['rate'], 'gasdet mJ': s['gd'], 'HxxDg1BmMon (a.u.)': s['hxx'],
                'MfxDg1BmMon (a.u.)': s['dg1'], 'MfxDg2BmMon (a.u.)': s['dg2'],
                'T = HxxDg1BmMon/gasdet 1 s': s['tput'], 'T 10 s': s['tput10'],
                'DAQ time of newest event (UNIX s)': s['t_last']}
        return (float(s['gd']), float(s['hxx']), float(s['dg1']), float(s['dg2']), float(s['tput']),
                float(s['tput10']), float(s['t_last']), summ)
