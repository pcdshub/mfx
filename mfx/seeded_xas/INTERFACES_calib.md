# seeded_xas: calibration record, AMI constants file, acceptance checks, SEER (P1-core-B)

Modules: `calib.py`, `amiconst.py`, `acceptance.py`, `seer.py`, `ami_json_loader_snippet.py`.
Spec: package `02_experiment_file_spec.md` sections 4.1, 8, 8b; decision log D5, D43, D53, D59, D63, D67, D68.
All pure or duck-typed: `calib` is stdlib only (shared with P2/P4, Python 3.9-3.13); `amiconst`,
`acceptance`, `seer` need numpy. No hardware import anywhere.

## 1. `calib.py`

### Shift identity (02 4.1, 8.3)

```python
calib.SHIFTS                        # default table; pass your own as shifts=
calib.current_shift(now=None, shifts=None) -> str     # window [start-2h, end+1h], else 'TEST<YYYYMMDD>'
calib.upcoming_shift_hint(now=None, shifts=None) -> "x.set_shift('<id>')" | None   # window starts within 12 h
calib.seeding_deadline(shift_id, shifts=None) -> aware datetime | None              # end - 6 h (D31)
calib.set_shift_problems(new_id, now, shifts, scan_running, current_has_constants, current_id) -> (hard, forceable)
calib.switch_shift(current_rec, new_id, new_shift_dir, now=None, shifts=None, scan_running=False,
                   force=False, reason='', **record_kw) -> CalibrationRecord        # x.set_shift core
calib.shift_folder(results_root, shift_id, home_fallback='~/shift_{shift_id}') -> (Path, is_fallback)
calib.is_test_id(sid), calib.is_dryrun_id(sid), calib.valid_shift_id(sid)
```
`now`: None, epoch seconds, a datetime (naive = US/Pacific) or `'YYYY-mm-dd HH:MM'` local.
`switch_shift` refuses (GuardError) an unknown id or a running scan always; outside [start-6h, end+2h]
or a real-to-real switch while the record holds constants unless `force=True`. It saves the old record
as it stands, opens/creates the new one, appends a `set_shift` event, posts `SHIFT ID a -> b: reason`
and carries `on_ami_trigger` over (not fired). The caller then makes it the current record, does
`settings = new.restore_settings()`, writes `hutch_mfx.json` (profile.to_json) into `new.shift_dir` and
calls `writer.request('set_shift <id>')`.

### CalibrationRecord (single writer of `calib_<id>_latest.json`)

```python
rec = calib.CalibrationRecord.open(shift_dir, shift_id, clock=None, printer=print, post=None, write=True)
#   shift_dir = results/shift_<id> (or the home fallback); loads only calib_<id>_latest.json
rec.on_ami_trigger = writer.request        # called after accept / DARK note / settings change / invalidate
rec.lock                                   # RLock: every mutation + write holds it
rec.latest_path, rec.final_path, rec.calib_dir, rec.fragments_dir

# constants (02 8.5)
rec.propose(name, value, unit, sigma=None, sigma_reason=None, method=None, runs=None, conditions=None,
            **payload_fields) -> entry          # pending.<name>; prints x.cal_accept('<name>')
rec.accept(name, source='live'|'sd', by=None, force=False, reason='', fragment=None) -> entry
rec.reject(name, reason='')
rec.accepted(name, allow_stale=False, when=None) -> entry | None    # this shift, accepted, not stale
#   acceptance / acceptance_sase: when defaults to 'start' (the end-of-shift scan never acts on a guard and
#   never supersedes the start one); when='end' or 'any' to read it
rec.use(name) -> entry                     # raises GuardError if missing/stale, StaleCalibration if other shift
rec.accepted_list(name), rec.pending(name), rec.ledger(name), rec.has_constants()
rec.show(name=None, ami=False, settings=None, printer=None) -> str      # x.cal_show / x.cal_show(ami=True)

# invalidation (02 8.4)
rec.invalidate(names, reason, recheck=())  # marks stale, validity.invalidated, fires AMI hook
rec.on_retune(reason)                      # d1_seeded, subscan_map, repeatability, acceptance
rec.on_seed_control_switch(reason)         # subscan_map, repeatability, acceptance
rec.on_dccm_reinsert(reason)               # trajectory_s1_seeded stale; xrt_map, xrt_position 'recheck'
rec.on_xrt_arm_moved(reason), rec.on_lens_change(reason)

# events, steps, settings
rec.event(type, **detail)                  # types: note dark lag_alarm dccm_in dccm_out crl_align_test set_shift
                                           #        beam_mode retune k_manual hold alert (+ forced invalidate accept)
rec.log_note(note, run=None) -> event      # x.log: 'DARK <det> run <n>' -> dark (+ jungfrau.pedestal_run, AMI hook);
                                           #        'LAG <mon> <lag> run <n>' -> lag_alarm; else note
rec.dark_run('jungfrau') -> int | None, rec.lag_alarms() -> [detail]
rec.step(name, status in pass|fail|aborted|run, run=None, scan_id=None, detail=None)
rec.step_status(name), rec.steps_passed()
rec.settings_change(setting, old, new, reason='', forced=False)   # settings_log row + AMI hook
rec.restore_settings() -> calib.Settings   # 5.3 defaults, then the last value per setting this shift
rec.note_forced(method, unmet, reason)
rec.set_first_use(path, passed, run=None, detail=None)
rec.set_block(path_tuple, value)           # record-only writes, e.g. S4e ('dccm','offset_eV_end'), ('machine',...), ('env',)
rec.add_scan(summary)                      # scans[]
rec.fragments(name=None) / rec.latest_fragment(name)    # this shift only, oldest first; each has _file, _run
rec.finalize() -> (path, problems)         # calib_<id>.json for x.end_of_shift (record-only fragments merged)
rec.save(snapshot=False)
```

