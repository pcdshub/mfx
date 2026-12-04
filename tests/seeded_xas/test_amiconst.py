"""Tier 2 tests of mfx.seeded_xas.amiconst (02 8.8; 02 T2.34; 05 T2.18)."""
import json
import math
import os
import threading
import time
from pathlib import Path

import numpy as np
import pytest

import calib_fixtures as fx
from mfx.seeded_xas import amiconst, calib

QUIET = lambda *a, **k: None          # noqa: E731
SNIPPET = Path(amiconst.__file__).with_name('ami_json_loader_snippet.py')


def empty_rec(tmp_path, sid=fx.SID):
    return calib.CalibrationRecord.open(tmp_path / ('shift_%s' % sid), sid, printer=QUIET,
                                        clock=fx.FakeClock(fx.t_local('2026-12-04 19:00')))


def is_missing(v):
    if isinstance(v, np.ndarray):
        return v.size == 0
    if isinstance(v, str):
        return v == ''
    return isinstance(v, float) and math.isnan(v)


# ---------------------------------------------------------------- render (pure)

def test_render_empty_execs_and_returns_dict(tmp_path):
    rec = empty_rec(tmp_path)
    txt = amiconst.render(rec, calib.Settings(), None, trigger='User()')
    compile(txt, 'x.py', 'exec')
    out = amiconst.exec_node(txt)
    assert set(out) == {'c', 'shift_of'}
    c, so = out['c'], out['shift_of']
    assert tuple(c) == amiconst.ORDER                          # table order
    assert c['shift_id'] == fx.SID
    # defaults (05 T2.18): beam_mode_code 0, i0 MFX:DG2 = 3, HXX = 1
    assert (c['beam_mode_code'], c['i0_mon_code'], c['tput_mon_code'], c['subscan_mode']) == (0, 3, 1, 4)
    assert c['i0_mon'] == 'MfxDg2BmMon'
    # every record key has a shift_of entry; settings keys and shift_id none
    assert set(so) == set(amiconst.RECORD_KEYS)
    assert not (set(so) & set(amiconst.SETTINGS_KEYS))
    for k in amiconst.RECORD_KEYS:
        if k == 'gd_min_mJ':
            continue                                           # profile constant (ASSUMED, documented)
        assert so[k] == '', k
        assert is_missing(c[k]), (k, c[k])
    for k in ('k_req_eV', 'seer_coef', 'd1_t_sase'):
        assert isinstance(c[k], np.ndarray) and c[k].dtype == float
    assert math.isnan(c['acceptance_ref_jump'])


