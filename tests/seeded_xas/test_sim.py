"""Simulated devices (02 11; 05 6.2 S1-S13; 02 T2.12)."""
import math

import numpy as np
import pytest

from core_helpers import sim
from mfx.seeded_xas import sim as sm
from mfx.seeded_xas.profile import MFX_PROFILE as P


def test_unknown_scenario_refused():
    with pytest.raises(ValueError):
        sm.SimWorld('no_such_fault')
    w = sm.SimWorld('drift+low_rate')
    assert {'drift', 'low_rate'} <= w.scenario


def test_no_hardware_imports_in_sim_source():
    import inspect
    src = inspect.getsource(sm)
    for mod in ('import epics', 'import ophyd', 'import pcdsdevices', 'import hutch_python',
                'from epics', 'from ophyd', 'from pcdsdevices', 'from hutch_python'):
        assert mod not in src


# ---------------------------------------------------------------- S1, S2 DCCM

def test_dccm_move_time_model():
    w = sm.SimWorld(dccm='IN')
    t0 = w.now()
    w.dccm.energy.move(7.1235, wait=True, timeout=30)
    assert w.now() - t0 == pytest.approx(1.0 + 0.4 * 1.5)
    t0 = w.now()
    w.dccm.energy.move(7.0485, wait=True, timeout=30)
    assert w.now() - t0 == pytest.approx(5.0)           # 75 eV sweep capped at 5 s


def test_dccm_error_and_forbidden_axes():
    w = sm.SimWorld('dccm_error', dccm='IN')
    with pytest.raises(RuntimeError):
        w.dccm.energy.move(7.11)
    w2 = sm.SimWorld()
    with pytest.raises(sm.SimError):
        w2.dccm.energy_with_vernier.move(7.11)
    with pytest.raises(sm.SimError):
        w2.dccm.energy_with_acr_status.move(7.11)
    assert len(w2.forbidden) == 2


def test_insertion_25s_and_faults():
    w = sm.SimWorld(dccm='OUT')
    w.dccm.insert()
    assert w.dccm.state() == 'MOVING'
    w.clock.sleep(24.9)
    assert w.dccm.state() == 'MOVING'
    w.clock.sleep(0.2)
    assert w.dccm.state() == 'IN'
    assert w.position('HXX', 'x') == pytest.approx(0.15, abs=0.03)      # 0.05 mm repointing
    w.dccm.remove()
    w.clock.sleep(26)
    assert w.dccm.state() == 'OUT'
    ws = sm.SimWorld('insert_short', dccm='OUT')
    ws.dccm.insert()
    ws.clock.sleep(100)
    assert ws.dccm.state() == 'MOVING'
    wl = sm.SimWorld('dccm_leaves_in', dccm='IN')
    wl.on_run_start()
    wl.clock.sleep(61)
    assert wl.dccm.state() == 'MOVING'
    assert sm.SimWorld('state_unreadable').dccm.state() is None


# ---------------------------------------------------------------- S3, S4 requests

def test_set1_readable_after_delay_and_ignored():
    w = sm.SimWorld()
    w.set1.put(7120.0)
    assert w.set1.get() == pytest.approx(7115.5)          # not yet readable (0.1-0.5 s)
    w.clock.sleep(0.5)
    assert w.set1.get() == pytest.approx(7120.0)
    wi = sm.SimWorld('set1_ignored')
    wi.set1.put(7120.0)
    wi.clock.sleep(1)
    assert wi.set1.get() == pytest.approx(7115.5)
    assert sm.SimWorld('vernier_offset').set1.get() == pytest.approx(7123.5)


def test_set2_ao805_timing():
    w = sm.SimWorld(seed=0)
    assert w.k.ao805() == 1
    w.k.put(7116.0)
    w.clock.sleep(0.31)
    assert w.k.ao805() == 0
    w.clock.sleep(30)
    assert w.k.ao805() == 1 and w.k.set2 == 7116.0
    n = len(w.k.puts)
    w.k.put(7116.02)                                       # within 0.05 eV: no toggle
    assert w.k.ao805() == 1 and len(w.k.puts) == n + 1
    nd = sm.SimWorld('k_never_done')
    nd.k.put(7116.0)
    nd.clock.sleep(1000)
    assert nd.k.ao805() == 0
    na = sm.SimWorld('k_no_ack')
    na.k.put(7116.0)
    na.clock.sleep(1)
    assert na.k.ao805() == 1


def test_set3_absent():
    w = sm.SimWorld('no_set3')
    assert not w.connected(P.seed_pv)
    with pytest.raises(sm.SimTimeout):
        w.set3.get()


def test_ref_pvs_never_written():
    w = sm.SimWorld()
    with pytest.raises(sm.SimError):
        w.put('MFX:USER:MCC:EPHOT:REF1', 7000.0)


