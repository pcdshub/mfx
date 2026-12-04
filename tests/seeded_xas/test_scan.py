"""Scan engine and points record (02 7; 02 T2.4, T2.5, T2.6, T2.11 part, T2.12, T2.15, T2.17 part /
05 T2.3, T2.5, T2.6, T2.7, T2.22)."""
import csv
import json
import statistics

import numpy as np
import pytest

import mfx.undulator_timing as ut
from core_helpers import LIST_1116, REQ_LIST, engine, sim, use_list, xanes_plan
from mfx.seeded_xas import scan as sc
from mfx.seeded_xas.scan import (KIND_BY_METHOD, POINTS_COLUMNS, PlanError, PointSpec,
                                 PointsRecord, ScanPlan, KWindow, validate_points)


def rows_of(res):
    with open(res.points_csv, newline='') as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------- grid and K window

def test_xanes_grid_d29():
    g = sc.xanes_grid()
    assert len(g) == 51 == sc.XANES_N_POINTS
    assert g[:4] == [7085, 7090, 7095, 7100]
    assert g[4:9] == [7105, 7106, 7107, 7108, 7109]
    assert g[9:24] == [7110 + 0.5 * i for i in range(15)]
    assert g[24:47] == list(range(7118, 7141))
    assert g[47:] == [7145, 7150, 7155, 7160]
    assert all(b > a for a, b in zip(g, g[1:]))
    assert sc.DWELL_S == 3.0
    assert 7112.0 in g


@pytest.mark.parametrize('koff,k', [(-5.2, 7127.0), (7.2, 7115.0), (20.0, 7102.0)])
def test_k_placement_t27(koff, k):
    use_list(REQ_LIST)
    kq, c = sc.place_k(koff)
    assert kq == k
    assert c == pytest.approx(k + koff)
    assert sc.check_k_window(sc.xanes_grid(), c) == []


def test_k_placement_refused_on_1116_list():
    use_list(LIST_1116)
    try:
        with pytest.raises(ValueError):
            sc.place_k(-5.2)               # 7127.0 above the 7124 eV cap
        kq, c = sc.place_k(7.2)
        assert kq == 7115.0
    finally:
        use_list(REQ_LIST)


def test_grid_outside_window_refused_before_any_write(tmp_path):
    dev = sim()
    plan = xanes_plan(dev)
    plan.k_windows = [KWindow(7100.0, 7106.0)]       # window 7066-7146: top of grid outside
    eng = engine(dev, tmp_path)
    n = len(dev.world.writes)
    with pytest.raises(PlanError) as e:
        eng.run_scan(plan)
    assert '7150' in str(e.value) and '7160' in str(e.value)
    assert len(dev.world.writes) == n


def test_plan_without_window_centre_refused(tmp_path):
    dev = sim()
    plan = xanes_plan(dev)
    plan.o_first = None
    with pytest.raises(PlanError):
        engine(dev, tmp_path).run_scan(plan)


def test_kind_by_method_table():
    for k in ('e1_pink_foil', 'rowland_align', 's7_k_offset', 's4_dccm_foil', 'd1_sase',
              's1_crosshairs', 's2_dccm_walk', 's6_spec_maps', 's8_lag_test', 'seer_check',
              'd1_seeded', 'd3_subscan_map', 'acceptance', 'sase_xanes', 'xanes', 'solvent_blank',
              'dccm_test'):
        assert KIND_BY_METHOD[k] == k
    assert KIND_BY_METHOD['s10_seer_align'] == 'seer_check'


def test_time_estimate():
    dev = sim()
    est = sc.estimate_time(xanes_plan(dev))
    assert est['s_per_point'] == pytest.approx(13.0)
    assert 11 * 60 <= est['total_s'] <= 12 * 60
    est_map = sc.estimate_time(xanes_plan(dev, map_mode=True, map_fn=lambda e: 3.0))
    assert est_map['s_per_point'] == pytest.approx(6.0) and est_map['sentinels_s'] == 54.0
    assert sc.estimate_time(xanes_plan(dev, beam='sase'))['s_per_point'] == pytest.approx(6.0)


# ---------------------------------------------------------------- full simulated XANES

