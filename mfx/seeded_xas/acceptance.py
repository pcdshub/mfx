"""
Acceptance scan checks (02 8.6, D22, D53). Pure: numpy only, no hardware.

    res = evaluate(rows, mode='seeded', d1=[(7090, 0.03), (7122, 0.08), (7155, 0.033)],
                   positions={'start': {...}, 'end': {...}}, refs={...}, s1_check_passed=True,
                   signals={'e_real_eV': e, 'mu': mu}, ref_jump=None)
    res['checks']          # {name: {source, value, rule, verdict}}  (02 8.6 storage form)
    res['verdict']         # 'pass' | 'fail' | 'pending'
    res['live_verdict']    # over the live checks only

``rows`` are points-record rows (02 7.4; dicts as read by csv.DictReader,
strings or numbers, '' = empty). The checks hutch python cannot see live
(lag 0, HERFD edge jump, ROI and steps) take their numbers from
``signals`` (synthetic, AMI or an ARP PA-D4 fragment via
``merge_fragment``); without them their verdict is ``'pending'``.

D53 jump rule: jump = mean of mu over 7140-7160 eV minus the pre-edge
line (linear fit over 7085-7109 eV) at 7150 eV; sigma = rms residual of
that line. The first acceptance scan of the shift (either mode) passes at
jump >= 10 sigma and becomes the reference; every later one passes at
jump >= 50 % of the reference jump. No absolute jump value anywhere.
The IP-foil inflection is recorded, never judged (D21).
"""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

# 02 4.5 (owned by 02, D49; 13.1 P22a)
ACC_N_POINTS = 51
ACC_SUBSCAN_OK_FRAC = 0.95
ACC_TPUT_MEDIAN_MIN = 0.7
ACC_TPUT_MIN = 0.5
ACC_TIME_TOL = 0.20
ACC_EDGE_JUMP_MIN_SIGMA = 10.0
ACC_EDGE_JUMP_REL_MIN = 0.5
ACC_STEP_MAX_SIGMA = 4.0
ACC_STEP_EXCLUDE_EV = (7108.0, 7125.0)
ACC_POS_TOL_MM = 0.1                    # S1_TOL_MM
PRE_EDGE_EV = (7085.0, 7109.0)
POST_EDGE_EV = (7140.0, 7160.0)
JUMP_AT_EV = 7150.0
PLAN_S_PER_POINT = {'full': 13.0, 'map': 6.0, 'ami': 18.0, 'sase': 6.0}

CHECK_ORDER = ('points_complete', 'subscan_fitted', 'throughput', 'lag0', 'trajectory',
               'edge_jump', 'roi_steps', 'time_per_point')
LIVE_CHECKS = ('points_complete', 'subscan_fitted', 'throughput', 'trajectory', 'time_per_point')
REMOTE_CHECKS = ('lag0', 'edge_jump', 'roi_steps')        # AMI E1 / A16, ARP PA-D4 / PA2


def _f(x, default=float('nan')) -> float:
    if x is None or x == '':
        return default
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _i(x, default=-1) -> int:
    v = _f(x)
    return int(v) if math.isfinite(v) else default


def _check(source, value, rule, verdict, **extra) -> dict:
    d = {'source': source, 'value': value, 'rule': rule, 'verdict': verdict}
    d.update(extra)
    return d


# ---------------------------------------------------------------------------
# D53 edge jump
# ---------------------------------------------------------------------------