# ---------------------------------------------------------------- S6 beam model, S7 monitors

def test_seeded_line_peaks_at_true_offset_on_15pct_pedestal():
    w = sm.SimWorld(dccm='IN', beam='seeded')
    w.dccm.energy.move(7.110)
    o = w.o_true(7110.0)
    vals = []
    for d in (-3.0, -0.55, 0.0, 0.55, 3.0):
        w.set1.put(7110.0 + o + d)
        w.clock.sleep(1.0)
        vals.append(w.transmission(w.now()))
    assert vals[2] == max(vals)
    assert vals[1] == pytest.approx(vals[3], rel=0.05)              # FWHM 1.1 eV
    assert vals[1] / vals[2] == pytest.approx(0.15 * 0.7 / vals[2] * w.params['a_seeded'] + 0.5, abs=0.15)
    assert vals[0] / vals[2] < 0.2                                  # pedestal ~15%


def test_sase_envelope_and_noise_per_1s_mean():
    w = sm.SimWorld(dccm='IN', beam='sase', seed=4)
    k = w.k.set2
    centre = k + w.params['k_offset_dccm']
    w.dccm.energy.move(centre / 1000.0)
    t_peak = w.transmission(w.now())
    w.dccm.energy.move((centre + 12.5) / 1000.0)
    assert w.transmission(w.now()) / t_peak == pytest.approx(0.5, abs=0.01)   # FWHM 25 eV
    rs = []
    for _ in range(400):
        m = w.mean(P.throughput_monitors['HXX'], P.gas_detector_pv, 1.0)
        rs.append(m['signal'] / m['norm'])
    assert np.std(rs) / np.mean(rs) == pytest.approx(0.05, abs=0.01)
    assert abs(m['n_signal'] - 10) <= 1


def test_monitors_attenuator_lens_and_foil_branch():
    w = sm.SimWorld(dccm='IN', beam='sase')
    t = w.now()
    hxx, dg1, dg2 = (w.monitor_value(n, t) for n in ('HXX', 'DG1', 'DG2'))
    w.att(0.1)
    assert w.monitor_value('DG1', w.now()) == pytest.approx(0.1 * dg1, rel=1e-6)
    assert w.monitor_value('HXX', w.now()) == pytest.approx(hxx, rel=1e-6)
    w.att(1.0)
    w.tfs.insert_set((4, 5, 6))
    w.clock.sleep(2)
    assert w.monitor_value('DG2', w.now()) == pytest.approx(0.196 * dg2, rel=1e-6)
    # Fe foil in the XRT branch: HXX/DG1 see no edge, the Zyla line does (D72)
    w.xrt.filter_move(87.0)                     # motor mode: degrees (review M8)
    assert w.monitor_value('HXX', w.now()) == pytest.approx(hxx, rel=1e-6)
    assert w.zyla.read(1)['total'] < 0.9 * 1e6 * w.transmission(w.now()) * w.gd(w.now())


def test_gd_dropout_window():
    w = sm.SimWorld('gd_dropout', dccm='IN')
    w.on_run_start()
    w.clock.sleep(35)
    assert w.gd(w.now()) < 0.02
    w.clock.sleep(20)
    assert w.gd(w.now()) == pytest.approx(2.0)


# ---------------------------------------------------------------- S9 XRT, S12 DAQ, S8 AMI

def test_xrt_filter_and_zyla_line():
    w = sm.SimWorld(dccm='IN')
    w.xrt.filter_move('Fe', wait=False)
    assert w.xrt.filter_position() == 'MOVING'
    w.clock.sleep(3.0)
    assert w.xrt.filter_position() == 'Fe'
    w.dccm.energy.move(7.1225)
    assert w.zyla.read(5)['px'] == pytest.approx(1024.0, abs=2.0)
    w.dccm.energy.move(7.1525)
    assert w.zyla.read(5)['px'] == pytest.approx(2024.0, abs=2.0)


def test_daq_refuses_pause_and_steps():
    w = sm.SimWorld()
    d = w.daq
    with pytest.raises(sm.SimError):
        d.setState('paused')
    for f in (d.beginStep, d.endStep, d.setTransition):
        with pytest.raises(sm.SimError):
            f()
    assert len(d.step_calls) == 4
    d.setState('configured')
    d.setRecord(True)
    d.setState('running')
    assert d.get_run() == 101 and d.getState() == 'running'


def test_daq_lost():
    w = sm.SimWorld('daq_lost')
    w.daq.setState('configured')
    w.daq.setState('running')
    w.clock.sleep(61)
    assert w.daq.getState() == 'configured'


