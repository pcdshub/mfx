"""nodes/dccm_e.py: TH1 -> E (Si(111)), keV/eV handling, settle partner, generator wiring."""
import json
import math

import pytest

import dccm_e

EID = lambda s: (int(s) << 32) | int(round((s - int(s)) * 1e9))


def test_th1_to_ev_si111():
    # E = 12398.4198 / (2 * 3.13560 * sin th). 7112 eV is th = 16.1401 deg; 16.0997 deg is 7129.36 eV.
    assert dccm_e.th1_to_ev(16.14007829) == pytest.approx(7112.0, abs=1e-3)
    assert dccm_e.th1_to_ev(16.0997) == pytest.approx(7129.363, abs=1e-3)
    assert dccm_e.th1_to_ev(16.182160) == pytest.approx(7093.998, abs=1e-3)     # mfx102095027 r197 TH1.RBV
    th = math.degrees(math.asin(12398.4198 / (2 * 3.1356 * 7150.0)))
    assert dccm_e.th1_to_ev(th) == pytest.approx(7150.0, abs=1e-6)
    for bad in (None, float('nan'), 0.0, -3.0, 'x'):
        assert math.isnan(dccm_e.th1_to_ev(bad))


def test_kev_ev_handling():
    assert dccm_e.to_ev(7.112) == pytest.approx(7112.0)        # CmdkeV / EstEnergy_RBV
    assert dccm_e.to_ev(7112.0) == pytest.approx(7112.0)       # already eV
    assert math.isnan(dccm_e.to_ev(None))
    p = dict(dccm_e.PARAMS, mode='sp')
    tr = dccm_e.SampleTracker(p)
    assert dccm_e.energy((EID(1.0), 7.11234, 7112.3), tr, p) == (pytest.approx(7112.34), pytest.approx(7112.3))
    sp, rbv = dccm_e.energy((EID(1.0), 7.112, None), tr, p)
    assert sp == pytest.approx(7112.0) and math.isnan(rbv)     # no readback alias -> no settle cut
    assert dccm_e.energy((EID(1.0), None, 7.112), tr, p) == (None, None)


def test_th1_binning_and_settle_between_samples():
    p = dict(dccm_e.PARAMS, mode='th1', f_arch_hz=1.0)
    tr = dccm_e.SampleTracker(p)
    th = lambda e: math.degrees(math.asin(12398.4198 / (2 * 3.1356 * e)))
    tol = 0.05
    sp, rbv = dccm_e.energy((EID(10.0), th(7112.01)), tr, p)
    assert sp == pytest.approx(7112.0) and abs(rbv - sp) < tol            # first sample: no history
    sp, rbv = dccm_e.energy((EID(11.0), th(7112.51)), tr, p)              # moved 0.5 eV since last sample
    assert sp == pytest.approx(7112.5) and abs(rbv - sp) >= tol
    sp, rbv = dccm_e.energy((EID(11.5), th(7112.51)), tr, p)              # same sample, held
    assert abs(rbv - sp) >= tol
    sp, rbv = dccm_e.energy((EID(12.6), th(7112.51)), tr, p)              # next sample equal -> settled
    assert abs(rbv - sp) < tol
    sp, rbv = dccm_e.energy((EID(13.6), th(7112.512)), tr, p)             # readback jitter only
    assert sp == pytest.approx(7112.5) and abs(rbv - sp) < tol
    assert dccm_e.energy((EID(14.0), None), tr, p) == (None, None)


def test_generator_th1_default_and_sp_mode(tmp_path):
    import make_graphs
    make_graphs.main(['--out', str(tmp_path / 'th1')])
    make_graphs.main(['--out', str(tmp_path / 'sp'), '--dccm-energy', 'sp'])
    for g in ('subscan', 'prod', 'cal', 'core'):
        d = json.load(open(str(tmp_path / 'th1' / ('mfx_seeded_%s.fc' % g))))
        names = {n['name'] for n in d['nodes']}
        assert 'DCCM_th1' in names and 'dccm_e' in names
        assert not names & {'dccm_E', 'dccm_E_setpoint', 'dccm_sp', 'dccm_rbv'}
        d = json.load(open(str(tmp_path / 'sp' / ('mfx_seeded_%s.fc' % g))))
        names = {n['name'] for n in d['nodes']}
        assert {'dccm_sp', 'dccm_rbv', 'dccm_e'} <= names and 'DCCM_th1' not in names
    d = json.load(open(str(tmp_path / 'th1' / 'mfx_seeded_prod.fc')))
    txt = [n for n in d['nodes'] if n['name'] == 'xanes'][0]['state']['widget']['text']
    assert 'E_dccm from TH1 (uncal.)' in txt
