"""experiments/102094727.py: loads without hutch-python, fixed API, FAIL instead of exceptions."""
import inspect
import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
EXP = REPO / 'experiments' / '102094727.py'

API = ['help', 'status', 'set_shift', 'procedure', 'checklist_pre', 'checklist_post', 'dry_run',
       'cal_show', 'cal_accept', 'log', 'first_use_dccm_insert', 'dccm_test', 'first_use_vernier',
       'first_use_k', 'first_use_seed', 'set_monitor', 'set_throughput_monitor', 'seed_control',
       'subscan_mode', 'map_mode', 'beam_mode', 'set_sample', 'e1_pink_foil', 'rowland_align',
       'dccm_in', 'dccm_out', 's7_k_offset', 's4_dccm_foil', 'd1_sase', 's1_crosshairs',
       's2_dccm_walk', 's3_crl_align', 's9_focus', 's10_seer_align', 's5_xrt_position',
       's6_spec_maps', 's8_lag_test', 'acceptance', 'sase_xanes', 'seer_save', 'seer_restore',
       'seer_check', 's1_check', 'd1_seeded', 'd3_subscan_map', 'repeatability', 'xanes',
       'solvent_blank', 'end_of_shift', 'lens_ab']


@pytest.fixture(scope='module')
def ns():
    d = {'__name__': 'experiment_102094727', '__file__': str(EXP)}
    exec(compile(EXP.read_text(), str(EXP), 'exec'), d)
    return d


@pytest.fixture
def x(ns, tmp_path):
    u = ns['User'](live=False, results_root=tmp_path)
    yield u
    if u.watch:
        u.watch.stop()


def test_api_names(x):
    missing = [m for m in API if not callable(getattr(x, m, None))]
    assert not missing


def test_signatures(x):
    sig = lambda m: inspect.signature(getattr(x, m)).parameters   # noqa: E731
    assert sig('e1_pink_foil')['att'].default == 1
    assert sig('xanes')['k_request'].default is None and sig('xanes')['n'].default == 1
    assert sig('s3_crl_align')['lenses'].default == (4, 5, 6) and sig('s3_crl_align')['test'].default is False
    assert sig('s2_dccm_walk')['energies'].default == (7085.0, 7160.0, 7122.0)
    assert sig('s4_dccm_foil')['norm'].default is None and sig('s4_dccm_foil')['when'].default == 'start'
    assert sig('dccm_out')['att_t'].default == 1e-2 and 'reason' in sig('dccm_out')
    assert sig('acceptance')['mode'].default is None and sig('acceptance')['when'].default == 'start'
    assert 'acr_list' in sig('first_use_k') and 'target' in sig('first_use_k')
    assert sig('set_monitor')['i0'].default == 'DG2'


def test_shifts_and_deadline(ns):
    from mfx.seeded_xas import calib
    assert ns['SHIFTS']['20261204N'] == ('2026-12-04 18:00', '2026-12-05 06:00')
    dl = calib.seeding_deadline('20261204N', ns['SHIFTS'])
    assert dl.strftime('%Y-%m-%d %H:%M') == '2026-12-05 00:00'


def test_no_devices_fail_cleanly(x, capsys):
    r = x.xanes()
    assert r.passed is False
    assert 'FAIL xanes' in capsys.readouterr().out


def test_methods_print_fail_not_raise(ns, tmp_path, capsys):
    from mfx.seeded_xas.devices import Devices
    dev = Devices.simulated('nominal', dccm='OUT', results_home=str(tmp_path / 'home'))
    u = ns['User'](results_root=tmp_path, devices=dev, ask=lambda p: 'no')
    try:
        for m, kw in (('xanes', {}), ('s3_crl_align', {}), ('lens_ab', {}), ('set_sample', {'name': 'fe_foil'}),
                      ('s7_k_offset', {}), ('first_use_dccm_insert', {})):
            r = getattr(u, m)(**kw)
            assert r.passed is False, m
        r = u.set_sample('ferricyanide')
        assert r.passed is None
        out = capsys.readouterr().out
        assert 'FAIL xanes' in out and 'RP exception not granted' in out and 'FAIL set_sample' in out
        assert 'refuses ferricyanide' in out
        assert dev.world.writes == [] or all(w['kind'] != 'insert' for w in dev.world.writes)
    finally:
        u.watch and u.watch.stop()


