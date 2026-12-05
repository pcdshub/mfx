# Shift plan 12/4 night: seeded DCCM Fe K-edge HERFD XANES at MFX

**mfx102094727** (proposal 1020947, PI Leland Gee) · **2026-12-04 18:00 – 12-05 06:00** · shift ID **`20261204N`** ·
**seeding deadline 00:00** · code: pcdshub/mfx branch **`1020947-seeded-xas`** (commit printed by `x.status()`), experiment
file `experiments/102094727.py`.

This is the one document for the shift. It supersedes `01_experiment_plan_20261204` for the 12/4 night wherever they
differ (D79: no prefocus, TFS interlock active; build facts of 2026-12-04). Every call below is exactly as in the code
(`x.help()`, `x.procedure('<block>')` print the same).

## Rules that hold all shift

1. **Mono beam is never attenuated** (D70). With the DCCM in, YAG/camera work uses exposure and gain only. The only
   attenuator writes are automatic: `x.dccm_in()` sets T = 1 the moment the DCCM reads IN; `x.dccm_out()` lowers to 1e-2
   right before removal. Pink beam (DCCM out) may be attenuated by the operator.
2. **Lenses: TFS 04,05,06 (58.8 µm), no prefocus, interlock active** (D79). Legal over the whole scan, trips only above
   ~8.19 keV. Never insert the 750 prefocus (`MFX:DIA:XFLS` must read OUT; scans, S3 and S9 refuse otherwise). TFS stage
   parked at the S9 waist for the whole scan (model 168.8 mm at 7122 eV). Lens moves with the DCCM in: pulse picker is
   the only beam block (D75/D78).
3. **DAQ always free-running**: one run per scan, never pause, never step transitions — not for K moves, beam drops or
   anything else (D34). The scan writes the points record; Ctrl-C ends the run cleanly and writes an abort row.
4. **Nothing from an earlier shift is a calibration** (D5). Each constant: look with `x.cal_show()`, accept with
   `x.cal_accept(name)` (shift lead). The XRT Fe-foil inflection is 7111.2 eV, always (D17); the IP foil never sets energy.
5. **Grid** (D29, real eV): 7085–7100/5, 7105–7109/1, 7110–7117/0.5, 7118–7140/1, 7145–7160/5 = 51 points, 3 s dwell,
   full subscan at every point (D15), **~11–12 min per scan**, one K window (±40 eV) around ~7122 eV, no K step.
6. **I0 = DG2** default (`x.set_monitor(i0='DG1'|'DG2')`); throughput monitor HXX:DG1/gas detector for subscans.
   Lag alarm → `x.log('LAG <monitor> <lag> run <n>')`, keep taking data (D55).
7. Every settings change / odd event → `x.log('...')` with the reason. AMI constants: after each printed
   `AMI constants ... paste into ...` line, paste the file into the `constants` node of each loaded graph **between runs only**.

## Before 18:00 (PI at mfx-control)

| # | Do | Pass |
|---|---|---|
| 1 | Deployed clone: `git fetch && git checkout 1020947-seeded-xas` (PCDS/PI go), **restart mfx3** | session starts on pcds-6.0.1; `import tfs.transfocator as T; T.PP_BLOCK` → True |
| 2 | `python scripts/seeded_xas/tier0_smoke.py` | 0 FAIL |
| 3 | `python scripts/seeded_xas/tier1_readonly.py` (read only, writes blocked) | SET3 absent; DCCM OUT; HXX:DG1 & GDET ≥ 5 updates/s → subscan level 0; `MFX:DG?:W8:01:SUM` live; MFX att reads its value (goes to 1 at insertion) |
| 4 | `x.status()`; red TEST block → `x.set_shift('20261204N')` | shift 20261204N, deadline 00:00, results folder shown |
| 5 | `x.checklist_pre()`, `x.dry_run()` | dry run PASS |
| 6 | Read `STEP:XRT1:446:MOTR.RBV`; find the Fe-foil and out angles on the XRT screen; `x.profile_set(xrt_fe_foil_position=<deg>, xrt_foil_out_position=<deg>)` | E1/S4 no longer refuse |
| 7 | Dark runs: Jungfrau 16M (pulse picker closed), epix100, Zyla; after each `x.log('DARK jungfrau run <n>')` etc. | 3 DARK entries |
| 8 | AMI: load `ami2/seeded_xas/graphs/mfx_seeded_core.fc` (+ `cal`, `subscan`, `prod`); paste constants | A2 shows "missing" (normal before accepts) |
| 9 | ARP: job per `offline/arp/README.md` (END_OF_RUN, `--points-root /sdf/home/m/mfxopr/seeded_xas/mfx102094727/results`) | — |
| 10 | People: ACR sheet (06) sent; DAQ staff asked for the epicsArch lines (`build/step0_facts.md` §2.3) and more AMI workers; DM asked to add mfxopr to the experiment group | — |

