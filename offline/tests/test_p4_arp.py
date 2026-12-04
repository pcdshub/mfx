"""P4: ARP job driver, fragments, PA-S4/S4e, PA-D4/D4S, PA-X1/X5-lite, PA-S7, PA-TT on simulator
points records + synthetic shots (truth: DCCM offset +1.3 eV, K offset on the DCCM axis +6.0 eV)."""
import csv
import json
import os
import stat
import sys
from pathlib import Path

import numpy as np
import pytest

import p4synth
from conftest import OFFLINE, copy_record

sys.path.insert(0, str(OFFLINE / 'arp'))
import seeded_xas_job as J                     # noqa: E402
from seeded_xas_analysis import fragments as FR  # noqa: E402
from seeded_xas_analysis import io as IO         # noqa: E402
from seeded_xas_analysis import elog as EL       # noqa: E402
from seeded_xas_analysis import pa_x1             # noqa: E402

SID = '20261204N'
EXP = 'mfx102094727'
QUIET = dict(printer=lambda *a, **k: None)


def seeded_env(points_csv, width=0.6, ped=0.1, shift=0.0):
    rows = list(csv.DictReader(open(points_csv)))
    sc = [(float(r['dccm_sp_eV']), float(r['subscan_offset_eV'])) for r in rows if r['kind'] == 'set_center']
    xs, ys = np.array(sc).T
    o = np.argsort(xs)
    xs, ys = xs[o], ys[o] + shift

    def f(e, v, k):
        return ped + np.exp(-0.5 * ((v - e - np.interp(e, xs, ys)) / width) ** 2)
    return f


def job(tmp_path, name, run=101, sase=None, herfd_kw=None, smd_kw=None, out=None, **side):
    hutch = tmp_path / 'hutch'
    c, j = copy_record(name, hutch, shift_id=SID, run=run, **side)
    smd = tmp_path / ('smd%04d.h5' % run)
    if sase == 'seeded':
        sase = seeded_env(c)
    p4synth.make(c, smd, sase=sase, herfd_kw=herfd_kw or dict(e0=7118.0, width=1.5), seed=run,
                 **(smd_kw or {}))
    out = out or (tmp_path / 'out')
    return J.run_job(EXP, run, points_root=hutch, out_root=out, smd_path=smd, n_boot=60, **QUIET), out


# ------------------------------------------------------------------ PA-S4

def test_s4_start_offset_and_fragment(tmp_path):
    rep, out = job(tmp_path, 's4_dccm_foil_end', when='start')
    a = rep['analyses']['PA-S4']
    assert rep['dispatch_key'] == 's4_dccm_foil:start'
    assert a['verdict'] == 'pass', a
    assert abs(a['offset_eV'] - 1.3) < max(3 * a['sigma_eV'], 0.02)
    assert 0 < a['sigma_eV'] <= 0.1
    p = FR.fragment_path(out, SID, 101, 'dccm_offset')
    assert str(p) in rep['fragments']
    fr = json.loads(p.read_text())
    _, calib = IO.p1()
    assert calib.validate_entry(fr, SID) == []
    assert fr['source'] == 'sd' and fr['normalization_option'] == 'xrt_line_over_hxx'
    assert os.stat(p).st_mode & stat.S_IROTH
    # P1 reads it the way x.cal_show does
    got = calib.list_fragments(p.parent, SID, name='dccm_offset')
    assert len(got) == 1 and abs(got[0]['value'] - a['offset_eV']) < 1e-9
    assert "x.cal_accept('dccm_offset', source='sd')" in rep['summary']
    assert 'DCCM offset = 7111.2 eV minus the DCCM readback at the inflection' in rep['summary']
    # sd file and text summary
    assert Path(rep['sd_file']).name == 'run0101_s4_dccm_foil.json'
    assert Path(rep['summary_file']).exists()
    assert rep['elog']['dry_run'] and not rep['elog']['posted']