def test_full_subscan_xanes_points_record(tmp_path):
    """T2.4 / T2.11 part: 51-point full-subscan XANES on sim devices."""
    dev = sim()
    w = dev.world
    eng = engine(dev, tmp_path)
    res = eng.run_scan(xanes_plan(dev))
    assert res.status == 'complete', res.stop_reason
    assert res.n_done == 51 and len(res.subscans) == 51
    assert validate_points(res.points_csv) == []
    rows = rows_of(res)
    kinds = [r['kind'] for r in rows]
    c = {k: kinds.count(k) for k in set(kinds)}
    assert c['subscan_step'] == 255 and c['dwell'] == 51
    assert c['subscan_step'] + c['dwell'] == 306          # read windows
    assert c['set_center'] == 51 and c['approach'] == 51
    assert c['dccm_move'] == 52                           # + the first-point approach move
    assert c['k_request'] == 2 and c['run_start'] == 1 and c['run_end'] == 1
    # T2.4 row count: 51 x 9 + run, K and first-point approach rows (+ xrt start/end, 7.9)
    assert len(rows) == 51 * 9 + 2 + 2 + 1 + 2
    # every row has every column, host times 6 decimals, run number on every row
    assert list(rows[0].keys()) == list(POINTS_COLUMNS)
    assert {r['run'] for r in rows} == {str(res.run)}
    assert all(r['schema_version'] == 'points-1.0' for r in rows)
    tm = [float(r['t_move_start']) for r in rows if r['t_move_start']]
    assert all(b >= a for a, b in zip(tm, tm[1:]))
    # time per point ~13 s (02 6.2), within +-20 %
    assert 0.8 * 13.0 <= res.s_per_point_median <= 1.2 * 13.0
    assert 11 * 60 * 0.8 <= res.t_end - res.t_start <= 12 * 60 * 1.2
    # free-running DAQ: one begin, one end, no step transitions, no pauses
    states = [s for _, s, _ in w.daq.transitions]
    assert states == ['configured', 'running', 'configured']
    assert w.daq.step_calls == []
    assert w.forbidden == []
    # K placement before point 0 only
    i_first = next(i for i, r in enumerate(rows) if r['kind'] == 'dccm_move')
    assert all(r['kind'] != 'k_request' for r in rows[i_first:])
    # estimator accuracy against the sim truth
    err = [s.offset - w.o_true(s.e_sp) for s in res.subscans]
    assert float(np.sqrt(np.mean(np.square(err)))) < 0.15
    # sidecar
    side = json.loads(open(res.sidecar).read())
    for k in sc.SIDECAR_KEYS:
        assert k in side
    assert side['kind'] == 'xanes' and side['status'] == 'complete'
    assert side['schema_version'] == 'points-1.0' and len(side['grid']) == 51
    assert side['k_override'] is None and side['k_manual'] is False
    # subscan log: one line per subscan
    lines = open(res.subscan_log).read().splitlines()
    assert len(lines) == 51 and json.loads(lines[0])['scan_id'] == res.scan_id
    # only allowed writes (D35): SET1, SET2, DCCM energy, pulse picker, DAQ
    targets = {x['target'] for x in w.writes}
    allowed = {dev.profile.vernier_pv, dev.profile.k_pv, dev.profile.dccm_cmd, 'mfx_pulsepicker',
               'DAQ', 'DAQ:record'}
    assert targets <= allowed, targets - allowed
    assert not any(x['target'] == dev.profile.att_mfx_rdes_pv for x in w.writes)


def test_scan_id_counter_and_norec(tmp_path):
    dev = sim()
    eng = engine(dev, tmp_path)
    plan = xanes_plan(dev, record=False)
    plan.points = plan.points[:3]
    r1 = eng.run_scan(plan)
    r2 = eng.run_scan(xanes_plan(dev, record=False, points=plan.points))
    assert r1.scan_id.endswith('_xanes_001') and r2.scan_id.endswith('_xanes_002')
    assert r1.run is None and r1.label.startswith('norec_')
    assert 'norec_' in r1.points_csv
    assert {r['run'] for r in rows_of(r1)} == {r1.label}
    assert validate_points(r1.points_csv) == []


# ---------------------------------------------------------------- stop conditions and Ctrl+C

