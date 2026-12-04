"""Regression tests for the live-path review fixes (reports/review_live_paths.md)."""
import math

import pytest

from core_helpers import FakeCA, FakeDCCM
from mfx.seeded_xas import steps
from mfx.seeded_xas.devices import Devices
from mfx.seeded_xas.profile import MFX_PROFILE as P


def _session(tmp_path, scenario='nominal', dccm='IN', beam='sase', **kw):
    dev = Devices.simulated(scenario, dccm=dccm, beam=beam, results_home=str(tmp_path / 'home'), **kw)
    return steps.make_session(dev, 'DRYRUN20261204', tmp_path / 'results', ask=lambda p: 'yes',
                              printer=lambda *a, **k: None)


def _moves(dev):
    return [w for w in dev.writes if w.get('kind') == 'move' and w.get('target') == P.dccm_cmd]


# ---------------------------------------------------------------- B1

def test_b1_dccm_in_from_9keV_park_uses_300s(tmp_path):
    s = _session(tmp_path, dccm='IN')
    s.dev.world.dccm.energy.setpoint_keV = 9.0
    s.dev._dccm_moves = 5                       # not the first move: the explicit timeout counts
    steps.dccm_in(s)
    assert [w['timeout'] for w in _moves(s.dev)][-2:] == [300.0, 300.0]


# ---------------------------------------------------------------- B3

def _dead_dg2(dev):
    from mfx.seeded_xas.devices import DeviceError
    orig = dev.read_mean

    def rm(sig, norm='default', seconds=1.0):
        if sig == P.throughput_monitors['DG2']:
            raise DeviceError(f"{sig} (signal) not connected in 2 s")
        return orig(sig, norm, seconds)
    dev.read_mean = rm


def test_b3_dead_dg2_w8_gives_nan_not_fail(tmp_path):
    s = _session(tmp_path, dccm='OUT')
    _dead_dg2(s.dev)
    assert math.isnan(steps._ratio_dg2_dg1(s, 1.0))

    def boom():
        raise RuntimeError('CA dead')
    s.dev.wave8_xy = boom
    w8 = steps._wave8_mean(s, 1.0, 3)
    assert set(w8) == set(P.wave8_xy_pvs) and all(math.isnan(v) for xy in w8.values() for v in xy)


def test_b3_s3_pink_test_runs_with_dead_dg2(tmp_path):
    s = _session(tmp_path, dccm='OUT')
    _dead_dg2(s.dev)
    r = steps.s3_crl_align(s, (4, 5, 6), test=True)
    assert r.values.get('exception') is None


# ---------------------------------------------------------------- M2

class _FakeEpics:
    def __init__(self, live=()):
        self.live = dict(live)
        self.calls = []
        self.now = 0.0

    class _PV:
        def __init__(self, ok):
            self.connected = ok

    def get_pv(self, pv, connect=False):
        return self._PV(pv in self.live)

    def caget(self, pv, timeout=5.0, as_string=False, connection_timeout=5.0, **kw):
        self.calls.append(('get', pv, timeout, connection_timeout))
        return self.live.get(pv)

    def caput(self, pv, value, wait=False, timeout=60.0, connection_timeout=5.0):
        self.calls.append(('put', pv, timeout, connection_timeout))
        if pv not in self.live:
            return None
        return self.live[pv] if isinstance(self.live[pv], int) and self.live[pv] < 0 else 1


class _Clk:
    def __init__(self):
        self.t = 0.0

    def time(self):
        return self.t


