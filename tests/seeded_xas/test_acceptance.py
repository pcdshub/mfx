"""Tier 2 tests of mfx.seeded_xas.acceptance (02 8.6, D22, D53; 02 T2.27; 05 T2.10)."""
import copy

import numpy as np
import pytest

from mfx.seeded_xas import acceptance as acc

# D29 grid (51 points)
SEG = ((7085, 7100, 5), (7105, 7109, 1), (7110, 7117, 0.5), (7118, 7140, 1), (7145, 7160, 5))
GRID = []
for a, b, s in SEG:
    GRID += list(np.round(np.arange(a, b + s / 2, s), 3))
assert len(GRID) == 51
D1 = [(7090.0, 0.08), (7122.0, 0.08), (7155.0, 0.08)]
REFS = {'HXX': (0.0, 0.0), 'DG1': (0.1, 0.05), 'DG2': (0.3, 0.08)}


def rows_for(mode='seeded', s_per_point=13.0, ok=None, flags=None, ratio=None, drop=None):
    """Points-record rows (strings, as csv.DictReader gives them)."""
    rows = [{'kind': 'run_start', 'point': '-1'}]
    t = 1.0e9
    for i, e in enumerate(GRID):
        if drop is not None and i in drop:
            t += s_per_point
            continue
        rows.append({'kind': 'dccm_move', 'point': str(i), 'e_real_eV': '%g' % e, 't_move_start': '%.6f' % t,
                     't_settled': '%.6f' % (t + 0.5)})
        if mode == 'seeded':
            okv = '1' if (ok is None or ok[i]) else '0'
            fl = '' if flags is None else flags.get(i, '')
            rows.append({'kind': 'set_center', 'point': str(i), 'e_real_eV': '%g' % e, 'subscan_ok': okv,
                         'subscan_flag': fl, 't_move_start': '%.6f' % (t + 9.0)})
        r = 0.08 * (1.0 if ratio is None else ratio[i])
        rows.append({'kind': 'dwell', 'point': str(i), 'e_real_eV': '%g' % e, 'subscan_index': '0',
                     't_dwell_start': '%.6f' % (t + s_per_point - 3.0), 't_dwell_end': '%.6f' % (t + s_per_point),
                     'tput_mean': '%g' % (r * 2.0), 'gd_mean_mJ': '2.0', 'tput_ratio': '%g' % r})
        t += s_per_point
    rows.append({'kind': 'run_end', 'point': '-1'})
    return rows


def spectrum(k_sigma=20.0, sigma=0.01, seed=1, step_at=None):
    """mu on the grid: pre-edge line + noise of rms `sigma` (exact after the
    fit), post-edge flat at line(7150) + k_sigma * sigma."""
    e = np.array(GRID)
    rng = np.random.RandomState(seed)
    mu = 0.1 + 0.0005 * (e - 7150.0)
    pre = (e >= 7085) & (e <= 7109)
    n = rng.normal(size=pre.sum())
    # make the residual of the linear fit exactly rms sigma (ddof 2)
    A = np.vstack([e[pre] - 7150.0, np.ones(pre.sum())]).T
    n = n - A @ np.linalg.lstsq(A, n, rcond=None)[0]
    n *= sigma / np.sqrt(np.sum(n ** 2) / (pre.sum() - 2))
    mu[pre] += n
    edge = (e > 7109)
    mu[edge] = 0.1 + k_sigma * sigma * np.clip((e[edge] - 7109.0) / 8.0, 0, 1)
    post = e >= 7140
    mu[post] = 0.1 + k_sigma * sigma
    if step_at is not None:
        mu[e >= step_at] += 5.0 * sigma * np.sqrt(2.0) * 1.01
    return e, mu


def run(mode='seeded', rows=None, signals='auto', ref_jump=None, positions=None, s1=True, **kw):
    if signals == 'auto':
        e, mu = spectrum()
        signals = {'e_real_eV': e, 'mu': mu, 'lags': {'DG1': 0, 'DG2': 0}, 'roi_centroid_in': True}
    pos = positions or {'start': dict(REFS), 'end': dict(REFS)}
    return acc.evaluate(rows if rows is not None else rows_for(mode), mode=mode, d1=D1, positions=pos,
                        refs=REFS, s1_check_passed=s1, signals=signals, ref_jump=ref_jump, **kw)


# ---------------------------------------------------------------- clean scans

