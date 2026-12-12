"""
Hutch profile: every PV, device name, z position and hutch-specific number
the seeded XAS series touches (02 section 3; PV table 3.10).

``HutchProfile`` is a frozen dataclass tree; ``MFX_PROFILE`` is the December
2026 MFX instance. Another hutch writes its own instance and changes nothing
else (D2, D38). Shift values (offsets, maps) never live here.

Fields marked "to confirm" are ``None`` until Tier 1 (05 section 5) fills them;
``validate(step)`` lists the ``None`` fields a step needs, and the step refuses
naming them.

Section attributes are reachable flat as well: ``MFX_PROFILE.vernier_pv`` is
``MFX_PROFILE.requests.vernier_pv``. Edit with ``with_changes(**fields)``
(flat names allowed), which returns a new profile.

Pure module: no EPICS, no ophyd. Python 3.9 compatible.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

# ---------------------------------------------------------------------------
# 3.1 identity, storage, DAQ, eLog


@dataclass(frozen=True)
class Identity:
    profile_id: str = 'mfx_2026-12'                       # ASSUMED
    hutch: str = 'MFX'                                    # DECIDED
    experiment: str = 'mfx102094727'                      # DECIDED (D73)
    results_root: str = '/sdf/data/lcls/ds/mfx/{experiment}/results'
    # Step 0 fact 7 (CONFIRMED): mfxopr cannot write the experiment results dir
    # (its groups lack ps-mfx / the experiment group). The session takes the
    # first writable candidate (x.status() prints which): the experiment dir
    # (in case DM adds mfxopr), then mfxopr's S3DF home (world-readable),
    # then ~ of whoever runs the session.
    results_root_candidates: Tuple[str, ...] = (
        '/sdf/data/lcls/ds/mfx/{experiment}/results',
        '/sdf/home/m/mfxopr/seeded_xas/{experiment}/results',
        '~/seeded_xas/{experiment}/results')
    # ARP fragments: the offline job writes run<NNNN>_<name>.json (world-readable)
    # under <root>/shift_<id>/calib/fragments/; the record reads its own folder
    # and each of these roots.
    fragments_roots: Tuple[str, ...] = ('/sdf/data/lcls/ds/mfx/{experiment}/results',)
    home_fallback: str = '~/shift_{shift_id}'             # ASSUMED; flagged red in x.status()
    daq_type: str = 'lcls2'
    daq_station: int = 0
    elog_tag: str = 'seeded_xas'                          # ASSUMED; step tag appended
    rep_rate_hz: float = 120.0                            # ASSUMED (confirm with ACR)
    # Lead override 4: fixed-name mirror of the AMI constants JSON, readable
    # from mfx-control and the AMI worker nodes. None until such a path is
    # confirmed (candidate /sdf/home/m/mfxopr/seeded_xas/ami_constants_current.json,
    # Step 0 section 10: AMI nodes read /sdf/home/m/mfxopr; mfxopr must mkdir it).
    ami_constants_mirror: Optional[str] = None


# ---------------------------------------------------------------------------
# 3.2 energy requests


@dataclass(frozen=True)
class Requests:
    vernier_pv: str = 'MFX:USER:MCC:EPHOT:SET1'           # DECIDED (D8)
    k_pv: str = 'MFX:USER:MCC:EPHOT:SET2'                 # DECIDED (D8)
    k_done_pv: str = 'SIOC:SYS0:ML07:AO805'               # DECIDED (D8)
    k_done_value: int = 1
    # does not exist as of 2026-12-03 (OPEN 2); name ASSUMED; never guess another
    seed_pv: str = 'MFX:USER:MCC:EPHOT:SET3'
    vernier_rbv_pv: Optional[str] = None                  # N1: no readback PV known
    seed_rbv_pv: Optional[str] = None                     # N1
    ref_pvs_never_write: Tuple[str, ...] = ('MFX:USER:MCC:EPHOT:REF1',
                                            'MFX:USER:MCC:EPHOT:REF2')
    # (lo, hi, step, K max), requested eV; ACR confirms at shift start
    acr_list_request: Tuple[float, float, float, float] = (7040.0, 7200.0, 0.5, 7200.0)
    # pink (DCCM out): SASE centre (true eV) - SET1, for x.stochastic; None = not known (12-12: SET1 7120 gave 7110
    # eV real, -10)
    pink_sase_minus_set1_eV: Optional[float] = None
    k_ack_s: float = 20.0                                 # request_k K_START_S
    k_alert_s: float = 60.0                               # 7.8 watchdog
    k_same_eV: float = 0.05                               # request_k K_SAME_EV
    # positioner request_k drives (7.8): BeamEnergyRequestACRWait(name, prefix, ...)
    k_positioner_name: str = 'seeded_xas_k'
    k_positioner_prefix: str = 'MFX'
    k_positioner_ack_suffix: str = 'AO805'
    k_positioner_pv_index: int = 2


# ---------------------------------------------------------------------------
# 3.3 DCCM (SP1L0, FEE, z = 737.3 m)


@dataclass(frozen=True)
class DCCMProfile:
    dccm_prefix: str = 'SP1L0:DCCM'
    dccm_class: str = 'mfx.dccm.DCCM'                     # never pcdsdevices.dccm.DCCM (D47)
    dccm_hutch: str = 'MFX'
    # CONFIRMED (archiver): mbbi enum 0 UNKNOWN, 1 OUT, 2 IN
    dccm_state_rbv: str = 'SP1L0:DCCM:MMS:STATE:GET_RBV'
    dccm_state_cmd: str = 'SP1L0:DCCM:MMS:STATE'          # written only through dccm.insert()/remove()
    dccm_state_in: str = 'IN'
    dccm_state_out: str = 'OUT'
    dccm_energy_rbv: str = 'SP1L0:DCCM:CTC:CRYS:01:EstEnergy_RBV'    # keV
    dccm_energy2_rbv: str = 'SP1L0:DCCM:CTC:CRYS:02:EstEnergy_RBV'   # keV
    dccm_cmd: str = 'SP1L0:DCCM:CTC:CRYS:01:CmdkeV'       # written only through dccm.energy.move
    dccm_cmd_rbv: str = 'SP1L0:DCCM:CTC:CRYS:01:CmdkeV_RBV'  # CONFIRMED (archiver)
    dccm_done: str = 'SP1L0:DCCM:CTC:CRYS:01:Done_RBV'
    dccm_plc_state: str = 'SP1L0:DCCM:CTC:CRYS:01:State_RBV'
    dccm_error: str = 'SP1L0:DCCM:CTC:CRYS:01:Error_RBV'
    dccm_cmd_move: str = 'SP1L0:DCCM:CTC:CRYS:01:CmdMoveEnergy'   # PLC handshake, through dccm.energy only
    dccm_cmd_reset: str = 'SP1L0:DCCM:CTC:CRYS:01:CmdReset'       # PLC handshake, through dccm.energy only
    dccm_coupled_rbv: str = 'SP1L0:DCCM:CTC:Coupled_RBV'  # CONFIRMED (archiver)
    dccm_angle_offset_pvs: Tuple[str, str] = ('SP1L0:DCCM:CTC:CRYS:01:AngleOffset',
                                              'SP1L0:DCCM:CTC:CRYS:02:AngleOffset')  # read only (D18)
    dccm_th_pvs: Tuple[str, str] = ('SP1L0:DCCM:MMS:TH1', 'SP1L0:DCCM:MMS:TH2')     # .OFF/.RBV read only
    dccm_energy_delta_rbv: str = 'SP1L0:DCCM:CTC:CRYS:01:EstEnergyDelta_RBV'        # CONFIRMED (keV)
    dccm_crystal: str = 'Si(111)'
    dccm_insert_timeout_s: float = 60.0                   # ASSUMED; also removal timeout
    dccm_move_timeout_s: float = 30.0                     # ASSUMED (N2), passed as timeout=
    dccm_class_timeout_s: float = 300.0                   # mfx.dccm DEFAULT_MOVE_TIMEOUT (D47)
    dccm_settle_tol_eV: float = 0.05
    dccm_settle_max_s: float = 2.0
    dccm_offset_alarm_eV: float = 5.0


# ---------------------------------------------------------------------------
# 3.4 monitors


@dataclass(frozen=True)
class Monitors:
    throughput_monitors: Dict[str, str] = field(default_factory=lambda: {
        'HXX': 'HXX:DG1:BMMON:SUM',
        # LIKELY, confirm in Tier 1 (PI question, touches D24): the MFX:DG?:BMMON
        # PVs are dead since ~11-04; the timed DG1/DG2 wave8s (WAVE8v3, BLD
        # MfxDg1BmMon / MfxDg2BmMon) are MFX:DG?:W8:01 (Step 0 section 3)
        'DG1': 'MFX:DG1:W8:01:SUM',
        'DG2': 'MFX:DG2:W8:01:SUM'})
    seed_offset_eV: float = 1.5                           # SET1 - DCCM of the seeded line (runs 17/18, 12-04); x.overlap() updates it
    throughput_default: str = 'DG1'                       # PI 12-04: HXX:DG1 target problem -> MFX:DG1 wave8
    throughput_fallback: str = 'DG1'                      # ASSUMED (level 1)
    gas_detector_pv: str = 'GDET:FEE1:241:ENRC'
    gd_min_mJ: float = 0.02
    # beam check v2 (12-06 notch runs: DG1 at its pedestal, the beam never reached the hutch)
    dg1_pedestal: float = 20.0                            # MFX:DG1:W8:01:SUM with no beam (12-04 runs 1, 2: 19.6 +- 9.6)
    beam_min_above_pedestal: float = 30.0                 # DG1 must read above pedestal + this before a scan
    normalization_monitors: Tuple[str, ...] = ('DG1', 'DG2')
    i0_default: str = 'DG2'                               # ASSUMED (D51)
    bld_names: Dict[str, str] = field(default_factory=lambda: {
        'HXX': 'HxxDg1BmMon', 'DG1': 'MfxDg1BmMon', 'DG2': 'MfxDg2BmMon'})
    # to confirm with cainfo (Tier 1)
    wave8_xy_pvs: Dict[str, Tuple[str, str]] = field(default_factory=lambda: {
        'HXX': ('HXX:DG1:BMMON:XPOS', 'HXX:DG1:BMMON:YPOS'),
        'DG1': ('MFX:DG1:W8:01:XPOS', 'MFX:DG1:W8:01:YPOS'),      # LIKELY, confirm in Tier 1
        'DG2': ('MFX:DG2:W8:01:XPOS', 'MFX:DG2:W8:01:YPOS')})     # LIKELY, confirm in Tier 1
    monitor_z_m: Dict[str, float] = field(default_factory=lambda: {
        'HXX': 810.332, 'DG1': 1019.59, 'DG2': 1021.54})
    # D24 named the untimed MFX:DG1:W8:01 box; since ~11-04 that prefix is the
    # timed DG1 wave8 and the old BMMON PVs are frozen. LIKELY, PI to rule (D24).
    never_use: str = 'MFX:DG1:BMMON:SUM'
    ca_min_updates_per_s: float = 5.0                     # OPEN 6
    ca_min_updates_per_read: int = 2                      # fewer updates in a read -> flagged


# ---------------------------------------------------------------------------
# 3.5 XRT spectrometer (STEP:XRT1, z = 805.8 m)


@dataclass(frozen=True)
class XRTProfile:
    xrt_class: str = 'mfx.xrt_spec.XRTspec'
    xrt_motors: Dict[str, str] = field(default_factory=lambda: {
        'y': 'STEP:XRT1:441', 'th': 'STEP:XRT1:442', 'tth': 'STEP:XRT1:443',
        'cam_dist': 'STEP:XRT1:444', 'camy': 'STEP:XRT1:447'})
    xrt_crystal: str = 'Si(400)'
    xrt_camera: str = 'XRT:ZYLA:CAM:01'
    xrt_npx: int = 2048
    xrt_max_pv: str = 'XRT:ZYLA:CAM:01:Stats1:MaxValue_RBV'      # to confirm
    xrt_total_pv: str = 'XRT:ZYLA:CAM:01:Stats1:Total_RBV'
    xrt_acquire_pv: str = 'XRT:ZYLA:CAM:01:Acquire'                # read only (left acquiring)
    xrt_image_pv: str = 'XRT:ZYLA:CAM:01:IMAGE1:ArrayData'
    xrt_full_scale_adu: int = 65535
    # CONFIRMED (archiver), read only
    xrt_exposure_pvs: Dict[str, Optional[str]] = field(default_factory=lambda: {
        'exposure_s': 'XRT:ZYLA:CAM:01:AcquireTime_RBV', 'gain': 'XRT:ZYLA:CAM:01:Gain_RBV'})
    # Filter wheel (review M8): XRT:HXS:FILTER is not known to exist; the wheel is the motor
    # STEP:XRT1:446 (:MOTR setpoint, :MOTR.RBV readback, degrees). xrt_filter_pv None = motor
    # mode (positions are numbers, degrees); a named PV = string mode (positions are its enum names).
    xrt_filter_pv: Optional[str] = None
    xrt_filter_motor: str = 'STEP:XRT1:446'
    xrt_filter_tol_deg: float = 0.1
    xrt_filter_timeout_s: float = 30.0
    xrt_fe_foil_position: Optional[Union[float, str]] = 36.0   # deg, STEP:XRT1:446 = Fe foil (PI 12-04)
    xrt_foil_out_position: Optional[Union[float, str]] = 0.0   # deg, STEP:XRT1:446 = no foil (PI 12-04)
    xrt_foil_location: str = 'branch'                     # DECIDED (D72); record only
    xrt_park_eV: float = 7122.5                           # ASSUMED
    xrt_locked: bool = True   # PI 12-06 15:14: XRT centred on the beam for ACR seeding tuning; no code moves it
    # XRT reference (centred by hand at a known energy) and pixel map, set on shift (x.xrt_set_reference / x.xrt_set_map)
    xrt_ref_eV: Optional[float] = None
    xrt_ref_th: Optional[float] = None
    xrt_ref_tth: Optional[float] = None
    xrt_ref_camy: Optional[float] = None
    xrt_map_e0: Optional[float] = None
    xrt_map_px0: Optional[float] = None
    xrt_map_disp: float = 0.05793          # eV/px, djr notch runs 42-46 (agent 0.05804)
    xrt_map_th: Optional[float] = None
    xrt_map_tth: Optional[float] = None
    # PI 12-12 by hand at the GUI energy 7120 eV (SET1; the beam was 7110 eV real, which makes it -1.884 on the
    # real-energy scale); 12-11 -1.96, 12-06 -1.84, 12-04 -1.88
    xrt_crystal_offset_deg: float = -1.818
    xrt_window_eV: Tuple[float, float] = (7085.0, 7160.0)  # DECIDED (D29)
    xrt_sevr_pv: str = 'XRT:HXS:TRNS.SEVR'


# ---------------------------------------------------------------------------
# 3.6 transfocator, attenuators, pulse picker, cameras

# scenario B, TFS 04,05,06, no prefocus: (energy_eV, stage_mm), lens_plan_tracks.csv
_TRACK_B = ((7050, 258.97), (7055, 252.74), (7060, 246.51), (7065, 240.27),
            (7070, 234.03), (7075, 227.78), (7080, 221.53), (7085, 215.27),
            (7090, 209.01), (7095, 202.74), (7100, 196.47), (7105, 190.20),
            (7110, 183.92), (7115, 177.63), (7120, 171.35), (7125, 165.05),
            (7130, 158.75), (7135, 152.45), (7140, 146.14), (7145, 139.83),
            (7150, 133.51), (7160, 120.87))

# 750 um prefocus (DIA:01) + TFS 02,04,06 (R_TFS 71.43 um), IP 400.13 m: (energy_eV, stage_mm), lens_plan_tracks.csv
# (rows 'mixed', 750, 02,04,06). mfx102094427 runs it under an RSWCF (forbidden in the PLC table at 7.1 keV); its
# measured focus plane is 400.169 m (+39.5 mm of stage): the TFS anchor carries that.
TRACK_750_246 = ((7050, 208.05), (7055, 199.99), (7060, 191.93), (7065, 183.86), (7070, 175.80), (7075, 167.74),
                 (7080, 159.69), (7085, 151.63), (7090, 143.57), (7095, 135.51), (7100, 127.46), (7105, 119.40),
                 (7110, 111.35), (7115, 103.30), (7120, 95.24), (7125, 87.19), (7130, 79.14), (7135, 71.08),
                 (7140, 63.03), (7145, 54.98), (7150, 46.93), (7155, 38.88), (7160, 30.83), (7163, 26.00))


@dataclass(frozen=True)
class Optics:
    tfs_object: str = 'tfs'
    tfs_lens_pvs: Tuple[str, ...] = tuple(f'MFX:LENS:TFS:{n:02d}' for n in range(2, 11))
    tfs_stage_pv: str = 'MFX:TFS:MMS:21'
    tfs_prefocus_pv: str = 'MFX:DIA:XFLS'
    tfs_interlock_pv: str = 'MFX:LENS:BEAM'
    tfs_radius_pv: str = 'MFX:LENS:BEAM:TFS_RADIUS'       # CONFIRMED (archiver)
    tfs_lenses_xanes: Tuple[int, ...] = (4, 5, 6)         # DECIDED (D28)
    tfs_track_csv: str = 'reference/lens_plan_tracks.csv'  # scenario B
    tfs_track: Tuple[Tuple[float, float], ...] = _TRACK_B
    tfs_model_t: float = 0.196
    # TFS focus tracking in basic_xanes (12-06: not tracked; shift 3 attempts it). The anchor is this shift's
    # measured best focus on the sample, (energy_eV, stage_mm), set with x.tfs_anchor(); the stage follows
    # tfs_track shifted to pass through it. No anchor -> no tracking. Never carried over between shifts.
    tfs_focus_anchor: Optional[Tuple[float, float]] = None
    tfs_track_scans: bool = False          # default for basic_xanes(tfs=None); x.profile_set(tfs_track_scans=True)
    tfs_track_deadband_mm: float = 2.0     # move only when the target is this far from the stage (2 mm ~ 0.5 um)
    tfs_track_backlash_mm: float = 1.0     # every stage move ends upward (from below)
    tfs_stage_range_mm: Tuple[float, float] = (2.0, 296.0)   # usable travel (archive 0-298.7 mm, 2-3 mm margin)
    att_mfx: str = 'att'                                  # happi mfx_attenuator
    att_mfx_rdes_pv: str = 'MFX:ATT:COM:R_DES'            # requested transmission (S3 watch)
    att_blade11_pv: str = 'MFX:ATT:11'                    # TFS PLC interlock blade
    att_mfx_open_min: float = 0.99                        # ASSUMED
    att_mfx_move_timeout_s: float = 30.0                  # ASSUMED
    att_blade11_clear_s: float = 10.0                     # D78: wait for T back to 1 after a lens move
    att_at2l0: str = 'at2l0'                              # read only, never written (D58)
    att_at2l0_trans_pv: Optional[str] = 'AT2L0:CALC:SYS:ActualTransmission_RBV'   # CONFIRMED, read only
    # CONFIRMED (pcdsdevices AttBase.readback); writes go through the hutch 'att'
    # object (att(T) -> MFX:ATT:COM:R_DES), never a caput here
    att_mfx_trans_pv: Optional[str] = 'MFX:ATT:COM:R_CUR'
    pulse_picker: str = 'mfx_pulsepicker'
    # IP inline camera 'Inline_Alvium' (D73) = MFX:ALV:09, CONFIRMED (Step 0
    # section 4; MFX:GIGE:LBL:01 is disabled). DG1/DG2 YAG PVs CONFIRMED.
    yag_cams: Dict[str, Optional[str]] = field(default_factory=lambda: {
        'DG1': 'MFX:GIGE:DG1:YAG', 'DG2': 'MFX:GIGE:DG2:YAG', 'IP': 'MFX:ALV:09'})
    yag_cam_names: Dict[str, str] = field(default_factory=lambda: {'IP': 'Inline_Alvium'})
    yag_um_per_px: Dict[str, Optional[float]] = field(default_factory=lambda: {
        'DG1': None, 'DG2': None, 'IP': None})
    # areaDetector names, to confirm (Tier 1); read only
    yag_exposure_pvs: Dict[str, Dict[str, Optional[str]]] = field(default_factory=lambda: {
        'DG1': {'exposure_s': 'MFX:GIGE:DG1:YAG:AcquireTime_RBV', 'gain': 'MFX:GIGE:DG1:YAG:Gain_RBV'},
        'DG2': {'exposure_s': 'MFX:GIGE:DG2:YAG:AcquireTime_RBV', 'gain': 'MFX:GIGE:DG2:YAG:Gain_RBV'},
        # LIKELY, confirm in Tier 1 (areaDetector names; not archived)
        'IP': {'exposure_s': 'MFX:ALV:09:AcquireTime_RBV', 'gain': 'MFX:ALV:09:Gain_RBV'}})
    color_mode_pvs: Dict[str, Optional[str]] = field(default_factory=lambda: {
        'IP': 'MFX:ALV:09:ColorMode_RBV',                 # LIKELY, confirm in Tier 1 (mono model)
        'DG1': 'MFX:GIGE:DG1:YAG:ColorMode_RBV',
        'DG2': 'MFX:GIGE:DG2:YAG:ColorMode_RBV'})
    ip_target_pv: Optional[str] = None                    # IP foil in/out is an operator action


# ---------------------------------------------------------------------------
# 3.7 detection


@dataclass(frozen=True)
class Detection:
    # Detector roles, CONFIRMED by the PI 2026-12-04: the Rowland spectrometer line (the HERFD /
    # PFY signal) is on ePix100 epix100_0 (DAQ drp-srcf-cmp031); SEER is on epix100_1; the
    # Jungfrau 16M ('jungfrau') is the forward-scattering detector: recorded, NOT the HERFD signal.
    # (Older AMI constants keys jf_module_subset / jf_roi_set_id / jf_dark_run keep the name and
    # refer to the forward-scatter Jungfrau; the HERFD keys are rowland_*.)
    jungfrau_alias: Optional[str] = 'jungfrau'            # CONFIRMED (psana detnames); forward scattering
    rowland_det: str = 'epix100_0'                        # CONFIRMED (PI 12-04): HERFD signal detector
    rowland_det_shape: Tuple[int, int] = (704, 768)       # ePix100 rows x cols
    # HERFD line ROI on epix100_0, [r0, r1, c0, c1] (half-open, calibrated frame). Default = full
    # frame until the Rowland alignment (phase P) sets it; the AMI reads c['rowland_roi'].
    rowland_roi: Tuple[int, int, int, int] = (0, 704, 0, 768)
    gas_detector_alias: str = 'gasdet'                    # CONFIRMED (psana detnames)
    rowland: Dict[str, Any] = field(default_factory=lambda: {
        'crystal': 'LiNbO3 (2 3 -4)', 'radius_mm': 200, 'line': 'Fe Ka1',  # line OPEN 4
        'bragg_deg': 80.7})
    # von Hamos crystal-6 motors (D73), CONFIRMED (Step 0 section 5); read .RBV only
    rowland_motors: Dict[str, str] = field(default_factory=lambda: {
        'x': 'MFX:SPEC:C6:X', 'rot': 'MFX:SPEC:C6:ROT', 'tilt': 'MFX:SPEC:C6:TILT'})
    # x.rowland_scan refuses a TILT scan or final pitch outside this (deg; 12-11 runs 101-105 ran at 6.11 deg).
    # Optima: 12-4 8.10 (set by hand), 12-6 IP foil 8.110, 12-11 jet 8.191-8.201
    rowland_pitch_window: Optional[Tuple[float, float]] = (7.6, 8.8)
    # rowland_scan / seer_scan without AMI (cols set): raw-frame rows x cols of the line (AMI image x = column),
    # summed >= 2 keV / (DG1 - 20) from the recorded run on S3DF after the scan. None = the AMI export.
    # mfx102094427 12-12: Rowland line at cols 80-150 (run 18: peak col 125, rows ~590-625; rows stay open, the
    # line moves along the rows with the pitch).
    rowland_scan_cols: Optional[Tuple[int, int]] = None
    rowland_scan_rows: Tuple[int, int] = (0, 704)
    seer_scan_cols: Optional[Tuple[int, int]] = None
    seer_scan_rows: Tuple[int, int] = (0, 704)
    # that analysis: ssh <s3df_user>@psana.sdf (None: asked at the scan), psana2 env, script, time limit
    s3df_user: Optional[str] = None
    s3df_psana_env: str = '/sdf/group/lcls/ds/ana/sw/conda2/manage/bin/psconda.sh'
    rowland_offline_script: str = '/sdf/home/l/lbgee/seeded_2026/mfx102094727_files/offline/rowland_scan_offline.py'
    remote_timeout_s: float = 900.0
    seer: Dict[str, Any] = field(default_factory=lambda: {
        'crystal': 'Ge(620)', 'radius_mm': 250, 'd_A': 0.8946, 'bragg_deg_7122': 76.6})
    seer_detector: Dict[str, Any] = field(default_factory=lambda: {
        'name': 'epix100', 'daq_alias': 'epix100_1',      # CONFIRMED (PI 12-04)
        'roi_px': (100, 620), 'rotation_deg': -1.6})
    seer_parker: Dict[str, str] = field(default_factory=lambda: {
        'z': 'MFX:USR:MMS:08', 'y': 'MFX:USR:MMS:09'})    # axis label of :08 to confirm
    # shutter 4 "SEER Spec Flipper": LIKELY, confirm in Tier 1. An OUTPUT: read
    # only, never written; which value is IN is unknown (recorded, no gate)
    seer_kapton_flag_pv: Optional[str] = 'MFX:USR:ao1:4'
    seer_crystal_motors: Tuple[str, ...] = ()             # OPEN 11; never moved


# ---------------------------------------------------------------------------
# 3.8 AMI-II exports (PvExport, served by AMI; names from P3, N9)


@dataclass(frozen=True)
class AmiExports:
    ami_subscan_center_pv: Optional[str] = None
    ami_subscan_seq_pv: Optional[str] = None
    ami_subscan_dccm_pv: Optional[str] = None
    ami_subscan_ok_pv: Optional[str] = None
    # MFX AMI export: 'ami-export ... ami' (mfx.py) + 'ana' + default graph name 'graph' (PI/agent 12-11, read live:
    # ami:ana:graph:data:rowland_roi). Served from the AMI manager host on the DRP network: Channel Access from the
    # hutch may not find it, so reads fall back to PV Access with this address list.
    ami_rowland_export: Optional[str] = 'ami:ana:graph:data'
    ami_export_pva_hosts: str = 'drp-srcf-mon006'
    ami_rowland_roi_pv: Optional[str] = None   # mfx_rowland_align.fc PvExport 'rowland_roi' (name from its label)
    ami_rowland_dg1_pv: Optional[str] = None   # mfx_rowland_align.fc PvExport 'rowland_dg1'
    ami_stale_s: float = 10.0                             # ASSUMED
    ami_transport: str = 'pva'                            # ASSUMED; 'ca' reads with pyepics


# ---------------------------------------------------------------------------
# 3.9 geometry; machine read-only PVs (3.10)


@dataclass(frozen=True)
class Geometry:
    dccm_to_ip_m: Optional[float] = None                  # to confirm
    ip_z_m: Optional[float] = None                        # to confirm


@dataclass(frozen=True)
class Machine:
    vernier_limit_pv: str = 'SIOC:SYS0:ML01:CALC034'      # MeV, read in x.status
    scan_range_pv: str = 'SIOC:SYS0:ML01:AO151'           # %, read in x.status
    deadband_pv_pattern: str = 'USEG:UNDH:{seg}:DeadbandHgEnc'   # read in ut.read_deadband
    # HXRSS seed crystal C(004) (read only; x.seed_check). 12-06 archiver: seeded at pitch 103.20 deg (7127.6 eV)
    seed_pitch_pv: str = 'XTAL:UNDH:2850:PIT:MOTOR.RBV'
    seed_x_pv: str = 'XTAL:UNDH:2850:X:ACT'
    seed_y_pv: str = 'XTAL:UNDH:2850:Y:ACT'
    seed_yaw_pv: str = 'XTAL:UNDH:2850:YAW:ACT'
    chicane_pv: str = 'BEND:UNDH:2850:BACT'
    seed_pitch_fit: Tuple[float, float] = (0.03069, -115.28)   # pitch = a*SET1 + b (12-06, 1431 pts, rms 0.22 deg)
    seed_pitch_tol_deg: float = 0.5
    seed_x_in: float = -5.40
    seed_x_out: float = 6.28
    seed_y_ref: float = 3.25
    seed_yaw_ref: float = 1.55
    chicane_on_min: float = 0.5                           # |BACT| above this: chicane on
    archiver_url: str = 'http://lcls-archapp.slac.stanford.edu/retrieval/data/getData.json'
    # EXAFS (x.exafs): K changes are made by ACR (the code never writes SET2); K window +-40 eV
    k_window_half_eV: float = 40.0
    exafs_k_origin_eV: float = 7112.0                     # k-space origin of the EXAFS grid (E0)


_SECTIONS = ('identity', 'requests', 'dccm', 'monitors', 'xrt', 'optics', 'detection',
             'ami', 'geometry', 'machine')

# fields each step needs (validate(step)); 'a.b[key]' names a dict entry
STEP_REQUIREMENTS = {
    'e1': ['xrt_fe_foil_position', 'xrt_foil_out_position'],
    's4': ['xrt_fe_foil_position'],
    's4e': ['xrt_fe_foil_position'],
    's9': ['yag_cams[IP]'],
    's1_ip': ['yag_cams[IP]'],
    's1_check_ip': ['yag_cams[IP]'],
    'subscan_level2': ['ami_subscan_center_pv', 'ami_subscan_seq_pv',
                       'ami_subscan_dccm_pv', 'ami_subscan_ok_pv'],
    's2_um': ['dccm_to_ip_m', 'yag_um_per_px[DG2]'],
    'rowland': ['rowland_motors'],
    'seer_kapton': ['seer_kapton_flag_pv'],
}


@dataclass(frozen=True)
class HutchProfile:
    """Frozen tree of hutch facts. Flat attribute access reaches the sections."""

    identity: Identity = field(default_factory=Identity)
    requests: Requests = field(default_factory=Requests)
    dccm: DCCMProfile = field(default_factory=DCCMProfile)
    monitors: Monitors = field(default_factory=Monitors)
    xrt: XRTProfile = field(default_factory=XRTProfile)
    optics: Optics = field(default_factory=Optics)
    detection: Detection = field(default_factory=Detection)
    ami: AmiExports = field(default_factory=AmiExports)
    geometry: Geometry = field(default_factory=Geometry)
    machine: Machine = field(default_factory=Machine)

    def __getattr__(self, name):
        # called only when normal lookup fails: search the sections
        if name.startswith('_'):
            raise AttributeError(name)
        for sec in _SECTIONS:
            try:
                obj = object.__getattribute__(self, sec)
            except AttributeError:
                continue
            if name in getattr(obj, '__dataclass_fields__', {}):
                return getattr(obj, name)
        raise AttributeError(f"HutchProfile has no field {name!r}")

    # -- helpers -----------------------------------------------------------
    def section_of(self, name: str) -> str:
        """Name of the section that holds the flat field ``name``."""
        for sec in _SECTIONS:
            if name in getattr(self, sec).__dataclass_fields__:
                return sec
        raise KeyError(name)

    def with_changes(self, **changes) -> 'HutchProfile':
        """New profile with flat fields replaced, e.g. with_changes(dccm_move_timeout_s=40.0)."""
        by_sec: Dict[str, Dict[str, Any]] = {}
        for k, v in changes.items():
            if k in _SECTIONS:
                by_sec.setdefault('__whole__', {})[k] = v
                continue
            by_sec.setdefault(self.section_of(k), {})[k] = v
        new = {sec: dataclasses.replace(getattr(self, sec), **kv)
               for sec, kv in by_sec.items() if sec != '__whole__'}
        new.update(by_sec.get('__whole__', {}))
        return dataclasses.replace(self, **new)

    def lookup(self, path: str):
        """Value of 'field' or 'field[key]'."""
        if '[' in path:
            name, key = path[:-1].split('[', 1)
            return getattr(self, name).get(key)
        return getattr(self, path)

    def validate(self, step: str) -> List[str]:
        """Required fields of ``step`` that are None (or empty). Empty list = ready."""
        missing = []
        for path in STEP_REQUIREMENTS.get(step, []):
            try:
                v = self.lookup(path)
            except (AttributeError, KeyError):
                v = None
            if v is None or (isinstance(v, (dict, tuple, list, str)) and len(v) == 0):
                missing.append(path)
        return missing

    def to_dict(self) -> Dict[str, Any]:
        return _plain(dataclasses.asdict(self))

    def to_json_text(self) -> str:
        return json.dumps(self.to_dict(), indent=1, sort_keys=True)

    def sha256(self) -> str:
        return hashlib.sha256(self.to_json_text().encode()).hexdigest()

    def to_json(self, path) -> str:
        """Write hutch_<hutch>.json (atomic) and return the sha256 of its bytes."""
        text = self.to_json_text()
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + '.tmp')
        tmp.write_text(text)
        tmp.replace(path)
        return hashlib.sha256(text.encode()).hexdigest()

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'HutchProfile':
        kw = {}
        for sec in _SECTIONS:
            sec_cls = cls.__dataclass_fields__[sec].default_factory
            vals = dict(d.get(sec, {}))
            for k, v in list(vals.items()):
                if isinstance(v, list):
                    vals[k] = _tuplify(v)
                elif isinstance(v, dict):
                    vals[k] = {kk: (_tuplify(vv) if isinstance(vv, list) else vv)
                               for kk, vv in v.items()}
            known = sec_cls.__dataclass_fields__
            kw[sec] = sec_cls(**{k: v for k, v in vals.items() if k in known})
        return cls(**kw)

    @classmethod
    def load(cls, path) -> 'HutchProfile':
        return cls.from_dict(json.loads(Path(path).read_text()))

    def hutch_json_name(self) -> str:
        return f"hutch_{self.identity.hutch.lower()}.json"

    def results_root_path(self) -> Path:
        return Path(self.identity.results_root.format(experiment=self.identity.experiment))

    def results_roots(self) -> List[Path]:
        """Candidate results roots in order (expanded); the session uses the first writable."""
        import os
        exp = self.identity.experiment
        out = []
        for c in (self.identity.results_root_candidates or (self.identity.results_root,)):
            out.append(Path(os.path.expanduser(c.format(experiment=exp))))
        return out

    def fragment_dirs(self, shift_id: str) -> List[Path]:
        """ARP fragment folders of ``shift_id`` under ``fragments_roots``."""
        import os
        exp = self.identity.experiment
        return [Path(os.path.expanduser(r.format(experiment=exp))) / ('shift_%s' % shift_id) / 'calib'
                / 'fragments' for r in (self.identity.fragments_roots or ())]


def _tuplify(v):
    return tuple(_tuplify(x) if isinstance(x, list) else x for x in v)


def _plain(obj):
    if isinstance(obj, dict):
        return {str(k): _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_plain(v) for v in obj]
    return obj


def validate(profile: HutchProfile, step: str) -> List[str]:
    """Module-level form of HutchProfile.validate."""
    return profile.validate(step)


def tfs_model_z(profile: HutchProfile, energy_eV: float) -> float:
    """Model TFS stage z (mm) at a real energy, linear in the scenario B track (168.8 mm at 7122 eV)."""
    pts = sorted(profile.optics.tfs_track)
    es = [p[0] for p in pts]
    zs = [p[1] for p in pts]
    e = float(energy_eV)
    if e <= es[0]:
        return float(zs[0])
    for (e0, z0), (e1, z1) in zip(pts[:-1], pts[1:]):
        if e0 <= e <= e1:
            return float(z0 + (z1 - z0) * (e - e0) / (e1 - e0))
    return float(zs[-1])


MFX_PROFILE = HutchProfile()
