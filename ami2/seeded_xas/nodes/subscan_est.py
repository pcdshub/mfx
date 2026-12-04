# seeded_xas AMI node `subscan_est` (graph `subscan`, global collector, once per heartbeat).
# Inputs : buf = RollingBuffer of (eventid, request, dccm_sp, dccm_rbv, HxxDg1, MfxDg1, MfxDg2, gasdet) tuples,
#          k   = the `constants` node output {'c': ..., 'shift_of': ...} (through Pick1).
# Outputs: rec_hxx, rec_dg1, rec_dg2 (float64[18], 03 3.3), center (float), seq (int), dccm (float), ok (int),
#          diff (float64[4]: last AMI - hutch centre, run rms, max |diff|, n), sub_x, sub_t (window display),
#          summary (dict, ObjectViewer).
# Labels come from epicsArch values (sample-and-hold); times from the DAQ eventid (sec<<32 | nsec), never
# from wall clock. Pure functions below; EventProcessor at the end. Generated text: do not edit by hand,
# edit ami2/seeded_xas/nodes/subscan_est.py and rerun make_graphs.py.
import math
import numpy as np

PARAMS = {'n_min_req': 100, 'f_arch_hz': 1.0, 'settle_s': 0.5, 'l2_min_rung_s': 1.5, 'rung_tol_eV': 0.01,
          'dwell_min_s': 2.5, 'gd_min_mJ': 0.02, 'dccm_in_frac': 0.05, 'settle_tol_eV': 0.05,
          'gd_bypass_frac': 0.5, 'max_windows': 2000, 'max_diffs': 5000}

NAN = float('nan')
REC_LEN = 18
MON_COL = {1: 4, 2: 5, 3: 6}          # mon code -> column in the buffer tuple (HXX:DG1, MFX:DG1, MFX:DG2)
MON_NAME = {1: 'HxxDg1BmMon', 2: 'MfxDg1BmMon', 3: 'MfxDg2BmMon'}


def eid_seconds(eid):
    """DAQ eventid (sec << 32 | nsec) -> float seconds. Works on int arrays."""
    e = np.asarray(eid).astype(np.uint64)
    return (e >> np.uint64(32)).astype(np.float64) + (e & np.uint64(0xffffffff)).astype(np.float64) * 1e-9


def to_ev(x):
    """DCCM setpoint/readback in keV (CmdkeV, OphydSetpoint) or eV -> eV."""
    x = np.asarray(x, dtype=float)
    return np.where(np.abs(x) < 100.0, x * 1000.0, x)


def log_parabola(t_minus, t0, t_plus):
    """Same estimator and clamp as mfx.seeded_xas.subscan.log_parabola (D12): (delta in steps, ok)."""
    try:
        fv = [float(v) for v in (t_minus, t0, t_plus)]
    except (TypeError, ValueError):
        return 0.0, False
    if not all(math.isfinite(v) and v > 0 for v in fv):
        return 0.0, False
    a, b, d = (math.log(v) for v in fv)
    den = a - 2.0 * b + d
    if not den < 0:
        return 0.0, False
    delta = 0.5 * (a - d) / den
    if abs(delta) > 0.5 + 1e-12:
        delta = max(-0.5, min(0.5, delta))
    return float(delta), True


def gauss_fixed(x, y, fwhm):
    """Fixed-width Gaussian + constant, centre by a 0.02 eV grid search (reference only, D12)."""
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    if not (np.isfinite(fwhm) and fwhm > 0) or len(x) < 3 or not np.all(np.isfinite(y)):
        return NAN
    s = fwhm / 2.3548
    best, bc = None, NAN
    for c in np.arange(x[0] - 1.0, x[-1] + 1.0001, 0.02):
        g = np.exp(-0.5 * ((x - c) / s) ** 2)
        A = np.vstack([g, np.ones_like(g)]).T
        coef, res, *_ = np.linalg.lstsq(A, y, rcond=None)
        r = float(np.sum((A @ coef - y) ** 2))
        if coef[0] > 0 and (best is None or r < best):
            best, bc = r, float(c)
    return bc


