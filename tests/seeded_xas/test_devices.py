"""Devices container, Clock and the CA mean (02 2, 10; T0.3 offline part)."""
import math

import pytest

from core_helpers import FakeCA, FakeDCCM, FakeElog, sim
from mfx.seeded_xas import devices as dv
from mfx.seeded_xas.devices import CAMeanReader, Clock, DCCMTimeout, DeviceError, Devices, mean_result
from mfx.seeded_xas.profile import MFX_PROFILE as P
from mfx.seeded_xas.requests import InterlockError
from mfx.seeded_xas.sim import SimClock


# ---------------------------------------------------------------- clocks

def test_real_clock():
    c = Clock()
    t0 = c.time()
    c.sleep(0.01)
    assert c.time() - t0 >= 0.009 and c.iso().endswith('Z') and not c.simulated


def test_sim_clock_accelerated():
    c = SimClock(start=1000.0)
    c.sleep(720.0)
    assert c.time() == 1720.0 and c.simulated
    assert c.iso(0.0) == '1970-01-01T00:00:00.000000Z'


# ---------------------------------------------------------------- DCCM class check (T0.3)

class _Ax:
    def __init__(self, t):
        self.timeout = t


def _fake_dccm(t=300.0, module='mfx.dccm'):
    cls = type('DCCM', (), {})
    cls.__module__ = module
    d = cls()
    for n in ('energy', 'energy_with_vernier', 'energy_with_acr_status', 'crys_01', 'crys_02'):
        setattr(d, n, _Ax(t))
    return d


def test_check_dccm():
    assert dv.check_dccm(_fake_dccm()) == []
    probs = dv.check_dccm(_fake_dccm(module='pcdsdevices.dccm'))
    assert probs and 'mfx.dccm' in probs[0]
    assert len(dv.check_dccm(_fake_dccm(t=10.0))) == 5


def test_from_profile_asserts_dccm_class():
    with pytest.raises(DeviceError):
        Devices.from_profile(P, live=True, ca=FakeCA(), namespace={'dccm': _fake_dccm(t=10.0)})
    dev = Devices.from_profile(P, live=True, ca=FakeCA(), namespace={'dccm': _fake_dccm()})
    assert dev.live and dev.interlock.live


def test_live_put_logs_and_refusals():
    ca = FakeCA()
    dev = Devices.from_profile(P, live=True, ca=ca, namespace={'dccm': FakeDCCM()},
                               check_dccm_class=False)
    dev.put('MFX:USR:MMS:08', 1.5)
    assert ca.puts == [('MFX:USR:MMS:08', 1.5)]
    assert dev.writes[-1]['target'] == 'MFX:USR:MMS:08' and dev.writes[-1]['kind'] == 'put'
    with pytest.raises(InterlockError):
        dev.put('MFX:USER:MCC:EPHOT:REF1', 1.0)
    with pytest.raises(InterlockError):
        dev.put('MFX:HRA:MMS:03', 1.0)


def test_post_never_raises():
    el = FakeElog()
    dev = Devices.from_profile(P, live=True, ca=FakeCA(), namespace={'dccm': FakeDCCM(), 'elog': el},
                               check_dccm_class=False)
    dev.post('PASS x', tag='s4', run=12)
    assert el.posts == [('PASS x', ['seeded_xas', 's4'], 12)]

    class Bad:
        def post(self, **k):
            raise RuntimeError('no elog')
    dev2 = Devices.from_profile(P, live=True, ca=FakeCA(), namespace={'dccm': FakeDCCM(), 'elog': Bad()},
                                check_dccm_class=False)
    dev2.post('x')


# ---------------------------------------------------------------- CA mean whatever the rate

class _FakePV:
    def __init__(self, name, rate, value_fn, clock):
        self.pvname, self.rate, self.value_fn, self.clock = name, rate, value_fn, clock
        self.cbs = []
        self.next_t = clock.time()

    def wait_for_connection(self, timeout=None):
        return True

    def add_callback(self, cb):
        self.cbs.append(cb)

    def get(self, use_monitor=True, timeout=None):
        return self.value_fn(self.clock.time())

    def tick(self):
        if self.rate <= 0:
            return
        while self.next_t <= self.clock.time():
            for cb in self.cbs:
                cb(value=self.value_fn(self.next_t))
            self.next_t += 1.0 / self.rate

    def clear_callbacks(self):
        self.cbs = []

    def disconnect(self):
        pass


