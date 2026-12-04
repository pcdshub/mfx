# mfx.seeded_xas core interfaces (P1-core-A)

Modules: `profile`, `devices`, `sim`, `requests`, `subscan`, `scan`, `fits` (this file), plus
`calib`, `amiconst`, `acceptance`, `seer` (P1-core-B, `INTERFACES_calib.md`). All import with numpy
only; hardware packages load lazily inside the live builders. Python 3.9 and 3.12.

Typical wiring in the experiment file / steps:

```python
from mfx.seeded_xas.profile import MFX_PROFILE
from mfx.seeded_xas.devices import Devices, Clock
from mfx.seeded_xas.scan import ScanEngine, ScanPlan, PointSpec, KWindow, xanes_points, place_k
from mfx.seeded_xas import requests as rq, subscan, fits

dev = Devices.from_profile(MFX_PROFILE, live=True, shift_active=lambda: rec_shift_window_open())
dev.interlock.open_from_first_use(first_use_dict)          # results/first_use.json / record
eng = ScanEngine(dev, shift_dir, shift_id, code={'branch': ..., 'commit': ...})
k, c_k = place_k(k_offset_real_eV)                         # 7.2
plan = ScanPlan(kind='xanes', points=xanes_points(), k_windows=[KWindow(k, c_k)],
                beam_mode='seeded', level=0, dccm_offset_eV=off, k_offset_dccm=koff_dccm,
                o_first=o0, sample='ferricyanide', settings=..., constants_used=...)
res = eng.run_scan(plan)                                   # ScanResult; never raises on stop/Ctrl+C
```

Simulation: `Devices.simulated('nominal', dccm='OUT'|'IN', beam='sase'|'seeded', att=1.0)`; the world
is `dev.world` (sim.SimWorld): `world.set_beam('seeded')`, `world.writes`, `world.elog.posts`,
`world.daq.transitions`, `world.att.log`, `world.tfs.align_lenses(...)`, `world.cameras['IP'].grab()`.

## profile.py

```
@dataclass(frozen=True) class HutchProfile(identity, requests, dccm, monitors, xrt, optics,
                                           detection, ami, geometry, machine)
    flat attribute access: MFX_PROFILE.vernier_pv == MFX_PROFILE.requests.vernier_pv
    .with_changes(**flat_fields) -> HutchProfile
    .validate(step) -> list[str]           # required fields that are None, e.g. ['yag_cams[IP]']
    .to_json(path) -> sha256 str           # writes hutch_mfx.json (atomic)
    .to_json_text() -> str ; .sha256() -> str ; .to_dict() -> dict
    .from_dict(d) / .load(path) -> HutchProfile (classmethods)
    .hutch_json_name() -> 'hutch_mfx.json' ; .results_root_path() -> Path
    .lookup('field' | 'field[key]')
MFX_PROFILE
STEP_REQUIREMENTS: {'e1', 's4', 's4e', 's9', 's1_ip', 's1_check_ip', 'subscan_level2', 's2_um',
                    'rowland', 'seer_kapton'} -> field paths
validate(profile, step) -> list[str]
tfs_model_z(profile, energy_eV) -> float  # scenario B track; 168.83 mm at 7122 eV
```
New field (lead override 4): `identity.ami_constants_mirror = None`.

## devices.py

