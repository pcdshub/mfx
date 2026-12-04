"""PA-JF helpers and the producer's SEER index (no psana needed)."""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

from seeded_xas_analysis import jf as JF

SMD = Path(__file__).resolve().parents[1] / 'smalldata'


def load(name):
    spec = importlib.util.spec_from_file_location(name, SMD / f'{name}.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_photonize():
    app = JF.adu_per_photon(6404.0, 1.0)
    x = np.array([0.1, 0.3 * app, 0.6 * app, 1.0 * app, 2.4 * app, 2.6 * app])
    assert JF.photonize(x, app, 0.5) == 1 + 1 + 2 + 3


def test_find_line_roi():
    rng = np.random.default_rng(0)
    img = rng.normal(0, 1, (8, 512, 1024))
    img[3, :, 400:404] += 50          # line along rows at col ~401 on module 3
    img[5, 200:203, :] += 30          # line along cols on module 5
    img[1, 10, 10] = 1e6              # a hot pixel on a module without line
    r = JF.find_line_roi(img, n_modules=2)
    assert set(r['module_subset']) == {3, 5}
    assert r['rois'][3]['dispersive_axis'] == 'rows' and 399 <= r['rois'][3]['centre_px'] <= 404
    assert r['rois'][5]['dispersive_axis'] == 'cols' and 199 <= r['rois'][5]['centre_px'] <= 203
    json.dumps(r)


def test_pedestal_check():
    assert JF.pedestal_check({}, {'jungfrau': 3}, 10)['ok']
    assert not JF.pedestal_check({}, {}, 10)['ok']
    assert not JF.pedestal_check({}, {'jungfrau': 12}, 10)['ok']


def test_seer_index_rotation():
    smd = load('seeded_smd')
    roi = dict(centre_rc=(352.0, 384.0), n_disp=620, n_across=100, rot_deg=-1.6, disp_axis='cols',
               bkg_offset_px=110)
    idx = smd.seer_index(roi, (704, 768))
    assert idx['bin'].min() == 0 and idx['bin'].max() == 619
    assert idx['pix'].size == pytest.approx(620 * 100, rel=0.02)
    assert idx['bkg'].size == pytest.approx(idx['pix'].size, rel=0.05)
    # a line tilted by -1.6 deg lands in one bin
    img = np.zeros((704, 768), np.float32)
    a = np.deg2rad(-1.6)
    for v in np.arange(-45, 45, 0.25):
        r = 352 + v * np.cos(a)
        c = 384 + 100 - v * np.sin(a)        # u = +100 px from the centre
        img[int(round(r)), int(round(c))] = 1
    proj = np.bincount(idx['bin'], weights=img.ravel()[idx['pix']], minlength=620)
    assert proj.argmax() in (409, 410, 411) and proj[408:413].sum() >= 0.95 * proj.sum()


def test_config_tables():
    cfg = load('prod_config_mfx102094727')
    assert cfg.seer_roi(5)['rot_deg'] == -1.6
    assert cfg.jf_rois(5) is None          # no ROI v0 yet: producer saves the run sum
    assert 162 in cfg.EVENT_CODES
    assert set(cfg.BLD) == {'HxxDg1BmMon', 'MfxDg1BmMon', 'MfxDg2BmMon'}
    for a in ('dccm_rbv', 'dccm_sp', 'vern_set', 'k_set', 'seed_set', 'k_done', 'xrt_th', 'xrt_tth',
              'xrt_dist', 'xrt_camy', 'tfs_z', 'tfs_lens', 'att_mfx', 'att_at2l0'):
        assert cfg.EPICS[a][0] == a