def test_s4e_writes_no_dccm_offset_fragment(tmp_path):
    rep, out = job(tmp_path, 's4_dccm_foil_end')
    assert rep['dispatch_key'] == 's4_dccm_foil:end'
    a = rep['analyses']['PA-S4e']
    assert abs(a['offset_eV'] - 1.3) < 0.05
    assert not FR.fragment_path(out, SID, 101, 'dccm_offset').exists()
    assert not any('dccm_offset' in Path(f).name for f in rep['fragments'])
    assert 'S4e' in rep['summary'] and 'drift_eV' in a


def test_s4_offset_alarm_beyond_5_eV(tmp_path, monkeypatch):
    monkeypatch.setattr(p4synth, 'DCCM_OFFSET', -5.8)       # edge moves up by 7.1 eV on the DCCM axis
    rep, _ = job(tmp_path, 's4_dccm_foil_end', when='start')
    a = rep['analyses']['PA-S4']
    # edge at 7117 DCCM is inside the 7100-7120 grid; offset -5.8 -> alarm
    assert a['verdict'] == 'fail' and any('> 5 eV' in f for f in a['fails'])


# ------------------------------------------------------------------ PA-D4

def test_acceptance_seeded_reference_and_checks(tmp_path):
    rep, out = job(tmp_path, 'acceptance_seeded_start', sase='seeded')
    a = rep['analyses']['PA-D4']
    v = {k: c['verdict'] for k, c in a['checks'].items()}
    assert v['points_complete'] == 'pass' and v['subscan_fitted'] == 'pass'
    assert v['lag0'] == 'pass' and v['edge_jump'] == 'pass' and v['roi_steps'] == 'pass', v
    assert v['time_per_point'] == 'pass'
    assert v['throughput'] == 'pending' and v['trajectory'] == 'pending'     # no calib JSON offline
    assert all(c['source'] == 'ARP' for c in a['checks'].values())
    assert a['is_reference'] and a['edge_jump_ref_scan_id'] == a['scan_id']
    fr = json.loads(FR.fragment_path(out, SID, 101, 'acceptance').read_text())
    for k in ('edge_jump', 'edge_jump_sigma', 'edge_jump_ref_scan_id', 'checks', 'verdict', 'scan_id', 'when'):
        assert k in fr
    # P1's AMI constants writer finds it as the D53 reference (acceptance_ref_jump source)
    from mfx.seeded_xas import amiconst
    ref = amiconst.find_ref_fragment(FR.shift_dir(out, SID) / 'calib' / 'fragments', SID)
    assert ref is not None and ref['_run'] == 101 and abs(ref['edge_jump'] - a['edge_jump']) < 1e-6 * a['edge_jump']
    assert a['inflection_real_eV'] is not None and a['minus_7111p2_eV'] is not None


@pytest.mark.parametrize('rel,verdict', [(0.45, 'fail'), (0.55, 'pass')])
def test_acceptance_d53_relative_rule(tmp_path, rel, verdict):
    out = tmp_path / 'out'
    r1, _ = job(tmp_path, 'acceptance_sase_end', run=101, out=out, when='start')
    assert r1['analyses']['PA-D4S']['is_reference']
    j1 = r1['analyses']['PA-D4S']['edge_jump']
    r2, _ = job(tmp_path, 'acceptance_sase_end', run=102, out=out,
                herfd_kw=dict(e0=7118.0, width=1.5, jump=rel), smd_kw=dict())
    a = r2['analyses']['PA-D4S']
    assert a['ref_run'] == 101
    c = a['checks']['edge_jump']
    assert c['verdict'] == verdict, (c, a['edge_jump'] / j1)
    assert not a['is_reference'] and a['edge_jump_ref_scan_id'] == r1['analyses']['PA-D4S']['scan_id']