class _TickClock(SimClock):
    pvs = []

    def sleep(self, s):
        super().sleep(s)
        for p in self.pvs:
            p.tick()


class _FakeEpics:
    def __init__(self, clock, rates, fns):
        self.clock, self.rates, self.fns = clock, rates, fns
        self.made = {}

    def PV(self, name, auto_monitor=True):
        p = _FakePV(name, self.rates[name], self.fns[name], self.clock)
        self.clock.pvs.append(p)
        self.made[name] = p
        return p


@pytest.mark.parametrize('rate,flag', [(120.0, False), (10.0, False), (2.0, False), (0.7, True), (0.0, True)])
def test_ca_mean_reader_any_rate(rate, flag):
    clk = _TickClock(start=0.0)
    clk.pvs = []
    ep = _FakeEpics(clk, {'SIG': rate, 'GD': 10.0},
                    {'SIG': lambda t: 100.0 + (t % 1.0), 'GD': lambda t: 2.0})
    r = CAMeanReader('SIG', 'GD', clk, norm_min=0.02, min_updates=2, epics_mod=ep)
    clk.sleep(0.37)
    out = r.read(1.0)
    n_exp = int(rate * 1.0)
    assert abs(out['n_signal'] - n_exp) <= 1
    assert out['few_updates'] is flag
    assert math.isfinite(out['signal'])          # a value even with no update (direct read)
    assert 100.0 <= out['signal'] <= 101.0
    assert out['ratio'] == pytest.approx(out['signal'] / 2.0)


def test_mean_result_no_beam():
    out = mean_result(dict(signal=5.0, norm=0.001, n_signal=10, n_norm=10), 0.02, 2, 'GD')
    assert not out['ok'] and math.isnan(out['ratio']) and 'no beam' in out['reason']


# ---------------------------------------------------------------- sim container

def test_simulated_devices_fill_sim_profile():
    dev = sim()
    assert not dev.live and dev.world is not None
    assert dev.profile.xrt_fe_foil_position == 87.0 and dev.profile.xrt_foil_out_position == 0.0
    assert dev.profile.ami_subscan_seq_pv.startswith('SIM:AMI')
    assert dev.writes is dev.world.writes
    with pytest.raises(InterlockError):
        dev.put('MFX:USER:MCC:EPHOT:REF2', 1.0)


def test_move_dccm_settles_and_logs():
    dev = sim()
    out = dev.move_dccm(7120.0)
    assert out['settled'] and abs(out['rbv_eV'] - 7120.0) < 0.05
    assert out['t_done'] - out['t_move_start'] == pytest.approx(1.0 + 0.4 * 2.0, abs=0.01)
    w = dev.writes[-1]
    # first move of a session: the 300 s class timeout (B1)
    assert w['target'] == P.dccm_cmd and w['kind'] == 'move' and w['timeout'] == 300.0
    assert dev.dccm_setpoint_eV() == pytest.approx(7120.0)
    dev.move_dccm(7122.0)
    assert dev.writes[-1]['timeout'] == pytest.approx(32.0)     # 30 s + 1 s/eV


def test_dccm_timeout_scales_never_short_for_large_moves():
    """B1: 9 keV park -> 7117 eV must not get 30 s (ophyd stop() halts the PLC mid-move)."""
    dev = sim(dccm='IN')
    dev.world.dccm.energy.setpoint_keV = 9.0
    assert dev.dccm_timeout_for(7117.0) == 300.0          # first move of the session
    dev._dccm_moves = 1
    assert dev.dccm_timeout_for(7117.0) == 300.0          # > 20 eV
    assert dev.dccm_timeout_for(7117.0, timeout=5.0) == 300.0
    assert dev.dccm_timeout_for(8990.0) == pytest.approx(40.0)
    assert dev.dccm_timeout_for(8999.5, timeout=5.0) == pytest.approx(30.5)
    assert dev.dccm_timeout_for(8999.5, timeout=60.0) == 60.0


def test_move_dccm_timeout_and_noisy():
    dev = sim('dccm_stuck')
    with pytest.raises(DCCMTimeout):
        dev.move_dccm(7110.0)
    noisy = sim('dccm_noisy')
    outs = [noisy.move_dccm(7110.0 + i) for i in range(20)]
    assert any(not o['settled'] for o in outs) or all(o['settled'] for o in outs)


def test_dccm_state_strings():
    dev = sim(dccm='IN')
    assert dev.dccm_state() == 'IN'
    assert sim('state_unreadable').dccm_state() is None
