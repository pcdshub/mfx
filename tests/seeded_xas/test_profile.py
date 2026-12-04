"""Hutch profile (02 3; T0.1 part, 02 3.10 PV table)."""
import dataclasses
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from mfx.seeded_xas import profile as pr
from mfx.seeded_xas.profile import MFX_PROFILE, HutchProfile

P = MFX_PROFILE
REPO = Path(__file__).resolve().parents[2]


def test_pv_table_3_10():
    assert P.vernier_pv == 'MFX:USER:MCC:EPHOT:SET1'
    assert P.k_pv == 'MFX:USER:MCC:EPHOT:SET2'
    assert P.seed_pv == 'MFX:USER:MCC:EPHOT:SET3'
    assert P.k_done_pv == 'SIOC:SYS0:ML07:AO805' and P.k_done_value == 1
    assert P.ref_pvs_never_write == ('MFX:USER:MCC:EPHOT:REF1', 'MFX:USER:MCC:EPHOT:REF2')
    assert P.dccm_prefix == 'SP1L0:DCCM' and P.dccm_class == 'mfx.dccm.DCCM'
    assert P.dccm_state_rbv == 'SP1L0:DCCM:MMS:STATE:GET_RBV'
    assert P.dccm_energy_rbv == 'SP1L0:DCCM:CTC:CRYS:01:EstEnergy_RBV'
    assert P.dccm_energy2_rbv == 'SP1L0:DCCM:CTC:CRYS:02:EstEnergy_RBV'
    assert P.dccm_cmd == 'SP1L0:DCCM:CTC:CRYS:01:CmdkeV'
    assert P.dccm_move_timeout_s == 30.0 and P.dccm_insert_timeout_s == 60.0
    # Step 0 section 3: DG1/DG2 on the WAVE8v3 IOC (LIKELY, PI question on D24)
    assert P.throughput_monitors == {'HXX': 'HXX:DG1:BMMON:SUM', 'DG1': 'MFX:DG1:W8:01:SUM',
                                     'DG2': 'MFX:DG2:W8:01:SUM'}
    assert P.throughput_default == 'HXX' and P.i0_default == 'DG2'
    assert P.gas_detector_pv == 'GDET:FEE1:241:ENRC' and P.gd_min_mJ == 0.02
    assert P.never_use == 'MFX:DG1:BMMON:SUM'
    assert P.never_use not in P.throughput_monitors.values()
    assert P.xrt_filter_pv is None and P.xrt_filter_motor == 'STEP:XRT1:446' and P.xrt_foil_location == 'branch'
    assert P.xrt_park_eV == 7122.5 and P.xrt_window_eV == (7085.0, 7160.0)
    assert P.tfs_lenses_xanes == (4, 5, 6)
    assert P.seer['crystal'] == 'Ge(620)' and P.seer_crystal_motors == ()
    assert P.experiment == 'mfx102094727'
    assert P.vernier_limit_pv == 'SIOC:SYS0:ML01:CALC034'


def test_to_confirm_fields_are_none():
    assert P.yag_um_per_px == {'DG1': None, 'DG2': None, 'IP': None}
    assert P.xrt_fe_foil_position is None and P.xrt_foil_out_position is None
    assert P.ami_subscan_center_pv is None and P.ami_subscan_seq_pv is None
    assert P.ami_constants_mirror is None
    assert P.dccm_to_ip_m is None and P.vernier_rbv_pv is None


def test_step0_facts_filled():
    assert P.yag_cams['IP'] == 'MFX:ALV:09' and P.yag_cam_names['IP'] == 'Inline_Alvium'
    assert P.att_at2l0_trans_pv == 'AT2L0:CALC:SYS:ActualTransmission_RBV'
    assert P.att_mfx_trans_pv == 'MFX:ATT:COM:R_CUR'
    assert P.rowland_motors == {'x': 'MFX:SPEC:C6:X', 'rot': 'MFX:SPEC:C6:ROT', 'tilt': 'MFX:SPEC:C6:TILT'}
    assert P.seer_kapton_flag_pv == 'MFX:USR:ao1:4'
    assert P.jungfrau_alias == 'jungfrau' and P.seer_detector['daq_alias'] == 'epix100_1'
    assert P.xrt_exposure_pvs['gain'] == 'XRT:ZYLA:CAM:01:Gain_RBV'
    roots = [str(r) for r in P.results_roots()]
    assert roots[0] == '/sdf/data/lcls/ds/mfx/mfx102094727/results'
    assert roots[1] == '/sdf/home/m/mfxopr/seeded_xas/mfx102094727/results'
    assert [str(d) for d in P.fragment_dirs('20261204N')] == [
        '/sdf/data/lcls/ds/mfx/mfx102094727/results/shift_20261204N/calib/fragments']