@pytest.mark.parametrize('n_sigma,verdict', [(9.0, 'fail'), (11.0, 'pass')])
def test_d53_first_scan_sigma_rule(n_sigma, verdict):
    """02 T2.27 points through the same edge_jump + jump_rule PA-D4 calls."""
    from mfx.seeded_xas import acceptance as acc
    e = np.linspace(7085, 7160, 51)
    pre = (e <= 7109)
    rng = np.random.default_rng(3)
    noise = rng.normal(0, 1, pre.sum())
    noise = (noise - noise.mean())
    a, b = np.polyfit(e[pre] - 7150, noise, 1)
    noise = noise - (a * (e[pre] - 7150) + b)
    noise /= np.sqrt(np.sum(noise ** 2) / (pre.sum() - 2))
    mu = np.where(e >= 7130, n_sigma * 0.01, 0.0)
    mu[pre] = 0.01 * noise
    ej = acc.edge_jump(e, mu)
    assert abs(ej['jump'] / ej['sigma'] - n_sigma) < 1e-6
    assert acc.jump_rule(ej['jump'], ej['sigma'])['verdict'] == verdict


def test_acceptance_injected_lag_fails_only_lag0(tmp_path):
    rep, _ = job(tmp_path, 'acceptance_seeded_start', sase='seeded', smd_kw=dict(lag={'dg2': 1}))
    a = rep['analyses']['PA-D4']
    failed = [k for k, c in a['checks'].items() if c['verdict'] == 'fail']
    assert failed == ['lag0'], a['checks']['lag0']


def test_acceptance_injected_abort_fails_points_complete(tmp_path):
    rep, _ = job(tmp_path, 'acceptance_seeded_start', sase='seeded', status='aborted')
    a = rep['analyses']['PA-D4']
    failed = [k for k, c in a['checks'].items() if c['verdict'] == 'fail']
    assert failed == ['points_complete']


# ------------------------------------------------------------------ PA-X1 / X5-lite

def test_xanes_reduction_normalisation_and_merge(tmp_path):
    out = tmp_path / 'out'
    r1, _ = job(tmp_path, 'xanes_full', run=101, sase='seeded', out=out)
    r2, _ = job(tmp_path, 'xanes_full', run=102, sase='seeded', out=out)
    a1, a2 = r1['analyses']['PA-X1'], r2['analyses']['PA-X1']
    assert len(a1['points']) == 51 and a1['retakes'] == []
    n1 = a1['normalised']['dg2']
    assert n1['ok'] and n1['noise_rms'] > 0
    # normalised post-edge ~ 1, pre-edge ~ 0
    e = np.array([p['e_real_eV'] for p in a1['points']])
    nm = np.array(n1['norm'])
    assert abs(np.mean(nm[e > 7145]) - 1) < 0.05 and abs(np.mean(nm[e < 7100])) < 0.05
    assert a2['merge']['runs'] == [101, 102] and a2['merge']['n_scans'] == 2
    m = a2['merge']['normalised']['noise_rms']
    assert m < n1['noise_rms'] * 0.85            # ~ 1/sqrt(2)
    assert 'merge of 2 scans' in r2['summary']
    # E_real from the sidecar placement offset when no dccm_offset is accepted (flagged)
    assert a1['e_real_source'] == 'sidecar_placement'


def test_x5_normalise_unit():
    e = np.linspace(7085, 7160, 76)
    mu = 0.2 + 0.001 * (e - 7085) + 2.0 * (e > 7124)
    n = pa_x1.normalise(e, mu, np.full_like(e, 0.018))
    assert n['ok'] and abs(n['edge_step'] - 2.0) < 1e-6
    assert abs(n['noise_rms'] - 0.009) < 1e-9 and n['noise_ok']


# ------------------------------------------------------------------ PA-TT

def test_subscan_table_matches_live(tmp_path):
    rep, _ = job(tmp_path, 'acceptance_seeded_start', sase='seeded')
    t = rep['analyses']['PA-TT']
    assert t['n'] == 51 and t['n_ok'] == 51
    assert t['live_minus_sd_rms_eV'] < 0.05
    row = t['table'][5]
    assert row['offset_sp_eV'] is not None and row['offset_rbv_eV'] is not None and row['sigma_eV'] > 0


def test_subscan_offline_shift_flagged(tmp_path):
    """true peak 0.3 eV away from the live centre -> every live-vs-sd flag fires."""
    hutch = tmp_path / 'hutch'
    c, _ = copy_record('acceptance_seeded_start', hutch, shift_id=SID)
    smd = tmp_path / 'smd.h5'
    p4synth.make(c, smd, sase=seeded_env(c, shift=0.3))
    rep = J.run_job(EXP, 101, points_root=hutch, out_root=tmp_path / 'out', smd_path=smd, n_boot=0, **QUIET)
    t = rep['analyses']['PA-TT']
    assert t['n_flag_live'] >= 45