`calib.Settings` (dataclass, 02 5.3 defaults): `beam_mode='sase', seed_ctrl='coupled', subscan_mode=4,
remembered_level=0, tput_mon='HXX', i0_mon='DG2', map_mode=False, sample='none', estimator='logparabola'`.
Helpers: `calib.sample_is_jet(name)`, `calib.sample_problem(name)` (refuses foil names other than `'ip_foil'`).

### Errors
`CalibError(ValueError)` validator/bounds refusal, nothing written; `StaleCalibration` another shift's
entry (never forceable, D5); `GuardError(method, unmet)` with `.unmet`.

### Guards (02 5.0, 8.7)
```python
g = rec.guard('method')            # or calib.Guard(rec, 'method')
g.constant(name)                   # accepted, not stale, this shift (StaleCalibration at once otherwise)
g.require(ok, text); g.warn(ok, text); g.never_forceable(ok, text)   # e.g. write locks, RP flag
g.dccm_state(actual, 'IN'); g.beam_mode(actual, want); g.not_test_shift(); g.before_deadline(now)
g.check(force=False, reason='') -> unmet list (forced) | raises GuardError
calib.guard_xanes(rec, settings, dccm_state, lock_ok)          # 8.7 rows, ready made
calib.guard_sase_xanes(rec, settings, dccm_state, lock_ok)
calib.guard_acceptance(rec, settings, dccm_state, mode, lock_ok=True)
calib.guard_map_mode(rec, settings, shift_id, full_only_shifts=('20261204N',))
calib.guard_d1_seeded(rec, now=None, shifts=None)
```
`force=True` logs `FORCED <method>: <unmet>; reason: <reason>` (settings_log `forced:<method>`, eLog
via `post`); the caller tags the run `forced=1`.

### Validator (shared with PA-SCH)
`calib.validate(record_dict) -> list[str]`, `calib.validate_entry(entry, shift_id=None) -> list[str]`,
`calib.bounds(name, entry) -> (refusals, warnings)` (8.4 bounds), `calib.parse_log_note(note)`.

### Storage layout (deviation D-1, see the report)
Top-level block **`ledger`** `{name: [entries oldest first]}` holds every entry ever accepted with its
status (`accepted`, `superseded`, `stale`, `rejected`). It is the source of truth; on every save the 8.2
blocks are regenerated from it as views at the 8.4 JSON paths:

| name | view |
|---|---|
| `dccm_offset` | `dccm` (= entry, `offset_eV` = value if absent; S4e fields via `set_block` kept) |
| `k_offset`, `rowland`, `xrt_position`, `xrt_map`, `seer_map`, `repeatability`, `vernier_follow_offset`, `lens_ab` | block of the same name = the entry |
| `seer_positions` | `seer` |
| `trajectory_s1` / `trajectory_s1_seeded` | `trajectory.s1` / `trajectory.s1_seeded_minus_s1_um` |
| `trajectory_s2` | `trajectory.s2_walk_ip_um` (entry field `s2_walk_ip_um`, else value) |
| `lenses`, `focus` | `lenses[]` (both), `trajectory.ref_lenses_in.s3` / `.s9` (entry field `ref_lenses_in`), `lenses_track.offset_mm` (focus) |
| `d1_sase`, `d1_seeded` | `seeding.d1[]` merged per energy (entry field `d1: [...]`) |
| `subscan_map` | `subscan.{d3, smooth_model, fixed_fwhm_eV, usable_band, k_partition}` |
| `repeatability` | also `subscan.map` (entry field `map`) |
| `lags` | `monitors[]` (entry field `monitors`, else value); optional entry field `jungfrau` merged into `jungfrau` |
| `acceptance` / `acceptance_sase` | `acceptance.seeded[]` / `acceptance.sase[]` |