@pytest.mark.parametrize('mode', ['seeded', 'sase'])
def test_clean_scan_passes(mode):
    rows = rows_for(mode, s_per_point=13.0 if mode == 'seeded' else 6.0)
    r = run(mode, rows)
    assert r['verdict'] == 'pass', acc.verdict_line(r)
    assert r['failed'] == [] and r['is_reference']
    assert list(r['checks']) == list(acc.CHECK_ORDER)
    for c in r['checks'].values():
        assert set(c) >= {'source', 'value', 'rule', 'verdict'}


def test_remote_checks_pending_without_signals():
    r = run('seeded', signals=None)
    assert r['verdict'] == 'pending' and r['live_verdict'] == 'pass'
    assert set(r['pending']) == {'lag0', 'edge_jump', 'roi_steps'}
    assert acc.verdict_line(r).startswith('DONE acceptance')


# ---------------------------------------------------------------- one injection, one failure (05 T2.10)

def only_fail(r, name):
    assert r['verdict'] == 'fail'
    assert r['failed'] == [name], r['failed']
    assert name in acc.verdict_line(r)


def test_missing_point_fails_points_only():
    rows = rows_for('sase', s_per_point=6.0, drop={20})
    only_fail(run('sase', rows), 'points_complete')


def test_aborted_run_fails_points():
    rows = rows_for('sase', s_per_point=6.0)
    rows[-1] = {'kind': 'aborted', 'point': '-1'}
    only_fail(run('sase', rows), 'points_complete')
    only_fail(run('sase', rows_for('sase', s_per_point=6.0), status='aborted'), 'points_complete')


def test_subscan_94_percent_fails():
    ok = [True] * 51
    for i in (3, 17, 40):
        ok[i] = False
    only_fail(run('seeded', rows_for('seeded', ok=ok)), 'subscan_fitted')
    ok[40] = True                                                     # 49/51 = 96 %
    assert run('seeded', rows_for('seeded', ok=ok))['verdict'] == 'pass'


def test_edge_after_retry_fails():
    only_fail(run('seeded', rows_for('seeded', flags={10: 'edge_after_retry'})), 'subscan_fitted')


def test_throughput_median_and_min():
    only_fail(run('seeded', rows_for('seeded', ratio=[0.65] * 51)), 'throughput')
    ratio = [0.9] * 51
    ratio[7] = 0.45
    only_fail(run('seeded', rows_for('seeded', ratio=ratio)), 'throughput')
    ratio[7] = 0.5
    assert run('seeded', rows_for('seeded', ratio=ratio))['verdict'] == 'pass'


def test_lag_plus_one_fails():
    e, mu = spectrum()
    only_fail(run('seeded', signals={'e_real_eV': e, 'mu': mu, 'lags': {'DG1': 1, 'DG2': 0}}), 'lag0')


def test_position_move_fails():
    end = dict(REFS)
    end['DG2'] = (0.45, 0.08)                                        # 0.15 mm
    only_fail(run('sase', rows_for('sase', s_per_point=6.0), positions={'start': dict(REFS), 'end': end}),
              'trajectory')
    only_fail(run('seeded', s1=False), 'trajectory')                 # S1' not passed this shift


def test_step_jump_fails_outside_edge_only():
    e, mu = spectrum(step_at=7140.0)
    only_fail(run('seeded', signals={'e_real_eV': e, 'mu': mu, 'lags': {'DG1': 0, 'DG2': 0}}), 'roi_steps')
    e, mu = spectrum(step_at=7115.0)                                  # inside 7108-7125: ignored
    assert run('seeded', signals={'e_real_eV': e, 'mu': mu, 'lags': {'DG1': 0, 'DG2': 0}})['verdict'] == 'pass'
    e, mu = spectrum()
    only_fail(run('seeded', signals={'e_real_eV': e, 'mu': mu, 'lags': {'DG1': 0, 'DG2': 0},
                                     'roi_centroid_in': False}), 'roi_steps')


def test_time_per_point_plus_27_percent_fails():
    only_fail(run('seeded', rows_for('seeded', s_per_point=16.5)), 'time_per_point')
    assert run('seeded', rows_for('seeded', s_per_point=15.5))['verdict'] == 'pass'   # +19 %
    only_fail(run('sase', rows_for('sase', s_per_point=13.0)), 'time_per_point')


