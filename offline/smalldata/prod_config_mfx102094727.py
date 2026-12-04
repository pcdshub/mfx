"""
Lean producer config for mfx102094727 (PA0), read by ``seeded_smd.py``.

Adapted from smalldata_tools ``lcls2_producers/prod_config_mfx.py`` and ``lcls2/hutch_default.py``
(mfxDetectors): only the BLD monitors, gas detector, ebeamh, timing (event codes incl. 162),
epicsArch aliases, Jungfrau ROI sums on the Rowland-line modules, XRT Zyla (feespec) projection and
the SEER epix100 projection. No qadc waveforms, no full images per shot.

Version per shift: bump ``CONFIG_VERSION`` and add ROI-table entries; the sha256 of this file is
written into every output (``seeded_xas`` attrs ``config_sha256``).
"""

CONFIG_VERSION = '2026-12-04.0'
EXPERIMENT = 'mfx102094727'

# ---------------------------------------------------------------- detector names
# confirmed on mfx102095027 (detnames, runs 2 and 197); AMI Q1/Q17 confirm for December
DETS = dict(
    jungfrau='jungfrau',          # Jungfrau 16M
    seer='epix100_1',             # SEER epix100 (10-26 alias; epix100_0 is the other epix100)
    zyla='feespec',               # XRT:ZYLA:CAM:01 through feespec raw.hproj
    timing='timing',
    ebeam='ebeamh',
    gasdet='gasdet',
)
BLD = ('HxxDg1BmMon', 'MfxDg1BmMon', 'MfxDg2BmMon')
BLD_FIELDS = ('totalIntensityJoules', 'xPositionMeters', 'yPositionMeters', 'peakAmplitude')
EBEAM_FIELDS = ('ebeamL3Energy', 'ebeamCharge', 'ebeamPkCurrBC2')
EVENT_CODES = (162, 137, 203)    # BYKIK, beam, (laser) ; lightStatus [[162],[-203]] for BYKIK
LIGHT_STATUS = ([162], [-203])   # never 162 together with -137

# ---------------------------------------------------------------- epicsArch aliases (04 1.2)
# canonical alias -> candidate epicsArch names, first present wins. The first name is the D36
# alias requested from DAQ staff (epicsArch_alias_request.md); later names exist on 11-16 data.
# DCCM values are keV in EPICS (OphydReadback/Setpoint of SP1L0:DCCM:energy also keV, ASSUMED).
EPICS = {
    'dccm_rbv': ['dccm_rbv', 'dccm_E'],
    'dccm_sp': ['dccm_sp', 'dccm_E_setpoint'],
    'vern_set': ['vern_set', 'user_set_vernier'],
    'k_set': ['k_set', 'user_set_k'],
    'seed_set': ['seed_set'],                        # OPEN 2
    'k_done': ['k_done'],
    'xrt_th': ['xrt_th', 'XRT_crystal_angle'],
    'xrt_tth': ['xrt_tth', 'XRT_camera_angle'],
    'xrt_dist': ['xrt_dist', 'XRT_camera_distance'],
    'xrt_camy': ['xrt_camy', 'Camera_Y'],
    'tfs_z': ['tfs_z', 'lens_z'],
    'tfs_lens': ['tfs_lens', 'lens_radius_tfs'],
    'att_mfx': ['att_mfx', 'atten_trans1'],
    'att_at2l0': ['att_at2l0'],
    # proposed (04 OPEN 13; loader works without them)
    'dccm2_rbv': ['dccm2_rbv'], 'dccm_state': ['dccm_state'], 'dccm_delta': ['dccm_delta'],
    'xrt_filter': ['xrt_filter', 'Camera_Filter'], 'seer_z': ['seer_z'], 'seer_y': ['seer_y'],
    'kapton_flag': ['kapton_flag'], 'ip_target': ['ip_target'], 'dccm_temp': ['dccm_temp'],
    'jet_p': ['jet_p'], 'jet_flow': ['jet_flow'],
}

