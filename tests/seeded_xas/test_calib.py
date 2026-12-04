"""Tier 2 tests of mfx.seeded_xas.calib (02 8.1-8.7; 02 T2.7, T2.8, T2.16,
T2.18, T2.32; 05 T2.8, T2.9, T2.16)."""
import json
import threading
from pathlib import Path

import pytest

import calib_fixtures as fx
from mfx.seeded_xas import calib
from mfx.seeded_xas.calib import (CalibError, CalibrationRecord, GuardError, StaleCalibration,
                                  current_shift, validate, validate_entry)

T = fx.t_local
QUIET = dict(printer=lambda *a, **k: None)


def rec_at(tmp_path, sid=fx.SID, t='2026-12-04 19:00'):
    return CalibrationRecord.open(tmp_path / ('shift_%s' % sid), sid, clock=fx.FakeClock(T(t)), **QUIET)


def propose_dccm(rec, v=1.4, sigma=0.03):
    return rec.propose('dccm_offset', v, 'eV', sigma=sigma, method={'fit_form': 'g'}, runs=[{'run': 12}],
                       offset_eV=v)


# ---------------------------------------------------------------- shift_id (8.3, 4.1)

def test_shift_id_night_window():
    assert current_shift(T('2026-12-04 19:00')) == '20261204N'
    assert current_shift('2026-12-04 16:00') == '20261204N'          # start - 2 h
    assert current_shift('2026-12-04 15:59') == 'TEST20261204'
    assert current_shift('2026-12-05 06:59') == '20261204N'          # end + 1 h
    assert current_shift('2026-12-05 07:01') == 'TEST20261205'
    assert current_shift('2026-12-06 10:00') == '20261206D'
    assert calib.seeding_deadline('20261204N').strftime('%m-%d %H:%M') == '12-05 00:00'


def test_early_session_gets_test_id_and_hint():
    t = T('2026-12-04 15:00')
    assert current_shift(t) == 'TEST20261204'
    assert calib.upcoming_shift_hint(t) == "x.set_shift('20261204N')"
    assert calib.upcoming_shift_hint(T('2026-12-03 12:00')) is None


@pytest.mark.parametrize('when,ok', [('2026-12-04 11:59', False), ('2026-12-04 12:01', True),
                                     ('2026-12-05 07:59', True), ('2026-12-05 08:01', False)])
def test_set_shift_window(when, ok):
    hard, soft = calib.set_shift_problems('20261204N', when)
    assert not hard
    assert (not soft) == ok


def test_set_shift_hard_refusals():
    hard, _ = calib.set_shift_problems('20261205N', '2026-12-04 15:00')
    assert hard and 'not a key of SHIFTS' in hard[0]
    hard, _ = calib.set_shift_problems('20261204N', '2026-12-04 15:00', scan_running=True)
    assert hard


def test_switch_from_test_to_real_shift(tmp_path):
    t = T('2026-12-04 15:00')
    test_id = current_shift(t)
    old = CalibrationRecord.open(tmp_path / ('shift_%s' % test_id), test_id, clock=fx.FakeClock(t), **QUIET)
    old.log_note('a note in the TEST record')
    fired = []
    old.on_ami_trigger = fired.append
    new = calib.switch_shift(old, '20261204N', tmp_path / 'shift_20261204N', now=t, reason='early start',
                             clock=fx.FakeClock(t), **QUIET)
    assert new.shift_id == '20261204N'
    assert new.latest_path.exists()
    assert new.events('set_shift')[0]['detail']['old'] == test_id
    assert fired == [] and new.on_ami_trigger is old.on_ami_trigger   # caller writes after switching
    # TEST record stays in its own folder, nothing moved
    assert old.latest_path.exists()
    assert json.loads(old.latest_path.read_text())['shift_id'] == test_id
    assert not new.events('note')
    assert new.restore_settings() == calib.Settings()


