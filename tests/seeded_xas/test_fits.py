"""Live fits (02 5.5-5.8, D15, D17, D18; 02 T2.17, T2.20, T2.21, T2.24-T2.26 parts / 05 T2.5, T2.21)."""
import math

import numpy as np
import pytest

from mfx.seeded_xas import fits
from mfx.seeded_xas.scan import segments_grid


def foil_mu(e, edge, gamma=1.0, jump=1.5, pre=0.3):
    return pre + jump * (0.5 + np.arctan((np.asarray(e) - edge) / gamma) / np.pi)


S4_SEGMENTS = ((7090, 7105, 1.0), (7105.25, 7118, 0.25), (7119, 7140, 1.0))


def test_reference_edge_constant():
    assert fits.REFERENCE_EDGE_EV == 7111.2


def test_edge_inflection_exact_and_offset():
    e = np.array(segments_grid(S4_SEGMENTS))
    edge_dccm = 7111.2 - 1.3                      # true DCCM offset +1.3 eV
    T = np.exp(-foil_mu(e, edge_dccm))
    out = fits.edge_inflection(e, signal=T * 1000.0, i0=np.full_like(e, 1000.0))
    assert out['ok'], out
    assert out['inflection_eV'] == pytest.approx(edge_dccm, abs=0.02)
    assert out['offset_eV'] == pytest.approx(1.3, abs=0.02)
    assert out['edge_jump'] == pytest.approx(1.5, rel=0.15)


def test_edge_inflection_noisy_within_005():
    rng = np.random.default_rng(3)
    e = np.array(segments_grid(S4_SEGMENTS))
    errs = []
    for _ in range(30):
        edge = 7109.9 + rng.uniform(-0.3, 0.3)
        mu = foil_mu(e, edge) + 0.01 * rng.standard_normal(len(e))
        out = fits.edge_inflection(e, mu=mu)
        errs.append(out['inflection_eV'] - edge)
        assert out['sigma_eV'] < 0.1
    assert np.sqrt(np.mean(np.square(errs))) < 0.05


def test_edge_inflection_wide_window_25eV_offset():
    e = np.array(segments_grid(((7070, 7160, 1.0),)))
    edge = 7111.2 - 25.0
    out = fits.edge_inflection(e, mu=foil_mu(e, edge))
    assert out['ok'] and out['offset_eV'] == pytest.approx(25.0, abs=0.3)


def test_edge_inflection_no_edge_and_few_points():
    e = np.arange(7100, 7120, 1.0)
    out = fits.edge_inflection(e, mu=np.zeros_like(e) - 0.01 * e)
    assert not out['ok']
    assert not fits.edge_inflection(e[:4], mu=e[:4])['ok']


def test_sase_center_and_k_offset():
    e = np.arange(7082.0, 7164.0, 2.0)
    c = 7121.5
    t = 0.05 + np.exp(-4 * math.log(2) * ((e - c) / 25.0) ** 2)
    out = fits.sase_center(e, t)
    assert out['ok'] and out['center'] == pytest.approx(c, abs=0.2)
    assert 20 < out['fwhm'] < 30
    assert fits.k_offset_dccm(7121.5, 7115.5, 7123.5) == pytest.approx(6.0 - 8.0)
    assert fits.k_offset_dccm(7121.5, 7115.5, 7115.5) == pytest.approx(6.0)


def test_linear_map():
    px = np.linspace(100, 1900, 16)
    e = 7091.78 + 0.03 * px + 0.001 * np.sin(px)
    out = fits.linear_map(px, e)
    assert out['ok'] and out['c1'] == pytest.approx(0.03, rel=0.01)
    assert out['c0'] == pytest.approx(7091.78, abs=0.1)
    assert out['resid_rms_px'] < 2.0


def test_fit_waist():
    z = np.arange(128.8, 209.0, 4.0)
    zw = 168.8 + 6.0
    w = 3.0 * np.sqrt(1 + ((z - zw) / 10.0) ** 2)
    out = fits.fit_waist(z, w)
    assert out['ok'] and out['best_z'] == pytest.approx(zw, abs=1.0)
    edge = fits.fit_waist(z[:5], w[:5])
    assert not edge['ok'] and edge['edge'] == 1


