"""
Simulated shift calibration record for tests and the sample AMI constants
file (P3). Values are plausible 12/4 numbers, not measurements.
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfx.seeded_xas import calib  # noqa: E402

SID = '20261204N'


class FakeClock:
    """Monotone fake clock (epoch seconds)."""

    def __init__(self, t0):
        self.t = float(t0)

    def __call__(self):
        self.t += 1.0
        return self.t


def t_local(s):
    """Epoch seconds of a local US/Pacific 'YYYY-mm-dd HH:MM'."""
    return calib.to_local(s).timestamp()


def write_fragment(shift_dir, run_no, name, **fields):
    """Write an ARP-style sd fragment (02 entry schema, source='sd')."""
    ent = {
        'id': 'sd-%s-run%04d' % (name, run_no), 'name': name, 'value': fields.pop('value', None),
        'sigma': fields.pop('sigma', None), 'sigma_reason': fields.pop('sigma_reason', None), 'n': None,
        'unit': fields.pop('unit', '-'), 'source': 'sd', 'status': 'pending',
        'method': fields.pop('method', {'version': 'PA-test'}), 'runs': [{'run': run_no}],
        't_utc': fields.pop('t_utc', '2026-12-05T04:00:00.000Z'),
        'shift_id': fields.pop('shift_id', SID), 'conditions': {},
    }
    ent.update(fields)
    p = calib.fragment_path(shift_dir, run_no, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(ent, indent=1))
    return p


def build_sample_record(shift_dir, shift_id=SID, full=True, printer=lambda *a, **k: None):
    """A record as it stands mid-shift: every 12/4 constant accepted."""
    clk = FakeClock(t_local('2026-12-04 19:00'))
    rec = calib.CalibrationRecord.open(shift_dir, shift_id, clock=clk, printer=printer)
    A = lambda name: rec.accept(name, by='sim')       # noqa: E731
    rec.log_note('DARK jungfrau run 3')
    rec.log_note('DARK epix100 run 4')
    rec.propose('dccm_offset', 1.42, 'eV', sigma=0.03, method={'fit_form': 'gauss+lin on dmu/dE'},
                runs=[{'run': 12}], offset_eV=1.42, inflection_dccm_eV=7109.78,
                normalization_option='xrt_line_over_hxx')
    rec.propose('k_offset', 6.1, 'eV', sigma=0.2, method={'fit_form': 'fit_peak'}, runs=[{'run': 10}],
                windows=[{'k_req_eV': 7115.5, 'approach': 'up', 'set1_eV': 7115.5, 'vernier_offset_eV': 0.0,
                          'centre_dccm_eV': 7120.18, 'k_offset_dccm_eV': 4.68, 'fwhm_eV': 22.0, 'sigma': 0.2,
                          'run': 10}],
                vernier_gain=1.0, vernier_gain_measured=False)
    A('k_offset')
    A('dccm_offset')
    rec.propose('d1_sase', 'see d1', '-', sigma_reason='per-energy cv in d1', runs=[{'run': 14}],
                d1=[{'e_real_eV': 7090.0, 't_sase': 0.012, 'cv_sase': 0.21, 'att_at2l0': 1.0},
                    {'e_real_eV': 7122.0, 't_sase': 0.031, 'cv_sase': 0.18, 'att_at2l0': 1.0},
                    {'e_real_eV': 7155.0, 't_sase': 0.014, 'cv_sase': 0.22, 'att_at2l0': 1.0}])
    A('d1_sase')
    if not full:
        return rec
    rec.propose('trajectory_s1', 'see wave8_xy_mm', 'mm', sigma_reason='single frame set', runs=[{'run': 16}],
                yag_px={'DG1': [512.0, 480.0], 'DG2': [600.0, 410.0]},
                wave8_xy_mm={'HXX': [0.012, -0.034], 'DG1': [0.101, 0.054], 'DG2': [-0.020, 0.077]},
                dccm_state='IN', lenses_in=[])
    A('trajectory_s1')
    rec.propose('lenses', 0.19, '-', sigma=0.01, runs=[{'run': 18}], lens_set='04,05,06', t_meas=0.19,
                t_model=0.196, ref_lenses_in={'dg2_yag_px': [604.0, 415.0],
                                              'wave8_xy_mm': {'HXX': [0.012, -0.034], 'DG1': [0.1, 0.05],
                                                              'DG2': [0.31, 0.08]},
                                              'e_real_eV': 7122.0, 'lens_set': '04,05,06'})
    A('lenses')
    rec.propose('focus', 170.2, 'mm', sigma=1.0, runs=[{'run': 19}], lens_set='04,05,06', energy_eV=7122.0,
                best_z_mm=170.2, model_z_mm=168.8, offset_mm=1.4,
                ref_lenses_in={'ip_yag_px': [640.0, 512.0], 'wave8_xy_mm': {}, 'tfs_z_mm': 170.2,
                               'e_real_eV': 7122.0})
    A('focus')
    rec.propose('seer_positions', 'ge620_%s' % shift_id, '-', sigma_reason='positions', runs=[],
                positions_tag='ge620_%s' % shift_id, parker_rbv={'z': 12.345, 'y': -3.21},
                crystal_motor_rbv={}, roi=[100, 620], kapton_flag='in')
    A('seer_positions')
    rec.propose('xrt_position', 1010.0, 'px', sigma=2.0, runs=[], px={'7085': 210.0, '7160': 1880.0},
                target_col_px=1024.0, arm_rbv={'th': 1.0, 'tth': 2.0, 'dist': 3.0, 'camy': 4.0})
    A('xrt_position')
    rec.propose('xrt_map', 0.0445, 'eV/px', sigma=0.0002, runs=[{'run': 21}], crystal='Si(400)',
                c0_dccm_eV=7076.3, c1_eV_per_px=0.0445, resid_rms_px=0.6, resid_rms_eV=0.03,
                px_at_7111p2=752.0, target_col_px=1024.0,
                arm_rbv={'th': 44.1, 'tth': 88.2, 'dist': 410.0, 'camy': 12.0}, tracking_mode='parked',
                hxx_ref_xy_mm=[0.012, -0.034], beam_mode='sase', n_points_used=16, run=21)
    A('xrt_map')
    rec.propose('d1_seeded', 'see d1', '-', sigma_reason='per-energy cv', runs=[{'run': 30}],
                d1=[{'e_real_eV': 7090.0, 't_seeded': 0.030, 'ratio': 2.5, 'cv_seeded': 0.3, 'subscan_offset_eV': -0.4},
                    {'e_real_eV': 7122.0, 't_seeded': 0.080, 'ratio': 2.6, 'cv_seeded': 0.3, 'subscan_offset_eV': -0.2},
                    {'e_real_eV': 7155.0, 't_seeded': 0.033, 'ratio': 2.4, 'cv_seeded': 0.3, 'subscan_offset_eV': 0.1}])
    A('d1_seeded')
    rec.propose('subscan_map', 'see d3', 'eV', sigma_reason='per-point sigma in d3', runs=[{'run': 31}],
                d3=[{'e_dccm_eV': 7083.6 + 10 * i, 'e_real_eV': 7085.0 + 10 * i, 'offset_eV': -0.4 + 0.07 * i,
                     'sigma': 0.05, 'amp': 1.0, 'fwhm_eV': 1.1, 'ok': True} for i in range(8)],
                smooth_model={'deg': 1, 'coef': [0.07, -0.4]}, fixed_fwhm_eV=1.1,
                usable_band=[{'k_window': 0, 'lo_eV': 7085.0, 'hi_eV': 7160.0, 'asym': 0.1}], map_id=None)
    A('subscan_map')
    rec.propose('acceptance_sase', 'pass', '-', sigma_reason='verdict', runs=[{'run': 25}],
                scan_id='%s_acceptance_001' % shift_id, when='start', run=25,
                checks={'points_complete': {'source': 'live', 'value': 51, 'rule': '51 dwell rows', 'verdict': 'pass'}},
                verdict='pass', edge_jump=None, edge_jump_sigma=None,
                edge_jump_ref_scan_id='%s_acceptance_001' % shift_id, inflection_real_eV=None)
    A('acceptance_sase')
    shift_dir = Path(shift_dir)
    write_fragment(shift_dir, 33, 'seer_map', value=[7050.1, 0.105, 1.1e-5], unit='eV', sigma=0.05,
                   crystal='Ge(620)', radius_mm=250, roi=[100, 620], fit_form='quadratic',
                   coef=[7050.1, 0.105, 1.1e-5], p0_px=0.0, resid_rms_px=0.8, e_lo_eV=7060.0, e_hi_eV=7180.0,
                   dg2_ref_xy_mm=[-0.02, 0.077], beam_mode='sase', run=33)
    rec.accept('seer_map', source='sd', by='sim')
    return rec


def sample_settings(**kw):
    s = calib.Settings(beam_mode='seeded', subscan_mode=0, remembered_level=0, sample='ip_foil')
    for k, v in kw.items():
        setattr(s, k, v)
    return s
