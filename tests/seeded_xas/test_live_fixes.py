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