def test_no_em3l0_fields():
    text = P.to_json_text().lower()
    assert 'em3l0' not in text


def test_frozen_and_flat_access():
    with pytest.raises(dataclasses.FrozenInstanceError):
        P.requests = None
    assert P.requests.vernier_pv == P.vernier_pv
    with pytest.raises(AttributeError):
        P.no_such_field
    p2 = P.with_changes(dccm_move_timeout_s=40.0, ami_constants_mirror='/tmp/x.json')
    assert p2.dccm_move_timeout_s == 40.0 and P.dccm_move_timeout_s == 30.0
    assert p2.ami_constants_mirror == '/tmp/x.json'


def test_validate_steps():
    assert P.validate('s9') == []          # MFX:ALV:09 (Step 0)
    assert P.with_changes(yag_cams={'DG1': 'a', 'DG2': 'b', 'IP': None}).validate('s9') == ['yag_cams[IP]']
    assert pr.validate(P, 's4') == ['xrt_fe_foil_position']
    assert set(P.validate('subscan_level2')) == {'ami_subscan_center_pv', 'ami_subscan_seq_pv',
                                                 'ami_subscan_dccm_pv', 'ami_subscan_ok_pv'}
    assert P.validate('rowland') == []
    assert P.with_changes(rowland_motors={}).validate('rowland') == ['rowland_motors']
    assert P.validate('unknown_step') == []
    p2 = P.with_changes(yag_cams={'DG1': 'a', 'DG2': 'b', 'IP': 'MFX:GIGE:X'})
    assert p2.validate('s9') == []


def test_to_json_sha256_and_roundtrip(tmp_path):
    path = tmp_path / 'shift_x' / P.hutch_json_name()
    sha = P.to_json(path)
    assert path.name == 'hutch_mfx.json'
    assert sha == hashlib.sha256(path.read_bytes()).hexdigest() == P.sha256()
    d = json.loads(path.read_text())
    assert d['requests']['vernier_pv'] == P.vernier_pv
    back = HutchProfile.load(path)
    assert back == P
    assert back.sha256() == sha


def test_tfs_model_z():
    assert pr.tfs_model_z(P, 7122.0) == pytest.approx(168.83, abs=0.01)
    assert pr.tfs_model_z(P, 7100.0) == pytest.approx(196.47)


def test_results_root():
    assert str(P.results_root_path()) == '/sdf/data/lcls/ds/mfx/mfx102094727/results'


def test_package_imports_without_hardware():
    code = ("import sys, warnings; warnings.simplefilter('error', DeprecationWarning);"
            "import mfx.seeded_xas as s;"
            "from mfx.seeded_xas import profile, devices, sim, requests, subscan, scan, fits;"
            "d = devices.Devices.simulated('nominal');"
            "bad = [m for m in sys.modules if m.split('.')[0] in "
            "('epics', 'ophyd', 'pcdsdevices', 'psdaq', 'hutch_python', 'p4p')];"
            "print(s.SEEDED_XAS_VERSION, bad); assert not bad, bad")
    r = subprocess.run([sys.executable, '-c', code], cwd=str(REPO), capture_output=True, text=True,
                       env={'PATH': '/usr/bin:/bin', 'EPICS_CA_AUTO_ADDR_LIST': 'NO',
                            'EPICS_CA_ADDR_LIST': '127.0.0.1', 'PYTHONPATH': str(REPO)})
    assert r.returncode == 0, r.stderr


def test_lazy_exports():
    import mfx.seeded_xas as s
    assert s.MFX_PROFILE is P
    assert s.log_parabola(1, 2, 1)[1]
    assert callable(s.edge_inflection)
    with pytest.raises(AttributeError):
        s.nothing_here