def test_switch_mid_shift_needs_force(tmp_path):
    t = T('2026-12-06 07:00')
    a = rec_at(tmp_path, '20261204N')
    propose_dccm(a)
    with pytest.raises(GuardError):
        calib.switch_shift(a, '20261206D', tmp_path / 'shift_20261206D', now=t, **QUIET)
    b = calib.switch_shift(a, '20261206D', tmp_path / 'shift_20261206D', now=t, force=True, reason='PI',
                           **QUIET)
    assert b.pending('dccm_offset') is None                # nothing moves between shifts (D5)
    assert b.accepted('dccm_offset') is None


# ---------------------------------------------------------------- files, accept flow (8.1, 8.5)

def test_propose_accept_writes_latest_and_snapshot(tmp_path):
    rec = rec_at(tmp_path)
    fired = []
    rec.on_ami_trigger = fired.append
    propose_dccm(rec)
    on_disk = json.loads(rec.latest_path.read_text())
    assert on_disk['pending']['dccm_offset']['status'] == 'pending'
    assert rec.accepted('dccm_offset') is None             # nothing used before the accept (D43)
    e = rec.accept('dccm_offset', by='lead')
    assert e['status'] == 'accepted' and e['accepted_by'] == 'lead'
    snaps = list(rec.calib_dir.glob('calib_%s_2*.json' % fx.SID))
    assert len(snaps) == 1
    d = json.loads(rec.latest_path.read_text())
    assert d['dccm']['offset_eV'] == 1.4
    assert 'dccm_offset' not in d['pending']
    assert any(x['constant'] == 'dccm_offset' and x['shift_id'] == fx.SID for x in d['ami_exports'])
    assert fired == ['cal_accept dccm_offset']
    assert validate(d) == []
    # second accept supersedes
    propose_dccm(rec, 1.5)
    e2 = rec.accept('dccm_offset')
    assert e2['supersedes'] == e['id']
    assert [x['status'] for x in rec.ledger('dccm_offset')] == ['superseded', 'accepted']
    assert rec.accepted('dccm_offset')['value'] == 1.5


def test_reload_same_shift_only(tmp_path):
    rec = rec_at(tmp_path)
    propose_dccm(rec)
    rec.accept('dccm_offset')
    again = CalibrationRecord.open(rec.shift_dir, fx.SID, **QUIET)
    assert again.accepted('dccm_offset')['value'] == 1.4
    # a file of another shift in this folder is refused
    other = rec.calib_dir / 'calib_20261206D_latest.json'
    d = json.loads(rec.latest_path.read_text())
    other.write_text(json.dumps(d))
    with pytest.raises(StaleCalibration):
        CalibrationRecord.open(rec.shift_dir, '20261206D', **QUIET)


def test_derived_k_offset_real(tmp_path):
    rec = rec_at(tmp_path)
    rec.propose('k_offset', 4.7, 'eV', sigma=0.2, method={}, runs=[{'run': 10}],
                windows=[{'k_req_eV': 7115.5, 'k_offset_dccm_eV': 4.7, 'fwhm_eV': 20.0}])
    rec.accept('k_offset')
    propose_dccm(rec, 1.4)
    rec.accept('dccm_offset')
    assert rec.accepted('k_offset')['windows'][0]['k_offset_real_eV'] == pytest.approx(6.1)


def test_bounds_refuse_unless_forced(tmp_path):
    rec = rec_at(tmp_path)
    propose_dccm(rec, 6.0)
    with pytest.raises(CalibError, match='5 eV'):
        rec.accept('dccm_offset')
    assert rec.accepted('dccm_offset') is None
    e = rec.accept('dccm_offset', force=True, reason='PI ruling')
    assert e['forced'] and e['force_reason'] == 'PI ruling'
    assert rec.data['settings_log'][-1]['forced'] is True


def test_schema_refusals_never_forceable(tmp_path):
    rec = rec_at(tmp_path)
    with pytest.raises(CalibError, match='no unit'):
        rec.propose('dccm_offset', 1.0, None, sigma=0.1, method={}, runs=[])
    assert rec.pending('dccm_offset') is None
    with pytest.raises(CalibError, match='no value'):
        rec.propose('dccm_offset', None, 'eV', sigma=0.1, method={}, runs=[])
    with pytest.raises(CalibError, match='sigma'):
        rec.propose('dccm_offset', 1.0, 'eV', method={}, runs=[])
    with pytest.raises(CalibError, match='unknown constant'):
        rec.propose('old_window_map', 1.0, 'eV', sigma=0.1)
    # a hand-broken pending entry is refused at accept even with force
    propose_dccm(rec)
    del rec.data['pending']['dccm_offset']['unit']
    with pytest.raises(CalibError):
        rec.accept('dccm_offset', force=True)