def segments(t, req, sp):
    """Contiguous label blocks: list of dict(i0, i1 (exclusive), req, sp, t0, t1 (last event), t_next)."""
    n = len(t)
    if n == 0:
        return []
    rq = np.round(np.nan_to_num(req, nan=-1e9), 3)
    sq = np.round(np.nan_to_num(sp, nan=-1e9), 3)
    change = np.nonzero((np.diff(rq) != 0) | (np.diff(sq) != 0))[0] + 1
    starts = np.concatenate([[0], change])
    ends = np.concatenate([change, [n]])
    segs = []
    for k, (a, b) in enumerate(zip(starts, ends)):
        segs.append({'i0': int(a), 'i1': int(b), 'req': float(rq[a]), 'sp': float(sq[a]), 't0': float(t[a]),
                     't1': float(t[b - 1]), 't_next': float(t[b]) if b < n else NAN, 'first': k == 0})
    return segs


def seg_duration(s, t_now):
    """Labelled duration: next label change - start (ended), or newest event - start (current)."""
    return (s['t_next'] if np.isfinite(s['t_next']) else t_now) - s['t0']


def ladders(segs, tol=0.01):
    """Maximal runs of consecutive segments (same DCCM setpoint) whose requests rise by 1.00 eV."""
    out, cur = [], []
    for j, s in enumerate(segs):
        if cur and s['sp'] == segs[cur[-1]]['sp'] and abs(s['req'] - segs[cur[-1]]['req'] - 1.0) <= tol:
            cur.append(j)
        else:
            if len(cur) >= 2:
                out.append(cur)
            cur = [j]
    if len(cur) >= 2:
        out.append(cur)
    return out


def windows(segs, t_now, level, p):
    """Candidate 5-rung windows: list of dict(rungs=[seg idx x5], complete, ladder_len, after=[seg idx])."""
    res = []
    for lad in ladders(segs, p['rung_tol_eV']):
        if len(lad) > 6:           # wide search (17 rungs, 02 6.3): not a subscan window
            continue
        ended = [j for j in lad if np.isfinite(segs[j]['t_next'])]
        cur_is_last = not np.isfinite(segs[lad[-1]]['t_next'])
        if level == 2:
            # 03 3.3: ended rungs count only if held >= 1.5 s; complete when 4 such rungs + the current rung
            long_ended = [j for j in ended if seg_duration(segs[j], t_now) >= p['l2_min_rung_s']]
            if cur_is_last and len(long_ended) >= 4:
                res.append({'rungs': long_ended[-4:] + [lad[-1]], 'complete': None, 'ladder_len': len(lad),
                            'after': [], 'level2_live': True})
                continue
        if len(lad) < 5:
            continue
        rungs = lad[-5:]
        after = list(range(lad[-1] + 1, len(segs)))
        after = [j for j in after if segs[j]['sp'] == segs[lad[-1]]['sp']]
        res.append({'rungs': rungs, 'complete': len(after) > 0 or (level == 2 and not cur_is_last),
                    'ladder_len': len(lad), 'after': after, 'level2_live': False})
    # a window whose first sub-step starts at the buffer start may be truncated: not usable
    return [w for w in res if not segs[w['rungs'][0]]['first']]


def shot_mask(seg, t, gd, mon, hxx, rbv, sp_ev, hxx_med, p, last_rung, f_arch):
    """Accepted shots of one sub-step after the label guards and the shot chain (03 0.5)."""
    i0, i1 = seg['i0'], seg['i1']
    m = np.zeros(len(t), bool)
    m[i0:i1] = True
    m &= t >= seg['t0'] + p['settle_s']
    if not last_rung and np.isfinite(seg['t_next']):
        m &= t <= seg['t_next'] - 1.0 / f_arch
    m &= np.isfinite(mon) & np.isfinite(gd)
    if np.isfinite(hxx_med) and hxx_med > 0:
        m &= hxx > p['dccm_in_frac'] * hxx_med          # DCCM-IN proxy (D64)
    ok_rbv = np.isfinite(rbv)
    m &= ~ok_rbv | (np.abs(rbv - sp_ev) < p['settle_tol_eV'])
    g = m & (gd > p['gd_min_mJ'])
    if m.sum() > 0 and g.sum() < (1.0 - p['gd_bypass_frac']) * m.sum():
        return m, True                                  # GD cut auto-bypassed (> 50 % rejected)
    return g, False


def empty_record(mon):
    r = np.full(REC_LEN, NAN)
    r[0] = 1.0
    r[3] = float(mon)
    r[10] = 0.0
    return r


