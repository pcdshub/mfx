# seeded_xas_analysis interfaces (P2, for P4)

Python 3.13 psana2 env (numpy, h5py). P1's `mfx.seeded_xas` is imported (not copied) for
`KIND_BY_METHOD`, `POINTS_COLUMNS`, `ROW_KINDS`, `SIDECAR_KEYS` and `calib.validate`; the mfx
checkout is found via `$SEEDED_XAS_MFX_PATH`, else `results/seeded_xas_analysis/mfx`, else the build clone.

## Entry point

```python
from seeded_xas_analysis.common import run_common, RunData
rd = run_common(exp='mfx102094727', run=N,
                smd_path=None,          # default /sdf/data/lcls/ds/mfx/<exp>/hdf5/smalldata/<exp>_Run<NNNN>.h5
                results_root=None,      # default /sdf/data/lcls/ds/mfx/<exp>/results (points + calib searched here)
                points_csv=None, sidecar_json=None,   # override the search
                legacy_points=None,     # 11-16 runNNNN_points.csv (legacy adapter)
                calib_path=None,        # default results/shift_<sid>/calib/calib_<sid>.json or _latest.json
                out_dir=None,           # default results/shift_<sid>/sd
                write=True, heavy=False,  # heavy: also load xrt_proj, seer_proj, jf_modules
                i0=None,                # 'dg1'|'dg2'; default from the record's i0_mon (DG2, D51)
                jf_key='jf_line')
```
Order (04 0.2): PA-SC 1 (points) -> PA0 check -> calibration JSON -> PA-SC 3 clock -> PA-SC 4-6
(assign, edge guard, label check) -> PA2 -> PA-SC 7 (lags, BYKIK pedestals) -> PA-SC 8 (chain) -> PA1.
Never raises on data problems (tags + `rd.errors`); raises `FileNotFoundError` only for a missing
smalldata file. `norec_*` record: returns early with tag `norec`.

## RunData (attributes)

