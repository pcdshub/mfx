"""Constants node wiring (02 8.8, D63, D67, D68), prod/core/cal node functions, graph files."""
import glob
import json
import math
import os

import numpy as np
import pytest

from conftest import SAMPLES, PKG
import cal_status
import xanes
import lag
import jf_roi
import rowland_roi
import prod_chain
import cam_proj
import cam_thumb
import core_stats
import s7_fit
import edge_fit


def load_sample(state):
    path = os.path.join(SAMPLES, state, 'ami_constants_20261204N.py')
    if not os.path.exists(path):
        pytest.skip('no P1 sample ' + path)
    ns = {}
    exec(compile(open(path).read(), path, 'exec'), ns)
    ep = ns['EventProcessor']()
    ep.begin_run()
    return ep.on_event(1234), open(path).read()


# -- constants ---------------------------------------------------------------------------------------
@pytest.mark.parametrize('state', ['empty', 'midshift', 'refjump'])
def test_p1_sample_pastes_and_gives_dict(state):
    k, text = load_sample(state)
    assert set(k) == {'c', 'shift_of'}
    assert k['c']['shift_id'] == '20261204N'
    stale, not_acc, summ = cal_status.classify(k)
    assert stale == 0                      # generated file: never stale (D5)
    if state == 'empty':
        assert not_acc == 1 and 'dccm_offset_eV' in summ['missing (not accepted this shift)']


def test_same_dict_is_returned_every_event():
    ns = {}
    k, text = load_sample('midshift')
    exec(text, ns)
    ep = ns['EventProcessor']()
    assert ep.on_event(1)['c'] is ep.on_event(2)['c']        # no per-event rebuild


def test_stale_and_missing_rules():
    k, _ = load_sample('midshift')
    k = {'c': dict(k['c']), 'shift_of': dict(k['shift_of'])}
    k['shift_of']['dccm_offset_eV'] = '20261116D'            # hand-typed from another shift
    stale, _, summ = cal_status.classify(k)
    assert stale == 1 and 'dccm_offset_eV (20261116D)' in summ['STALE calibration']
    k['shift_of']['dccm_offset_eV'] = ''                     # D68: '' is missing, never stale
    stale, _, summ = cal_status.classify(k)
    assert stale == 0 and 'dccm_offset_eV' in summ['missing (not accepted this shift)']
    assert cal_status.classify({'c': {}, 'shift_of': {}})[2]['STATUS'].startswith('constants missing')


def test_not_accepted_follows_beam_mode():
    k, _ = load_sample('midshift')        # seeded beam, only SASE accepted
    assert cal_status.classify(k)[1] == 1
    c = dict(k['c'], beam_mode_code=0)
    assert cal_status.classify({'c': c, 'shift_of': k['shift_of']})[1] == 0


def test_json_loader_text_is_a_valid_node(tmp_path):
    src = open(os.path.join(PKG, 'nodes', 'constants_json_loader.py')).read()
    js = os.path.join(SAMPLES, 'refjump', 'ami_constants_20261204N.json')
    if not os.path.exists(js):
        pytest.skip('no json sample')
    ns = {}
    exec(src.replace('PATH = None', 'PATH = %r' % js), ns)
    ep = ns['EventProcessor']()
    ep.begin_run()
    k = ep.on_event(1)
    assert k['c']['acceptance_ref_jump'] == pytest.approx(0.84)
    assert isinstance(k['c']['k_req_eV'], np.ndarray)


# -- prod: E1 / P1 -----------------------------------------------------------------------------------
def grid():
    return np.concatenate([np.arange(7085, 7101, 5), np.arange(7105, 7110, 1), np.arange(7110, 7117.5, 0.5),
                           np.arange(7118, 7141, 1), np.arange(7145, 7161, 5)]).astype(float)


def edge(e, jump=1.0, noise=0.002, seed=0):
    rng = np.random.default_rng(seed)
    return 0.2 + 0.0005 * (e - 7085) + jump / (1 + np.exp(-(e - 7112.5) / 1.2)) + noise * rng.standard_normal(len(e))


def test_d29_grid_has_51_points():
    assert len(grid()) == 51


def test_edge_jump_10_sigma_rule_without_reference():
    e = grid()
    ck = xanes.edge_checks(e, edge(e), float('nan'))
    assert ck['c6'] == 1.0 and ck['jump'] > 10 * ck['sigma']
    assert abs(ck['infl'] - 7112.5) < 0.6
    flat = xanes.edge_checks(e, edge(e, jump=0.001, noise=0.002), float('nan'))
    assert flat['c6'] == 0.0


def test_edge_jump_reference_rule():
    e = grid()
    mu = edge(e, jump=1.0)
    j = xanes.edge_checks(e, mu, float('nan'))['jump']
    assert xanes.edge_checks(e, mu, 1.5 * j)['c6'] == 1.0      # 67 % of the reference
    assert xanes.edge_checks(e, mu, 2.5 * j)['c6'] == 0.0      # 40 %
    assert xanes.edge_checks(e, mu, 2.5 * j)['ratio'] == pytest.approx(0.4, rel=1e-6)