def compute(buf, c, p=PARAMS):
    """Return dict(records={mon: float64[18]}, key, wins_complete=[keys], window display, hp_centre)."""
    out = {'records': {m: empty_record(m) for m in (1, 2, 3)}, 'key': None, 'complete_keys': [],
           'x': np.zeros(0), 't': np.zeros(0), 'hp_centre': NAN, 'note': 'no window', 'n_buf': 0}
    if buf is None or len(buf) < 10:
        return out
    a = np.asarray(buf, dtype=object)
    eid = np.array([int(v) for v in a[:, 0]], dtype=np.uint64)
    order = np.argsort(eid, kind='stable')
    a = a[order]
    t = eid_seconds(eid[order])
    col = lambda i: np.array(a[:, i], dtype=float)
    req, sp, rbv = col(1), to_ev(col(2)), to_ev(col(3))
    mons = {1: col(4), 2: col(5), 3: col(6)}
    gd = col(7)
    out['n_buf'] = len(t)
    level = int(c.get('subscan_mode', 0)) if np.isfinite(_f(c.get('subscan_mode', 0))) else 0
    gdmin = _f(c.get('gd_min_mJ', p['gd_min_mJ']))
    if np.isfinite(gdmin):
        p = dict(p, gd_min_mJ=gdmin)
    f_arch = p['f_arch_hz']
    t_now = float(t[-1])
    segs = segments(t, req, sp)
    wins = windows(segs, t_now, level, p)
    hxx_med = float(np.nanmedian(mons[1])) if np.any(np.isfinite(mons[1])) else NAN
    fw = _f(c.get('d3_fixed_fwhm_eV', NAN))
    usable = []
    prev_sp, prev_idx = None, 0
    for w in wins:                       # win_index: 1 = first window of the visit, 2 = retry window
        sp0 = segs[w['rungs'][0]]['sp']
        w['win_index'] = 1 if prev_sp != sp0 else min(2, prev_idx + 1)
        prev_sp, prev_idx = sp0, w['win_index']
    for w in wins:
        live = w['level2_live']
        r = [segs[j] for j in w['rungs']]
        key = (round(r[0]['sp'], 3), round(r[0]['t0'], 2))
        recs, n_list, tdisp = {}, [], {}
        for mon in (1, 2, 3):
            vals, ns = [], []
            for k, s in enumerate(r):
                last = (k == 4) and (live or not w['complete'])
                msk, _ = shot_mask(s, t, gd, mons[mon], mons[1], rbv, s['sp'], hxx_med, p, last, f_arch)
                n = int(msk.sum())
                ns.append(n)
                mg = float(np.mean(gd[msk])) if n else NAN
                vals.append(float(np.mean(mons[mon][msk])) / mg if n and mg > 0 else NAN)
            recs[mon] = _record(r, vals, ns, mon, w, t, p, fw)
            n_list.append(ns)
            tdisp[mon] = np.array(vals, float)
        complete = bool(w['complete'])
        if live:                                        # 03 3.3 level 2: current rung has n_min_req shots
            complete = n_list[0][4] >= p['n_min_req']
        usable.append((key, complete, recs, r, w, tdisp))
    done = [u for u in usable if u[1]]
    out['complete_keys'] = [u[0] for u in done]
    if done:
        key, _, recs, r, w, tdisp = done[-1]
        out.update(records=recs, key=key, note='window %s complete' % (key,), t_disp=tdisp)
        out['x'] = np.array([s['req'] - s['sp'] for s in r])
        out['hp_centre'] = hutch_centre(segs, w, t_now, p)
    elif usable:
        out['note'] = 'window in progress'
    return out


def hutch_centre(segs, w, t_now, p):
    """Hutch-python centre = request of the first post-window segment held >= dwell_min_s (the dwell)."""
    for j in w['after']:
        if seg_duration(segs[j], t_now) >= p['dwell_min_s']:
            return segs[j]['req']
    return NAN


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return NAN