def edge_jump(e, mu, pre=PRE_EDGE_EV, post=POST_EDGE_EV, at=JUMP_AT_EV) -> Dict[str, float]:
    """HERFD edge jump of one scan (02 8.6, D53). Returns {jump, sigma,
    n_pre, n_post, slope, intercept}. sigma = rms residual of the linear
    pre-edge fit (ddof 2, i.e. divided by n - 2). NaN when fewer than 3
    pre-edge or 1 post-edge finite points."""
    e = np.asarray(e, dtype=float)
    mu = np.asarray(mu, dtype=float)
    ok = np.isfinite(e) & np.isfinite(mu)
    mp = ok & (e >= pre[0]) & (e <= pre[1])
    mq = ok & (e >= post[0]) & (e <= post[1])
    out = {'jump': float('nan'), 'sigma': float('nan'), 'n_pre': int(mp.sum()), 'n_post': int(mq.sum()),
           'slope': float('nan'), 'intercept': float('nan')}
    if mp.sum() < 3 or mq.sum() < 1:
        return out
    x0 = at
    a, b = np.polyfit(e[mp] - x0, mu[mp], 1)
    res = mu[mp] - (a * (e[mp] - x0) + b)
    sigma = float(np.sqrt(np.sum(res ** 2) / max(1, mp.sum() - 2)))
    out.update(jump=float(np.mean(mu[mq]) - b), sigma=sigma, slope=float(a), intercept=float(b))
    return out


def jump_rule(jump: float, sigma: float, ref_jump: Optional[float] = None) -> dict:
    """The D53 check. ``ref_jump`` None or NaN: this is a reference candidate
    (first acceptance scan of the shift, or every one before the first that
    passed): pass at jump >= 10 sigma, and then it is the reference.
    Otherwise pass at jump >= 0.5 x ref_jump."""
    have_ref = ref_jump is not None and math.isfinite(_f(ref_jump))
    if not (math.isfinite(_f(jump))):
        return _check('ami/arp', None, 'edge jump (no value yet)', 'pending', is_reference=False)
    if not have_ref:
        ns = jump / sigma if (math.isfinite(_f(sigma)) and sigma > 0) else float('nan')
        ok = math.isfinite(ns) and ns >= ACC_EDGE_JUMP_MIN_SIGMA
        return _check('ami/arp', {'jump': jump, 'sigma': sigma, 'n_sigma': ns},
                      'first acceptance scan: jump >= %g sigma of the pre-edge noise' % ACC_EDGE_JUMP_MIN_SIGMA,
                      'pass' if ok else 'fail', is_reference=bool(ok))
    rel = jump / float(ref_jump)
    ok = rel >= ACC_EDGE_JUMP_REL_MIN
    return _check('ami/arp', {'jump': jump, 'sigma': sigma, 'ref_jump': float(ref_jump), 'rel': rel},
                  'later acceptance scan: jump >= %g x reference jump' % ACC_EDGE_JUMP_REL_MIN,
                  'pass' if ok else 'fail', is_reference=False)


def judge_series(scans: Iterable[Tuple[str, float, float]]) -> Tuple[List[dict], Optional[str], float]:
    """Apply D53 over a shift's acceptance scans in order. ``scans``:
    (scan_id, jump, sigma). Returns (per-scan checks, reference scan_id,
    reference jump). A first scan below 10 sigma is no reference; the next
    passing one takes its place (02 8.6)."""
    out, ref_id, ref_j = [], None, float('nan')
    for sid, j, s in scans:
        c = jump_rule(j, s, ref_j if ref_id else None)
        c['scan_id'] = sid
        c['edge_jump_ref_scan_id'] = sid if c.get('is_reference') else ref_id
        if c.get('is_reference') and ref_id is None:
            ref_id, ref_j = sid, float(j)
        out.append(c)
    return out, ref_id, ref_j