`ami_exports[]` lists every accepted constant with its shift_id.

### Entry and fragment format (02 8.2; what P4 writes)
An entry is `{id, name, value, sigma, sigma_reason, n, unit, source, status, method{}, runs[], t_utc,
shift_id, conditions{}, accepted_by, accepted_utc, forced, force_reason, plot, inputs_sha256, supersedes}`
plus the block's payload fields at the top level (e.g. dccm_offset: `offset_eV, inflection_dccm_eV,
edge_jump, normalization_option, ...`; acceptance: `scan_id, when, run, checks{}, verdict, edge_jump,
edge_jump_sigma, edge_jump_ref_scan_id, inflection_real_eV, ...`). Required by the validator: `name`,
`shift_id` (= the file's), `unit` (str; `'-'` dimensionless), `value` (not null; for structured
constants the main payload or a verdict string), `sigma` or a non-empty `sigma_reason`, `method` (dict),
`runs` (list), `t_utc` ISO 8601 UTC ending in `Z`. ARP fragments: same schema, `source='sd'`, file
`results/shift_<id>/calib/fragments/run<NNNN>_<name>.json` (`calib.fragment_path(shift_dir, run, name)`),
`<name>` = the 8.4 constant name or a record-only block name (`repointing`, `seer_alignment`,
`seer_transmission_ref`, `clock`, `harmonic`). Fragments of another shift_id are ignored (warning).

### Other
`calib.prior_guesses(results_root, shift_id)` -> dict labelled `prior` from the previous shift's final file
(never a constant, D5). `calib.update_first_use(results_root, record_dict)` -> `results/first_use.json`.
`calib.atomic_write_text/atomic_write_json(path, ...)`, `calib.utc_iso(t)`, `calib.utc_stamp(t)`.

## 2. `amiconst.py` (02 8.8)

```python
amiconst.render(record, settings, ref_fragment, trigger='', t_utc=None, bld_names=None) -> str   # pure
amiconst.compute(record, settings, ref_fragment, bld_names=None) -> (c, shift_of)                # pure, plain Python
amiconst.to_json_obj(...) -> dict                                       # JSON twin
amiconst.write(record, settings, folder, trigger, ref_fragment='auto', mirror=None, printer=print,
               post=None, bld_names=None, t=None) -> Path               # immediate write
amiconst.find_ref_fragment(fragments_dir, shift_id) -> fragment | None  # D53 reference (first >= 10 sigma)
amiconst.show_keys(record, settings) -> str                              # x.cal_show(ami=True)
amiconst.last_write_info(folder, shift_id) -> {path, trigger, written_utc, age_s} | None   # x.status()
amiconst.exec_node(text) -> {'c', 'shift_of'}
amiconst.ORDER, TYPES, KEYS, RECORD_KEYS, SETTINGS_KEYS, GRAPHS

w = amiconst.AmiConstWriter.for_profile(profile, record_fn, settings_fn, printer=print, post=devices.post,
                                        scan_running_fn=lambda: engine.running)
w.request(trigger, post=False) -> Path | None    # deferred while a scan runs (02 N18)
w.scan_started(); w.scan_ended(); with w.scan(): ...
engine.on_scan_end.append(lambda res: w.scan_ended())

watch = amiconst.RefJumpWatch.for_record(w, period=30.0).start()   # daemon; watch.stop(); watch.poll_once()
```
`record`: a CalibrationRecord or its dict. `settings`: `calib.Settings`, any object with the attributes,
or a dict. `folder`: `results/shift_<id>` or its `ami/` subfolder. Files: `ami/ami_constants_<id>.py`
(atomic), `ami/ami_constants_<id>_<YYYYmmddTHHMMSSZ>.py` snapshot per write, `ami/ami_constants_<id>.json`
(same keys/values/shift_of; arrays as lists, NaN as the JSON `NaN` token, `types` per key), the mirror
copy of that JSON when `mirror` (profile `ami_constants_mirror`) is set, `d3_map_<id>.csv` (accepted
`subscan_map`), `seer_tx_ref_<id>.csv` (fragment `seer_transmission_ref`, field `transmission_ref`
as `{e_real_eV: [], t_ref: []}` or `[{e_real_eV, t_ref}]`). Printout:
`AMI constants <path> (<trigger>): paste into core, subscan, cal, prod, trouble`.

Typical User wiring:
```python
rec = calib.CalibrationRecord.open(shift_dir, shift_id, post=devices.post)
settings = rec.restore_settings()
writer = amiconst.AmiConstWriter.for_profile(profile, lambda: self.rec, lambda: self.settings,
                                             post=devices.post, scan_running_fn=lambda: self.engine.running)
