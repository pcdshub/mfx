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