def step_jumps(e, mu, mu_sigma=None, sigma_fallback: Optional[float] = None,
               exclude=ACC_STEP_EXCLUDE_EV, max_sigma=ACC_STEP_MAX_SIGMA) -> List[dict]:
    """Point-to-point steps of mu larger than ``max_sigma`` outside the edge
    region (02 8.6). Step sigma = per-point sigmas in quadrature (04 PA-D4);
    without per-point sigmas, sqrt(2) x ``sigma_fallback`` (pre-edge rms).
    A step is skipped when either point lies inside ``exclude``."""
    e = np.asarray(e, dtype=float)
    mu = np.asarray(mu, dtype=float)
    o = np.argsort(e)
    e, mu = e[o], mu[o]
    if mu_sigma is not None:
        sg = np.asarray(mu_sigma, dtype=float)[o]
    else:
        sg = np.full(len(e), _f(sigma_fallback))
    bad = []
    for i in range(len(e) - 1):
        a, b = e[i], e[i + 1]
        if (exclude[0] <= a <= exclude[1]) or (exclude[0] <= b <= exclude[1]):
            continue
        s = math.sqrt(sg[i] ** 2 + sg[i + 1] ** 2)
        if not (math.isfinite(s) and s > 0):
            continue
        d = mu[i + 1] - mu[i]
        if abs(d) > max_sigma * s:
            bad.append({'e_lo_eV': float(a), 'e_hi_eV': float(b), 'step': float(d), 'n_sigma': float(abs(d) / s)})
    return bad


# ---------------------------------------------------------------------------
# points-record helpers
# ---------------------------------------------------------------------------

def points_summary(rows: Sequence[dict]) -> Dict[int, dict]:
    """Per grid point: e_real_eV, the production dwell row(s), the last
    set_center row, start and end host times."""
    pts = {}
    for r in rows:
        p = _i(r.get('point'))
        if p < 0:
            continue
        d = pts.setdefault(p, {'point': p, 'e_real_eV': _f(r.get('e_real_eV')), 'dwell': [], 'centers': [],
                               't_start': float('inf'), 't_end': float('-inf')})
        k = r.get('kind')
        if k == 'dwell':
            d['dwell'].append(r)
        elif k == 'set_center':
            d['centers'].append(r)
        for c in ('t_move_start', 't_step_start', 't_dwell_start'):
            t = _f(r.get(c))
            if math.isfinite(t):
                d['t_start'] = min(d['t_start'], t)
        for c in ('t_dwell_end', 't_step_end', 't_settled'):
            t = _f(r.get(c))
            if math.isfinite(t):
                d['t_end'] = max(d['t_end'], t)
        if not math.isfinite(d['e_real_eV']):
            d['e_real_eV'] = _f(r.get('e_real_eV'))
    return pts


def _interp_d1(d1, e):
    if not d1:
        return float('nan')
    xs = np.array([_f(a) for a, _ in d1])
    ys = np.array([_f(b) for _, b in d1])
    ok = np.isfinite(xs) & np.isfinite(ys)
    if not ok.any():
        return float('nan')
    o = np.argsort(xs[ok])
    return float(np.interp(e, xs[ok][o], ys[ok][o]))


def d1_levels(entry: Optional[dict], col: str) -> List[Tuple[float, float]]:
    """[(e_real_eV, t)] from a d1_sase / d1_seeded entry (col 't_sase' or
    't_seeded')."""
    return [(_f(r.get('e_real_eV')), _f(r.get(col))) for r in (entry or {}).get('d1') or []]


# ---------------------------------------------------------------------------
# evaluation
# ---------------------------------------------------------------------------

