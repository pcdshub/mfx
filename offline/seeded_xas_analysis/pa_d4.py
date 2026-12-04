"""PA-D4 / PA-D4S acceptance scan (D22, 02 8.6, D53). Uses P1's acceptance.evaluate so the code,
AMI E1 and ARP apply one set of numbers.

Offline inputs: mu = Rowland ROI / I0 per point (PA-X1 ratio of sums, I0 = the reference scan's
I0 monitor), lags from PA2 (best lag of MFX:DG1:BMMON and MFX:DG2:BMMON), wave8 positions at
scan start / end against the calibration-JSON references when present.
'parsed' sub-tests (ASSUMED, 02 sets no number): >= 300 shots assigned per dwell, clock
sigma <= 0.2 s, no label mismatch.
Checks with no offline input (D1 level or trajectory references absent from the calibration
JSON) are 'pending' (the live verdict of record), not 'fail'.
D53: the reference is the first acceptance fragment of the shift (either mode) with
jump >= 10 sigma (P1 amiconst.find_ref_fragment over the fragments folder); its edge_jump is
what hutch python copies into the AMI constant acceptance_ref_jump.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Optional

import numpy as np

from . import pa_base as B
from . import pa_x1

PARSE_MIN_SHOTS = 300
PARSE_CLOCK_SIGMA_S = 0.2
REFERENCE_EDGE_EV = 7111.2


def _ref_fragment(out_root, shift_id, run):
    if out_root is None:
        return None
    from .fragments import shift_dir
    amiconst = B.p1_module('amiconst')
    calib = B.p1_module('calib')
    fd = shift_dir(out_root, shift_id) / 'calib' / 'fragments'
    if not fd.is_dir():
        return None
    # only earlier runs can be the reference of this one
    cands = []
    for nm in ('acceptance', 'acceptance_sase'):
        cands += [f for f in calib.list_fragments(fd, shift_id, name=nm) if int(f.get('_run', 0)) < int(run)]
    if not cands:
        return None
    fr = amiconst.find_ref_fragment(fd, shift_id)
    if fr is not None and int(fr.get('_run', 0)) >= int(run):
        return None
    return fr


def _positions(rd):
    """{'start': {BLD: (x, y)}, 'end': {...}} in mm from the first / last production dwell."""
    wins = B.dwell_windows(rd, production_only=True)
    if not wins:
        return None
    idx = B.window_shots(rd, [wins[0], wins[-1]], 'v2')
    out = {}
    for tag, w in (('start', wins[0]), ('end', wins[-1])):
        ii = idx[int(w['win'])]
        d = {}
        for m in ('hxx', 'dg1', 'dg2'):
            x, y = B.sig(rd, m + '_x'), B.sig(rd, m + '_y')
            if x is None or y is None or not ii.size:
                continue
            d[B.BLD_FULL[m]] = (float(np.nanmean(x[ii]) * 1e3), float(np.nanmean(y[ii]) * 1e3))
        out[tag] = d
    return out


def _refs(calib: Optional[dict]):
    """Same-lens-state references (S1 for HXX:DG1 and MFX:DG1, S3 lenses-in for MFX:DG2), mm."""
    tr = (calib or {}).get('trajectory') or {}
    refs = {}

    def pick(block, want):
        xy = (block or {}).get('wave8_xy_mm') or {}
        if isinstance(xy, dict):
            for k, v in xy.items():
                if B.mon_key(k) == want and isinstance(v, (list, tuple)) and len(v) >= 2:
                    return (float(v[0]), float(v[1]))
        return None
    for m, blk in (('hxx', tr.get('s1')), ('dg1', tr.get('s1')),
                   ('dg2', ((tr.get('ref_lenses_in') or {}).get('s3')))):
        v = pick(blk, m)
        if v is not None:
            refs[B.BLD_FULL[m]] = v
    return refs or None


def _d1(calib, mode):
    col = 't_seeded' if mode == 'seeded' else 't_sase'
    return [(B.f(r.get('e_real_eV')), B.f(r.get(col))) for r in ((calib or {}).get('seeding') or {}).get('d1') or []
            if B.finite(B.f(r.get(col)))]


def _s1_passed(calib):
    st = (calib or {}).get('steps') or {}
    for k, v in st.items():
        if 's1' in k.lower() and ('seeded' in k.lower() or "'" in k or 'prime' in k.lower()):
            return (v or {}).get('status') == 'pass'
    return None


def analyse(rd, out_root=None, ref_fragment='auto') -> Dict[str, Any]:
    acc = B.p1_module('acceptance')
    fits = B.p1_module('fits')
    side = rd.sidecar or {}
    mode = str(side.get('mode') or (side.get('plan') or {}).get('beam_mode') or 'seeded')
    mode = 'sase' if mode == 'sase' else 'seeded'
    when = str(side.get('when') or 'start')
    scan_id = side.get('scan_id')
    ref = _ref_fragment(out_root, rd.shift_id, rd.run) if ref_fragment == 'auto' else ref_fragment
    ref_jump = B.f(ref.get('edge_jump')) if ref else None
    i0 = B.mon_key((ref or {}).get('i0_mon') or (side.get('plan') or {}).get('i0_mon') or 'DG2')
    red = pa_x1.reduce(rd)
    pts = red['points']
    e = np.array([p['e_real_eV'] for p in pts])
    mu = np.array([p['mu_%s' % i0] for p in pts])
    mus = np.array([p['sigma_%s' % i0] for p in pts])
    lagd = {}
    for m in (rd.lags or {}).get('monitors', []):
        k = B.mon_key(m.get('bld_name') or m.get('monitor'), default=None)
        if k in ('dg1', 'dg2') and m.get('best_lag') is not None:
            lagd[k.upper()] = int(m['best_lag'])
    signals = dict(e_real_eV=e, mu=mu, mu_sigma=mus, lags=lagd or None, lags_source='ARP')
    jfc = B.sig(rd, 'jf_line_com')
    signals['roi_centroid_in'] = None if jfc is None else None     # needs ROI v1 bounds: not available offline
    d1 = _d1(rd.calib, mode)
    positions, refs = _positions(rd), _refs(rd.calib)
    r = acc.evaluate(rd.rows, mode=mode, d1=d1 or None, status=side.get('status'), positions=positions,
                     refs=refs, s1_check_passed=_s1_passed(rd.calib), signals=signals,
                     ref_jump=ref_jump if (ref_jump is not None and math.isfinite(ref_jump)) else None)
    checks = r['checks']
    # parsed sub-tests (offline part of points_complete)
    dw = B.dwell_windows(rd, production_only=True)
    low = [int(w['point']) for w in dw if int(w.get('n_assigned') or 0) < PARSE_MIN_SHOTS]
    mism = [int(w['point']) for w in dw if w.get('label_mismatch')]
    csig = B.f((rd.clock or {}).get('sigma_s'))
    parsed_ok = not low and not mism and B.finite(csig) and csig <= PARSE_CLOCK_SIGMA_S
    pc = checks['points_complete']
    pc['value'] = dict(pc.get('value') or {}, parsed=dict(points_below_300_shots=low, label_mismatch=mism,
                                                          clock_sigma_s=csig, ok=parsed_ok))
    pc['rule'] += '; parsed: >= %d shots per dwell, clock sigma <= %.1f s, no label mismatch (ASSUMED)' % (
        PARSE_MIN_SHOTS, PARSE_CLOCK_SIGMA_S)
    if not parsed_ok:
        pc['verdict'] = 'fail'
    if not d1:
        checks['throughput'] = dict(checks['throughput'], verdict='pending',
                                    note='no D1 level in the calibration JSON offline; live verdict of record')
    if not (positions and refs):
        checks['trajectory'] = dict(checks['trajectory'], verdict='pending',
                                    note='no references in the calibration JSON offline; live verdict of record')
    if signals['roi_centroid_in'] is None:
        checks['roi_steps']['value'] = dict(checks['roi_steps'].get('value') or {},
                                            roi_centroid_note='ROI v1 centroid test not evaluated offline')
    for c in checks.values():
        c['source'] = 'ARP'
    r = acc.summarize(checks, extra={'edge': r.get('edge'), 'mode': mode})
    ed = r.get('edge') or {}
    infl = fits.edge_inflection(e, mu=mu, search=(7105.0, 7125.0))
    off = B.e_real_offset(rd)
    res = dict(analysis='PA-D4S' if mode == 'sase' else 'PA-D4', mode=mode, when=when, scan_id=scan_id,
               run=rd.run, checks=r['checks'], verdict=r['verdict'], failed=r['failed'], pending=r['pending'],
               passed=r['verdict'] == 'pass', is_reference=bool(r.get('is_reference')),
               edge_jump=ed.get('jump'), edge_jump_sigma=ed.get('sigma'),
               edge_jump_ref_scan_id=(scan_id if r.get('is_reference') else (ref or {}).get('scan_id')),
               ref_jump=ref_jump, ref_run=(ref or {}).get('_run'), i0_mon=B.BLD_FULL[i0],
               mu_definition='Rowland ROI (%s) / %s per point, ratio of sums' % (red['jf_signal'], B.BLD_FULL[i0]),
               inflection_real_eV=infl.get('inflection_eV') if infl.get('ok') else None,
               minus_7111p2_eV=(infl['inflection_eV'] - REFERENCE_EDGE_EV) if infl.get('ok') else None,
               inflection_note='record only, never a gate (D21)', e_real_offset_eV=off[0], e_real_source=off[1],
               points=pts, retakes=red['retakes'])
    if mode == 'sase':
        res['checks']['subscan_fitted'] = dict(res['checks']['subscan_fitted'], verdict='n/a')
    return res


def fragment(rd, res, out_root=None) -> Optional[dict]:
    from .fragments import make_entry
    name = 'acceptance_sase' if res['mode'] == 'sase' else 'acceptance'
    return make_entry(name, res['verdict'], '-', rd.shift_id, rd.run, sigma_reason='verdict',
                      method={'analysis': res['analysis'], 'rules': '02 8.6 (P1 acceptance.evaluate), D53',
                              'mu': res['mu_definition']},
                      scan_id=res['scan_id'], when=res['when'], run=rd.run, checks=res['checks'],
                      verdict=res['verdict'], passed=res['passed'], edge_jump=res['edge_jump'],
                      edge_jump_sigma=res['edge_jump_sigma'], edge_jump_ref_scan_id=res['edge_jump_ref_scan_id'],
                      i0_mon=res['i0_mon'], inflection_real_eV=res['inflection_real_eV'],
                      minus_7111p2_eV=res['minus_7111p2_eV'], is_reference=res['is_reference'])


def summary(res) -> str:
    ej, s = res.get('edge_jump'), res.get('edge_jump_sigma')
    j = ('jump %.4g (%.1f sigma)' % (ej, ej / s)) if (B.finite(ej) and B.finite(s) and s > 0) else 'jump n/a'
    return 'acceptance %s/%s %s: %s%s; %s%s; inflection %s eV (record only)' % (
        res['mode'], res['when'], res.get('scan_id'), res['verdict'].upper(),
        (' (' + ', '.join(res['failed']) + ')') if res['failed'] else '',
        j, ' REFERENCE' if res.get('is_reference') else (' vs ref %.4g' % res['ref_jump']
                                                         if B.finite(res.get('ref_jump')) else ''),
        '%.2f' % res['inflection_real_eV'] if B.finite(res.get('inflection_real_eV')) else 'n/a')