def test_render_full_record_values_and_shift_of(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    out = amiconst.exec_node(amiconst.render(rec, fx.sample_settings(), None))
    c, so = out['c'], out['shift_of']
    assert c['dccm_offset_eV'] == 1.42 and so['dccm_offset_eV'] == fx.SID
    assert c['k_offset_real_eV'][0] == pytest.approx(4.68 + 1.42)
    assert c['s1_ref_xy_mm'].shape == (3, 2)
    assert list(c['d1_att_at2l0']) == [1.0, 1.0, 1.0]           # from seeding.d1[] (D1-SASE)
    assert list(c['d1_t_seeded']) == [0.030, 0.080, 0.033]
    assert c['accepted_sase_shift_id'] == fx.SID and c['accepted_shift_id'] == ''
    assert so['accepted_shift_id'] == ''
    assert c['jf_dark_run'] == 3
    assert c['beam_mode_code'] == 1 and c['sample_is_jet'] == 0
    assert c['seer_coef'].shape == (3,)
    for k, v in so.items():
        assert v in ('', fx.SID), k                            # never another shift
    assert math.isnan(c['acceptance_ref_jump'])


def test_other_shift_entry_never_rendered(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    d = json.loads(json.dumps(rec.data))
    for e in d['ledger']['dccm_offset']:
        e['shift_id'] = '20261206D'                            # hand-edited: another shift
    c, so = amiconst.compute(d, fx.sample_settings(), None)
    assert math.isnan(c['dccm_offset_eV']) and so['dccm_offset_eV'] == ''


def test_stale_constant_is_missing(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    rec.on_retune('test')
    c, so = amiconst.compute(rec, fx.sample_settings(), None)
    assert c['d1_t_seeded'].__len__() == 0 and so['d1_t_seeded'] == ''


def test_cal_accept_fills_key(tmp_path):
    rec = empty_rec(tmp_path)
    c, so = amiconst.compute(rec, None, None)
    assert math.isnan(c['dccm_offset_eV']) and so['dccm_offset_eV'] == ''
    rec.propose('dccm_offset', 0.8, 'eV', sigma=0.02, method={}, runs=[{'run': 1}])
    c, so = amiconst.compute(rec, None, None)
    assert math.isnan(c['dccm_offset_eV'])                     # pending is not used
    rec.accept('dccm_offset')
    c, so = amiconst.compute(rec, None, None)
    assert c['dccm_offset_eV'] == 0.8 and so['dccm_offset_eV'] == fx.SID


# ---------------------------------------------------------------- reference jump (D53, D67)

def test_ref_jump_from_fragment_only(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    fd = rec.fragments_dir
    assert amiconst.find_ref_fragment(fd, fx.SID) is None
    # an accept of the acceptance scan alone leaves the key NaN
    rec.propose('acceptance', 'pass', '-', sigma_reason='verdict', runs=[{'run': 40}], verdict='pass', checks={})
    rec.accept('acceptance')
    c, _ = amiconst.compute(rec, None, amiconst.find_ref_fragment(fd, fx.SID))
    assert math.isnan(c['acceptance_ref_jump'])
    # first scan at 9 sigma: no reference
    fx.write_fragment(rec.shift_dir, 25, 'acceptance_sase', value='fail', unit='-', sigma_reason='v',
                      scan_id='s25', edge_jump=0.9, edge_jump_sigma=0.1)
    assert amiconst.find_ref_fragment(fd, fx.SID) is None
    # next at 11 sigma: the reference
    fx.write_fragment(rec.shift_dir, 40, 'acceptance', value='pass', unit='-', sigma_reason='v',
                      scan_id='s40', edge_jump=1.1, edge_jump_sigma=0.1)
    fr = amiconst.find_ref_fragment(fd, fx.SID)
    assert fr['scan_id'] == 's40'
    c, so = amiconst.compute(rec, None, fr)
    assert c['acceptance_ref_jump'] == 1.1 and so['acceptance_ref_jump'] == fx.SID
    # a later scan's fragment changes nothing
    fx.write_fragment(rec.shift_dir, 44, 'acceptance', value='pass', unit='-', sigma_reason='v',
                      scan_id='s44', edge_jump=2.0, edge_jump_sigma=0.1)
    assert amiconst.find_ref_fragment(fd, fx.SID)['scan_id'] == 's40'
    # other-shift fragment ignored
    fx.write_fragment(rec.shift_dir, 1, 'acceptance', value='pass', unit='-', sigma_reason='v',
                      scan_id='old', edge_jump=5.0, edge_jump_sigma=0.1, shift_id='20261206D')
    assert amiconst.find_ref_fragment(fd, fx.SID)['scan_id'] == 's40'


# ---------------------------------------------------------------- write (files)

def test_write_files_json_mirror_and_printout(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    lines = []
    mirror = tmp_path / 'cds' / 'ami_constants_current.json'
    p = amiconst.write(rec, fx.sample_settings(), rec.shift_dir, 'cal_accept dccm_offset', mirror=str(mirror),
                       printer=lines.append)
    assert p == rec.shift_dir / 'ami' / ('ami_constants_%s.py' % fx.SID)
    assert lines[-1] == 'AMI constants %s (cal_accept dccm_offset): paste into core, subscan, cal, prod, trouble' % p
    snaps = list(p.parent.glob('ami_constants_%s_2*.py' % fx.SID))
    assert len(snaps) == 1 and snaps[0].read_text() == p.read_text()
    js = json.loads((p.parent / ('ami_constants_%s.json' % fx.SID)).read_text())
    assert js == json.loads(mirror.read_text()) or _nan_eq(js, json.loads(mirror.read_text()))
    node = amiconst.exec_node(p.read_text())
    assert js['order'] == list(amiconst.ORDER)
    assert js['shift_of'] == node['shift_of']
    for k in amiconst.ORDER:
        a, b = node['c'][k], js['c'][k]
        if isinstance(a, np.ndarray):
            assert np.allclose(a, np.array(b, dtype=float), equal_nan=True)
        elif isinstance(a, float) and math.isnan(a):
            assert math.isnan(b)
        else:
            assert a == b, k
    # d3 map side file (subscan_map accepted)
    d3 = (p.parent / ('d3_map_%s.csv' % fx.SID)).read_text().splitlines()
    assert d3[0] == 'e_real_eV,offset_eV,amp,fwhm_eV,ok' and len(d3) == 9
    # a second write in the same second gets its own snapshot
    amiconst.write(rec, fx.sample_settings(), rec.shift_dir / 'ami', 'x', printer=QUIET,
                   t=time.time())
    amiconst.write(rec, fx.sample_settings(), rec.shift_dir / 'ami', 'y', printer=QUIET,
                   t=time.time())
    assert len(list(p.parent.glob('ami_constants_%s_2*.py' % fx.SID))) == 3


def _nan_eq(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_seer_tx_ref_csv(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    fx.write_fragment(rec.shift_dir, 50, 'seer_transmission_ref', value='curve', unit='-', sigma_reason='curve',
                      transmission_ref={'e_real_eV': [7085.0, 7122.0], 't_ref': [0.9, 0.7]})
    amiconst.write(rec, None, rec.shift_dir, 'x', printer=QUIET)
    rows = (rec.shift_dir / 'ami' / ('seer_tx_ref_%s.csv' % fx.SID)).read_text().splitlines()
    assert rows == ['e_real_eV,t_ref', '7085.0,0.9', '7122.0,0.7']


def test_mirror_failure_does_not_raise(tmp_path):
    rec = empty_rec(tmp_path)
    lines = []
    f = tmp_path / 'afile'
    f.write_text('x')
    amiconst.write(rec, None, rec.shift_dir, 'x', mirror=str(f / 'sub' / 'm.json'), printer=lines.append)
    assert any('mirror' in l for l in lines)


def test_mirror_from_settings_attribute(tmp_path):
    rec = empty_rec(tmp_path)
    st = calib.Settings()
    st.ami_constants_mirror = str(tmp_path / 'm' / 'cur.json')
    amiconst.write(rec, st, rec.shift_dir, 'x', printer=QUIET)
    assert (tmp_path / 'm' / 'cur.json').exists()


# ---------------------------------------------------------------- writer, deferral (02 N18)

def make_writer(rec, lines, settings=None):
    return amiconst.AmiConstWriter(lambda: rec, lambda: settings or calib.Settings(), printer=lines.append)


def test_hook_writes_on_accept_dark_setting(tmp_path):
    rec = empty_rec(tmp_path)
    lines = []
    w = make_writer(rec, lines)
    rec.on_ami_trigger = w.request
    rec.log_note('DARK jungfrau run 11')
    p = rec.shift_dir / 'ami' / ('ami_constants_%s.py' % fx.SID)
    assert amiconst.exec_node(p.read_text())['c']['jf_dark_run'] == 11
    rec.log_note('just a note')
    assert len([l for l in lines if l.startswith('AMI constants')]) == 1      # notes do not rewrite
    rec.settings_change('sample', 'none', 'blank')
    rec.propose('dccm_offset', 0.8, 'eV', sigma=0.02, method={}, runs=[{'run': 1}])
    rec.accept('dccm_offset')
    trig = [l.split('(')[1].split(')')[0] for l in lines if l.startswith('AMI constants')]
    assert trig == ['dark jungfrau run 11', 'setting sample=blank', 'cal_accept dccm_offset']
    info = amiconst.last_write_info(rec.shift_dir, fx.SID)
    assert info['trigger'] == 'cal_accept dccm_offset'


def test_write_deferred_during_scan(tmp_path):
    rec = empty_rec(tmp_path)
    lines = []
    w = make_writer(rec, lines)
    rec.on_ami_trigger = w.request
    w.request('User()')
    p = rec.shift_dir / 'ami' / ('ami_constants_%s.py' % fx.SID)
    before = p.read_text()
    with w.scan():
        rec.log_note('DARK jungfrau run 12')
        assert p.read_text() == before                        # not during the scan
        assert w.deferred == ['dark jungfrau run 12']
    after = p.read_text()
    assert after != before and 'deferred to scan end' in after
    assert amiconst.exec_node(after)['c']['jf_dark_run'] == 12


def test_writer_never_raises(tmp_path):
    lines = []
    w = amiconst.AmiConstWriter(lambda: 1 / 0, lambda: None, printer=lines.append)
    assert w.request('x') is None
    assert lines[-1].startswith('FAIL AMI constants file not written')


# ---------------------------------------------------------------- RefJumpWatch (D67)

def test_refjumpwatch_poll_picks_up_fragment(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    lines, posts = [], []
    w = amiconst.AmiConstWriter(lambda: rec, fx.sample_settings, printer=lines.append,
                                post=lambda m, tag=None: posts.append(m))
    watch = amiconst.RefJumpWatch.for_record(w, printer=lines.append)
    assert watch.poll_once() is None
    fx.write_fragment(rec.shift_dir, 25, 'acceptance_sase', value='pass', unit='-', sigma_reason='v',
                      scan_id='%s_acceptance_001' % fx.SID, edge_jump=0.84, edge_jump_sigma=0.02)
    assert watch.poll_once() == '%s_acceptance_001' % fx.SID
    assert watch.poll_once() is None                          # only once
    p = rec.shift_dir / 'ami' / ('ami_constants_%s.py' % fx.SID)
    assert amiconst.exec_node(p.read_text())['c']['acceptance_ref_jump'] == 0.84
    assert 'ref_jump %s_acceptance_001' % fx.SID in lines[-1]
    assert posts and 'paste into' in posts[-1]               # the ref_jump write goes to the eLog
    assert rec.accepted('acceptance') is None                # before any accept


def test_refjumpwatch_thread_and_deferral(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    lines = []
    w = amiconst.AmiConstWriter(lambda: rec, fx.sample_settings, printer=lines.append)
    watch = amiconst.RefJumpWatch.for_record(w, period=0.02, printer=lines.append).start()
    try:
        assert watch.alive and watch._thread.daemon
        w.scan_started()
        fx.write_fragment(rec.shift_dir, 25, 'acceptance_sase', value='pass', unit='-', sigma_reason='v',
                          scan_id='sref', edge_jump=0.84, edge_jump_sigma=0.02)
        t0 = time.time()
        while not w.deferred and time.time() - t0 < 5:
            time.sleep(0.01)
        assert w.deferred == ['ref_jump sref']
        p = rec.shift_dir / 'ami' / ('ami_constants_%s.py' % fx.SID)
        assert not p.exists()
        w.scan_ended()
        assert amiconst.exec_node(p.read_text())['c']['acceptance_ref_jump'] == 0.84
    finally:
        watch.stop(timeout=2)
    assert not watch.alive


def test_refjumpwatch_never_raises():
    lines = []

    def boom():
        raise OSError('nfs gone')
    watch = amiconst.RefJumpWatch(None, boom, lambda: fx.SID, period=0.01, printer=lines.append)
    assert watch.poll_once() is None and watch.errors == 1
    watch.start()
    time.sleep(0.1)
    watch.stop()
    assert watch.errors > 1 and not watch.alive


# ---------------------------------------------------------------- JSON loader snippet

def test_json_loader_snippet(tmp_path, monkeypatch):
    rec = fx.build_sample_record(tmp_path / 's')
    mirror = tmp_path / 'm.json'
    amiconst.write(rec, fx.sample_settings(), rec.shift_dir, 'a', mirror=str(mirror), printer=QUIET)
    src = SNIPPET.read_text().replace(
        "PATH = '/cds/home/opr/mfxopr/seeded_xas/ami_constants_current.json'", 'PATH = %r' % str(mirror))
    assert len(src.splitlines()) <= 55
    ns = {}
    exec(compile(src, 'snippet', 'exec'), ns)
    ep = ns['EventProcessor']()
    assert ep.on_event(None)['c']                           # first event loads (t_check 0)
    ep.begin_run()
    out = ep.on_event(None)
    node = amiconst.exec_node((rec.shift_dir / 'ami' / ('ami_constants_%s.py' % fx.SID)).read_text())
    assert set(out) == {'c', 'shift_of'} and out['shift_of'] == node['shift_of']
    assert isinstance(out['c']['k_req_eV'], np.ndarray)
    assert math.isnan(out['c']['acceptance_ref_jump'])
    # cheap per event: no reload within 2 s even if the file changes
    rec.propose('dccm_offset', 0.5, 'eV', sigma=0.02, method={}, runs=[{'run': 1}])
    rec.accept('dccm_offset')
    amiconst.write(rec, fx.sample_settings(), rec.shift_dir, 'b', mirror=str(mirror), printer=QUIET)
    os.utime(str(mirror), (time.time() + 5, time.time() + 5))
    assert ep.on_event(None)['c']['dccm_offset_eV'] == 1.42
    ep.t_check -= 3.0
    assert ep.on_event(None)['c']['dccm_offset_eV'] == 0.5
    # a broken file keeps the last good values
    mirror.write_text('{broken')
    os.utime(str(mirror), (time.time() + 9, time.time() + 9))
    ep.t_check -= 3.0
    assert ep.on_event(None)['c']['dccm_offset_eV'] == 0.5 and ep.load_error


def test_show_keys_matches_node(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    txt = amiconst.show_keys(rec, fx.sample_settings())
    keys = [l.split()[0] for l in txt.splitlines()[1:]]
    assert tuple(keys) == amiconst.ORDER


def test_writer_follows_engine_running_flag(tmp_path):
    rec = empty_rec(tmp_path)
    lines = []

    class Eng:
        running = False
        on_scan_end = []
    eng = Eng()
    from mfx.seeded_xas.profile import MFX_PROFILE
    w = amiconst.AmiConstWriter.for_profile(MFX_PROFILE, lambda: rec, calib.Settings, printer=lines.append,
                                            scan_running_fn=lambda: eng.running)
    eng.on_scan_end.append(lambda res: w.scan_ended())
    eng.running = True
    assert w.request('dark jungfrau run 1') is None
    p = rec.shift_dir / 'ami' / ('ami_constants_%s.py' % fx.SID)
    assert not p.exists()
    eng.running = False
    for cb in eng.on_scan_end:
        cb(None)
    assert p.exists() and w.deferred == []


def test_user_style_set_shift_writes_new_folder(tmp_path):
    """02 T2.32 / 05 T2.16 wiring: TEST id at 15:00, then x.set_shift."""
    t = fx.t_local('2026-12-04 15:00')
    sid0 = calib.current_shift(t)
    state = {}
    state['rec'] = calib.CalibrationRecord.open(tmp_path / ('shift_%s' % sid0), sid0, printer=QUIET)
    state['settings'] = state['rec'].restore_settings()
    lines = []
    w = amiconst.AmiConstWriter(lambda: state['rec'], lambda: state['settings'], printer=lines.append)
    state['rec'].on_ami_trigger = w.request
    w.request('User()')
    state['rec'] = calib.switch_shift(state['rec'], fx.SID, tmp_path / ('shift_%s' % fx.SID), now=t,
                                      reason='early', printer=QUIET)
    state['settings'] = state['rec'].restore_settings()
    w.request('set_shift %s' % fx.SID)
    p = tmp_path / ('shift_%s' % fx.SID) / 'ami' / ('ami_constants_%s.py' % fx.SID)
    out = amiconst.exec_node(p.read_text())
    assert out['c']['shift_id'] == fx.SID and out['c']['beam_mode'] == 'sase'
    assert (tmp_path / ('shift_%s' % sid0) / 'ami' / ('ami_constants_%s.py' % sid0)).exists()
    state['rec'].log_note('DARK jungfrau run 5')             # hook carried over to the new record
    assert amiconst.exec_node(p.read_text())['c']['jf_dark_run'] == 5
