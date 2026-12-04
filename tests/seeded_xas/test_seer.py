"""Tier 2 tests of mfx.seeded_xas.seer (02 8b; 02 T2.30; 05 T2.14)."""
import json
import math

import numpy as np
import pytest

from mfx.seeded_xas import seer

SID = '20261204N'


class FakeDevices:
    """Minimal duck-typed devices (seer.py protocol)."""

    def __init__(self, z=10.0, y=-2.0, pp='CLOSED', dccm='IN', crystal=()):
        self.pos = {'MFX:USR:MMS:08': z, 'MFX:USR:MMS:09': y}
        for pv in crystal:
            self.pos[pv] = 1.0
        self.puts = []
        self.posts = []
        self._pp = pp
        self._dccm = dccm

        class P:
            seer_parker = dict(seer.SEER_PARKER)
            seer_crystal_motors = tuple(crystal)
            seer_detector = {'name': 'epix100', 'roi_px': (100, 620), 'rotation_deg': -1.6}
            seer_kapton_flag_pv = None
        self.profile = P()

    def get(self, pv, default=None):
        base = pv.rsplit('.', 1)[0]
        return self.pos.get(base, default)

    def put(self, pv, value, wait=True, timeout=2.0):
        base = pv.rsplit('.', 1)[0]
        if base.startswith('MFX:HRA:MMS'):
            raise AssertionError('crystal motor written')
        self.puts.append((pv, float(value), wait, timeout))
        self.pos[base] = float(value)

    def pp_state(self):
        return self._pp

    def dccm_state(self):
        return self._dccm

    def post(self, msg, tag=None, run=None):
        self.posts.append((msg, tag, run))


def test_geometry_ge620():
    assert seer.GE620_D_A == pytest.approx(0.8946, abs=1e-4)
    assert seer.bragg_deg(7122.0) == pytest.approx(76.6, abs=0.1)
    assert seer.von_hamos_position_mm(7085.0) == pytest.approx(106.5, abs=0.5)
    assert seer.von_hamos_position_mm(7122.0) == pytest.approx(118.6, abs=0.5)
    assert seer.von_hamos_position_mm(7160.0) == pytest.approx(130.0, abs=0.5)
    assert seer.tag_for(SID) == 'ge620_20261204N'


def test_save_writes_both_folders_no_pv(tmp_path):
    d = FakeDevices()
    rec = seer.save(d, seer.tag_for(SID), SID, shift_dir=tmp_path / 'shift', home=tmp_path / 'home', t=1.8e9)
    assert d.puts == []
    for p in (tmp_path / 'shift' / 'seer' / 'ge620_20261204N.json', tmp_path / 'home' / 'ge620_20261204N.json'):
        j = json.loads(p.read_text())
        assert j['rbv'] == {'z': 10.0, 'y': -2.0} and j['shift_id'] == SID and j['time'] and j['t_utc']
        assert j['pvs'] == {'z': 'MFX:USR:MMS:08', 'y': 'MFX:USR:MMS:09'}
    assert d.posts and d.posts[0][1] == 'seer'


@pytest.mark.parametrize('tag', ['ge' + '660', 'GE' + '660_1204', 'ge(' + '660)'])
def test_only_ge620_tags(tmp_path, tag):
    with pytest.raises(seer.SeerError):
        seer.save(FakeDevices(), tag, SID, home=tmp_path)


def test_restore_steps_after_yes(tmp_path):
    d = FakeDevices(z=10.0, y=-2.0)
    seer.save(d, 'ge620_x', SID, shift_dir=tmp_path, home=tmp_path / 'h')
    d.pos['MFX:USR:MMS:08'] = 11.2          # moved by 1.2 mm since
    d.pos['MFX:USR:MMS:09'] = -2.0
    out = seer.restore(d, 'ge620_x', SID, shift_dir=tmp_path, home=tmp_path / 'h', ask=lambda q: 'yes',
                       printer=lambda *a: None)
    assert out['moved']
    sps = [p for p in d.puts if p[0] == 'MFX:USR:MMS:08.VAL']
    assert len(sps) == 3 and sps[-1][1] == pytest.approx(10.0)
    steps = np.diff([11.2] + [p[1] for p in sps])
    assert np.all(np.abs(steps) <= 0.5 + 1e-9)
    assert all(p[2] is True for p in d.puts)
    assert not [p for p in d.puts if p[0].startswith('MFX:USR:MMS:09')]      # already there
    assert out['saved']['tag'].startswith('ge620_x_restored_')


def test_restore_refusals(tmp_path):
    d = FakeDevices()
    seer.save(d, 'ge620_x', SID, home=tmp_path)
    kw = dict(home=tmp_path, printer=lambda *a: None)
    assert not seer.restore(d, 'ge620_x', SID, scan_running=True, ask=lambda q: 'yes', **kw)['moved']
    d._pp = 'OPEN'
    r = seer.restore(d, 'ge620_x', SID, ask=lambda q: 'yes', **kw)
    assert not r['moved'] and 'pulse picker' in r['reason']
    d._pp = 'CLOSED'
    assert not seer.restore(d, 'ge620_x', SID, ask=lambda q: 'y', **kw)['moved']
    assert d.puts == []
    with pytest.raises(seer.SeerError):
        seer.restore(d, 'ge620_missing', SID, ask=lambda q: 'yes', **kw)