Known limits tonight (not blockers): epicsArch is 1 Hz and lacks the DCCM setpoint/readback → AMI bins on E from
`DCCM_th1` ("uncal."), AMI-driven subscan (ladder level 2) is not usable; IP camera `MFX:ALV:09` reports px (no µm
scale); ARP results may lag a scan (Jungfrau read time); results go to the mfxopr home if DM has not fixed access.

## Timeline (phases open on beam state, not clock; times are targets)

| Target | Phase | Beam | Calls (in order) |
|---|---|---|---|
| 18:00–18:40 | **P** | pink, DCCM OUT | `x.e1_pink_foil()` · `x.set_sample('ip_foil')` · `x.rowland_align()` → `x.cal_accept('rowland')` · `x.s3_crl_align((4, 5, 6), test=True)` (~20 min, Amine/slimbark) · `x.blade11_watch(15)` after one lens y move |
| 18:40–18:50 | **first use** | SASE through DCCM | `x.first_use_dccm_insert()` · `x.dccm_test()` · `x.first_use_vernier()` · `x.first_use_k(acr_list=(lo, hi, step, k_max))` · (`x.first_use_seed()` reports SET3 absent) |
| 18:50–19:40 | **S** | pure SASE, DCCM IN | `x.beam_mode('sase')` · `x.s7_k_offset()` → `x.cal_accept('k_offset')` · `x.s4_dccm_foil()` → `x.cal_accept('dccm_offset')` · `x.set_sample('none')`; `x.s6_spec_maps()` → `x.cal_accept('xrt_map')` · `x.d1_sase()` → `x.cal_accept('d1_sase')` · **tell ACR: start seeding** |
| 19:40–~22:00 | **W** | any mono | `x.s1_crosshairs()` → accept `trajectory_s1` · `x.s2_dccm_walk()` → `trajectory_s2` · `x.s3_crl_align((4, 5, 6))` → `lenses` · `x.s9_focus((4, 5, 6))` → `focus` · `x.s10_seer_align()` … `x.s10_seer_align(done=True)` → `seer_positions`; `x.seer_save('ge620_20261204N')` · `x.s5_xrt_position()` → `xrt_position` · `x.s6_spec_maps()` again (SEER map, if SASE) · `x.set_sample('ip_foil')`; `x.s8_lag_test()` → `lags` · jet setup · **SASE filler**: `x.beam_mode('sase')`; `x.set_sample('ip_foil')`; `x.acceptance(mode='sase')` → `acceptance_sase`; `x.set_sample('ferricyanide')`; `x.sase_xanes(n)` |
| when seeded (**before 00:00**) | **D** | seeded | `x.beam_mode('seeded')` · `x.s1_check()` → `trajectory_s1_seeded` · `x.d1_seeded()` → `d1_seeded` · `x.d3_subscan_map()` → `subscan_map` · `x.set_sample('ip_foil')`; `x.acceptance()` → `acceptance` · `x.acceptance()`; `x.repeatability()` → `repeatability` · `x.set_sample('ferricyanide')`; `x.xanes(n)` (production, repeat) |
| 05:05–06:00 | **end** | mono | `x.solvent_blank()` (if not done earlier) · `x.set_sample('ip_foil')`; `x.acceptance(when='end')` · `x.s4_dccm_foil(when='end')` (S4e, ~5 min) · `x.end_of_shift()` · `x.checklist_post()` |

Production budget: seeded at ~22:30 → D calibrations + two acceptance scans ~45 min → ferricyanide ~23:15–05:05 ≈ 30
scans. Each `x.xanes(n)` refuses ferricyanide until an acceptance scan has passed this shift.

## What to check at each step (AMI graph in brackets)

- **E1** [trouble/cal]: foil-out image not saturated — else lower Zyla exposure/gain and repeat (operator call, D66).
  Parks XRT at 7122.5 eV for the rest of the shift. Pink: TFS lenses out.
- **Rowland** [cal, Jungfrau module image]: line on the expected modules; then set the Jungfrau ROI in the `prod`/`core`
  graphs (`jf_roi` node PARAMS, or regenerate with `--jf-roi`).
- **Pink CRL test**: record only, ends with all lenses out. **Blade 11**: if `x.blade11_watch` says blade 11 stays in, the
  S3 of record needs the PI ruling `x.s3_crl_align((4, 5, 6), blade11_restore=True, reason='PI ruling …')` (sets T = 1
  only, never lower); otherwise every lens move will alert after 10 s with the picker closed.
- **First use**: insertion with the pink attenuation still in, T → 1 at IN; DG1/DG2 YAGs out first. `dccm_test` VERDICT
  MOVED; vernier ±1 eV follows; K request → AO805 toggles. If `first_use_k` fails: `x.procedure('k_manual')` (ACR sets K
  by hand; K-writing methods run with `force=True, reason='k_manual …'`).