# ------------------------------------------------------------------ PA-S7

@pytest.mark.parametrize('gain', [1.0, 1.05])
def test_s7_k_offset_v8_gain_not_measured(tmp_path, gain):
    hutch = tmp_path / 'hutch'
    c, _ = p4synth.write_s7_record(hutch, shift_id=SID, set1=7122.5)
    smd = tmp_path / 'smd.h5'
    p4synth.make(c, smd, sase=p4synth.s7_env(k_offset=6.0, gain=gain), xrt=False)
    rep = J.run_job(EXP, 101, points_root=hutch, out_root=tmp_path / 'out', smd_path=smd, **QUIET)
    a = rep['analyses']['PA-S7']
    assert a['verdict'] == 'pass', a['fails']
    assert abs(a['k_offset_dccm_eV'] - 6.0) < 0.5
    assert not a['vernier_gain_measured'] and a['vernier_gain'] == 1.0
    assert any('|v| = 8.0 eV' in f for f in a['flags'])
    fr = json.loads(FR.fragment_path(tmp_path / 'out', SID, 101, 'k_offset').read_text())
    _, calib = IO.p1()
    assert calib.validate_entry(fr, SID) == []
    assert calib.bounds('k_offset', fr)[0] == []
    assert fr['windows'][0]['fwhm_eV'] == pytest.approx(20.0, abs=1.5)


# ------------------------------------------------------------------ driver robustness

def test_no_points_record_pa1_only(tmp_path):
    c, _ = copy_record('xanes_full', tmp_path / 'other', shift_id=SID)
    smd = tmp_path / 'smd.h5'
    p4synth.make(c, smd)
    rep = J.run_job(EXP, 101, points_root=tmp_path / 'hutch_empty', out_root=tmp_path / 'out', smd_path=smd,
                    **QUIET)
    assert 'no_points_record' in rep['tags'] and rep['fragments'] == []


def test_missing_smalldata_fails_cleanly(tmp_path):
    rep = J.run_job(EXP, 101, points_root=tmp_path, out_root=tmp_path / 'out', smd_path=tmp_path / 'none.h5',
                    **QUIET)
    assert rep['fails'] and 'smalldata' in rep['fails'][0]


def test_analysis_crash_is_contained(tmp_path, monkeypatch):
    from seeded_xas_analysis import pa_s4

    def boom(rd, **kw):
        raise RuntimeError('boom')
    monkeypatch.setattr(pa_s4, 'analyse', boom)
    rep, _ = job(tmp_path, 's4_dccm_foil_end', when='start')
    assert any('PA-S4 crashed' in f for f in rep['fails'])
    assert rep['sd_file'] and Path(rep['sd_file']).exists()


def test_fragment_refused_by_validator(tmp_path):
    e = FR.make_entry('dccm_offset', 1.0, 'eV', SID, 5, sigma=0.01)
    e['t_utc'] = 'yesterday'
    with pytest.raises(FR.FragmentError):
        FR.write_fragment(tmp_path, e, 5)
    with pytest.raises(FR.FragmentError):
        FR.write_fragment(tmp_path, FR.make_entry('acceptance_ref_jump', 1.0, '-', SID, 5, sigma=0.1), 5)


def test_s8_lags_fragment(tmp_path):
    rep, out = job(tmp_path, 'acceptance_seeded_start', sase='seeded')
    # same loader output, relabelled as an S8 run
    hutch = tmp_path / 'hutch8'
    c, _ = copy_record('acceptance_seeded_start', hutch, shift_id=SID, run=103, kind='s8_lag_test')
    smd = tmp_path / 's8.h5'
    p4synth.make(c, smd, sase=seeded_env(c))
    rep = J.run_job(EXP, 103, points_root=hutch, out_root=out, smd_path=smd, **QUIET)
    p = FR.fragment_path(out, SID, 103, 'lags')
    fr = json.loads(p.read_text())
    assert {m['bld_name'] for m in fr['monitors']} >= {'MfxDg1BmMon', 'MfxDg2BmMon'}


