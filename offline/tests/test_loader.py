"""PA-SC loader, clock, assignment, chain, PA2, PA1 on simulator points records + synthetic shots."""
import csv
import json

import numpy as np
import pytest

import synth
from conftest import SAMPLES, copy_record
from seeded_xas_analysis import assign as A
from seeded_xas_analysis import clock as K
from seeded_xas_analysis import io as IO
from seeded_xas_analysis import lags as L
from seeded_xas_analysis import points as P
from seeded_xas_analysis.common import run_common


def run(tmp_path, name='xanes_full', delta=0.03, shift_id=None, results=None, **kw):
    root = results or (tmp_path / 'results')
    c, j = copy_record(name, root, shift_id=shift_id)
    smd = tmp_path / 'smd.h5'
    synth.make_smd(c, smd, delta_s=delta, **kw)
    return run_common('mfx102094727', 101, smd_path=smd, results_root=root, out_dir=tmp_path / 'out')


# ------------------------------------------------------------------ reading

def test_every_row_kind_and_column_parsed():
    scan, _ = IO.p1()
    for name in ('xanes_full', 'xanes_map', 'sase', 'acceptance_seeded_start', 'acceptance_sase_end',
                 's4_dccm_foil_end'):
        rows = IO.read_points_csv(SAMPLES / name / 'run0101_points.csv')
        assert set(rows[0]) == set(scan.POINTS_COLUMNS)
        assert {r['kind'] for r in rows} <= set(scan.ROW_KINDS)
        side = IO.read_sidecar(SAMPLES / name / 'run0101_points.json')
        assert set(scan.SIDECAR_KEYS) <= set(side)
        assert side['kind'] in scan.KIND_BY_METHOD.values()
        assert P.analyses_for(P.dispatch_key(side))


def test_unknown_schema_refused(tmp_path):
    src = (SAMPLES / 'xanes_full' / 'run0101_points.csv').read_text()
    p = tmp_path / 'run0101_points.csv'
    p.write_text(src.replace('points-1.0', 'points-2.0'))
    with pytest.raises(IO.SchemaError):
        IO.read_points_csv(p)
    j = tmp_path / 'run0101_points.json'
    j.write_text(json.dumps({'schema_version': 'points-0.9'}))
    with pytest.raises(IO.SchemaError):
        IO.read_sidecar(j)


def test_overlapping_windows_refused():
    rows = IO.read_points_csv(SAMPLES / 'xanes_full' / 'run0101_points.csv')
    w = P.windows(rows)
    assert len(w) == 51 + 255
    dw = [r for r in rows if r['kind'] == 'dwell']
    dw[3]['t_dwell_end'] = dw[4]['t_dwell_start'] + 0.5
    with pytest.raises(IO.SchemaError):
        P.windows(rows)


def test_dispatch_keys_and_kind_check():
    assert P.dispatch_key({'kind': 's4_dccm_foil', 'when': 'end'}) == 's4_dccm_foil:end'
    assert P.analyses_for('s4_dccm_foil:end') == ['PA-S4e']
    assert P.dispatch_key({'kind': 'acceptance', 'mode': 'sase', 'when': 'start'}) == 'acceptance:sase:start'
    assert P.analyses_for('acceptance:sase:start')[0] == 'PA-D4S'
    assert P.check_kind({'kind': 'xanes', 'scan_id': '20261204N_xanes_003', 'shift_id': '20261204N'}) == []
    assert 'kind_scan_id_mismatch' in P.check_kind({'kind': 'xanes', 'scan_id': '20261204N_d3_subscan_map_001',
                                                    'shift_id': '20261204N'})
    assert 'unknown_method' in P.check_kind({'kind': 'spec_calib', 'scan_id': 'x_spec_calib_001', 'shift_id': 'x'})
    # every P1 kind has a dispatch entry
    for k in set(IO.kind_by_method().values()):
        side = {'kind': k, 'when': 'start', 'mode': 'seeded'}
        assert P.analyses_for(P.dispatch_key(side)) is not None, k