# ---------------------------------------------------------------- ROI tables (versioned by run range)
# Jungfrau: module subset where the Rowland line falls (D33). Boxes are [[r0, r1], [c0, c1]] in
# module pixels (512 x 1024). v0 = PA-RW / AMI C14 on phase P, v1 = step S8. Until an entry covers
# the run, the producer saves the full-detector run sum (1 event in RUNSUM_EVERY) so the subset
# can be chosen with ``python -m seeded_xas_analysis.jf find-roi``.
JF_ROI_TABLE = [
    # dict(first_run=1, last_run=None, roi_set_id='v0_20261204', module_subset=[...],
    #      line={m: [[r0, r1], [c0, c1]]}, bkg={m: ...}, water={m: ...}, elastic={m: ...},
    #      dispersive_axis='cols'),
]
# Read only the xtc streams holding the subset modules (DataSource detectors=['jungfrau_<m>']).
# Cuts IO (the producer is IO bound: ~32 MB/shot for the 16M), but psana's C++ calib (v3) fails on
# partial segments and the python path (cversion=0) gave different sums on mfx102095027 r197
# (no mask / common mode): OFF until validated against the full calib (P2 report).
JF_STREAM_SUBSET = False
RUNSUM_EVERY = 120                 # 1 event in 120 into the full calib run sum
JF_PHOTON_EV = 6404.0              # Fe Ka1 (OPEN 4)
JF_ADU_PER_KEV = 1.0               # psana2 jungfrau calib is in keV (ASSUMED; check at S8)
JF_PHOTON_THRESHOLD = 0.5          # photons
JF_SAT_KEV = 1000.0                # nsat threshold (ASSUMED)
JF_HIST_EVERY = 10                 # ADU histogram in the line ROI on 1 shot in 10
JF_HIST_BINS = (-5.0, 40.0, 0.5)   # keV

# SEER epix100 (704 x 768): 10-26 start values; re-set every shift at S10 (D5: start values only)
SEER_ROI_TABLE = [
    dict(first_run=1, last_run=None, roi_set_id='seer_v0_1026start',
         centre_rc=(352.0, 384.0),     # ROI centre (row, col) px  (ASSUMED; S10 sets it)
         n_disp=620, n_across=100,     # px
         rot_deg=-1.6,                 # rotation of the dispersive axis
         disp_axis='cols',             # dispersive axis before rotation
         bkg_offset_px=110),           # equal-area background ROI, offset across
]
SEER_FULL_SCALE_ADU = 16383.0          # epix100 14-bit (ASSUMED); nsat at 90%
SEER_NSAT_FRAC = 0.9

# XRT Zyla: dark frame projection (2048) of this shift, .npy path per run range (D59)
ZYLA_DARK_TABLE = [
    # dict(first_run=1, last_run=None, path='/sdf/data/lcls/ds/mfx/mfx102094727/results/.../zyla_dark.npy', run=N)
]

# dark-run ids (from the calibration JSON events[] 'dark'; written into outputs for provenance)
PEDESTAL_RUNS = {}                 # e.g. {'jungfrau': 3, 'epix100': 4} -- filled per shift


def _pick(table, run):
    hit = None
    for e in table:
        if e['first_run'] <= run and (e.get('last_run') is None or run <= e['last_run']):
            hit = e
    return hit


def jf_rois(run):
    return _pick(JF_ROI_TABLE, run)


def seer_roi(run):
    return _pick(SEER_ROI_TABLE, run)


def zyla_dark(run):
    return _pick(ZYLA_DARK_TABLE, run)


# ---------------------------------------------------------------- smalldata_tools compatibility
# The standard smd_producer can also read this file (--config mfx102094727): it then adds the
# hutch_default mfx detectors (incl. qadc waveforms; slower). Only the epicsArch list is shared.
detectors = []
integrating_detectors = []
epicsArchFilePV = sorted({c for v in EPICS.values() for c in v})
epicsPV = []
epicsOncePV = []


def getROIs(run):
    return {}