def test_m2_connection_timeout_and_dead_cache():
    from mfx.seeded_xas.devices import DeviceError, PyEpicsCA
    ep, clk = _FakeEpics(live={'OK:PV': 3.0, 'BADPUT:PV': -1}), _Clk()
    ca = PyEpicsCA(epics_mod=ep, clock=clk)
    assert ca.get('OK:PV') == 3.0
    assert ep.calls[-1][3] <= 1.0                     # connection_timeout passed, <= 1 s
    assert ca.get('DEAD:PV') is None
    n = len(ep.calls)
    for _ in range(20):                               # cached: no CA search for 5 s
        assert ca.get('DEAD:PV') is None
    assert len(ep.calls) == n
    with pytest.raises(DeviceError):
        ca.put('DEAD:PV', 1)
    assert len(ep.calls) == n
    clk.t = 6.0
    assert ca.get('DEAD:PV') is None and len(ep.calls) == n + 1   # searched again after 5 s
    ca.put('OK:PV', 1.0)
    assert ep.calls[-1][0] == 'put' and ep.calls[-1][3] <= 1.0
    with pytest.raises(DeviceError):                  # MINOR 3: a negative caput return is a failure
        ca.put('BADPUT:PV', 1)


# ---------------------------------------------------------------- M1

def test_m1_e1_with_dccm_out_never_moves_dccm(tmp_path):
    s = _session(tmp_path, dccm='OUT')
    n0 = len(_moves(s.dev))
    r = steps.e1_pink_foil(s)
    assert r.passed, r.text
    assert len(_moves(s.dev)) == n0
    from mfx.seeded_xas import scan as sc
    rows = sc.read_points(s.engine.record.csv_path)
    dm = [x for x in rows if x['kind'] == 'dccm_move']
    assert dm and all(x['note'] == 'no_move' for x in dm)


def test_m1_small_engine_move_skipped(tmp_path):
    s = _session(tmp_path, dccm='IN')
    sp = s.dev.dccm_setpoint_eV()
    e = s.engine
    e.plan = type('P', (), {'require_dccm_in': True})()
    e.row = lambda *a, **k: None
    n0 = len(_moves(s.dev))
    mv = e.move_dccm(sp + 0.01)
    assert mv.get('no_move') and len(_moves(s.dev)) == n0
    e.move_dccm(sp + 1.0)
    assert len(_moves(s.dev)) == n0 + 1


# ---------------------------------------------------------------- M3

class _SlowDaq:
    """Configure takes ``t_cfg`` s of (sim) clock."""

    def __init__(self, clock, t_cfg):
        self.clock, self.t_cfg = clock, t_cfg
        self.state, self.t_set, self.rec = 'connected', None, False

    def getState(self):
        if self.state == 'configuring' and self.clock.time() - self.t_set >= self.t_cfg:
            self.state = 'configured'
        return self.state

    def setState(self, st):
        if st == 'configured' and self.state != 'configured':
            self.state, self.t_set = 'configuring', self.clock.time()
        elif st == 'running':
            self.state = 'running'

    def setRecord(self, r):
        self.rec = r


def _daq_dev(t_cfg):
    from mfx.seeded_xas.sim import SimClock
    clk = SimClock()
    d = type('D', (), {})()
    d.clock, d.daq = clk, _SlowDaq(clk, t_cfg)
    d.get_run = lambda: 41
    return d


def test_m3_daq_configure_waits_up_to_180s_with_progress():
    from mfx.seeded_xas.scan import DaqError, DaqRun
    lines = []
    d = _daq_dev(95.0)
    r = DaqRun(d, printer=lines.append)
    assert r.begin(True) == 42
    assert len([x for x in lines if 'waiting' in x]) >= 9
    d = _daq_dev(500.0)
    with pytest.raises(DaqError, match='180'):
        DaqRun(d, printer=lambda *a: None).begin(True)


def test_m3_daq_wait_ctrl_c():
    from mfx.seeded_xas.scan import DaqRun
    d = _daq_dev(500.0)

    def sleep(s):
        raise KeyboardInterrupt
    d.clock.sleep = sleep
    with pytest.raises(KeyboardInterrupt):
        DaqRun(d, printer=lambda *a: None).begin(True)


# ---------------------------------------------------------------- M4