def test_overview_methods_run(x, capsys):
    x.help()
    x.procedure()
    x.procedure('W')
    x.checklist_pre()
    x.checklist_post()
    x.cal_show()
    x.log('note from test')
    x.status()
    out = capsys.readouterr().out
    assert 'x.s3_crl_align((4, 5, 6), test=True)' in out
    assert 'ami_constants_mirror' in out
    assert 'results folder' in out


def test_user_dry_run(x):
    out = x.dry_run()
    assert out['passed'] is True


def test_results_root_candidates(ns, tmp_path):
    from mfx.seeded_xas.profile import MFX_PROFILE
    p = MFX_PROFILE.with_changes(results_root_candidates=('/proc/nope/{experiment}', str(tmp_path / '{experiment}')))
    root, errs = ns['_pick_results_root'](p, 'TEST20261204')
    assert root == tmp_path / 'mfx102094727' and errs


def test_ctrl_c_mid_scan_ends_run(ns, tmp_path, capsys):
    """Ctrl+C inside a scan: the engine ends the DAQ run (aborted rows); the User never raises."""
    from mfx.seeded_xas.devices import Devices
    from mfx.seeded_xas import steps
    dev = Devices.simulated('nominal', dccm='IN', results_home=str(tmp_path / 'home'))
    u = ns['User'](results_root=tmp_path, devices=dev, ask=lambda p: 'yes')
    try:
        s = u._session()
        n = [0]
        orig = dev.read_mean

        def boom(*a, **k):
            n[0] += 1
            if n[0] == 20:
                raise KeyboardInterrupt
            return orig(*a, **k)
        dev.read_mean = boom
        r = u.s7_k_offset()
        assert dev.world.daq.getState() == 'configured'
        assert dev.world.daq.step_calls == []
        csv = s.rec.data['scans'][-1]['points_csv']
        kinds = [x['kind'] for x in steps.sc.read_points(csv)]
        assert 'aborted' in kinds and kinds[-1] == 'run_end'
        assert r is not None
    finally:
        u.watch and u.watch.stop()


def test_test_id_loud_line_before_shift(ns, tmp_path, capsys, monkeypatch):
    """Review MINOR 1: TEST id between 12:00 and 18:00 on 12-04: loud line, no auto switch."""
    from mfx.seeded_xas import calib
    w = ns['test_id_warning']
    t = calib.to_local('2026-12-04 14:00').timestamp()
    line = w('TEST20261204', t)
    assert line and "x.set_shift('20261204N')" in line
    assert w('TEST20261204', calib.to_local('2026-12-04 11:59').timestamp()) is None
    assert w('TEST20261204', calib.to_local('2026-12-04 18:00').timestamp()) is None
    assert w('20261204N', t) is None
    monkeypatch.setattr(ns['time'], 'time', lambda: t)
    u = ns['User'](live=False, results_root=tmp_path)
    try:
        assert u.shift_id.startswith('TEST')
        out = capsys.readouterr().out
        assert "x.set_shift('20261204N')" in out and '!!!' in out
        u.status()
        out = capsys.readouterr().out
        assert out.index('!!! TEST shift id') < out.index('seeded XAS status')
        assert u.shift_id.startswith('TEST')            # not switched
    finally:
        if u.watch:
            u.watch.stop()


def test_acr_list_restored_after_restart(ns, tmp_path):
    """Review MINOR 8: a new User() on the same shift restores the ACR list / K cap from the record."""
    import mfx.undulator_timing as ut
    from mfx.seeded_xas.devices import Devices
    dev = Devices.simulated('nominal', dccm='IN', results_home=str(tmp_path / 'home'))
    u = ns['User'](live=False, results_root=tmp_path, shift_id='DRYRUN20261204', devices=dev)
    try:
        u.rec.set_block(('machine',), dict(acr_list_eV=[7040.0, 7200.0, 0.5], k_max_eV=7200.0))
        ut.set_acr_list(7064.0, 7144.0, 0.5, k_max=7124.0)           # module defaults after a restart
        assert u._restore_machine() is not None
        assert tuple(ut.ACR_LIST_EV) == (7040.0, 7200.0, 0.5) and ut.K_MAX_EV == 7200.0
        assert u._restore_machine() is None                           # already equal: no change
    finally:
        ut.set_acr_list(7064.0, 7144.0, 0.5, k_max=7124.0)
        if u.watch:
            u.watch.stop()