def _record(r, vals, ns, mon, w, t, p, fw):
    rec = empty_record(mon)
    sp = r[0]['sp']
    x = np.array([s['req'] - sp for s in r])
    v = np.array(vals, float)
    rec[1] = sp
    rec[2] = 1.0                      # request source SET1 (coupled); SET3 under independent control (OPEN 2)
    rec[4] = 5.0 * w.get('win_index', 1)
    rec[5] = float(w.get('win_index', 1))
    rec[6] = x[0]
    rec[12] = float(min(ns))
    rec[13] = float(ns[-1])
    rec[16] = r[0]['t0']
    rec[17] = float(t[min(r[-1]['i1'], len(t)) - 1])
    good = np.isfinite(v)
    if good.sum() < 3:
        return rec
    k = int(np.argmax(np.where(good, v, -np.inf)))
    rec[8] = x[k]
    at_end = k in (0, 4)
    rec[11] = 1.0 if at_end else 0.0
    if not at_end:
        delta, okp = log_parabola(v[k - 1], v[k], v[k + 1])
        if okp:
            a, b, d = math.log(v[k - 1]), math.log(v[k]), math.log(v[k + 1])
            den = a - 2 * b + d
            rec[7] = x[k] + delta * 1.0
            rec[14] = 2.3548 / math.sqrt(-den)
            rec[15] = math.exp(b - (a - d) ** 2 / (8.0 * den))
        else:
            rec[7] = x[k]
        rec[10] = 1.0 if (okp and min(ns) >= p['n_min_req']) else 0.0
    else:
        rec[7] = x[k]
    rec[9] = gauss_fixed(x, v, fw)
    return rec


class EventProcessor():

    def __init__(self):
        self.seen = {}            # window key -> seq number (bounded)
        self.seq = 0
        self.diffs = {}           # window key -> AMI - hutch centre (eV)
        self.last = None

    def begin_run(self):
        pass

    def end_run(self):
        pass

    def begin_step(self, step):
        pass

    def end_step(self, step):
        pass

    def on_event(self, buf, k, *args, **kwargs):
        c = k.get('c', {}) if isinstance(k, dict) else {}
        try:
            r = compute(buf, c)
        except Exception as e:     # never break the export: keep the last published values
            r = None
            err = '%s: %s' % (type(e).__name__, e)
        if r is None:
            if self.last is None:
                recs = {m: empty_record(m) for m in (1, 2, 3)}
                self.last = (recs, NAN, NAN, 0, np.zeros(0), np.zeros(0))
            recs, center, dccm, ok, x, tt = self.last
            return (recs[1], recs[2], recs[3], center, int(self.seq), dccm, int(ok), self._diff(), x, tt,
                    {'error': err, 'seq': int(self.seq)})
        for key in r['complete_keys']:
            if key not in self.seen:
                self.seq += 1
                self.seen[key] = self.seq
        if len(self.seen) > PARAMS['max_windows']:
            for key in sorted(self.seen, key=self.seen.get)[:len(self.seen) - PARAMS['max_windows']]:
                del self.seen[key]
        mon = int(_f(c.get('tput_mon_code', 1))) if np.isfinite(_f(c.get('tput_mon_code', 1))) else 1
        mon = mon if mon in (1, 2, 3) else 1
        est = int(_f(c.get('estimator_code', 0))) if np.isfinite(_f(c.get('estimator_code', 0))) else 0
        recs = r['records']
        rec = recs[mon]
        det = rec[8] if est == 1 else rec[7]
        center = float(rec[1] + det) if np.isfinite(rec[1]) and np.isfinite(det) else NAN
        dccm = float(rec[1])
        ok = int(rec[10] == 1.0)
        if r['key'] is not None and np.isfinite(r['hp_centre']) and np.isfinite(center):
            self.diffs[r['key']] = center - r['hp_centre']
            if len(self.diffs) > PARAMS['max_diffs']:
                self.diffs.pop(next(iter(self.diffs)))
        x = r['x']
        tt = self._window_t(r, mon)
        self.last = (recs, center, dccm, ok, x, tt)
        summ = {'seq': int(self.seq), 'center_eV': center, 'dccm_sp_eV': dccm, 'ok': ok,
                'monitor': MON_NAME[mon], 'estimator': 'argmax' if est == 1 else 'logparabola',
                'level': c.get('subscan_mode', 'constants missing'), 'note': r['note'],
                'n_min': rec[12], 'n_last': rec[13], 'at_end': rec[11], 'fwhm_eV': rec[14],
                'gauss_ref_det_eV': rec[9], 'hutch_centre_eV': r['hp_centre'], 'diff': self._diff().tolist(),
                'events_in_buffer': r['n_buf']}
        return (recs[1], recs[2], recs[3], center, int(self.seq), dccm, ok, self._diff(), x, tt, summ)

    def _window_t(self, r, mon):
        return np.asarray(r.get('t_disp', {}).get(mon, np.full(len(r['x']), np.nan)), float)

    def _diff(self):
        d = np.array(list(self.diffs.values()), float)
        if len(d) == 0:
            return np.array([NAN, NAN, NAN, 0.0])
        return np.array([d[-1], float(np.sqrt(np.mean(d ** 2))), float(np.max(np.abs(d))), float(len(d))])