def test_abort_mid_scan_ends_run_and_writes_rows(tmp_path):
    dev = sim()
    w = dev.world
    eng = engine(dev, tmp_path)
    plan = xanes_plan(dev)
    calls = {'n': 0}
    real = dev.read_mean

    def interrupting(*a, **k):
        calls['n'] += 1
        if calls['n'] == 60:
            raise KeyboardInterrupt
        return real(*a, **k)
    dev.read_mean = interrupting
    res = eng.run_scan(plan)
    assert res.status == 'aborted' and 0 < res.n_done < 51
    rows = rows_of(res)
    assert [r['kind'] for r in rows[-2:]] == ['aborted', 'run_end']
    assert w.daq.getState() == 'configured' and w.daq._record is False
    side = json.loads(open(res.sidecar).read())
    assert side['status'] == 'aborted'
    assert validate_points(res.points_csv) == []
    # nothing moved after the abort: last write is the DAQ end
    assert w.writes[-1]['kind'] == 'daq_state'
    assert any('ABORTED' in p['msg'] for p in w.elog.posts)
    assert not eng.running


@pytest.mark.parametrize('scenario,kind', [('dccm_leaves_in', 'dccm_not_in'),
                                           ('daq_lost', 'daq_lost'),
                                           ('dccm_stuck', 'dccm_timeout')])
def test_stop_conditions(tmp_path, scenario, kind):
    dev = sim(scenario)
    res = engine(dev, tmp_path).run_scan(xanes_plan(dev))
    assert res.status == 'failed' and res.stop_kind == kind
    rows = rows_of(res)
    assert rows[-2]['kind'] == kind and rows[-1]['kind'] == 'run_end'
    assert dev.world.daq.step_calls == []
    assert json.loads(open(res.sidecar).read())['status'] == 'failed'


def test_dccm_not_in_at_start(tmp_path):
    dev = sim(dccm='OUT')
    res = engine(dev, tmp_path).run_scan(xanes_plan(dev))
    assert res.stop_kind == 'dccm_not_in' and res.n_done == 0
    assert not any(x['kind'] == 'move' for x in dev.world.writes)


def test_daq_error_refuses_begin(tmp_path):
    dev = sim('daq_error')
    res = engine(dev, tmp_path).run_scan(xanes_plan(dev))
    assert res.status == 'failed' and 'error' in res.stop_reason
    assert not any(x['kind'] in ('put', 'move') for x in dev.world.writes)


def test_crash_leaves_parseable_csv_and_recover(tmp_path):
    rec = PointsRecord(tmp_path, 7, dict(kind='xanes', scan_id='s', shift_id='x'))
    rec.write('run_start', run=7, t_move_start=1.5)
    rec.write('dwell', run=7, point=0, t_dwell_start=2.0, t_dwell_end=5.0, tput_mean=float('nan'))
    # no close(): the process "dies" here
    rows = list(csv.DictReader(open(rec.csv_path)))
    assert len(rows) == 2 and rows[1]['tput_mean'] == ''
    assert json.loads(rec.json_path.read_text())['status'] == 'running'
    assert PointsRecord.recover(rec.csv_path) == 'aborted'
    assert json.loads(rec.json_path.read_text())['status'] == 'aborted'
    assert validate_points(rec.csv_path) == []
    assert PointsRecord.recover(rec.csv_path) is None


def test_points_record_rejects_unknown_kind_and_column(tmp_path):
    rec = PointsRecord(tmp_path, 8, dict(kind='xanes'))
    with pytest.raises(ValueError):
        rec.write('step')
    with pytest.raises(ValueError):
        rec.write('dwell', em3l0_mean=1.0)
    rec.close('complete', 1.0)


# ---------------------------------------------------------------- modes

def test_sase_follow_production(tmp_path):
    dev = sim(beam='sase')
    w = dev.world
    plan = xanes_plan(dev, beam='sase', level=4, kind='sase_xanes', o_first=None)
    res = engine(dev, tmp_path).run_scan(plan)
    assert res.status == 'complete' and res.subscans == []
    rows = rows_of(res)
    assert not any(r['kind'] == 'subscan_step' for r in rows)
    req = [r for r in rows if r['kind'] == 'request']
    k = plan.k_windows[0].k_req_eV
    for r in req:
        if r['note'] == 'sase_follow' and r['request_eV'] and r['dccm_sp_eV']:
            e_sp = float(r['dccm_sp_eV'])
            want = k + (e_sp - k - 6.0)
            assert float(r['request_eV']) in (pytest.approx(want), pytest.approx(want - 1.0))
    assert 4.5 <= res.s_per_point_median <= 7.5