def test_cli_dry_run(tmp_path, capsys):
    hutch = tmp_path / 'hutch'
    c, _ = copy_record('s4_dccm_foil_end', hutch, shift_id=SID, when='start')
    smd = tmp_path / 'smd.h5'
    p4synth.make(c, smd)
    rc = J.main(['--run', '101', '--points-root', str(hutch), '--out-root', str(tmp_path / 'out'),
                 '--smd', str(smd), '--n-boot', '20'])
    o = capsys.readouterr().out
    assert rc == 0 and '[eLog DRY RUN]' in o and 'DCCM offset' in o


def test_elog_post_default_is_dry_run():
    msgs = []
    r = EL.post(EXP, 'text', step='S4', run=1, printer=msgs.append)
    assert r['dry_run'] and not r['posted'] and 'DRY RUN' in msgs[0]
    assert EL.counters([['a', 1]], post=False) is False


# ------------------------------------------------------------------ PA-D3, PA-R, PA-D1

def test_d3_subscan_map_fragment(tmp_path):
    rep, out = job(tmp_path, 'xanes_full', sase='seeded', kind='d3_subscan_map')
    assert rep['dispatch_key'] == 'd3_subscan_map'
    a = rep['analyses']['PA-D3']
    assert a['verdict'] == 'pass' and a['n_ok'] == 51
    assert abs(a['fixed_fwhm_eV'] - 2.3548 * 0.6) < 0.15          # synthetic seeded line sigma 0.6 eV
    assert a['smooth_model']['deg'] in (1, 2, 3)
    fr = json.loads(FR.fragment_path(out, SID, 101, 'subscan_map').read_text())
    _, calib = IO.p1()
    assert calib.validate_entry(fr, SID) == []
    assert len(fr['d3']) == 51 and fr['usable_band'][0]['lo_eV'] is not None


def test_repeatability_after_second_start_acceptance(tmp_path):
    out = tmp_path / 'out'
    job(tmp_path, 'acceptance_seeded_start', run=101, sase='seeded', out=out)
    rep, _ = job(tmp_path, 'acceptance_seeded_start', run=102, sase='seeded', out=out)
    r = rep['analyses']['PA-R']
    assert r['n_common'] == 51 and r['rms_eV'] < 0.15 and r['runs'] == [101, 102]
    fr = json.loads(FR.fragment_path(out, SID, 102, 'repeatability').read_text())
    assert fr['map_mode_allowed'] is False and fr['verdict'] in ('pass', 'fail')


def test_d1_sase_then_seeded(tmp_path):
    out = tmp_path / 'out'
    r1, _ = job(tmp_path, 'sase', run=101, out=out, kind='d1_sase')
    a = r1['analyses']['PA-D1S']
    assert a['live_unit_scale'] and all(d['ok'] and d['t_sase'] > 0 and d['gamma_M'] > 1 for d in a['d1'])
    fr = json.loads(FR.fragment_path(out, SID, 101, 'd1_sase').read_text())
    _, calib = IO.p1()
    assert calib.validate_entry(fr, SID) == [] and calib.bounds('d1_sase', fr)[0] == []
    r2, _ = job(tmp_path, 'acceptance_seeded_start', run=102, out=out, sase='seeded', kind='d1_seeded')
    b = r2['analyses']['PA-D1']
    assert all(d.get('ratio') is not None for d in b['d1'] if d.get('ok'))
    low = any(d['ratio'] < 1.5 for d in b['d1'] if d.get('ok'))
    assert (b['verdict'] == 'fail') == low
    assert ('call ACR' in ' '.join(b['flags'])) == low