def evaluate(rows: Sequence[dict], mode: str = 'seeded', d1: Optional[Sequence[Tuple[float, float]]] = None,
             status: Optional[str] = None, positions: Optional[dict] = None, refs: Optional[dict] = None,
             s1_check_passed: Optional[bool] = None, signals: Optional[dict] = None,
             ref_jump: Optional[float] = None, plan_key: Optional[str] = None,
             n_expected: int = ACC_N_POINTS, plan_s_per_point: Optional[dict] = None) -> dict:
    """All 02 8.6 checks for one acceptance scan.

    rows: points-record rows. mode: 'seeded' | 'sase'. d1: D1 level
    [(e_real_eV, t)] in the units of ``tput_ratio`` (t_seeded for seeded,
    t_sase for SASE). status: sidecar ``status`` (``complete`` needed).
    positions: {'start': {mon: (x, y)}, 'end': {mon: (x, y)}} wave8 mm;
    refs: {mon: (x, y)} the same-lens-state references (5.8).
    s1_check_passed: seeded only (S1' this shift). signals: optional
    {'e_real_eV', 'mu', 'mu_sigma', 'roi', 'i0', 'edge_jump',
    'edge_jump_sigma', 'lags': {'DG1': lag, 'DG2': lag}, 'roi_centroid_in'}.
    ref_jump: the reference jump if a reference exists this shift, else None.
    plan_key: key of PLAN_S_PER_POINT (default 'full' seeded, 'sase')."""
    plan = dict(PLAN_S_PER_POINT)
    if plan_s_per_point:
        plan.update(plan_s_per_point)
    sig = dict(signals or {})
    pts = points_summary(rows)
    checks = {}

    # 1 every point recorded and parsed
    n_dw = sum(1 for p in pts.values() if p['dwell'])
    kinds = [r.get('kind') for r in rows]
    st = status
    if st is None:
        st = 'complete' if ('run_end' in kinds and not any(k in kinds for k in ('aborted', 'daq_lost', 'dccm_not_in',
                                                                               'dccm_timeout'))) else 'incomplete'
    ok = (n_dw == n_expected) and st == 'complete'
    checks['points_complete'] = _check('live', {'dwell_points': n_dw, 'status': st},
                                       '%d dwell rows, status complete' % n_expected, 'pass' if ok else 'fail')

    # 2 subscan fitted (seeded)
    if mode == 'seeded':
        n_ok, n_tot, edge = 0, 0, []
        for p in sorted(pts):
            cs = pts[p]['centers']
            if not cs:
                if pts[p]['dwell']:
                    n_tot += 1
                continue
            n_tot += 1
            last = cs[-1]
            if _i(last.get('subscan_ok'), 0) == 1:
                n_ok += 1
            if (last.get('subscan_flag') or '') == 'edge_after_retry':
                edge.append(p)
        frac = n_ok / float(max(n_tot, n_expected)) if (n_tot or n_expected) else 0.0
        ok = frac >= ACC_SUBSCAN_OK_FRAC and not edge
        checks['subscan_fitted'] = _check('live', {'ok_frac': frac, 'n_ok': n_ok, 'n': max(n_tot, n_expected),
                                                   'edge_after_retry_points': edge},
                                          'ok at >= %d %% of points, none edge_after_retry'
                                          % int(100 * ACC_SUBSCAN_OK_FRAC), 'pass' if ok else 'fail')
    else:
        checks['subscan_fitted'] = _check('live', None, 'n/a (SASE)', 'n/a')

    # 3 throughput near the D1 level
    ratios = []
    for p in sorted(pts):
        for r in pts[p]['dwell'][-1:]:
            t = _f(r.get('tput_ratio'))
            if not math.isfinite(t):
                tm, gd = _f(r.get('tput_mean')), _f(r.get('gd_mean_mJ'))
                t = tm / gd if (math.isfinite(tm) and math.isfinite(gd) and gd > 0) else float('nan')
            lvl = _interp_d1(d1, pts[p]['e_real_eV'])
            ratios.append(t / lvl if (math.isfinite(lvl) and lvl > 0) else float('nan'))
    rr = np.array(ratios, dtype=float)
    if rr.size and np.isfinite(rr).any():
        med = float(np.nanmedian(rr))
        mn = float(np.nanmin(rr))
        ok = med >= ACC_TPUT_MEDIAN_MIN and mn >= ACC_TPUT_MIN and np.isfinite(rr).all()
        checks['throughput'] = _check('live', {'median': med, 'min': mn, 'n': int(rr.size),
                                               'n_nan': int((~np.isfinite(rr)).sum()),
                                               'vs': 't_seeded' if mode == 'seeded' else 't_sase'},
                                      'median >= %g and every point >= %g of the D1 level'
                                      % (ACC_TPUT_MEDIAN_MIN, ACC_TPUT_MIN), 'pass' if ok else 'fail')
    else:
        checks['throughput'] = _check('live', None, 'D1 level or throughput missing', 'fail')

    # 4 DG1, DG2 vs Rowland ROI at lag 0 (AMI A16 / ARP PA2)
    lags = sig.get('lags')
    if isinstance(lags, dict) and lags:
        ok = all(_i(lags.get(m), 99) == 0 for m in ('DG1', 'DG2'))
        checks['lag0'] = _check(sig.get('lags_source', 'ami/arp'), dict(lags), 'lag 0 for DG1 and DG2',
                                'pass' if ok else 'fail')
    else:
        checks['lag0'] = _check('ami/arp', None, 'lag 0 for DG1 and DG2 (AMI A16 / ARP PA2)', 'pending')

    # 5 trajectory and positions
    if positions and refs:
        worst, steady, miss = 0.0, 0.0, []
        for mon, ref in refs.items():
            a = (positions.get('start') or {}).get(mon)
            b = (positions.get('end') or {}).get(mon)
            if a is None or b is None or ref is None:
                miss.append(mon)
                continue
            for q in (a, b):
                worst = max(worst, abs(_f(q[0]) - _f(ref[0])), abs(_f(q[1]) - _f(ref[1])))
            steady = max(steady, abs(_f(b[0]) - _f(a[0])), abs(_f(b[1]) - _f(a[1])))
        ok = (not miss) and worst <= ACC_POS_TOL_MM + 1e-12 and steady <= ACC_POS_TOL_MM + 1e-12
        val = {'max_dev_mm': worst, 'max_drift_mm': steady, 'missing': miss}
        if mode == 'seeded':
            val['s1_check_passed'] = s1_check_passed
            ok = ok and bool(s1_check_passed)
        checks['trajectory'] = _check('live', val, 'wave8 x/y within %g mm of the references, steady%s'
                                      % (ACC_POS_TOL_MM, "; S1' passed this shift" if mode == 'seeded' else ''),
                                      'pass' if ok else 'fail')
    else:
        checks['trajectory'] = _check('live', None, 'positions or references missing', 'fail')

    # 6 HERFD edge jump (D53) and 7 ROI / steps
    e = sig.get('e_real_eV')
    mu = sig.get('mu')
    if mu is None and sig.get('roi') is not None and sig.get('i0') is not None:
        roi = np.asarray(sig['roi'], dtype=float)
        i0 = np.asarray(sig['i0'], dtype=float)
        mu = np.where(i0 > 0, roi / np.where(i0 > 0, i0, 1.0), np.nan)
    ej = {}
    if e is not None and mu is not None:
        ej = edge_jump(e, mu)
        j, s = ej['jump'], ej['sigma']
    else:
        j, s = _f(sig.get('edge_jump')), _f(sig.get('edge_jump_sigma'))
    jc = jump_rule(j, s, ref_jump)
    checks['edge_jump'] = jc
    if e is not None and mu is not None:
        steps = step_jumps(e, mu, sig.get('mu_sigma'), sigma_fallback=s)
        roi_in = sig.get('roi_centroid_in')
        ok = not steps and roi_in is not False
        checks['roi_steps'] = _check('ami/arp', {'steps_over': steps, 'roi_centroid_in': roi_in},
                                     'line centroid inside ROI v1; no step > %g sigma outside %g-%g eV'
                                     % (ACC_STEP_MAX_SIGMA, ACC_STEP_EXCLUDE_EV[0], ACC_STEP_EXCLUDE_EV[1]),
                                     'pass' if ok else 'fail')
    else:
        checks['roi_steps'] = _check('ami/arp', None, 'ROI and step check (AMI E1 / ARP PA-D4)', 'pending')

    # 8 time per point
    key = plan_key or ('full' if mode == 'seeded' else 'sase')
    ends = sorted(p['t_end'] for p in pts.values() if math.isfinite(p['t_end']))
    if len(ends) >= 2:
        med = float(np.median(np.diff(ends)))
        rel = med / plan[key] - 1.0
        ok = abs(rel) <= ACC_TIME_TOL + 1e-12
        checks['time_per_point'] = _check('live', {'median_s': med, 'plan_s': plan[key], 'rel': rel},
                                          'median within +-%d %% of PLAN_S_PER_POINT[%r]'
                                          % (int(100 * ACC_TIME_TOL), key), 'pass' if ok else 'fail')
    else:
        checks['time_per_point'] = _check('live', None, 'fewer than 2 timed points', 'fail')

    return summarize(checks, extra={'edge': ej, 'mode': mode})