def test_sim_ami_ladder_detection():
    w = sm.SimWorld(dccm='IN', beam='seeded')
    w.ami.configure('c', 's', 'd', 'o')
    w.dccm.energy.move(7.110)
    o = w.o_true(7110.0)
    w.set1.put(7110 + o - 3)                               # approach: no hold
    for i in range(5):
        w.set1.put(7110 + o - 2 + i)
        w.clock.sleep(2.0)
    w.clock.sleep(1.0)
    assert w.get('s') == 0                                  # latency not yet passed
    w.clock.sleep(1.5)
    assert w.get('s') == 1 and w.get('o') == 1
    assert w.get('c') == pytest.approx(7110 + o, abs=0.1) and w.get('d') == pytest.approx(7110.0)


# ---------------------------------------------------------------- S10, S13 TFS, attenuator, pulse picker

def _code_att_writes(w):
    return [x for x in w.att.log if x['source'] == 'code']


def test_blade11_during_lens_move():
    w = sm.SimWorld(dccm='IN')
    w.tfs.tfs_04.insert()
    assert w.att.blade11_in()
    assert w.att.position == pytest.approx(1e-3)
    w.clock.sleep(0.6)
    assert not w.att.blade11_in() and w.att.position == 1.0
    assert any(x['kind'] == 'plc' for x in w.writes)


def test_align_lenses_stub_pp_only_with_dccm_in(tmp_path):
    w = sm.SimWorld(dccm='IN')
    out = w.tfs.align_lenses((4, 5, 6), zip_dir=tmp_path)
    assert (tmp_path / out['zip'].split('/')[-1]).exists()
    assert w.tfs.inserted() == [4, 5, 6]
    assert all(x['value'] >= 1.0 for x in _code_att_writes(w))     # nothing below the start T
    # pulse picker closed before every lens move
    moves = [i for i, x in enumerate(w.writes) if x['target'].startswith('MFX:LENS:TFS')]
    for i in moves:
        prev = [x for x in w.writes[:i] if x.get('device') == 'pulse_picker']
        assert prev[-1]['value'] == 'CLOSED'


def test_align_att_and_pp_stuck():
    w = sm.SimWorld('align_att', dccm='IN')
    w.tfs.align_lenses((4,))
    assert any(x['value'] == 0.0 for x in _code_att_writes(w))
    ws = sm.SimWorld('pp_stuck', dccm='IN')
    with pytest.raises(RuntimeError) as e:
        ws.tfs.align_lenses((4,))
    assert 'not CLOSED' in str(e.value)
    assert ws.tfs.inserted() == []


def test_lens_minder_att_block_rule():
    w = sm.SimWorld(dccm='IN')
    out = w.tfs.lens_minder_correct((4,), att_block=None)
    assert out['block'] == 'pp' and out['moved']
    assert not any(x['value'] < 1.0 for x in _code_att_writes(w))
    wo = sm.SimWorld(dccm='OUT')
    out = wo.tfs.lens_minder_correct((4,), att_block=None)
    assert out['block'] == 'pp+att'
    assert any(x['value'] == 0.0 for x in _code_att_writes(wo))
    assert wo.att.T == 1.0                                          # restored
    ws = sm.SimWorld('pp_stuck', dccm='IN')
    out = ws.tfs.lens_minder_correct((4,), att_block=None)
    assert not out['moved'] and 'skipping' in out['note']


def test_att_log_records_dccm_state_and_stuck():
    w = sm.SimWorld('att_stuck', dccm='IN', att=1e-2)
    w.att(1.0)
    assert w.att.position == pytest.approx(0.5)
    rec = w.att.log[-1]
    assert rec['dccm_state'] == 'IN' and rec['before'] == pytest.approx(1e-2)


def test_ip_camera_waist_model():
    w = sm.SimWorld(dccm='IN')
    w.dccm.energy.move((7122.0 - 1.3) / 1000.0)
    cam = w.cameras['IP']
    zs = np.arange(150.0, 190.0, 1.0)
    fw = []
    for z in zs:
        w.tfs.translation.mv(z)
        fw.append(cam.grab(10)['fwhm_x'])
    assert zs[int(np.argmin(fw))] == pytest.approx(168.8 + 6.0, abs=1.0)


def test_elog_and_seer_motor():
    w = sm.SimWorld()
    w.elog.post('hello', tags='seeded_xas', run=3)
    assert w.elog.posts[-1]['msg'] == 'hello'
    w.put('MFX:USR:MMS:08', 2.0)
    assert w.get('MFX:USR:MMS:08.RBV') == 2.0
    with pytest.raises(sm.SimError):
        w.put('MFX:HRA:MMS:02', 1.0)


def test_blade11_stuck_leaves_picker_closed():
    w = sm.SimWorld('blade11_stuck', dccm='IN')
    with pytest.raises(RuntimeError) as e:
        w.tfs.align_lenses((4,))
    assert 'pulse picker left CLOSED' in str(e.value)
    assert w.pp.position == 'CLOSED'