| attribute | content |
|---|---|
| `exp, run, kind, shift_id` | sidecar `kind` (= x. method name), `shift_id` from the sidecar only |
| `dispatch_key` | `kind`, plus `:<when>` for `s4_dccm_foil` (`start` default), `:<mode>[:<when>]` for `acceptance` (e.g. `acceptance:sase:end`, `s4_dccm_foil:end`) |
| `analyses` | per-type analyses from the 04 PA-SC table (`points.DISPATCH`); `[]` + tag `unknown_method` -> PA1 only |
| `sidecar, rows, rows_by_index` | points record, 02 names; numeric columns float (NaN empty), text columns str |
| `windows` | `points.Windows`: arrays `row, kind, t0, t1, point, sub, attempt, sentinel, production` (host s), sorted |
| `window_table` | PA1 point table, one dict per window (see below); also `run<NNNN>_points_table.csv` |
| `shots` | raw canonical per-shot arrays from smalldata (`io.SMD_KEYS`): `t_daq, timestamp, hxx, dg1, dg2, gd, *_x, *_y, *_pkmax, ec162, jf_line, jf_line_phot, jf_bkg, jf_water, jf_elastic, jf_total, jf_line_nsat, xrt_int, xrt_max, seer_sum, seer_bkg, l3, charge, ipk` (+ heavy `xrt_proj, seer_proj, jf_modules`); `shots['epics'][alias]` (EPICS units: DCCM in keV); `shots['meta']` |
| `shots_corr` | same 1-D arrays with PA2 lags applied (`mon_corr[i] = mon[i+lag]`) and BYKIK pedestals subtracted from hxx/dg1/dg2 |
| `t_host` | per shot host time = t_daq - Delta |
| `shot_table` | per shot: `t_daq, t_host, row, win, in_window, edge_ok, label_ok, point, subscan_index, subscan_try, sentinel, e_real_eV, settle_drop, f1_complete, f2_point_valid, f3_production, f4_gd, f5_i0, f6_seeded, v1, v2, jet_hit, jf_inlier, xrt_present, seer_present` |
| `flags` | chain output (same bool arrays + `bypass_gd` per window, `tags`, `state_source`, `filter_version`) |
| `counts` | per window: `assigned, edge_dropped, f1..f6 (each), cum_f1..cum_f6 (cumulative as AMI A3), v1, v2` |
| `clock` | `{run, delta_s, sigma_s, p_hat_s, n_writes, n_tried, n_skipped, d_s[], settle_median_s, settle_n, settle_out_of_range, fault, wide, aliases_used}` -> the `clock` fragment (`{run, delta_s, sigma_s, p_hat_s, n_writes}`) |
| `label` | `{mismatch[win], detail{win: [alias]}, frac, review, checked[]}` |
| `lags` | PA2: `{monitors: [{monitor, bld_name, pv, r{-2..2}, r0, best_lag, n, alarm, warn, enough, rolling[], lag_unstable, bykik_drops, bykik{ratio, lag, decisive, pedestal}, paired_fraction, lag_shots, lag_source, pedestal}], pairs[], jf_off, jf_on_drops, tags}`; for `s8_lag_test` P4 writes `monitors[]` as the `lags` fragment (`bld_name, lag_shots, r0, best_lag, bykik_drops, paired_fraction, pedestal`) |
| `calib, calib_path, calib_problems` | calibration JSON of the run's shift (None if absent or another shift, D5), `calib.validate` problems |
| `calib_events, lag_alarms` | `events[]` naming the run or inside its time span; `lag_alarm` details (+ `offline_best_lag`, `confirmed`) |
| `thresholds` | `chain.thresholds(calib)` (JSON `thresholds` over defaults) |
| `dccm_offset` | `{value_eV, source ('sd' preferred, else 'live' + tag dccm_offset_live), entry_id, flag}`; this shift only |
| `jungfrau` | JSON `jungfrau` block + `pedestal_check`, `epix100_pedestal_check`, `roi_set_id` |
| `subscans` | per `set_center`/`sentinel_center` row: `point, center_eV, offset_sp_eV` (02 6.1), `offset_rbv_eV` (04 0.7), `offset_real_eV`, `sp_rbv_mismatch, ok, flag` |
| `subscan_log` | `run<NNNN>_subscans.jsonl` lines (02 6.7) |
| `pa0` | `{n_events, missing[], complete_frac, seer_frac, n_ec162, epics_aliases, gasdet_channels, keys, producer}` |
| `qa` | `{retakes[], events[] (merged, host time), elog (text)}` |
| `tags, errors, warnings, timing{stage: s}, paths{smd, points_csv, shots_h5, point_table, common_json}` | |
| `filter_version, analysis_version` | `seeded_xas_analysis.FILTER_VERSION` (must equal P3's .fc string) |

Methods: `rd.dwell_mask('v2'|'v1')` (accepted shots in dwell windows), `rd.summary()` (JSON-able,
written as `run<NNNN>_common.json`).

Window table keys: `win, row, kind, point, subscan_index, subscan_try, sentinel, t_start, t_end,
beam_mode, e_target_real_eV, dccm_sp_eV, request_eV, n_assigned, n_edge_dropped, n_f1_complete ...
n_v1, n_v2, n_cum_*, e_dccm_eV (epicsArch mean in window, fallback points dccm_rbv_eV), e_dccm_src,
e_dccm_flag (>0.05 eV), e_real_eV (= e_dccm + accepted DCCM offset, NaN without one), label_mismatch,
bypass_gd, jet_miss_frac, crys_diff_eV, crys_flag (>0.1 eV)`.

## Tags (run level)

`norec, no_points_record, points_refused, no_sidecar, partial (no run_end row), status_aborted,
status_failed, forced, k_manual, k_override, unknown_method, kind_scan_id_mismatch, run_mismatch,
smd_incomplete_fields, complete_below_95pct, no_calib, calib_invalid, calib_other_shift,
no_dccm_offset, dccm_offset_live, lag_alarm_logged, jf_pedestal_fail, roi_before_v1, clock_unknown,
clock_fault (|Delta| > 1 s), clock_wide (sigma > 0.2 s), overlapping_windows, label_review (> 5%),
lag_alarm:<BLD>, lag_unstable[:<BLD>], pair_lag:<a>-<b>, jungfrau_off, pa2_failed, gd_bypass,
no_d1_levels, attenuated_mono, legacy_points`.

## Lower-level modules

```python
io.find_points(run, root=None, exp=...) -> (csv | None, json | None, warnings)
io.read_points_csv(path) -> rows ; io.read_sidecar(path) -> dict ; io.read_legacy_points(path, run=None) -> (rows, sidecar)
io.find_calib(shift_id, root=None) ; io.load_calib(path) -> (rec, problems) ; io.calib_events_for_run(rec, run, t0, t1)
io.dark_runs(rec) -> {detector: run} ; io.lag_alarms(rec, run) ; io.read_subscan_log(path)
io.read_smd(path, heavy=False) -> dict ; io.daq_unix(timestamp) -> UNIX s ; io.SMD_KEYS ; io.BLD_FULL
points.windows(rows) -> Windows (SchemaError on overlap) ; points.writes(rows) ; points.dispatch_key(sidecar)
points.analyses_for(key) ; points.check_kind(sidecar) -> tags ; points.DISPATCH
clock.estimate(writes, t_daq, epics) -> dict
assign.assign(t_host, windows, rows_time, rows_index) ; assign.edge_guard(t_host, win, windows, sigma, shot_s)
assign.label_check(t_host, win, windows, rows_by_index, epics, p_hat) ; assign.window_epics_mean(...)
lags.lag_scan(ref, mon, grp) ; lags.bykik(mon, drops) ; lags.pa2(shots, grp, drops, names, ...) ; lags.apply(shots, res) ; lags.shift(a, lag)
chain.thresholds(calib) ; chain.t_cut_model(calib) -> (fn | None, reason) ; chain.compute(s, ctx, th) ; chain.window_counts(flags, win, nw)
jf.photonize(calib_roi, adu_per_photon, threshold=0.5) ; jf.find_line_roi(sum_img, modules=None, n_modules=4) ; jf.pedestal_check(rec, darks, run, det)
qa.point_table(...) ; qa.retakes(table) ; qa.event_log(...) ; qa.elog_table(...) ; qa.write_csv(path, table)
```
CLI: `python -m seeded_xas_analysis.jf find-roi <smd.h5 | sum.npy> [--modules 3,4] [--out roi.json]`.

## Smalldata layout read (producer `offline/smalldata/seeded_smd.py`; standard smalldata_tools keys as fallback)

`timestamp`; `HxxDg1BmMon|MfxDg1BmMon|MfxDg2BmMon/{totalIntensityJoules, xPositionMeters, yPositionMeters,
peakAmplitudeMax}` (or `peakAmplitude` (N,16)); `gasdet/f11ENRC ...` (all ENRC channels; f11 used as GD,
ASSUMED, AMI Q9); `ebeamh/{ebeamL3Energy, ebeamCharge, ebeamPkCurrBC2}`; `timing/ec162` (or
`timing/eventcodes[:,162]`); `jungfrau/{line_sum, line_phot, bkg_sum, water_sum, elastic_sum, total,
line_max, line_nsat, line_com, line_proj, module_sums}`; `xrt/{proj, integral, max}` (or
`feespec/{hproj, integral}`); `seer/{proj, sum, bkg, max, nsat, nd_com}`; `epics/<alias>` (or
`epicsUser/<alias>`); `seeded_xas` group attrs (config sha256, ROI set ids, pedestal runs).