def test_map_mode_with_sentinels_and_misses(tmp_path):
    dev = sim()
    w = dev.world
    truth = lambda e: w.o_true(e - 1.3)
    res = engine(dev, tmp_path).run_scan(xanes_plan(dev, map_mode=True, map_fn=truth))
    assert res.status == 'complete' and res.map_mode_used and res.map_mode_off is None
    rows = rows_of(res)
    assert sum(r['kind'] == 'sentinel_step' for r in rows) == 6 * 5
    assert sum(r['kind'] == 'sentinel_center' for r in rows) == 6
    assert not any(r['kind'] == 'subscan_step' for r in rows)
    assert len(res.sentinels) == 6 and all(s['miss_eV'] < 0.2 for s in res.sentinels)
    assert 4.0 <= res.s_per_point_median <= 7.0          # ~5-6 s per point
    # start-sentinel miss > 0.2 eV: this scan switches to full subscan
    dev2 = sim()
    w2 = dev2.world
    res2 = engine(dev2, tmp_path / 'b').run_scan(
        xanes_plan(dev2, map_mode=True, map_fn=lambda e: w2.o_true(e - 1.3) + 0.5))
    assert res2.map_mode_off and 'start sentinel' in res2.map_mode_off
    assert sum(r['kind'] == 'subscan_step' for r in rows_of(res2)) >= 255
    # end-sentinel miss only: map mode off for the next scan
    dev3 = sim()
    w3 = dev3.world
    state = {'end': False}

    def drifting(e):
        return w3.o_true(e - 1.3) + (0.5 if state['end'] else 0.0)

    def hook(eng, i, spec, ctx):
        if i == len(eng.plan.points) - 1:
            state['end'] = True
        return eng.dwell(spec.dwell_s, point=i)
    res3 = engine(dev3, tmp_path / 'c').run_scan(
        xanes_plan(dev3, map_mode=True, map_fn=drifting, point_hook=hook))
    assert res3.map_mode_off and 'next scan' in res3.map_mode_off


def test_level3_map_no_subscans(tmp_path):
    dev = sim()
    w = dev.world
    res = engine(dev, tmp_path).run_scan(xanes_plan(dev, level=3, map_fn=lambda e: w.o_true(e - 1.3)))
    rows = rows_of(res)
    assert res.status == 'complete' and not any(r['kind'] in ('subscan_step', 'sentinel_step')
                                                for r in rows)
    req = [r for r in rows if r['kind'] == 'request' and r['note'] == 'map']
    assert len({r['point'] for r in req}) == 51 and len(req) >= 51
    assert 4.0 <= res.s_per_point_median <= 7.0


def test_independent_seed_control_scan(tmp_path):
    dev = sim()
    w = dev.world
    w.seed_ctrl = 'independent'
    plan = xanes_plan(dev, seed_ctrl='independent', vernier_follow_offset=-6.0)
    plan.points = plan.points[:6]
    res = engine(dev, tmp_path).run_scan(plan)
    assert res.status == 'complete'
    rows = rows_of(res)
    follow = [r for r in rows if r['kind'] == 'request' and r['note'] == 'vernier_follow']
    sp = [float(r['dccm_sp_eV']) for r in rows if r['kind'] == 'dccm_move' and not r['note']]
    final = [float(r['request_eV']) for r in follow if abs(float(r['request_eV']) + 6.0 -
                                                          float(r['dccm_sp_eV'])) < 1e-6]
    assert len(final) == 6 and final == pytest.approx([e - 6.0 for e in sp])
    assert len(w.set3.puts) == 6 * 8 and all(s.ok for s in res.subscans)
    with pytest.raises(PlanError):
        engine(dev, tmp_path).run_scan(xanes_plan(dev, seed_ctrl='independent'))


def test_multi_window_k_step_and_lens_rows(tmp_path):
    """12/6 engine support: two K windows, K step between them, lens change row."""
    use_list()
    dev = sim(beam='sase')
    lens_calls = []
    pts = [PointSpec(e_real=e, k_window=0) for e in (7100.0, 7120.0, 7140.0)]
    pts += [PointSpec(e_real=e, k_window=1, lens=(4, 6) if e == 7180.0 else None)
            for e in (7180.0, 7200.0)]
    plan = ScanPlan(kind='xanes', points=pts, beam_mode='sase', level=4, dccm_offset_eV=1.3,
                    k_offset_dccm=6.0,
                    k_windows=[KWindow(7114.5, 7121.8, 0), KWindow(7184.5, 7191.8, 1)],
                    lens_hook=lambda eng, lenses: lens_calls.append(lenses))
    res = engine(dev, tmp_path).run_scan(plan)
    assert res.status == 'complete', res.stop_reason
    rows = rows_of(res)
    kk = [(i, r) for i, r in enumerate(rows) if r['kind'] == 'k_request']
    assert [float(r['request_eV']) for _, r in kk] == [7109.5, 7114.5, 7179.5, 7184.5]
    i_k2 = kk[2][0]
    pts_before = {r['point'] for r in rows[:i_k2] if r['kind'] == 'dwell'}
    assert pts_before == {'0', '1', '2'}
    assert lens_calls == [(4, 6)]
    lens = [r for r in rows if r['kind'] == 'lens']
    assert len(lens) == 1 and lens[0]['lens_set'] == '04,06' and lens[0]['point'] == '3'
    assert {r['k_window'] for r in rows if r['kind'] == 'dwell' and r['point'] in ('3', '4')} == {'1'}