def test_smooth_map_jumps_and_band():
    e = np.array([7085, 7095, 7105, 7115, 7125, 7135, 7145, 7155, 7160], float)
    o = 3.0 + 0.01 * (e - 7120) + 1e-4 * (e - 7120) ** 2
    m = fits.smooth_map(e, o)
    assert m['deg'] in (2, 3)
    assert fits.eval_map(m, 7120.0) == pytest.approx(3.0, abs=0.01)
    o2 = o.copy()
    o2[5:] += 0.35
    j = fits.neighbour_jumps(e, o2)
    assert len(j) == 1 and j[0]['e_lo'] == 7125 and j[0]['jump_eV'] == pytest.approx(0.47, abs=0.01)
    t = np.array([0.5, 0.75, 0.9, 1.0, 0.95, 0.8, 0.72, 0.6, 0.5])
    b = fits.usable_band(e, t)
    assert b['lo_eV'] == 7095 and b['hi_eV'] == 7145


def _pair(d_rms=None, d_max=None, n=51):
    e = np.linspace(7085, 7160, n)
    a = 3.0 + 0.0 * e
    d = np.zeros(n)
    if d_rms is not None:
        d = np.where(np.arange(n) % 2 == 0, 1.0, -1.0) * d_rms
        d[-1] = d_rms * (1 if n % 2 else -1)
        d *= d_rms / np.sqrt(np.mean(d ** 2))
    if d_max is not None:
        d[10] = d_max
    return e, a, a + d


@pytest.mark.parametrize('rms,ok', [(0.149, True), (0.151, False)])
def test_repeatability_rms_threshold(rms, ok):
    e, a, b = _pair(d_rms=rms)
    out = fits.repeatability(e, a, b)
    assert out['rms_eV'] == pytest.approx(rms, abs=1e-6)
    assert out['passed'] is ok


def test_repeatability_max_threshold():
    e, a, b = _pair()
    b[10] += 0.301
    out = fits.repeatability(e, a, b)
    assert not out['passed'] and 'max' in out['reasons'][0]
    b[10] = a[10] + 0.299
    assert fits.repeatability(e, a, b)['passed']


@pytest.mark.parametrize('drift,ok', [(0.199, True), (0.201, False)])
def test_repeatability_drift_threshold(drift, ok):
    e = np.linspace(7085, 7160, 51)
    ta = 1000.0 + np.arange(51) * 13.0
    tb = ta + 1800.0                                  # half an hour later
    a = np.full(51, 3.0)
    b = a + drift * 0.5
    out = fits.repeatability(e, a, b, ta, tb)
    assert out['drift_eV_per_h'] == pytest.approx(drift, abs=1e-6)
    assert out['passed'] is ok and out['rms_eV'] < 0.15


def test_repeatability_with_d3_lever_arm():
    e = np.linspace(7085, 7160, 51)
    ta = 1000.0 + np.arange(51) * 13.0
    tb = ta + 700.0
    a = np.full(51, 3.0)
    b = a + 0.0
    d3 = {7085.0: (ta[0] - 1800.0, 3.15)}             # D3 point 0.5 h earlier, 0.15 eV higher
    out = fits.repeatability(e, a, b, ta, tb, d3=d3)
    assert out['drift_eV_per_h'] == pytest.approx(0.0, abs=1e-9)   # median over energies


def test_freeze_map_id_stable():
    e, a, b = _pair(d_rms=0.05)
    m1 = fits.freeze_map(e, a, b)
    m2 = fits.freeze_map(list(e), list(a), list(b))
    assert len(m1['table']) == 51 and m1['map_id'] == m2['map_id'] and len(m1['map_id']) == 12
    assert fits.map_lookup(m1['table'], 7085.0) == pytest.approx(m1['table'][0]['offset_eV'])