def test_step_rule_flags_a_jump_outside_the_edge():
    e = grid()
    mu = edge(e)
    mu[e == 7150] += 0.3
    assert xanes.edge_checks(e, mu, float('nan'))['c7'] == 0.0
    assert xanes.edge_checks(e, edge(e), float('nan'))['c7'] == 1.0


def test_xanes_node_axis_and_i0_choice():
    k, _ = load_sample('refjump')
    e = grid() - 1.42
    roi = edge(e + 1.42) * 1e4
    ep = xanes.EventProcessor()
    ee, mu, alt, acc, summ = ep.on_event(e, roi, np.full(51, 2.0), np.full(51, 4.0), k)
    assert ee[0] == pytest.approx(7085.0)                       # E_real = setpoint + DCCM offset
    assert summ['I0 (primary)'] == 'MfxDg2BmMon' and mu[0] == pytest.approx(roi[0] / 2.0)
    assert acc.shape == (13,) and acc.dtype == np.float64
    assert acc[12] == pytest.approx(acc[10] / 0.84)             # jump / acceptance_ref_jump
    c = dict(k['c'], i0_mon_code=2, dccm_offset_eV=float('nan'))
    ee, mu, alt, acc, summ = ep.on_event(e, roi, np.full(51, 2.0), np.full(51, 4.0), {'c': c})
    assert summ['I0 (primary)'] == 'MfxDg1BmMon' and mu[0] == pytest.approx(roi[0] / 4.0)
    assert summ['axis'].startswith('E_dccm')


def test_prod_chain_cuts():
    c = {'gd_min_mJ': 0.02}
    assert prod_chain.chain(10.0, 1.0, 1.0, 1.0, 1.0, 7.112, 7.11201, c) == (7112.0, 10.0, 1.0, 1.0)
    assert prod_chain.chain(10.0, 0.01, 1.0, 1.0, 1.0, 7.112, 7.112, c) is None          # gas detector
    assert prod_chain.chain(10.0, 1.0, 1.0, 1.0, 1.0, 7.112, 7.1121, c) is None          # not settled
    assert prod_chain.chain(float('nan'), 1.0, 1.0, 1.0, 1.0, 7.112, 7.112, c) is None   # incomplete
    assert prod_chain.chain(10.0, 1.0, 1.0, 1.0, 1.0, 7.112, None, {}) is not None       # no rbv alias


def test_jf_roi_sums_box_and_subtracts_background():
    a = np.ones((32, 512, 1024), np.float32)
    a[18, 100:110, 200:300] += 5
    p = {'roi': (18, 100, 110, 200, 300), 'bkg': (18, 300, 310, 200, 300)}
    s, b = jf_roi.roi_pair(a, p)
    assert s == pytest.approx(5 * 1000) and b == pytest.approx(1000)


def test_rowland_roi_epix100_box_background_and_constants():
    a = np.ones((704, 768), np.float32)
    a[300:310, 200:300] += 5
    s, b = rowland_roi.roi_pair(a, (300, 310, 200, 300), (400, 410, 200, 300))
    assert s == pytest.approx(5 * 1000) and b == pytest.approx(1000)
    assert rowland_roi.pick_roi({'c': {}, 'shift_of': {}}) == (0, 704, 0, 768)       # PARAMS default
    assert rowland_roi.pick_roi(None) == (0, 704, 0, 768)
    assert rowland_roi.pick_roi({'c': {'rowland_roi': [300, 310, 200, 300]}}) == (300, 310, 200, 300)
    assert rowland_roi.pick_roi({'c': {'rowland_roi': [5, 5, 0, 1]}}) == (0, 704, 0, 768)  # empty box
    ep = rowland_roi.EventProcessor()
    s, _ = ep.on_event(a, {'c': {'rowland_roi': (300, 310, 200, 300)}})
    assert s == pytest.approx(6 * 1000)
    assert ep.on_event(a, {'c': {}})[0] == pytest.approx(704 * 768 + 5000)


def test_graphs_use_epix100_0_for_rowland_and_no_jungfrau(tmp_path):
    import make_graphs
    make_graphs.main(['--out', str(tmp_path)])
    for g in ('prod', 'core', 'cal'):
        t = open(str(tmp_path / ('mfx_seeded_%s.fc' % g))).read()
        assert 'epix100_0:raw:calib' in t and 'Rowland (epix100_0)' in t, g
    for g in GRAPH_NAMES:
        t = open(str(tmp_path / ('mfx_seeded_%s.fc' % g))).read()
        assert 'jungfrau' not in t.lower(), g
    assert 'epix100_1:raw:calib' in open(str(tmp_path / 'mfx_seeded_core.fc')).read()
    d = json.load(open(str(tmp_path / 'mfx_seeded_prod.fc')))
    assert 'rowland_roi' in json.dumps(d) and 'jf_roi' not in json.dumps(d)