def summarize(checks: Dict[str, dict], extra: Optional[dict] = None) -> dict:
    """Overall verdicts: 'fail' if any check fails; 'pending' if none fails
    and some are pending; else 'pass'. live_verdict over LIVE_CHECKS."""
    vs = [c.get('verdict') for c in checks.values()]
    live = [checks[k].get('verdict') for k in LIVE_CHECKS if k in checks]
    failed = [k for k in CHECK_ORDER if k in checks and checks[k].get('verdict') == 'fail']
    pending = [k for k in CHECK_ORDER if k in checks and checks[k].get('verdict') == 'pending']
    verdict = 'fail' if failed else ('pending' if pending else 'pass')
    lv = 'fail' if 'fail' in live else 'pass'
    out = {'checks': dict((k, checks[k]) for k in CHECK_ORDER if k in checks), 'verdict': verdict,
           'live_verdict': lv, 'failed': failed, 'pending': pending}
    if checks.get('edge_jump', {}).get('is_reference'):
        out['is_reference'] = True
    if extra:
        out.update(extra)
    return out


def merge_fragment(result: dict, fragment: dict, ref_jump: Optional[float] = None) -> dict:
    """Fold an ARP PA-D4 fragment (02 entry schema) into a live result:
    the fragment's own checks for lag0 / edge_jump / roi_steps replace the
    pending ones; edge_jump is re-judged with D53 from the fragment's
    edge_jump and edge_jump_sigma against ``ref_jump``. Returns a new
    result."""
    checks = dict(result.get('checks') or {})
    for k, c in (fragment.get('checks') or {}).items():
        if k in REMOTE_CHECKS and isinstance(c, dict):
            checks[k] = dict(c, source=c.get('source', 'arp'))
    j, s = _f(fragment.get('edge_jump')), _f(fragment.get('edge_jump_sigma'))
    if math.isfinite(j):
        jc = jump_rule(j, s, ref_jump)
        jc['source'] = 'arp'
        checks['edge_jump'] = jc
    extra = {k: v for k, v in result.items() if k not in ('checks', 'verdict', 'live_verdict', 'failed',
                                                           'pending', 'is_reference')}
    return summarize(checks, extra=extra)


def verdict_line(result: dict) -> str:
    """One line for the console / eLog: PASS/FAIL with the failed checks named."""
    v = result.get('verdict')
    if v == 'pass':
        return 'PASS acceptance: every check passed'
    if v == 'pending':
        return 'DONE acceptance: live checks %s; waiting for %s (AMI E1/A16, ARP PA-D4)' % (
            result.get('live_verdict'), ', '.join(result.get('pending') or []))
    parts = []
    for k in result.get('failed') or []:
        parts.append('%s %s' % (k, _fmt(result['checks'][k].get('value'))))
    return 'FAIL acceptance: ' + '; '.join(parts)


def _fmt(v) -> str:
    if isinstance(v, dict):
        return '(' + ', '.join('%s=%s' % (k, _fmt(x)) for k, x in v.items() if not isinstance(x, (list, dict))) + ')'
    if isinstance(v, float):
        return '%.3g' % v
    return str(v)