```
class Clock: time() -> float ; sleep(s) ; iso(t=None) -> str ; simulated = False
class Devices:
    Devices.from_profile(profile=None, live=True, clock=None, namespace=None, ca=None,
                         connect_timeout=2.0, check_dccm_class=True, shift_active=None)
    Devices.simulated(scenario='nominal', profile=None, clock=None, seed=0,
                      dccm='OUT', beam=None, att=1.0, set2=7115.5, results_home=None)
    .profile, .clock, .live, .world (sim only), .writes [{t, target, value, kind, ...}],
    .interlock (requests.WriteInterlock; enforced whenever .world is None), .alerts
    .get(pv, default=None, timeout=1.0, as_string=False)
    .put(pv, value, wait=True, timeout=2.0)          # SET1/2/3 only via requests.py; REF1/REF2,
                                                     # raw DCCM PVs, MFX:HRA:MMS never
    .connected(pv, timeout=None) -> bool ; .check_connections(pvs, timeout=None) -> [unconnected]
    .ca_rate(pv, seconds=5.0) -> updates/s
    .mean_reader(signal_pv, norm_pv='default') -> reader with .read(seconds) -> dict(
         signal, norm, ratio, n_signal, n_norm, ok, reason, few_updates, t_start, t_end)
    .read_mean(signal_pv, norm_pv='default', seconds=1.0) -> same dict
    .dccm (mfx.dccm.DCCM live / SimDCCM) ; .dccm_state() -> 'IN'|'OUT'|other|None
    .dccm_rbv_eV() -> (crys01_eV, crys02_eV) ; .dccm_setpoint_eV()
    .move_dccm(e_sp_eV, timeout=None) -> dict(t_move_start, t_done, t_settled, settled, rbv_eV, rbv2_eV)
         # dccm.energy.move(E/1000, wait=True, timeout=30); raises DCCMTimeout
    .dccm_remove_cmd()                                # x.dccm_out only (requests.remove_dccm)
    .att_T() ; .at2l0_T() (read only) ; .set_att(T, wait=True, timeout=None) -> readback
    .pp_state() ; .pp_open() ; .pp_close(wait=False)
    .tfs ; .xrt ; .zyla (ZylaLine: read(frames) -> dict(px, fwhm_px, total, n, ok, reason))
    .camera(name) ; .seer_motor(axis) ; .daq (control object) ; .get_run() ; .k_positioner
    .wave8_xy() -> {'HXX': (x, y), 'DG1': ..., 'DG2': ...}
    .post(msg, tag=None, run=None)                    # print + eLog 'seeded_xas,<tag>', never raises
    .alert(msg, tag=None, run=None)                   # banner + eLog
    .ns(name)                                         # live hutch-python object
check_dccm(dccm) -> list[str]   # class from mfx.dccm, five 300 s timeouts (T0.3)
mean_result(raw, norm_min, min_updates, norm_pv) -> dict
CAMeanReader(signal_pv, norm_pv, clock, norm_min=0.02, min_updates=2, timeout=2.0)
DeviceError, DCCMTimeout
```

## sim.py (02 section 11)

```
SimClock(start=None, realtime_factor=0.0): time(), sleep(s), iso(t), set(t)
SimWorld(scenario='nominal', clock=None, seed=0, profile=None, dccm='OUT', beam=None, att=1.0,
         set2=7115.5, results_home=None)
    .get(pv) / .put(pv, value) ; .mean(signal_pv, norm_pv, seconds) ; .ca_rate(pv)
    .o_true(e_sp, t=None) ; .transmission(t) ; .gd(t) ; .set_beam(mode) ; .seed_ctrl
    .dccm (SimDCCM: energy.move, insert, remove, state, force_state) ; .k (SimK) ; .set1 / .set3
    .att (SimAtt: __call__/mv, position, log, blade11_in) ; .pp (SimPulsePicker)
    .tfs (SimTFS: tfs_02..tfs_10, translation, insert_set, remove_all, inserted, align_lenses,
          lens_minder_correct, PP_BLOCK) ; .xrt (SimXRT) ; .zyla (SimZylaLine) ; .daq (SimDAQ)
    .ami (SimAMI) ; .elog (SimElog) ; .cameras {'DG1','DG2','IP'} ; .seer {'z','y'} (SimMotor)
    .writes ; .forbidden ; .params (truth: k_offset_dccm 6.0, dccm_offset 1.3, ...)
KNOWN_SCENARIOS ; SimError ; SimTimeout
```
Write log record: `{t, target, value, kind}`; `kind` in `put`, `move`, `insert`, `remove`,
`daq_state`, `motor`, `plc`; attenuator records add `source` ('code'|'plc'), `dccm_state`, `before`,
`after`; DCCM moves add `timeout`, `dccm_state`; inserts/removes add `att_T`.

## requests.py

