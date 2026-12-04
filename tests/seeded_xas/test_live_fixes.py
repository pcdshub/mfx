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