def test_m4_points_record_never_overwrites(tmp_path):
    from mfx.seeded_xas import scan as sc
    a = sc.PointsRecord(tmp_path, 12, {'kind': 'xanes'})
    a.write('event', note='first')
    a.close('complete', 1.0)
    before = a.csv_path.read_text()
    b = sc.PointsRecord(tmp_path, 12, {'kind': 'xanes'})
    assert b.csv_path.name == 'run0012_dup1_points.csv'
    assert b.sidecar['duplicate_of'] == 'run0012_points.csv' and b.sidecar['notes']
    assert a.csv_path.read_text() == before
    c = sc.PointsRecord(tmp_path, 12, {'kind': 'xanes'})
    assert c.csv_path.name == 'run0012_dup2_points.csv'
    # relabel never lands on an existing file
    assert c.relabel(12, 'test')
    assert c.csv_path.name == 'run0012_dup3_points.csv' and c.json_path.exists()
    assert not (tmp_path / 'run0012_dup2_points.json').exists()


def test_m4_get_run_timeout_raises_device_error():
    import time
    from mfx.seeded_xas.devices import DeviceError
    dev = Devices.from_profile(P, live=True, ca=FakeCA(), check_dccm_class=False,
                               namespace={'dccm': FakeDCCM(), 'get_run': lambda: time.sleep(5)})
    t0 = time.time()
    with pytest.raises(DeviceError, match='did not answer'):
        dev.get_run(timeout=0.2)
    assert time.time() - t0 < 2


def _one_point_plan():
    from mfx.seeded_xas import scan as sc
    return sc.ScanPlan(kind='e1_pink_foil', points=[sc.PointSpec(e_dccm=7110.0, dwell_s=1.0, request='none')],
                       require_dccm_in=False, approach_first=False, record=True)


def _engine(dev, tmp_path):
    from mfx.seeded_xas import scan as sc
    return sc.ScanEngine(dev, tmp_path / 'shift_X', 'DRYRUN20261204', print_fn=lambda *a, **k: None)


def test_m4_get_run_failure_gives_norec_label(tmp_path):
    from mfx.seeded_xas.devices import DeviceError
    dev = Devices.simulated('nominal', dccm='OUT')

    def bad():
        raise DeviceError('logbook down')
    dev.get_run = bad
    res = _engine(dev, tmp_path).run_scan(_one_point_plan())
    assert res.status == 'complete', res.stop_reason
    assert res.run is None and res.label.startswith('norec_')
    assert any('run number not' in w for w in res.warnings)


def test_m4_wrong_guess_replaced_by_daq_run(tmp_path):
    from mfx.seeded_xas import scan as sc
    dev = Devices.simulated('nominal', dccm='OUT')
    daq = dev.world.daq
    daq.run = 30                                   # DAQ: the next run will be 31
    stale = iter([7])                              # logbook (wrong experiment) said 7 first
    dev.get_run = lambda: next(stale, None) or daq.run
    eng = _engine(dev, tmp_path)
    res = eng.run_scan(_one_point_plan())
    assert res.status == 'complete' and res.run == 31
    assert res.points_csv.endswith('run0031_points.csv')
    import json
    side = json.loads(open(res.sidecar).read())
    assert side['run_guess'] == 8 and side['run_confirmed'] is True and '31' in side['run_note']
    assert sc.validate_points(res.points_csv) == []


def test_m4_unconfirmed_at_begin_renamed_at_end(tmp_path):
    from mfx.seeded_xas import scan as sc
    dev = Devices.simulated('nominal', dccm='OUT')
    daq = dev.world.daq
    daq.run = 30
    calls = {'n': 0}

    def gr():                                      # logbook lags: shows 30 until the run end
        calls['n'] += 1
        return 30 if calls['n'] <= 4 else 31
    dev.get_run = gr
    res = _engine(dev, tmp_path).run_scan(_one_point_plan())
    assert res.status == 'complete' and res.run == 31, res.warnings
    assert res.points_csv.endswith('run0031_points.csv')
    assert sc.validate_points(res.points_csv) == []
    assert not list((tmp_path / 'shift_X' / 'points').glob('*.tmp'))


# ---------------------------------------------------------------- M5