def test_k_manual_skips_set2_write(tmp_path):
    dev = sim()
    plan = xanes_plan(dev, k_manual=True, k_manual_ask=lambda p: 'yes')
    plan.k_windows = [KWindow(7115.5, 7122.8)]        # ACR handed over SET2 = 7115.5
    plan.points = plan.points[:3]
    res = engine(dev, tmp_path).run_scan(plan)
    assert res.status == 'complete' and dev.world.k.puts == []
    assert json.loads(open(res.sidecar).read())['k_manual'] is True
    from mfx.seeded_xas.requests import RequestError
    plan.k_windows = [KWindow(7114.5, 7121.8)]
    with pytest.raises(RequestError):
        engine(dev, tmp_path).run_scan(plan)


def test_outside_k_window_rows_marked_not_refused(tmp_path):
    dev = sim()
    w = dev.world
    plan = xanes_plan(dev, o_first=w.o_true(7083.7) - 2.6)    # first point retries downward? no: upward
    plan.points = plan.points[:1]
    plan.k_windows = [KWindow(plan.k_windows[0].k_req_eV, 7085.0 + 39.0)]   # window edge at 7085-1
    res = engine(dev, tmp_path).run_scan(plan)
    assert res.status == 'complete'
    notes = [r['note'] for r in rows_of(res) if r['kind'] in ('approach', 'subscan_step')]
    assert any('outside_k_window' in n for n in notes)


def test_point_hook_and_filter_rows(tmp_path):
    """Steps (S4, E1) replace the dwell with their own reads and filter moves."""
    dev = sim()
    seen = []

    def hook(eng, i, spec, ctx):
        eng.filter_move(dev.profile.xrt_fe_foil_position, point=i)
        rd = eng.dwell(spec.dwell_s, point=i, xrt_total=dev.zyla.read(2)['total'])
        seen.append(ctx['e_sp'])
        return dict(ratio=rd['ratio'])
    plan = ScanPlan(kind='s4_dccm_foil', points=[PointSpec(e_dccm=e, dwell_s=2.0) for e in (7105.0, 7106.0)],
                    request_mode='none', point_hook=hook, normalization_option='xrt_line_over_hxx')
    res = engine(dev, tmp_path).run_scan(plan)
    assert res.status == 'complete' and seen == [7105.0, 7106.0]
    rows = rows_of(res)
    assert sum(r['kind'] == 'filter' for r in rows) == 2
    assert all(r['xrt_foil'] == 'in' for r in rows if r['kind'] == 'dwell')
    assert all(r['xrt_total'] for r in rows if r['kind'] == 'dwell')
    assert dev.world.set1.puts == [] and dev.world.k.puts == []
    assert json.loads(open(res.sidecar).read())['normalization_option'] == 'xrt_line_over_hxx'


def test_level2_scan_time(tmp_path):
    dev = sim()
    plan = xanes_plan(dev, level=2)
    plan.points = plan.points[:8]
    res = engine(dev, tmp_path).run_scan(plan)
    assert res.status == 'complete'
    assert all(s.flag == '' for s in res.subscans)
    assert 15.0 <= res.s_per_point_median <= 22.0           # plan 18 s


def test_k_not_replaced_on_next_scan(tmp_path):
    dev = sim()
    eng = engine(dev, tmp_path)
    plan = xanes_plan(dev)
    plan.points = plan.points[:2]
    eng.run_scan(plan)
    n = len(dev.world.k.puts)
    assert n == 2
    res = eng.run_scan(xanes_plan(dev, points=plan.points))
    assert len(dev.world.k.puts) == n and res.k_requests == []
    assert not any(r['kind'] == 'k_request' for r in rows_of(res))