- **S7** [cal C7]: SASE centre vs K request → K offset. **S4** [cal C4]: XRT Fe-foil edge, offset = 7111.2 − inflection,
  |offset| ≤ 5 eV, σ ≤ 0.1 eV; fallback `x.s4_dccm_foil(norm='inout')`; wide fallback
  `segments=((7070, 7160, 1.0),)`. **S6**: XRT map (first run); SEER map from the repeat after S10. **D1-SASE**: SASE
  throughput reference.
- **S1/S2/S9** [trouble]: crosshair/beam position by exposure and gain. S2 ends at 7122 eV for S3 and S9.
- **S3 of record**: DCCM in, pulse-picker-only block; S3 refuses if `PP_BLOCK` is missing (restart mfx3).
- **S10 SEER**: Kapton flag in (stays in for production), `x.seer_check()` for the elastic line, Parker stages
  MFX:USR:MMS:08/09 by hand in ≤ 0.5 mm steps.
- **S8** [core lag panel]: DG1, DG2 correlate with the Jungfrau ROI at lag 0; a nonzero lag is tagged, not fatal.
- **D1-seeded**: seeded/SASE throughput ratio; < 1.5 → call ACR (seeding not good enough).
- **D3** [subscan]: subscan offset vs energy, record of the map (map mode stays OFF tonight).
- **Acceptance** (IP foil, HERFD) [prod]: every point recorded; subscan fitted at ≥ 95 % of points; throughput near
  the D1 seeded level; DG1/DG2 lag 0; S1' trajectory in tolerance; edge jump ≥ 10σ of pre-edge noise (first scan), later
  scans ≥ 50 % of the first; time per point near 13 s. The printout gives PASS/FAIL per check; shift lead accepts.
- **Repeatability**: two back-to-back full-subscan scans, offsets agree ≤ 0.15 eV rms, none > 0.3 eV, drift < 0.2 eV/h
  (recorded tonight; map mode not used).
- **Production** [prod]: live XANES accumulating; [subscan] AMI − hutch centre small; watch gas detector and DG2 in
  [core]. Between scans paste new constants if any were printed.

## Contingencies

| Trigger | Action |
|---|---|
| Seeded beam not ready at **00:00** | `x.beam_mode('sase')`; SASE acceptance if none passed (`x.acceptance(mode='sase')`); SASE production (`x.sase_xanes(n)`) for the rest of the shift; seeded work moves to 12/6 (D31) |
| Seeded beam lost mid-shift | finish/abort the scan (Ctrl-C), `x.log(...)`, SASE filler until ACR restores; after recovery `x.s1_check()` and `x.d1_seeded()` |
| Subscan fits fail / flagged points pile up | ladder `x.subscan_mode(level, reason)`: 1 = DG1 or DG2 as throughput monitor (`x.set_throughput_monitor('DG1')`); 3 = subscan map without subscans (needs accepted D3 map); 4 = SASE production. Level 2 (AMI-driven) not available tonight (1 Hz epicsArch) |
| K request does not complete (AO805) | method alerts after 60 s and fails after 600 s; call ACR; `x.procedure('k_manual')` |
| Need pink for troubleshooting | between scans `x.dccm_out(reason='…')` (`x.procedure('pink')`); back with `x.dccm_in()` then `x.s1_check()` |
| Attenuator readback not 1 after a lens move (alert, picker closed) | reset from the TFS/attenuator screen; or with PI ruling `blade11_restore=True` (S3) |
| DCCM move timeout | first/large moves get 300 s automatically; if it still fails, check the DCCM PLC screen; nothing moves until you rerun |
| hutch python restart mid-shift | `x.status()` restores this shift's record (constants, accepts, first-use locks); re-paste AMI constants |
| Lag alarm in production | `x.log('LAG <monitor> <lag> run <n>')`, keep going (corrected offline) |
| pcds-6.0.1 broken | fallback pcds-5.9.1 only with PCDS agreement, shift lead decides and logs (D57) |

## Constants accepted tonight (`x.cal_accept(name)`)

`rowland`, `k_offset`, `dccm_offset`, `xrt_map`, `d1_sase`, `trajectory_s1`, `trajectory_s2`, `lenses`, `focus`,
`seer_positions`, `xrt_position`, (`seer_map` from the S6 repeat), `lags`, `acceptance_sase`, `trajectory_s1_seeded`,
`d1_seeded`, `subscan_map`, `acceptance`, `repeatability`. `x.cal_show()` lists pending and accepted values with their
shift ID; `x.cal_show(ami=True)` prints the AMI constants in node order.

## Open items the PI decides on shift

D24 DG1/DG2 PVs (`MFX:DG?:W8:01`, shipped as default) · blade-11 ruling (D78) · XRT foil angles · Kapton flag IN value
(`MFX:USR:ao1:4`, recorded only) · Fe Kα1 vs Kβ line (OPEN 4, Kα1 assumed) · jet diameter (OPEN 5) · whether to ask
ACR for more pure-SASE time (OPEN 10). Full list: `BUILD_STATUS.md`.