def test_m5_pp_open_only_when_not_open_and_bounded(tmp_path):
    import time
    dev = Devices.simulated('nominal', dccm='IN')
    pp = dev.world.pp
    n0 = len(pp.log)
    assert dev.pp_open(who='test') is True and len(pp.log) == n0      # already OPEN: no command
    pp._pos = 'CLOSED'
    assert dev.pp_open(who='xanes X') is True and pp.position == 'OPEN'

    class Hang:
        position = 'CLOSED'

        def open(self, wait=False):
            time.sleep(30)
    dev2 = Devices.from_profile(P, live=True, ca=FakeCA(), check_dccm_class=False,
                                namespace={'dccm': FakeDCCM(), P.pulse_picker: Hang(), 'elog': None})
    t0 = time.time()
    assert dev2.pp_open(timeout=0.3) is False
    assert time.time() - t0 < 2 and dev2.alerts and 'PULSE PICKER' in dev2.alerts[-1]


# ---------------------------------------------------------------- M7

def _fake_live_s(tmp_path):
    from types import SimpleNamespace as NS
    tfs = NS(**{f'tfs_{n:02d}': NS(n=n) for n in range(2, 11)})
    dev = NS(world=None, tfs=tfs)
    return NS(dev=dev, profile=P, shift_dir=tmp_path)


def test_m7_typeerror_inside_alignment_not_rerun(tmp_path, monkeypatch):
    import tfs.align as tal
    import tfs.transfocator_scan as tsc
    monkeypatch.setattr(tsc, 'gigE_camera_accessor', lambda pv: None)
    calls = []

    def align_lenses(tfs, lenses, camera, method='ring', write_in_set=None, dccm_in=None):
        calls.append(dccm_in)
        raise TypeError("None readback inside the alignment")
    monkeypatch.setattr(tal, 'align_lenses', align_lenses)
    with pytest.raises(TypeError):
        steps._align(_fake_live_s(tmp_path), (4, 5, 6), 'ring', None, True)
    assert calls == [True]                       # once, with dccm_in; no second alignment


def test_m7_old_align_lenses_refused_with_dccm_in(tmp_path, monkeypatch):
    import tfs.align as tal
    import tfs.transfocator_scan as tsc
    monkeypatch.setattr(tsc, 'gigE_camera_accessor', lambda pv: None)
    calls = []
    monkeypatch.setattr(tal, 'align_lenses', lambda tfs, lenses, camera, method='ring', write_in_set=None:
                        calls.append(1))
    with pytest.raises(steps.StepError, match='dccm_in'):
        steps._align(_fake_live_s(tmp_path), (4,), 'ring', None, True)
    steps._align(_fake_live_s(tmp_path), (4,), 'ring', None, False)     # pink: old signature OK
    assert calls == [1]


# ---------------------------------------------------------------- M8

def test_m8_filter_motor_mode(tmp_path):
    from mfx.seeded_xas import scan as sc
    s = _session(tmp_path, dccm='OUT')
    assert s.profile.xrt_filter_pv is None
    s.engine.plan = None
    s.engine.row = lambda *a, **k: rows.append((a, k))
    rows = []
    assert s.engine.filter_move(87.0) is True
    w = [x for x in s.dev.writes if x.get('target') == 'STEP:XRT1:446:MOTR']
    assert w and w[-1]['value'] == 87.0
    assert abs(s.dev.get('STEP:XRT1:446:MOTR.RBV') - 87.0) < 0.1
    assert rows[-1][1]['xrt_foil'] == 'in'
    assert s.engine.filter_move(0.0) and rows[-1][1]['xrt_foil'] == 'out'
    assert s.engine.filter_move('not-a-number') is False


def test_m8_profile_set_accepts_degrees_and_e1_runs(tmp_path):
    s = _session(tmp_path, dccm='OUT')
    s.profile = s.profile.with_changes(xrt_fe_foil_position=45.5, xrt_foil_out_position=1.25)
    s.dev.profile = s.profile
    s.engine.profile = s.profile
    r = steps.e1_pink_foil(s)
    assert r.passed, r.text
    vals = [x['value'] for x in s.dev.writes if x.get('target') == 'STEP:XRT1:446:MOTR']
    assert 45.5 in vals and vals[-1] == 1.25