def test_legacy_reader(tmp_path):
    p = tmp_path / 'run0042_points.csv'
    with open(p, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=IO.LEGACY_COLUMNS)
        w.writeheader()
        t = 1.7e9
        for i in range(5):
            w.writerow(dict(run=42, step=0, point=i, k_target_eV=7115.5, dccm_eV=7100 + i, offset_eV=7.2,
                            t_k_write=t, t_dccm_start=t + 10 * i, t_dccm_done=t + 10 * i + 1,
                            t_dwell_start=t + 10 * i + 1.5, t_dwell_end=t + 10 * i + 8,
                            done_at_dwell_start=1, done_at_dwell_end=1, t_k_done=t + 5))
    rows, side = IO.read_legacy_points(p)
    kinds = [r['kind'] for r in rows]
    assert kinds.count('dwell') == 5 and kinds.count('dccm_move') == 5 and kinds.count('k_request') == 1
    assert len(P.windows(rows)) == 5
    assert [w['alias'] for w in P.writes(rows)].count('dccm_sp') == 5


# ------------------------------------------------------------------ clock and assignment

@pytest.mark.parametrize('delta', [0.03, -0.4, 0.7])
def test_clock_offset_recovered(tmp_path, delta):
    rd = run(tmp_path, delta=delta)
    c = rd.clock
    assert c['n_writes'] > 100
    # lower envelope: within one shot + the epicsArch sample latency above the truth
    assert delta - 0.01 <= c['delta_s'] <= delta + 0.03
    assert c['sigma_s'] == pytest.approx(0.05)
    assert 0.5 < c['p_hat_s'] < 1.2                     # ~ epicsArch period
    assert c['settle_n'] > 40 and c['settle_out_of_range'] == 0
    assert 'clock_wide' not in rd.tags and 'clock_fault' not in rd.tags
    assert rd.label['frac'] == 0.0


def test_clock_fault_tag(tmp_path):
    rd = run(tmp_path, delta=1.6)
    assert rd.clock['delta_s'] == pytest.approx(1.6, abs=0.04)
    assert 'clock_fault' in rd.tags


def test_assignment_and_edges(tmp_path):
    rd = run(tmp_path)
    st = rd.shot_table
    w = rd.windows
    inw = st['in_window'].astype(bool)
    t = rd.t_host[inw]
    j = st['win'][inw]
    assert np.all((t >= w.t0[j]) & (t < w.t1[j]))
    # ~120 Hz x 3 s dwell
    dw = [d for d in rd.window_table if d['kind'] == 'dwell']
    assert all(355 <= d['n_assigned'] <= 362 for d in dw)
    # edge guard sigma + 1 shot at each end: ~ 2 x (0.05 + 1/120) s x 120 Hz = 14 shots
    assert all(12 <= d['n_edge_dropped'] <= 16 for d in dw)
    # out-of-window shots keep the preceding row index
    out = ~inw
    assert np.all(st['row'][out][1:] >= 0)
    assert len(rd.retakes if hasattr(rd, 'retakes') else rd.qa['retakes']) == 0


def test_clock_wide_edge_drop():
    w = P.Windows(row=np.array([1]), kind=np.array(['dwell'], object), t0=np.array([0.0]),
                  t1=np.array([3.0]), point=np.array([0]), sub=np.array([0]), attempt=np.array([0]),
                  sentinel=np.array([False]), production=np.array([True]))
    t = np.arange(0, 3, 1 / 120)
    win = np.zeros(t.size, int)
    g = A.edge_guard(t, win, w, 0.3, 1 / 120)
    assert g['clock_wide'] and g['guard_s'] == 0.5
    assert g['edge_ok'].sum() == pytest.approx(240, abs=2)


