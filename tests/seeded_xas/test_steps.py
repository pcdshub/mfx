"""steps.py on simulated devices: the D74 dry run, the attenuator rule, the guards."""
import json

import pytest

from mfx.seeded_xas import calib, steps, scan as sc
from mfx.seeded_xas.calib import GuardError
from mfx.seeded_xas.devices import Devices


@pytest.fixture(scope='module')
def dry(tmp_path_factory):
    root = tmp_path_factory.mktemp('dry')
    lines = []
    out = steps.dry_run(root=root, printer=lines.append)
    out['lines'] = lines
    return out


def test_dry_run_passes_every_step(dry):
    bad = [r for r in dry['steps'] if not r['ok']]
    assert not bad, bad
    assert dry['passed'] is True
    assert dry['lines'][-1].startswith('PASS dry run')


def test_dry_run_records_valid(dry):
    from pathlib import Path
    folder = Path(dry['folder'])
    csvs = sorted((folder / 'points').glob('*_points.csv'))
    assert len(csvs) >= 15
    for c in csvs:
        assert sc.validate_points(c) == [], c
    final = folder / 'calib' / ('calib_%s.json' % folder.name.replace('shift_', ''))
    d = json.loads(final.read_text())
    assert calib.validate(d) == []
    for n in ('dccm_offset', 'k_offset', 'd1_sase', 'd1_seeded', 'subscan_map', 'acceptance',
              'acceptance_sase', 'repeatability', 'lenses', 'focus', 'trajectory_s1'):
        assert any(e['status'] in ('accepted', 'superseded') for e in d['ledger'][n]), n
    ami = folder / 'ami' / ('ami_constants_%s.json' % d['shift_id'])
    assert ami.exists()
    assert (Path(dry['root']) / 'mirror' / 'ami_constants_current.json').exists()


def test_dry_run_offsets_near_sim_truth(dry):
    s = dry['session']
    off = s.rec.accepted('dccm_offset')['offset_eV']
    assert abs(off - 1.3) < 0.3
    k = s.rec.accepted('k_offset')['windows'][0]['k_offset_dccm_eV']
    assert abs(k - 6.0) < 0.5


def test_attenuator_rule_in_dry_run(dry):
    """No attenuator write with the DCCM IN except the D76 move to 1 (D70, D76, D78)."""
    w = dry['session'].dev.world
    code = [r for r in w.att.log if r.get('source') == 'code']
    in_writes = [r for r in code if r.get('dccm_state') == 'IN']
    assert all(r['value'] >= 0.99 for r in in_writes), in_writes
    assert len(in_writes) <= 2
    assert not w.forbidden and not w.daq.step_calls


def _session(tmp_path, scenario='nominal', dccm='IN', beam='sase'):
    dev = Devices.simulated(scenario, dccm=dccm, beam=beam, results_home=str(tmp_path / 'home'))
    return steps.make_session(dev, 'DRYRUN20261204', tmp_path / 'results', ask=lambda p: 'yes',
                              printer=lambda *a, **k: None)


def test_dccm_out_lowers_att_before_removal_only(tmp_path):
    s = _session(tmp_path)
    t0 = s.dev.clock.time()
    r = steps.dccm_out(s, reason='test')
    assert r.passed
    w = s.dev.world
    low = [x for x in w.att.log if x['t'] >= t0 and x.get('source') == 'code']
    assert len(low) == 1 and low[0]['value'] <= 1e-2 and low[0]['dccm_state'] == 'IN'
    rem = [x for x in w.writes if x.get('kind') == 'remove']
    assert rem and rem[0]['t'] >= low[0]['t']
    # back in: D76 move to 1 at IN, no lowering
    t1 = s.dev.clock.time()
    r = steps.dccm_in(s)
    assert r.passed
    after = [x for x in w.att.log if x['t'] >= t1 and x.get('source') == 'code']
    assert all(x['value'] >= 0.99 for x in after)


def test_steps_with_dccm_in_write_no_attenuator(tmp_path):
    s = _session(tmp_path)
    w = s.dev.world
    n0 = len(w.att.log)
    steps.s7_k_offset(s)
    steps.dccm_test(s)
    steps.s3_crl_align(s, (4, 5, 6))
    code = [x for x in w.att.log[n0:] if x.get('source') == 'code']
    assert code == []