rec.on_ami_trigger = writer.request
self.engine.on_scan_end.append(lambda res: writer.scan_ended())
writer.request('User()')
self.watch = amiconst.RefJumpWatch.for_record(writer).start()
# x.set_shift: self.rec = calib.switch_shift(self.rec, new_id, new_dir, ...); self.settings = self.rec.restore_settings()
#              profile.to_json(new_dir / 'hutch_mfx.json'); writer.request('set_shift %s' % new_id)
# setters: after changing self.settings, call rec.settings_change(name, old, new, reason) (fires the hook)
# x.solvent_blank: writer.request('solvent_blank start') / ('solvent_blank end')
```
Missing-value rules: float NaN, array `np.array([], dtype=float)`, str `''`, int keys NaN
(`jf_dark_run`, `s6_kapton_in`); `shift_of[key] = ''`. `gd_min_mJ` falls back to the profile 0.02 mJ
with the current shift_id (a profile constant, not a calibration).

`ami_json_loader_snippet.py`: PythonEditor node text that loads the JSON mirror (begin_run, then mtime
check at most every 2 s) and returns the same `{'c', 'shift_of'}`; set `PATH`.

## 3. `acceptance.py` (02 8.6)

```python
acceptance.evaluate(rows, mode='seeded'|'sase', d1=[(e, t)], status=None, positions={'start':{mon:(x,y)},
                    'end':{...}}, refs={mon:(x,y)}, s1_check_passed=None, signals=None, ref_jump=None,
                    plan_key=None, n_expected=51) -> {checks, verdict, live_verdict, failed, pending, edge, ...}
acceptance.edge_jump(e, mu) -> {jump, sigma, n_pre, n_post, slope, intercept}
acceptance.jump_rule(jump, sigma, ref_jump=None) -> check (is_reference)
acceptance.judge_series([(scan_id, jump, sigma), ...]) -> (checks, ref_scan_id, ref_jump)
acceptance.step_jumps(e, mu, mu_sigma=None, sigma_fallback=None) -> [steps > 4 sigma outside 7108-7125]
acceptance.merge_fragment(result, pa_d4_fragment, ref_jump=None) -> result
acceptance.d1_levels(entry, 't_seeded'|'t_sase') -> [(e, t)]
acceptance.verdict_line(result) -> 'PASS ...' | 'FAIL acceptance: <checks>' | 'DONE ... waiting for ...'
```
`checks` = `{name: {source, value, rule, verdict}}` with names `points_complete, subscan_fitted,
throughput, lag0, trajectory, edge_jump, roi_steps, time_per_point`. `signals`: `{e_real_eV, mu |
(roi, i0), mu_sigma, lags: {DG1, DG2}, roi_centroid_in, edge_jump, edge_jump_sigma}`; checks without
data are `pending`. `d1` in the units of the rows' `tput_ratio`.

## 4. `seer.py` (02 8b, Ge(620) only)

Devices protocol (= `devices.Devices`): `get(pv)`, `put(pv, value, wait=, timeout=)`, `pp_state()`,
`dccm_state()`, `post(msg, tag=, run=)`, `profile.{seer_parker, seer_crystal_motors, seer_detector,
seer_kapton_flag_pv}`.
```python
seer.tag_for(shift_id) -> 'ge620_<shift_id>'
seer.save(devices, tag, shift_id, shift_dir=None, home=None, extra_pvs=()) -> rec    # no PV write
seer.restore(devices, tag, shift_id, shift_dir=None, home=None, scan_running=False, ask=input,
             step_max_mm=0.5) -> {moved, reason, steps, saved}   # pulse picker CLOSED, typed 'yes', Parker only
seer.check(devices, shift_id, run_dwell=None, reader=None, run_length=60, energy=7122.0,
           scan_id=None) -> {run, run_name, parker_rbv, line, text}   # refuses unless DCCM IN
seer.coverage(coef=(a0,a1,a2) | two_points=(px_a,e_a,px_b,e_b), n_px=620, p0_px=0.0) -> {ok, lo_eV, hi_eV, text}
seer.centroid(profile1d), seer.projection(img, roi, rotation_deg), seer.bragg_deg(e), seer.von_hamos_position_mm(e)
```
`run_dwell(run_length=, sample='kapton', kind='seer_check', run_name='kapton_seer_ge620_elastic_<scan_id>',
energy=, record=)` is the steps layer's one-dwell scan-engine call; it returns a dict with `run`.