def test_label_mismatch(tmp_path):
    root = tmp_path / 'results'
    c, j = copy_record('xanes_full', root)
    rows = list(csv.DictReader(open(c)))
    smd = tmp_path / 'smd.h5'
    synth.make_smd(c, smd, delta_s=0.03)
    import h5py
    # DCCM setpoint off by 0.3 eV during the 10th dwell -> that window mismatches
    rd0 = run_common('mfx102094727', 101, smd_path=smd, results_root=root, write=False)
    dw = [d for d in rd0.window_table if d['kind'] == 'dwell'][10]
    with h5py.File(smd, 'r+') as h:
        t = IO.daq_unix(h['timestamp'][()]) - rd0.clock['delta_s']
        v = h['epics/dccm_sp'][()]
        m = (t >= dw['t_start']) & (t < dw['t_end'])
        v[m] += 0.0003
        h['epics/dccm_sp'][...] = v
    rd = run_common('mfx102094727', 101, smd_path=smd, results_root=root, write=False)
    bad = [d for d in rd.window_table if d['label_mismatch']]
    assert [d['row'] for d in bad] == [dw['row']]
    assert rd.window_table[dw['win']]['n_v1'] == 0


def test_no_points_record(tmp_path):
    c, _ = copy_record('xanes_full', tmp_path / 'elsewhere')
    smd = tmp_path / 'smd.h5'
    synth.make_smd(c, smd)
    rd = run_common('mfx102094727', 101, smd_path=smd, results_root=tmp_path / 'results', write=False)
    assert 'no_points_record' in rd.tags
    assert rd.lags['monitors']           # PA2 still runs
    assert rd.flags['v1'].sum() == 0     # no window -> nothing in spectra


def test_partial_record(tmp_path):
    root = tmp_path / 'results'
    c, j = copy_record('xanes_full', root)
    lines = c.read_text().splitlines()
    c.write_text('\n'.join(lines[:200]) + '\n')
    smd = tmp_path / 'smd.h5'
    synth.make_smd(c, smd)
    rd = run_common('mfx102094727', 101, smd_path=smd, results_root=root, write=False)
    assert 'partial' in rd.tags


# ------------------------------------------------------------------ PA2

def test_lag_plus_one_on_dg1_flagged_and_corrected(tmp_path):
    rd = run(tmp_path, lag={'dg1': 1})
    m = {d['monitor']: d for d in rd.lags['monitors']}
    assert m['dg1']['alarm'] and m['dg1']['best_lag'] == 1
    assert m['dg1']['lag_shots'] == 1 and m['dg1']['lag_source'] == 'measured'
    assert not m['dg2']['alarm'] and m['dg2']['best_lag'] == 0
    assert any(t.startswith('lag_alarm:MfxDg1BmMon') for t in rd.tags)
    assert not rd.lags['jf_off']
    # after correction DG1 correlates with the JF at lag 0
    grp = rd.shot_table['win']
    r = L.lag_scan(rd.shots_corr['jf_line'], rd.shots_corr['dg1'], grp)
    assert r['best_lag'] == 0 and r['r0'] > 0.9


def test_dg1_dg2_same_lag_flags_jungfrau(tmp_path):
    rd = run(tmp_path, lag={'dg1': 1, 'dg2': 1, 'hxx': 1, 'gd': 1})
    assert rd.lags['jf_off'] and 'jungfrau_off' in rd.tags
    m = {d['monitor']: d for d in rd.lags['monitors']}
    assert m['dg1']['lag_shots'] == 0


def test_bykik_pedestal():
    rng = np.random.default_rng(0)
    n = 6000
    I = rng.gamma(4, .25, n)
    drops = np.zeros(n, bool)
    drops[60::120] = True
    I[drops] = 0
    mon = I + 0.01
    res = L.bykik(mon, drops)
    assert res['lag'] == 0 and res['decisive']
    assert res['pedestal'] == pytest.approx(0.01, abs=1e-6)
    res = L.bykik(L.shift(mon, -1), drops)     # recorded one event late
    assert res['lag'] == 1


# ------------------------------------------------------------------ calibration JSON, chain