def test_ferricyanide_guard(tmp_path):
    s = _session(tmp_path, beam='seeded')
    steps.beam_mode(s, 'seeded')
    steps.set_sample(s, 'ferricyanide')
    with pytest.raises(GuardError) as e:
        steps.xanes(s)
    assert 'refuses ferricyanide until the acceptance scan has passed this shift' in str(e.value)
    r = steps.xanes(s, force=True, reason='test')
    assert any(x.get('setting') == 'forced:xanes' for x in s.rec.data['settings_log'])
    side = json.loads(open(s.rec.data['scans'][-1]['sidecar']).read())
    assert side['forced'] is True
    assert r.values['scans']


def test_s3_refuses_without_pp_block(tmp_path):
    s = _session(tmp_path, scenario='no_pp_block')
    with pytest.raises(GuardError) as e:
        steps.s3_crl_align(s, (4, 5, 6))
    assert 'PP_BLOCK' in str(e.value)
    r = steps.s3_crl_align(s, (4, 5, 6), force=True, reason='PI ruling (test)')
    assert r.name == 's3'


def test_s3_pink_test_refuses_dccm_in(tmp_path):
    s = _session(tmp_path)
    with pytest.raises(steps.StepError):
        steps.s3_crl_align(s, (4, 5, 6), test=True)


def test_e1_refuses_dccm_in(tmp_path):
    s = _session(tmp_path)
    with pytest.raises(steps.StepError):
        steps.e1_pink_foil(s)


def test_first_use_seed_absent(tmp_path):
    s = _session(tmp_path, scenario='no_set3')
    r = steps.first_use_seed(s)
    assert r.passed is None and 'SET3 absent' in r.text
    assert s.rec.data['first_use']['seed']['passed'] is None


def test_lens_ab_refuses(tmp_path):
    s = _session(tmp_path)
    with pytest.raises(steps.StepError) as e:
        steps.lens_ab(s)
    assert 'D79' in str(e.value)


def test_prefocus_in_refuses_s3_and_scans(tmp_path):
    s = _session(tmp_path)
    s.dev.world.tfs.prefocus_in = True
    with pytest.raises(steps.StepError) as e:
        steps.s3_crl_align(s, (4, 5, 6))
    assert 'D79' in str(e.value)
    with pytest.raises(steps.StepError):
        steps._require_no_prefocus(s, 'xanes')
    s.dev.world.tfs.prefocus_in = False
    steps._require_no_prefocus(s, 'xanes')


def test_s2_keeps_order(tmp_path):
    import inspect
    assert inspect.signature(steps.s2_dccm_walk).parameters['energies'].default == (7085.0, 7160.0, 7122.0)


def test_settings_refuse_unknown(tmp_path):
    s = _session(tmp_path)
    with pytest.raises(steps.StepError):
        steps.set_monitor(s, 'HXX')
    with pytest.raises(steps.StepError):
        steps.set_sample(s, 'fe_foil_ip')
    with pytest.raises(steps.StepError):
        steps.subscan_mode(s, 1, '')


def test_s3_external_records_refs_without_motion(tmp_path):
    dev = Devices.simulated('nominal', dccm='IN', beam='sase', att=1.0, results_home=str(tmp_path / 'home'))
    s = steps.make_session(dev, 'DRYRUN20261204', tmp_path / 'results', ask=lambda p: 'yes',
                           printer=lambda *a, **k: None)
    s.dev.world.tfs.insert_set((4, 5, 6))
    s.dev.clock.sleep(5.0)                 # sim PLC takes blade 11 out after the lens moves
    n0 = len(s.dev.world.writes)
    r = steps.s3_crl_align(s, (4, 5, 6), external=True)
    assert r.passed
    assert not [w for w in s.dev.world.writes[n0:] if w.get('kind') in ('motor', 'att')]
    with pytest.raises(steps.StepError):
        s.dev.world.tfs.remove_all()
        steps.s3_crl_align(s, (4, 5, 6), external=True)