def test_s4_pa_q_against_live_value(tmp_path, calib_record):
    sid, latest, root = calib_record
    c, _ = copy_record('s4_dccm_foil_end', root, shift_id=sid, when='start')
    smd = tmp_path / 'smd.h5'
    p4synth.make(c, smd)
    rep = J.run_job(EXP, 101, points_root=root, out_root=tmp_path / 'out', smd_path=smd, n_boot=40, **QUIET)
    a = rep['analyses']['PA-S4']
    q = a['pa_q']
    assert q['limit_eV'] == 0.05 and abs(q['live_minus_sd_eV'] - (q['live_eV'] - a['offset_eV'])) < 1e-12
    assert 'PA-Q live' in rep['summary']
    assert rep['pa_v']['n_used'] == 0


# ------------------------------------------------------------------ PA-S5/S6

def _s6(tmp_path, name, **side):
    hutch = tmp_path / 'hutch'
    c, _ = copy_record(name, hutch, shift_id=SID, kind='s6_spec_maps', **side)
    smd = tmp_path / 's6.h5'
    p4synth.make(c, smd, rate=20.0)
    p4synth.add_projections(c, smd)
    out = tmp_path / 'out'
    return J.run_job(EXP, 101, points_root=hutch, out_root=out, smd_path=smd, **QUIET), out


def test_s6_xrt_and_seer_maps(tmp_path):
    rep, out = _s6(tmp_path, 'sase', sample='none')
    a = rep['analyses']['PA-S5/S6']
    x, s = a['xrt'], a['seer']
    assert x['verdict'] == 'pass', x
    assert abs(x['c1_eV_per_px'] - 0.03) < 3e-4 and abs(x['c0_dccm_eV'] - 7078.0) < 0.2
    assert s['verdict'] == 'pass', s
    assert np.allclose(s['coef'], [7070.0, 0.15, 1e-5], rtol=0, atol=[0.3, 3e-3, 5e-6])
    assert s['coverage']['ok'] and 'SEER not aligned this shift' in a['flags']
    names = sorted(Path(f).name for f in rep['fragments'])
    assert names == ['run0101_clock.json', 'run0101_seer_map.json', 'run0101_seer_transmission_ref.json',
                     'run0101_xrt_map.json']
    _, calib = IO.p1()
    for f in rep['fragments']:
        assert calib.validate_entry(json.loads(Path(f).read_text()), SID) == []


def test_s6_seeded_only_writes_no_map(tmp_path):
    rep, out = _s6(tmp_path, 'acceptance_seeded_start')
    a = rep['analyses']['PA-S5/S6']
    assert a['verdict'] == 'no_sase' and 'no SASE points' in rep['summary']
    assert not any(n in Path(f).name for f in rep['fragments'] for n in ('xrt_map', 'seer_map'))


# ------------------------------------------------------------------ PA-C1 / PA-B

def test_brief_and_c1(tmp_path, calib_record):
    from seeded_xas_analysis import pa_b
    sid, latest, root = calib_record
    out = tmp_path / 'out'
    for run, name, kw in ((101, 's4_dccm_foil_end', dict(when='start')), (102, 'xanes_full', {}),
                          (103, 'xanes_full', {})):
        c, _ = copy_record(name, root, shift_id=sid, run=run, **kw)
        smd = tmp_path / ('b%d.h5' % run)
        p4synth.make(c, smd, sase=seeded_env(c) if 'xanes' in name else None, seed=run,
                     herfd_kw=dict(e0=7118.0, width=1.5))
        J.run_job(EXP, run, points_root=root, out_root=out, smd_path=smd, n_boot=20, **QUIET)
    assert (FR.shift_dir(out, sid) / 'sd' / ('merge_%s.json' % sid)).exists()
    b = pa_b.brief(sid, root, out)
    t = b['text']
    for k in range(1, 10):
        assert '## (%d)' % k in t
    assert 'xanes: 2 scans, merged noise' in t
    assert 'dccm_offset:' in t and 'DCCM offset start' in t
    c1 = b['pa_c1']
    assert c1['calib_path'].endswith('_latest.json') and not c1['final']
    assert [p for p in c1['problems'] if 'not written yet' not in p] == []
    assert len(c1['runs']) == 3
    rc = pa_b.main(['--shift', sid, '--points-root', str(root), '--out-root', str(out)])
    assert rc == 0 and (FR.shift_dir(out, sid) / 'sd' / ('brief_%s.md' % sid)).exists()