def test_other_shift_constants_refused_even_with_force(tmp_path):
    rec = rec_at(tmp_path)
    shift_dir = rec.shift_dir
    fx.write_fragment(shift_dir, 40, 'dccm_offset', value=1.1, unit='eV', sigma=0.02, shift_id='20261206D')
    assert rec.fragments('dccm_offset') == []                   # ignored with a warning
    fr = json.loads(calib.fragment_path(shift_dir, 40, 'dccm_offset').read_text())
    with pytest.raises(StaleCalibration):
        rec.accept('dccm_offset', source='sd', fragment=fr, force=True)
    propose_dccm(rec)
    rec.data['pending']['dccm_offset']['shift_id'] = '20261206D'
    with pytest.raises(StaleCalibration):
        rec.accept('dccm_offset', force=True, reason='try')
    # an accepted entry with another shift_id (hand-edited file) is never used
    rec.data['pending'].clear()
    rec.data['ledger']['k_offset'] = [dict(rec.make_entry('k_offset', 1.0, 'eV', sigma=0.1),
                                           status='accepted', shift_id='20261206D')]
    with pytest.raises(StaleCalibration):
        rec.accepted('k_offset')
    with pytest.raises(StaleCalibration):
        rec.guard('xanes').constant('k_offset').check(force=True)


def test_accept_sd_fragment(tmp_path):
    rec = rec_at(tmp_path)
    fx.write_fragment(rec.shift_dir, 12, 'dccm_offset', value=1.38, unit='eV', sigma=0.01, offset_eV=1.38,
                      decimation_bias_eV=0.01, extra_field_from_arp={'a': 1})
    propose_dccm(rec, 1.40)
    txt = rec.show('dccm_offset')
    assert 'sd fragment run0012_dccm_offset.json' in txt and 'PA-Q 0.05' in txt
    assert 'extra_field_from_arp' in txt
    e = rec.accept('dccm_offset', source='sd')
    assert e['source'] == 'sd' and e['value'] == 1.38
    assert not [k for k in e if k.startswith('_')] and e['fragment_file'].endswith('run0012_dccm_offset.json')
    rec.add_scan({'scan_id': 'x', 'run': 12, 'kind': 's4_dccm_foil'})
    assert json.loads(rec.latest_path.read_text())['scans'][0]['run'] == 12
    # the fragment file is untouched
    assert json.loads(calib.fragment_path(rec.shift_dir, 12, 'dccm_offset').read_text())['status'] == 'pending'
    assert rec.pending('dccm_offset') is not None             # live candidate stays pending


# ---------------------------------------------------------------- validator (8.2)