# -- core / cal ----------------------------------------------------------------------------------------
def eids(n, t0=1.1e9, rate=120.0):
    t = t0 + np.arange(n) / rate
    return [(int(math.floor(x)) << 32) | int((x - math.floor(x)) * 1e9) for x in t]


def test_lag_detects_off_by_one():
    rng = np.random.default_rng(1)
    n = 2400
    i0 = 1 + 0.3 * rng.standard_normal(n)
    roi = 100 * i0 * (1 + 0.02 * rng.standard_normal(n))
    dg2_late = np.roll(i0, 1)                      # DG2 shifted by one event
    buf = list(zip(eids(n), np.full(n, 7.112), i0, dg2_late, roi))
    tab, alarm, info = lag.lag_table(buf)
    assert tab[0] == 0 and tab[1] > 0.9            # MfxDg1BmMon fine
    assert tab[3] != 0 and tab[4] < 0.3            # MfxDg2BmMon off by one
    assert alarm == 1


def test_core_stats_means_and_unix_time():
    n = 1200
    buf = list(zip(eids(n), np.full(n, 1.0), np.full(n, 2.0), np.full(n, 3.0), np.full(n, 4.0)))
    s = core_stats.stats(buf)
    assert s['gd'] == 1.0 and s['hxx'] == 2.0 and s['tput10'] == 2.0
    assert s['t_last'] == pytest.approx(1.1e9 + (n - 1) / 120.0 + 631152000.0)
    assert 115 < s['rate'] <= 121


def test_cam_proj_centroid_and_pv_frame():
    img = np.zeros((50, 200))
    img[:, 120] = 10
    prof, cen, tot, mx = cam_proj.project(img)
    assert cen == pytest.approx(120.0) and mx == 10
    prof, cen, tot, mx = cam_proj.project(img.ravel(), dict(cam_proj.PARAMS, shape=(50, 200)))
    assert cen == pytest.approx(120.0)
    assert cam_thumb.thumb(img, dict(cam_thumb.PARAMS, bin=4)).shape == (12, 50)


def test_s7_per_k_centres():
    bins, vals = [], []
    for k in (7115.5, 7125.5):
        for e in np.arange(k - 40, k + 41, 2.0):
            bins.append(round(k * 10) * 1e7 + round(e * 1000))
            vals.append(math.exp(-0.5 * ((e - (k + 4.7)) / 12) ** 2))
    res = s7_fit.per_k(bins, vals)
    assert [r[0] for r in res] == [7115.5, 7125.5]
    for k, c, off, e, v in res:
        assert abs(off - 4.7) < 0.5


def test_s4_inflection():
    e = np.arange(7095, 7130, 0.5)
    mu = 1 / (1 + np.exp(-(e - 7109.8) / 0.8))
    x, de = edge_fit.inflection(e, mu)
    assert abs(x - 7109.8) < 0.1


# -- graph files -------------------------------------------------------------------------------------
GRAPH_NAMES = ('core', 'subscan', 'cal', 'prod', 'trouble')


def test_generator_writes_five_graphs_and_all(tmp_path):
    import make_graphs
    make_graphs.main(['--out', str(tmp_path)])
    files = sorted(os.path.basename(p) for p in glob.glob(str(tmp_path / '*.fc')))
    assert files == sorted('mfx_seeded_%s.fc' % g for g in GRAPH_NAMES + ('all',))
    for p in glob.glob(str(tmp_path / '*.fc')):
        d = json.load(open(p))
        names = {n['name'] for n in d['nodes']}
        classes = {n['class'] for n in d['nodes']}
        assert not classes & {'Caput', 'Pvput'}                        # R21, D35
        for n1, t1, n2, t2 in d['connects']:
            assert n1 in names and n2 in names
        for n in d['nodes']:
            if n['class'] == 'PythonEditor':
                compile(n['state']['widget']['text'], n['name'], 'exec')
            if n['class'] == 'PvExport':                                # both inputs wired (else apply aborts)
                ins = {c[3] for c in d['connects'] if c[2] == n['name']}
                assert ins == {'In', 'eventid'}
        if 'trouble' not in p:
            assert any(n['name'] == 'constants' for n in d['nodes'])


def test_committed_graphs_match_generator(tmp_path):
    import make_graphs
    make_graphs.main(['--out', str(tmp_path)])
    for p in glob.glob(str(tmp_path / '*.fc')):
        committed = os.path.join(PKG, 'graphs', os.path.basename(p))
        assert open(p).read() == open(committed).read(), 'rerun make_graphs.py: %s is stale' % committed


def test_subscan_exports_named_as_02():
    d = json.load(open(os.path.join(PKG, 'graphs', 'mfx_seeded_subscan.fc')))
    aliases = {n['state']['ctrl']['alias'] for n in d['nodes'] if n['class'] == 'PvExport'}
    assert {'subscan_center', 'subscan_seq', 'subscan_dccm', 'subscan_ok'} <= aliases