def test_restore_never_moves_crystal_motors(tmp_path):
    d = FakeDevices(crystal=('MFX:HRA:MMS:02',))
    seer.save(d, 'ge620_x', SID, home=tmp_path)
    d.pos['MFX:HRA:MMS:02'] = 5.0
    d.pos['MFX:USR:MMS:09'] = -1.9
    out = seer.restore(d, 'ge620_x', SID, home=tmp_path, ask=lambda q: 'yes', printer=lambda *a: None)
    assert out['moved'] and all(not p[0].startswith('MFX:HRA') for p in d.puts)


def test_restore_reads_1026_format(tmp_path):
    (tmp_path / 'ge620.json').write_text(json.dumps(
        {'tag': 'ge620', 'time': '2026-10-26 23:10:00', 'pvs': dict(seer.SEER_PARKER),
         'rbv': {'z': 9.8, 'y': -2.0}}))
    d = FakeDevices(z=10.0)
    msgs = []
    out = seer.restore(d, 'ge620', SID, home=tmp_path, ask=lambda q: 'yes', printer=msgs.append)
    assert out['moved'] and d.pos['MFX:USR:MMS:08'] == pytest.approx(9.8)
    assert any('starting guess only' in m for m in msgs)


def test_centroid_and_projection():
    x = np.arange(620)
    prof = 5.0 + 100.0 * np.exp(-0.5 * ((x - 301.3) / 3.0) ** 2)
    c = seer.centroid(prof)
    assert c['ok'] and c['px'] == pytest.approx(301.3, abs=0.3)
    img = np.tile(prof, (100, 1))
    c2 = seer.centroid(seer.projection(img, rotation_deg=0.0))
    assert c2['px'] == pytest.approx(301.3, abs=0.3)
    assert not seer.centroid(np.zeros(10))['ok']


def test_check_with_sim_reader():
    d = FakeDevices(dccm='IN')
    calls = []

    def run_dwell(**kw):
        calls.append(kw)
        return {'run': 77}
    x = np.arange(620)
    reader = lambda: np.tile(100.0 * np.exp(-0.5 * ((x - 250.0) / 3.0) ** 2), (100, 1))   # noqa: E731
    out = seer.check(d, SID, run_dwell=run_dwell, reader=reader, scan_id='%s_seer_check_001' % SID,
                     printer=lambda *a: None)
    assert out['run'] == 77 and out['line']['in_roi']
    assert out['line']['px'] == pytest.approx(250.0, abs=1.5)
    assert calls[0]['sample'] == 'kapton' and calls[0]['kind'] == 'seer_check'
    assert calls[0]['run_name'] == 'kapton_seer_ge620_elastic_%s_seer_check_001' % SID
    assert calls[0]['energy'] == 7122.0 and calls[0]['run_length'] == 60.0
    assert d.puts == []
    # line off the ROI
    out = seer.check(d, SID, reader=lambda: np.exp(-0.5 * ((x - 2.0) / 2.0) ** 2), printer=lambda *a: None)
    assert not out['line']['in_roi'] and 'OFF the ROI' in out['text']


def test_check_refuses_dccm_out():
    out = seer.check(FakeDevices(dccm='OUT'), SID, run_dwell=lambda **k: 1 / 0)
    assert out['passed'] is False and 'DCCM OUT' in out['text']


def test_coverage():
    # ~0.16 eV/px over 620 px from 7070 eV: 7070-7169 eV -> margin 5 eV: covers 7085-7160
    ok = seer.coverage(coef=(7070.0, 0.16, 0.0))
    assert ok['ok'] and 'fits' in ok['text']
    bad = seer.coverage(coef=(7080.0, 0.13, 0.0))            # 7080-7160.5: no margin
    assert not bad['ok'] and 'DOES NOT FIT' in bad['text']
    quad = seer.coverage(coef=(7072.0, 0.13, 3e-5))
    assert quad['monotonic']
    two = seer.coverage(two_points=(100.0, 7085.0, 500.0, 7150.0))
    assert two['ev_per_px'] == pytest.approx(65.0 / 400.0, rel=1e-6)


def test_with_simulated_devices(tmp_path):
    try:
        from mfx.seeded_xas.devices import Devices
        dev = Devices.simulated('nominal')
    except Exception as e:                                    # P1-core-A's sim not ready
        pytest.skip('Devices.simulated unavailable: %s' % e)
    rec = seer.save(dev, 'ge620_sim', SID, shift_dir=tmp_path, home=tmp_path / 'h')
    assert set(rec['rbv']) == {'z', 'y'}
    if str(dev.pp_state()).upper() != 'CLOSED':
        dev.pp_close(wait=True)
    z0 = rec['rbv']['z'] or 0.0
    rec['rbv']['z'] = z0 + 0.8
    (tmp_path / 'seer' / 'ge620_sim.json').write_text(json.dumps(rec))
    out = seer.restore(dev, 'ge620_sim', SID, shift_dir=tmp_path, home=tmp_path / 'h', ask=lambda q: 'yes',
                       printer=lambda *a: None)
    assert out['moved'], out
    assert dev.get('MFX:USR:MMS:08.RBV') == pytest.approx(z0 + 0.8)
    assert not [w for w in dev.writes if str(w.get('target', '')).startswith('MFX:HRA')]
