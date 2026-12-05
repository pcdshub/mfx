"""ePix100 noise filter (nodes/epix_filter.py) and detector view (nodes/det_view.py) for mfx_seeded_all.fc."""
import json
import os

import numpy as np
import pytest

from conftest import PKG
import epix_filter
import det_view


def test_threshold_zeroes_below_2kev_and_keeps_photons():
    img = np.array([[0.3, -0.5, 1.99], [2.0, 6.9, 7.1]], dtype=np.float32)
    out = epix_filter.threshold(img, 2.0, 1.0)
    assert out.tolist() == [[0, 0, 0], [2.0, pytest.approx(6.9), pytest.approx(7.1)]]
    assert img[0, 0] == pytest.approx(0.3)                    # input untouched


def test_threshold_scales_with_adu_per_kev():
    img = np.array([[30.0, 40.0]])
    assert epix_filter.threshold(img, 2.0, 16.9).tolist() == [[0, 40.0]]


def test_thr_mode_then_roi_sum_drops_noise():
    import rowland_roi
    rng = np.random.default_rng(1)
    img = rng.normal(0, 0.25, (704, 768)).astype(np.float32)   # run-231 noise width in calib (keV) units
    img[100, 100] = 7.0
    p = dict(epix_filter.PARAMS, mode='thr')
    f = epix_filter.apply(img, p)
    assert rowland_roi.box_sum(f, (0, 704, 0, 768)) == pytest.approx(7.0)


@pytest.mark.parametrize('sk', [False, True])
def test_var_mode_masks_noisy_pixels_once(sk):
    if sk and epix_filter.VarianceThreshold is None:
        pytest.skip('no sklearn')
    rng = np.random.default_rng(2)
    acc = epix_filter.VarAccumulator(n=20, k=5.0, use_sklearn=sk)
    p = dict(epix_filter.PARAMS, mode='var')
    for i in range(20):
        img = rng.normal(0, 0.25, (32, 40)).astype(np.float32)
        img[5, 7] = rng.normal(0, 5.0)                          # noisy pixel
        out = epix_filter.apply(img, p, acc)
    m = acc.mask
    assert m is not None and m[5, 7] and m.sum() == 1
    img = np.full((32, 40), 3.0, np.float32)
    out = epix_filter.apply(img, p, acc)
    assert out[5, 7] == 0 and out[0, 0] == 3.0
    assert acc.add(img) is m                                    # computed once


def test_var_mode_passes_frames_before_mask_ready():
    acc = epix_filter.VarAccumulator(n=5, use_sklearn=False)
    img = np.ones((4, 4), np.float32)
    out = epix_filter.apply(img, dict(epix_filter.PARAMS, mode='var'), acc)
    assert acc.mask is None and np.array_equal(out, img)


def test_det_view_bins_2d_and_tiles_jungfrau_modules():
    v = det_view.view(np.ones((704, 768)), dict(det_view.PARAMS, bin=2))
    assert v.shape == (352, 384)
    jf = np.zeros((32, 512, 1024), np.float32)
    jf[5] = 1.0
    v = det_view.view(jf, dict(det_view.PARAMS, bin=8, tile_cols=4))
    assert v.shape == (8 * 64, 4 * 128)
    assert v[64:128, 128:256].min() == 1.0 and v.sum() == 64 * 128     # module 5 -> row 1, col 1


def test_det_view_decimates_and_keeps_max_of_all_events(monkeypatch):
    ep = det_view.EventProcessor()
    t = [100.0]
    monkeypatch.setattr(det_view.time, 'monotonic', lambda: t[0])
    img, mx = ep.on_event(np.zeros((4, 4)))
    assert img is not None and mx == 0.0
    a = np.zeros((4, 4)); a[1, 1] = 9.0
    assert ep.on_event(a) == (None, None)                       # within period: nothing shipped
    t[0] += 2.0
    img, mx = ep.on_event(np.zeros((4, 4)))
    assert mx == 9.0                                           # saturating event between shipments not lost


def test_all_graph_wiring():
    d = json.load(open(os.path.join(PKG, 'graphs', 'mfx_seeded_all.fc')))
    names = {n['name'] for n in d['nodes']}
    up = {(c[2], c[3]): c[0] for c in d['connects']}
    assert up[('rowland_roi', 'calib')] == 'rowland_filt'
    assert up[('seer_proj', 'img')] == 'seer_filt'
    assert up[('rowland_view', 'calib')] == 'epix100_0:raw:calib'   # images are unfiltered
    assert {'jf_view', 'P1 XANES', 'C11 window', 'constants', 'throughput'} <= names
    assert {'subscan_center', 'subscan_seq'} <= {n['state']['ctrl']['alias'] for n in d['nodes']
                                                   if n['class'] == 'PvExport'}