def test_validator_catches_schema_errors(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    good = json.loads(rec.latest_path.read_text())
    assert validate(good) == []
    bad = json.loads(json.dumps(good))
    del bad['schema_version']
    assert any('schema_version' in p for p in validate(bad))
    bad = json.loads(json.dumps(good))
    bad['bogus_block'] = {}
    assert any('unknown block' in p for p in validate(bad))
    bad = json.loads(json.dumps(good))
    del bad['ledger']['dccm_offset'][0]['unit']
    assert any('no unit' in p for p in validate(bad))
    bad = json.loads(json.dumps(good))
    bad['ledger']['dccm_offset'][0]['shift_id'] = '20261206D'
    assert any('differs' in p for p in validate(bad))
    bad = json.loads(json.dumps(good))
    bad['ledger']['dccm_offset'][0]['t_utc'] = '2026-12-04 19:00'
    assert any('ISO' in p for p in validate(bad))
    bad = json.loads(json.dumps(good))
    bad['events'].append({'t_utc': '2026-12-05T01:00:00Z', 'type': 'bogus', 'detail': {}})
    assert any('unknown type' in p for p in validate(bad))
    bad = json.loads(json.dumps(good))
    bad['shift_id'] = '2026-12-04'
    assert any('shift_id' in p for p in validate(bad))
    assert validate_entry({'name': 'x'}, fx.SID)            # many problems, no exception


def test_validator_is_pure_and_importable_without_hardware():
    src = Path(calib.__file__).read_text()
    for mod in ('import epics', 'import ophyd', 'pcdsdevices', 'hutch_python'):
        assert mod not in src


# ---------------------------------------------------------------- events, x.log (5.1, T2.16)

def test_log_dark_and_lag(tmp_path):
    rec = rec_at(tmp_path)
    fired = []
    rec.on_ami_trigger = fired.append
    rec.log_note('DARK jungfrau run 7')
    rec.log_note('LAG MfxDg1BmMon +1 run 31')
    rec.log_note('beam back after BYKIK', run=30)
    assert [e['type'] for e in rec.events()] == ['dark', 'lag_alarm', 'note']
    assert rec.data['jungfrau']['pedestal_run'] == 7
    assert rec.dark_run('jungfrau') == 7
    assert rec.lag_alarms()[0] == {'monitor': 'MfxDg1BmMon', 'lag': 1, 'run': 31,
                                   'text': 'LAG MfxDg1BmMon +1 run 31'}
    assert fired == ['dark jungfrau run 7']                 # only DARK rewrites the AMI file
    rec.log_note('DARK epix100 run 8')
    assert rec.data['jungfrau']['pedestal_run'] == 7
    assert calib.parse_log_note('dark Zyla run 9') == ('dark', {'detector': 'Zyla', 'run': 9})
    with pytest.raises(ValueError):
        rec.event('bogus')


def test_settings_defaults_restore_and_log(tmp_path):
    rec = rec_at(tmp_path)
    s = rec.restore_settings()
    assert (s.beam_mode, s.subscan_mode, s.remembered_level, s.i0_mon, s.tput_mon, s.map_mode, s.sample) == \
        ('sase', 4, 0, 'DG2', 'HXX', False, 'none')
    fired = []
    rec.on_ami_trigger = fired.append
    rec.settings_change('i0_mon', 'DG2', 'DG1', reason='PA-X9')
    rec.settings_change('beam_mode', 'sase', 'seeded')
    rec.settings_change('subscan_mode', 4, 0)
    again = CalibrationRecord.open(rec.shift_dir, fx.SID, **QUIET)
    s2 = again.restore_settings()
    assert (s2.i0_mon, s2.beam_mode, s2.subscan_mode) == ('DG1', 'seeded', 0)
    assert len(fired) == 3
    assert calib.sample_problem('fe_foil_ip')
    assert calib.sample_problem('ip_foil') is None
    assert calib.sample_is_jet('ferricyanide') and not calib.sample_is_jet('ip_foil')


def test_step_registry(tmp_path):
    rec = rec_at(tmp_path)
    rec.step('s7_k_offset', 'fail', run=10)
    rec.step('s7_k_offset', 'pass', run=11)
    rec.step('e1', 'run', run=2)
    assert rec.step_status('s7_k_offset') == 'pass'
    assert rec.data['steps']['s7_k_offset']['history'][0]['status'] == 'fail'
    assert rec.steps_passed() == ['s7_k_offset']
    with pytest.raises(ValueError):
        rec.step('x', 'ok')


# ---------------------------------------------------------------- guards (8.7, T2.8, T2.18)

def test_xanes_guard_refuses_before_acceptance(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    st = fx.sample_settings(sample='ferricyanide')
    g = calib.guard_xanes(rec, st, 'IN', lock_ok=True)
    with pytest.raises(GuardError, match='acceptance scan has passed'):
        g.check()
    unmet = calib.guard_xanes(rec, st, 'IN', lock_ok=True).check(force=True, reason='PI test')
    assert unmet and rec.data['settings_log'][-1]['setting'] == 'forced:xanes'
    rec.propose('acceptance', 'pass', '-', sigma_reason='verdict', runs=[{'run': 40}], scan_id='a2',
                verdict='pass', checks={})
    rec.accept('acceptance')
    assert calib.guard_xanes(rec, st, 'IN', lock_ok=True).check() == []
    # write lock never forceable
    with pytest.raises(GuardError):
        calib.guard_xanes(rec, st, 'IN', lock_ok=False).check(force=True)
    # DCCM state
    with pytest.raises(GuardError, match='DCCM'):
        calib.guard_xanes(rec, st, 'OUT', lock_ok=True).check()
    with pytest.raises(GuardError, match='unreadable'):
        calib.guard_xanes(rec, st, None, lock_ok=True).check()


def test_retune_marks_four_stale_and_guards_follow(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    rec.propose('acceptance', 'pass', '-', sigma_reason='verdict', runs=[{'run': 40}], verdict='pass', checks={})
    rec.accept('acceptance')
    rec.propose('repeatability', 'pass', '-', sigma_reason='verdict', runs=[{'run': 41}], verdict='pass',
                rms_eV=0.1, max_eV=0.2, drift_eV_per_h=0.1, map_mode_allowed=True, map_id='m1')
    rec.accept('repeatability')
    done = rec.on_retune('ACR retune')
    assert sorted(done) == sorted(calib.STALE_ON_RETUNE)
    for n in calib.STALE_ON_RETUNE:
        assert rec.accepted(n) is None
    st = fx.sample_settings(sample='ferricyanide')
    with pytest.raises(GuardError, match='acceptance'):
        calib.guard_xanes(rec, st, 'IN', True).check()
    assert len(rec.data['validity']['invalidated']) == 4
    d = json.loads(rec.latest_path.read_text())
    assert d['repeatability']['status'] == 'stale'


def test_dccm_reinsert_invalidation(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    rec.on_dccm_reinsert()
    assert rec.accepted('xrt_map')['recheck']
    assert rec.accepted('xrt_position')['recheck']


def test_map_mode_guard(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    st = fx.sample_settings(subscan_mode=0)
    with pytest.raises(GuardError, match='repeatability'):
        calib.guard_map_mode(rec, st, '20261206D').check()
    rec.propose('repeatability', 'pass', '-', sigma_reason='verdict', runs=[{'run': 41}], verdict='pass',
                rms_eV=0.149, max_eV=0.2, drift_eV_per_h=0.199, map_mode_allowed=True, map_id='m1')
    rec.accept('repeatability')
    assert calib.guard_map_mode(rec, st, '20261206D').check() == []
    with pytest.raises(GuardError, match='D15'):
        calib.guard_map_mode(rec, st, fx.SID).check()


@pytest.mark.parametrize('rms,mx,drift,ok', [(0.149, 0.2, 0.1, True), (0.151, 0.2, 0.1, False),
                                             (0.1, 0.301, 0.1, False), (0.1, 0.2, 0.199, True),
                                             (0.1, 0.2, 0.201, False)])
def test_repeatability_bounds(rms, mx, drift, ok):
    bad, _ = calib.bounds('repeatability', {'rms_eV': rms, 'max_eV': mx, 'drift_eV_per_h': drift})
    assert (not bad) == ok


def test_d1_seeded_deadline_guard(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    assert calib.guard_d1_seeded(rec, now='2026-12-04 23:59').check() == []
    with pytest.raises(GuardError, match='deadline'):
        calib.guard_d1_seeded(rec, now='2026-12-05 00:01').check()


def test_test_shift_refuses_production(tmp_path):
    rec = rec_at(tmp_path, 'TEST20261204')
    with pytest.raises(GuardError, match='TEST'):
        rec.guard('xanes').not_test_shift().check()
    rec2 = rec_at(tmp_path, 'DRYRUN20261204')
    assert rec2.guard('xanes').not_test_shift().check() == []


# ---------------------------------------------------------------- misc

def test_s4e_direct_block_survives_rebuild(tmp_path):
    rec = rec_at(tmp_path)
    propose_dccm(rec)
    rec.accept('dccm_offset')
    rec.set_block(('dccm', 'offset_eV_end'), 1.47)
    rec.set_block(('dccm', 'offset_end_run'), 99)
    propose_dccm(rec, 1.41)
    rec.accept('dccm_offset')
    d = json.loads(rec.latest_path.read_text())
    assert d['dccm']['offset_eV_end'] == 1.47 and d['dccm']['offset_eV'] == 1.41
    assert 'dccm_offset' not in d['pending']


def test_prior_guesses_label_only(tmp_path):
    rec = rec_at(tmp_path)
    propose_dccm(rec, 1.4)
    rec.accept('dccm_offset')
    path, probs = rec.finalize()
    assert probs == [] and path.exists()
    g = calib.prior_guesses(tmp_path, '20261206D')
    assert g['label'] == 'prior' and g['from_shift'] == fx.SID and g['dccm_offset_eV'] == 1.4
    nxt = CalibrationRecord.open(tmp_path / 'shift_20261206D', '20261206D', **QUIET)
    assert nxt.accepted('dccm_offset') is None


def test_finalize_merges_record_only_fragments(tmp_path):
    rec = rec_at(tmp_path)
    fx.write_fragment(rec.shift_dir, 2, 'repointing', value=0.4, unit='eV', sigma=0.1, delta_eV=0.4,
                      e1_edge_px=812.0)
    fx.write_fragment(rec.shift_dir, 5, 'clock', value=0.02, unit='s', sigma=0.01,
                      clock=[{'run': 5, 'delta_s': 0.02}])
    path, probs = rec.finalize()
    d = json.loads(path.read_text())
    assert probs == []
    assert d['repointing']['delta_eV'] == 0.4
    assert d['clock'] == [{'run': 5, 'delta_s': 0.02}]
    assert sorted(d['validity']['merged_fragments']) == ['clock', 'repointing']


def test_first_use_json(tmp_path):
    rec = rec_at(tmp_path)
    rec.set_first_use('dccm_insert', True, run=1, detail={'att_at2l0': 1.0})
    p = calib.update_first_use(tmp_path, rec.data)
    d = json.loads(p.read_text())
    assert d['dccm_insert']['passed'] is True and d['dccm_insert']['shift_id'] == fx.SID


def test_concurrent_writers_keep_file_valid(tmp_path):
    rec = rec_at(tmp_path)
    errs = []

    def worker(i):
        try:
            for j in range(15):
                rec.log_note('note %d %d' % (i, j))
        except Exception as e:      # pragma: no cover
            errs.append(e)
    ths = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert not errs
    d = json.loads(rec.latest_path.read_text())
    assert len(d['events']) == 60 and validate(d) == []
    assert not list(rec.calib_dir.glob('.*.tmp'))


def test_cal_show_lists_constants_with_shift(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    out = []
    txt = rec.show(printer=out.append)
    assert 'dccm_offset' in txt and 'shift %s' % fx.SID in txt
    assert 'acceptance' in txt and 'missing' in txt
    amitxt = rec.show(ami=True, settings=fx.sample_settings(), printer=out.append)
    assert amitxt.splitlines()[1].split()[0] == 'shift_id'


def test_end_acceptance_never_acts_on_guard(tmp_path):
    rec = fx.build_sample_record(tmp_path / 's')
    st = fx.sample_settings(sample='ferricyanide')
    rec.propose('acceptance', 'pass', '-', sigma_reason='verdict', runs=[{'run': 40}], when='start',
                verdict='pass', checks={})
    a = rec.accept('acceptance')
    rec.propose('acceptance', 'fail', '-', sigma_reason='verdict', runs=[{'run': 90}], when='end',
                verdict='fail', checks={'x': {'verdict': 'fail'}})
    e = rec.accept('acceptance', force=True, reason='record only')
    assert a['status'] == 'accepted' and e['supersedes'] is None
    assert rec.accepted('acceptance')['id'] == a['id']
    assert rec.accepted('acceptance', when='end')['id'] == e['id']
    assert calib.guard_xanes(rec, st, 'IN', True).check() == []
    rec.on_retune('retune')
    assert rec.accepted('acceptance') is None and rec.accepted('acceptance', when='end') is None