```
class InterlockError(RuntimeError) ; class RequestError(RuntimeError) ; class KRequestTimeout(RequestError)
FIRST_USE_METHOD = {'vernier': 'x.first_use_vernier()', 'k': ..., 'seed': ..., 'dccm_insert': ...}
class WriteInterlock(live, shift_active=None):
    .check(path) ; .is_open(path) ; .open_lock(path, record) ; .open_from_first_use(first_use) -> [paths]
    .first_use(path)  (context manager) ; .close_all() ; .status() -> {path: text}
class VernierRequest(devices, clock=None, pv=None, approach_eV=1.0, follow_s=1.0, tol_eV=0.005):
    .get() ; .write(value, settle_s=0.0, verify=True) -> dict(value, readback, t_move_start, t_settled)
    .set(value, from_below=True, settle_s=0.0) -> [write dicts]
class SeedRequest(VernierRequest): .exists(timeout=2.0)
class KRequest(devices, clock=None, alert_s=None, on_hold=None, max_wait_s=None, tag='k'):
    .get() ; .done() ; .request(target) -> dict(target, sent, t_write, t_ack, t_done, ack_s, done_s,
                                                n_alerts, from_below)
    .place(k_req, approach_eV=5.0, on_request=None) -> [request dicts]   # none if already there from below
    .manual(target, ask) -> dict                                          # K-manual rule (5.0, D52)
    .reached_from_below, .history, .alerts
insert_dccm(devices, clock=None, timeout=None, poll_s=0.2, first_use=False) -> dict(passed, state_in,
    sent_insert, time_to_in_s, states, att_mfx_before, att_mfx_at_in, att_mfx_after, att_to_1_s,
    att_ok, att_at2l0, wave8_before, wave8_after, reason)                 # D76
remove_dccm(devices, clock=None, att_t=1e-2, timeout=None, poll_s=0.2) -> dict(passed, sent_remove,
    states, time_to_out_s, att_before, att_after, wave8_before, wave8_after, reason)   # D59
first_use_vernier(devices, ask, delta_eV=1.0, follow_s=1.0, clock=None) -> {passed, t_utc, detail}
first_use_k(devices, ask, acr_list=None, target=None, clock=None, kreq=None) -> {passed, t_utc, detail}
first_use_seed(devices, ask, delta_eV=1.0, follow_s=1.0, clock=None) -> {passed: None, detail: 'absent'} | ...
```
The first-use helpers open their lock on pass (`devices.interlock.open_lock`); the caller writes the
record to `first_use.<path>` in the calibration JSON.

## subscan.py

```
window(e_sp, centre_offset, n=5, step=1.0) -> list[float]
log_parabola(t_minus, t0, t_plus) -> (delta, ok, reason)
estimate(requests, values, method='logparabola') -> Estimate(centre, k, delta, ok, flag, n_valid)
first_offset(e_real, frozen_table=None, d3_model=None, d1=None) -> (offset | None, 'frozen_map'|'d3'|'d1'|'')
@dataclass SubscanSettings(subscan_level=0, tput_mon='HXX', estimator='logparabola', seed_ctrl='coupled')
@dataclass SubscanResult(requests, values, n_signal, n_norm, tries, k, delta, centre, offset, ok, flag,
    level, monitor, estimator, ami_centre, ami_seq, ami_age_s, t_start, t_end, holds, few_updates,
    e_sp, window_centre_offset, kind, hp_centre) ; .to_dict()
class Subscan(devices, clock=None, settings=None, row=None, log=None, ami=None):
    .run(e_sp, o_prev, point_index=-1, e_real=None, k_centre=None, kind_prefix='subscan',
         row_extra=None) -> SubscanResult
    .wide_search(e_sp, centre_offset=0.0, half=8.0, point_index=-1, e_real=None, k_centre=None)
    .on_alert, .n_stale_run
class AmiExport(devices, timeout=1.0): .configured() ; .connected() ; .read() -> dict(center, seq, dccm, ok, t, age_s)
class SubscanLog(path): .append(result, **ctx)      # run<NNNN>_subscans.jsonl
level_monitor(level, tput_mon, profile) ; level_preconditions(level, devices, tput_mon=None,
    has_map=False, beam_mode='seeded', measure_rate=True, rate_s=5.0) -> list[str]
LEVELS, constants of 4.3 (SUBSCAN_*, AMI_SUBSTEP_MIN_S=2.0, AMI_STALE_S=10.0)
```
Flags: `edge_after_retry`, `logparabola_invalid`, `wide_edge`, `no_beam`, `ami_stale`, `ami_invalid`,
`unsettled` (DCCM rows), `few_updates` (a read with fewer than 2 CA updates; added here).

## scan.py