def test_with_calibration_record(tmp_path, calib_record):
    sid, path, results = calib_record
    rec, probs = IO.load_calib(path)
    assert probs == []
    assert IO.dark_runs(rec) == {'jungfrau': 3, 'epix100': 4}
    assert IO.lag_alarms(rec, 101)[0]['monitor'] == 'MfxDg1BmMon'
    rd = run(tmp_path, shift_id=sid, results=results)
    assert rd.calib_problems == []
    assert rd.dccm_offset['value_eV'] == pytest.approx(1.42)
    assert rd.dccm_offset['source'] == 'live' and 'dccm_offset_live' in rd.tags
    assert rd.jungfrau['pedestal_check']['ok']
    assert 'lag_alarm_logged' in rd.tags
    assert rd.lag_alarms[0]['confirmed'] is False          # synthetic data has no lag
    dw = [d for d in rd.window_table if d['kind'] == 'dwell']
    assert dw[0]['e_real_eV'] == pytest.approx(dw[0]['e_dccm_eV'] + 1.42)
    assert rd.subscans and rd.subscans[0]['offset_real_eV'] is not None
    assert any(e['type'] == 'lag_alarm' for e in rd.qa['events'])


def test_calib_of_other_shift_not_used(tmp_path, calib_record):
    sid, path, results = calib_record
    root = tmp_path / 'r2'
    c, j = copy_record('xanes_full', root, shift_id='20261206D')
    smd = tmp_path / 'smd.h5'
    synth.make_smd(c, smd)
    rd = run_common('mfx102094727', 101, smd_path=smd, results_root=root, calib_path=path, write=False)
    assert rd.calib is None and 'calib_other_shift' in rd.tags
    assert rd.dccm_offset['value_eV'] is None


def test_chain_flags_and_counts(tmp_path):
    rd = run(tmp_path)
    f = rd.flags
    drops = rd.shots['ec162'] > 0
    assert not f['f5_i0'][drops].any()                  # BYKIK drops fail the I0 window
    assert (f['v2'] <= f['v1']).all()
    for d in rd.window_table:
        assert d['n_v1'] <= d['n_assigned'] and d['n_cum_f6_seeded'] == d['n_v1']
    assert f['f3_production'][rd.shot_table['subscan_index'] > 0].sum() == 0
    assert rd.filter_version


def test_gd_bypass(tmp_path):
    root = tmp_path / 'results'
    c, j = copy_record('xanes_full', root)
    smd = tmp_path / 'smd.h5'
    synth.make_smd(c, smd)
    import h5py
    with h5py.File(smd, 'r+') as h:
        h['gasdet/f11ENRC'][...] = 0.01                 # all below 0.02 mJ
    rd = run_common('mfx102094727', 101, smd_path=smd, results_root=root, write=False)
    assert 'gd_bypass' in rd.tags and rd.flags['bypass_gd'].all()


def test_outputs_written(tmp_path):
    rd = run(tmp_path)
    import h5py
    with h5py.File(rd.paths['shots_h5']) as h:
        assert h['shots/v2'].shape[0] == rd.shots['n']
        assert 'signals/dg2' in h and 'windows/n_v1' in h
    js = json.loads(open(rd.paths['common_json']).read())
    assert js['clock']['n_writes'] == rd.clock['n_writes']
    assert open(rd.paths['point_table']).readline().startswith('win,row,kind')


def test_map_and_sase_records(tmp_path):
    rd = run(tmp_path, name='xanes_map')
    assert any(d['sentinel'] for d in rd.window_table)
    assert rd.clock['n_writes'] > 20
    rd = run(tmp_path / 'b', name='sase')
    assert rd.kind == 'sase_xanes' and 'no_d1_levels' not in rd.tags


def test_latency_full_scan(tmp_path):
    rd = run(tmp_path)
    assert rd.shots['n'] > 80000
    assert rd.timing['total'] < 30


@pytest.mark.parametrize('name,key,first', [
    ('acceptance_seeded_start', 'acceptance:seeded:start', 'PA-D4'),
    ('acceptance_sase_end', 'acceptance:sase:end', 'PA-D4S'),
    ('s4_dccm_foil_end', 's4_dccm_foil:end', 'PA-S4e')])
def test_variants_dispatch(tmp_path, name, key, first):
    rd = run(tmp_path, name=name)
    assert rd.dispatch_key == key and rd.analyses[0] == first
    assert 'unknown_method' not in rd.tags and 'kind_scan_id_mismatch' not in rd.tags
    assert rd.clock['delta_s'] is not None