def test_dccm_walk_with_dccm_out_no_requests(tmp_path):
    """T2.13 engine part: walk on the DCCM axis, DCCM OUT, no request write, dccm_move rows."""
    dev = sim(dccm='OUT')
    pts = [PointSpec(e_dccm=e, dwell_s=0.5) for e in sc.xanes_grid()]
    plan = ScanPlan(kind='dccm_test', points=pts, request_mode='none', require_dccm_in=False,
                    xrt_check=False)
    res = engine(dev, tmp_path).run_scan(plan)
    assert res.status == 'complete'
    rows = rows_of(res)
    mv = [r for r in rows if r['kind'] == 'dccm_move']
    assert len(mv) == 52 and all(r['t_settled'] for r in mv)
    assert dev.world.set1.puts == [] and dev.world.k.puts == [] and dev.world.set3.puts == []
    assert not any(x['kind'] == 'insert' for x in dev.world.writes)


def test_live_scan_refused_before_daq_when_locks_closed(tmp_path):
    from core_helpers import FakeAtt, FakeCA, FakeDCCM, FakeElog
    from mfx.seeded_xas.devices import Devices
    from mfx.seeded_xas.profile import MFX_PROFILE as P
    from mfx.seeded_xas.requests import InterlockError

    class FakeDaq:
        calls = []

        def getState(self):
            self.calls.append('get')
            return 'configured'

        def setState(self, s):
            self.calls.append(s)

        def setRecord(self, r):
            self.calls.append(('rec', r))
    daq = FakeDaq()
    ca = FakeCA({P.k_pv: 7115.5, P.vernier_pv: 7115.5, P.dccm_state_rbv: 'IN', P.k_done_pv: 1})
    dev = Devices.from_profile(P, live=True, ca=ca, check_dccm_class=False, shift_active=lambda: True,
                               namespace={'dccm': FakeDCCM(), 'daq': daq, 'att': FakeAtt(),
                                          'at2l0': FakeAtt(), 'elog': FakeElog(), 'get_run': lambda: 5})
    simdev = sim()
    plan = xanes_plan(simdev)
    eng = sc.ScanEngine(dev, tmp_path, 'TEST20261204', print_fn=lambda *a: None)
    with pytest.raises(InterlockError):
        eng.run_scan(plan)
    assert ca.puts == [] and daq.calls == []
    plan_sase = xanes_plan(simdev, beam='sase', level=4, o_first=None, k_windows=[])
    with pytest.raises(InterlockError):
        eng.run_scan(plan_sase)
    assert ca.puts == [] and daq.calls == []


def test_daq_error_touches_no_daq_state(tmp_path):
    dev = sim('daq_error')
    res = engine(dev, tmp_path).run_scan(xanes_plan(dev))
    assert res.status == 'failed' and dev.world.daq.transitions == []


def test_unwritable_results_folder_falls_back_and_ends_daq(tmp_path, monkeypatch):
    dev = sim()
    plan = xanes_plan(dev)
    plan.points = plan.points[:2]
    ro = tmp_path / 'ro'
    ro.mkdir()
    ro.chmod(0o500)
    home = tmp_path / 'home'
    monkeypatch.setenv('HOME', str(home))
    try:
        res = sc.ScanEngine(dev, ro / 'shift_X', 'X', print_fn=lambda *a: None).run_scan(plan)
    finally:
        ro.chmod(0o700)
    assert res.status == 'complete' and str(home) in res.points_csv
    assert any('not writable' in w for w in res.warnings)
    assert dev.world.daq.getState() == 'configured'


def test_multi_window_points_repeat_edge():
    pts = sc.multi_window_points([[7100.0, 7120.0], [7160.0, 7180.0]], lenses={1: (4, 6)})
    assert [p.e_real for p in pts] == [7100.0, 7120.0, 7120.0, 7160.0, 7180.0]
    assert [p.k_window for p in pts] == [0, 0, 1, 1, 1]
    assert pts[2].lens == (4, 6) and all(p.lens is None for i, p in enumerate(pts) if i != 2)


def test_summary_line_fields(tmp_path):
    dev = sim()
    plan = xanes_plan(dev)
    plan.points = plan.points[:5]
    res = engine(dev, tmp_path).run_scan(plan)
    s = res.summary()
    for part in ('5/5 points', 'subscans ok', 'retries', 'flags', 'offset', 'median |centre', 's/point'):
        assert part in s