```
POINTS_SCHEMA='points-1.0' ; POINTS_COLUMNS ; ROW_KINDS ; SIDECAR_KEYS ; KIND_BY_METHOD ; KINDS
XANES_SEGMENTS ; XANES_N_POINTS=51 ; DWELL_S=3.0 ; XANES_K_CENTER_EV=7122.0 ; K_WINDOW_HALF_EV=40.0
K_APPROACH_EV=5.0 ; DCCM_APPROACH_EV=2.0 ; SENTINEL_EV ; SENTINEL_MISS_EV=0.2 ; PLAN_S_PER_POINT
segments_grid(segments) ; xanes_grid() ; xanes_points(dwell_s=3.0, subscan=True)
multi_window_points(windows, dwell_s=3.0, repeat_edge=True, lenses=None) -> [PointSpec]   # 12/6
place_k(k_offset_real, centre_target=7122.0, acr_list=None) -> (K_req, c_K)
check_k_window(energies, centre_eV, half_eV=40.0) -> [energies outside]
point_mode(plan, spec=None) ; estimate_time(plan, k_needed=None) -> dict(n_points, s_per_point,
    sentinels_s, k_s, total_s, text)
@dataclass PointSpec(e_real=None, e_dccm=None, dwell_s=3.0, subscan=False, filter=None, k_window=0,
                     request=None, lens=None, note='')
@dataclass KWindow(k_req_eV, centre_eV, index=0)
@dataclass ScanPlan(kind, points, sample='none', k_windows=[], beam_mode='sase', seed_ctrl='coupled',
    level=0, map_mode=False, record=True, request_mode='auto', when=None, mode=None, scan_id=None,
    dccm_offset_eV=0.0, k_offset_dccm=6.4 (float or callable(K)), vernier_gain=1.0,
    vernier_follow_offset=None, map_fn=None, o_first=None, estimator='logparabola', tput_mon='HXX',
    i0_mon='DG2', settings={}, constants_used={}, forced=False, k_manual=False, k_manual_ask=None,
    k_override=None, normalization_option=None, require_dccm_in=True, approach_first=True,
    xrt_check=True, sentinels=SENTINEL_EV, point_hook=None,
    lens_hook=None, sidecar_extra={}, label='')
class ScanEngine(devices, shift_dir, shift_id, clock=None, code=None, print_fn=print, kreq=None):
    .run_scan(plan) -> ScanResult           # PlanError / InterlockError before any write
    .row(kind, **cols) ; .dwell(seconds, point=-1, **cols) -> mean dict ; .note(text)
    .filter_move(position, timeout=30.0, point=-1) -> bool ; .move_dccm(e_sp, point, e_real, approach)
    .follow_value(plan, e_sp, k) ; .running ; .on_scan_end [callables(res)] ; .kreq ; .plan ; .record
@dataclass ScanResult(status, kind, scan_id, run, label, points_csv, sidecar, subscan_log, n_points,
    n_done, subscans, dwell, point_times, s_per_point_median, components, k_requests, sentinels,
    map_mode_used, map_mode_off, flags, retries, stop_kind, stop_reason, estimate, t_start, t_end,
    rows, xrt_moved, warnings) ; .summary()
class PointsRecord(folder, label, sidecar): .write(kind, **cols) -> row ; .close(status, t_end, **extra)
    .validate() ; PointsRecord.recover(csv_path) ; PointsRecord.recover_folder(folder)
validate_points(csv_path, json_path=None) -> list[str] ; read_points(csv_path) -> list[dict]
class DaqRun(devices, clock=None) ; PlanError ; DaqError
```
`point_hook(engine, i, spec, ctx)` replaces the default dwell at each point (ctx: e_sp, e_real,
subscan, move); it writes its own rows (`engine.dwell(..., xrt_total=..., zyla_max_adu=...)`,
`engine.filter_move(...)`). `lens_hook(engine, lenses)` makes a lens change; the engine writes the
`lens` row. `map_fn(e_real) -> offset` serves map mode and level 3 (frozen map or D3 model).

## fits.py

```
REFERENCE_EDGE_EV = 7111.2
edge_inflection(e, signal=None, i0=None, mu=None, half_window_eV=3.0, search=None,
                reference_eV=7111.2) -> dict(inflection_eV, sigma_eV, offset_eV, edge_jump, ok, reason, method, n)
sase_center(e, t, fwhm_max=60.0) -> energy_calib.fit_peak dict
k_offset_dccm(centre_dccm_eV, k_req_eV, set1_eV, gain=1.0) -> float
linear_map(px, e) -> dict(c0, c1, resid_rms_eV, resid_rms_px, n, ok, reason)
fit_waist(z, w, n_near=7) -> dict(best_z, w_min, ok, edge, reason)
smooth_map(e, offsets, max_deg=3, min_deg=1) -> model ; eval_map(model, e, extrap_eV=10.0)
neighbour_jumps(e, offsets, flag_eV=0.3) ; usable_band(e, tput, frac=0.7)
repeatability(e, off_a, off_b, t_a=None, t_b=None, d3=None, sigma_a=None, sigma_b=None)
    -> dict(n, rms_eV, max_eV, drift_eV_per_h, rms_expected_eV, passed, verdict, reasons)
freeze_map(e, off_a, off_b) -> dict(table, map_id) ; map_lookup(table, e_real)
```