def test_m8_string_mode_still_works(tmp_path):
    dev = Devices.simulated('nominal', dccm='OUT', profile=P.with_changes(xrt_filter_pv='XRT:HXS:FILTER'))
    assert dev.profile.xrt_fe_foil_position == 'Fe'
    from mfx.seeded_xas import scan as sc
    eng = sc.ScanEngine(dev, tmp_path / 'sh', 'DRYRUN20261204', print_fn=lambda *a, **k: None)
    eng.row = lambda *a, **k: None
    assert eng.filter_move('Fe') is True


# ---------------------------------------------------------------- B2

def test_b2_s3_blade11_stuck_default_fails_with_hint(tmp_path):
    s = _session(tmp_path, scenario='blade11_stuck', dccm='IN')
    r = steps.s3_crl_align(s, (4, 5, 6))
    assert r.passed is False and 'blade 11' in r.text


def test_b2_s3_blade11_restore_needs_reason(tmp_path):
    s = _session(tmp_path, scenario='blade11_stuck', dccm='IN')
    with pytest.raises(steps.StepError, match='reason'):
        steps.s3_crl_align(s, (4, 5, 6), blade11_restore=True)


def test_b2_s3_blade11_restore_passes_and_writes_only_T1(tmp_path):
    s = _session(tmp_path, scenario='blade11_stuck', dccm='IN')
    t0 = s.dev.clock.time()
    r = steps.s3_crl_align(s, (4, 5, 6), blade11_restore=True, reason='PI ruling 12-04 test')
    assert r.passed, r.text
    code = [x for x in s.dev.world.att.log if x['t'] >= t0 and x.get('source') == 'code']
    assert code and all(x['value'] == 1.0 for x in code)
    assert any('PI RULING' in x['msg'] and 'pi_ruling' in x['tags'] for x in s.dev.world.elog.posts)


def test_b2_blade11_watch_read_only(tmp_path):
    s = _session(tmp_path, dccm='OUT')
    n0 = len(s.dev.writes)
    r = steps.blade11_watch(s, 3)
    assert len(r.values['rows']) == 4 and 'D78 holds' in r.text
    assert len(s.dev.writes) == n0
    s.dev.world.att.plc_blade11(s.dev.clock.time() + 100)
    r = steps.blade11_watch(s, 2)
    assert 'does not hold' in r.text


# ---------------------------------------------------------------- XRT arm RBV PV names

def test_xrt_arm_rbv_reads_motr_rbv():
    ca = FakeCA({'STEP:XRT1:442:MOTR.RBV': 16.5, 'STEP:XRT1:442.RBV': None})
    dev = Devices.from_profile(P, live=True, ca=ca, check_dccm_class=False, namespace={'dccm': FakeDCCM()})
    assert dev.xrt_motor_rbv('STEP:XRT1:442') == 16.5
    assert dev.xrt_motor_rbv('STEP:XRT1:443') is None


# ---------------------------------------------------------------- MINOR 5, 9

def test_minor5_failed_ao805_read_is_not_an_ack():
    from types import SimpleNamespace as NS
    from mfx.seeded_xas.requests import _KWatch
    from mfx.seeded_xas.sim import SimClock
    vals = iter([None, None, 0, 1])
    k = NS(clock=SimClock(), done=lambda: next(vals), done_value=1, alert_s=60.0, _alert=lambda *a: None)
    w = _KWatch(k, 7120.0, k.clock.time())
    w.poll()
    w.poll()
    assert w.t_ack is None and w.t_done is None
    w.poll()
    assert w.t_ack is not None
    w.poll()
    assert w.t_done is not None


def test_minor9_dccm_state_set_pv_refused():
    from mfx.seeded_xas.requests import InterlockError
    dev = Devices.from_profile(P, live=True, ca=FakeCA(), check_dccm_class=False, namespace={'dccm': FakeDCCM()})
    with pytest.raises(InterlockError):
        dev.put(P.dccm_state_cmd + ':SET', 2)