def test_inflection_never_gated():
    # an IP-foil edge shifted 1 eV changes nothing (D21): the verdict reads no inflection
    e, mu = spectrum()
    r1 = run('seeded', signals={'e_real_eV': e, 'mu': mu, 'lags': {'DG1': 0, 'DG2': 0}})
    r2 = run('seeded', signals={'e_real_eV': e + 1.0, 'mu': mu, 'lags': {'DG1': 0, 'DG2': 0}})
    assert r1['verdict'] == r2['verdict'] == 'pass'


# ---------------------------------------------------------------- D53 jump rule (T2.27)

def test_edge_jump_definition():
    e, mu = spectrum(k_sigma=11.0, sigma=0.01)
    ej = acc.edge_jump(e, mu)
    assert ej['sigma'] == pytest.approx(0.01, rel=1e-9)
    assert ej['jump'] == pytest.approx(0.11, rel=1e-9)
    assert ej['n_pre'] == 9 and ej['n_post'] == 5


@pytest.mark.parametrize('k,verdict', [(9.0, 'fail'), (11.0, 'pass')])
def test_first_scan_10_sigma(k, verdict):
    e, mu = spectrum(k_sigma=k)
    r = run('sase', rows_for('sase', s_per_point=6.0),
            signals={'e_real_eV': e, 'mu': mu, 'lags': {'DG1': 0, 'DG2': 0}})
    assert r['checks']['edge_jump']['verdict'] == verdict
    assert r['checks']['edge_jump']['is_reference'] == (verdict == 'pass')
    if verdict == 'fail':
        assert r['failed'] == ['edge_jump']


@pytest.mark.parametrize('rel,verdict', [(0.45, 'fail'), (0.55, 'pass')])
def test_later_scan_half_of_reference(rel, verdict):
    ref = 0.20                                                   # 20 sigma reference
    e, mu = spectrum(k_sigma=20.0 * rel, sigma=0.01)             # jump = rel x ref
    r = run('seeded', signals={'e_real_eV': e, 'mu': mu, 'lags': {'DG1': 0, 'DG2': 0}}, ref_jump=ref)
    c = r['checks']['edge_jump']
    assert c['value']['rel'] == pytest.approx(rel)
    assert c['verdict'] == verdict and not c['is_reference']


def test_judge_series_reference_moves_to_first_pass():
    checks, ref_id, ref_j = acc.judge_series([('a1', 0.09, 0.01), ('a2', 0.11, 0.01), ('a3', 0.045, 0.01),
                                              ('a4', 0.055, 0.01), ('a5', 0.5, 0.01)])
    assert [c['verdict'] for c in checks] == ['fail', 'pass', 'fail', 'pass', 'pass']
    assert ref_id == 'a2' and ref_j == 0.11
    assert [c['edge_jump_ref_scan_id'] for c in checks] == [None, 'a2', 'a2', 'a2', 'a2']


def test_jump_rule_no_absolute_value():
    # tiny jumps pass when the noise is tiny: no absolute threshold (D53)
    assert acc.jump_rule(1e-6, 1e-8)['verdict'] == 'pass'
    assert acc.jump_rule(float('nan'), 0.1)['verdict'] == 'pending'


def test_merge_fragment_fills_remote_checks():
    r = run('seeded', signals=None)
    assert r['verdict'] == 'pending'
    frag = {'edge_jump': 0.3, 'edge_jump_sigma': 0.01,
            'checks': {'lag0': {'source': 'arp', 'value': {'DG1': 0, 'DG2': 0}, 'rule': 'lag 0', 'verdict': 'pass'},
                       'roi_steps': {'source': 'arp', 'value': {}, 'rule': '4 sigma', 'verdict': 'pass'}}}
    m = acc.merge_fragment(r, frag)
    assert m['verdict'] == 'pass' and m['checks']['edge_jump']['source'] == 'arp'
    m2 = acc.merge_fragment(r, dict(frag, edge_jump=0.1), ref_jump=0.3)
    assert m2['failed'] == ['edge_jump']


def test_mu_from_roi_over_i0():
    e, mu = spectrum()
    i0 = np.full(len(e), 2.0)
    r = run('seeded', signals={'e_real_eV': e, 'roi': mu * i0, 'i0': i0, 'lags': {'DG1': 0, 'DG2': 0}})
    assert r['verdict'] == 'pass'


def test_d1_levels_helper():
    ent = {'d1': [{'e_real_eV': 7090.0, 't_seeded': 0.03}, {'e_real_eV': 7122.0, 't_seeded': 0.08}]}
    assert acc.d1_levels(ent, 't_seeded') == [(7090.0, 0.03), (7122.0, 0.08)]
