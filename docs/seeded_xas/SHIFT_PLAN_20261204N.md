# Run sheet 12/4 night: seeded DCCM Fe K-edge HERFD XANES at MFX

**mfx102094727** · **2026-12-04 18:00 – 12-05 06:00** · shift ID **`20261204N`** · **seeding deadline 00:00** · branch
**`1020947-seeded-xas`** · lenses **TFS 04,05,06, no prefocus, interlock active** (D79) · mono beam never attenuated (D70)

**None of this code has run on hardware.** Treat every `x.` call as first use: read its printout before the next line.
Every method prints `PASS` / `FAIL <reason>` / `DONE`, never crashes the session, and Ctrl-C ends a scan cleanly (DAQ run
ended, points file closed). A refused guard can be overridden with `force=True, reason='...'` (logged), except the three
first-use locks.

**Column "need":** **G** = gates seeded production (skip it and `x.xanes()` refuses), **r** = recording/check only (skip if
short of time, nothing downstream refuses), **man** = done by hand / by someone else, code only records.

## What the code does and does not do automatically

| Step | Automatic? |
|---|---|
| Rowland alignment | **No.** Align the crystal by hand: von Hamos crystal-6 motors `MFX:SPEC:C6:X / :ROT / :TILT`, watching the Fe Kα1 line on the Jungfrau in AMI (`cal` graph module image) with the IP foil in. `x.rowland_align()` only reads those motor RBVs and takes one 60 s check run for the record. |
| CRL alignment (S3) | **Amine/slimbark run it with their code** (`tfs/align.py` on this branch, PR #324). Afterwards `x.s3_crl_align((4,5,6), external=True)` records the lenses-in references for the S1' check; nothing moves. |
| SEER alignment | **No.** Parker stages `MFX:USR:MMS:08/09` by hand ≤ 0.5 mm steps, `x.seer_check()` takes a check run. |
| Crosshairs S1 / S1' | Grabs DG1/DG2 (and IP) YAG centroids; you set exposure/gain, move YAGs when asked. |
| Subscan at every point | **Yes** — inside `x.acceptance()`, `x.xanes()`, `x.sase_xanes()`: 5 SET1 steps, log-parabola centre, dwell. |
| K offset, DCCM offset, D1 | **Yes** — scan + fit, then **you accept** (`x.cal_accept(name)`). |

## Before beam (≈ 17:00–18:00)

| # | Type this | What it does | need |
|---|---|---|---|
| 1 | in the deployed clone: `git fetch && git checkout 1020947-seeded-xas` (PCDS go), restart mfx3 | loads the branch (new `tfs/align.py` loads only at startup) | G |
| 2 | `python scripts/seeded_xas/tier1_readonly.py` | read-only PV table + CA rates (writes blocked) | r |
| 3 | `x.status()` | shift ID, deadline, results folder, constants | G |
| 4 | `x.set_shift('20261204N')` — only if a red TEST block shows | opens this shift's record | G |
| 5 | `caget STEP:XRT1:446:MOTR.RBV`; read foil angles off the XRT screen; `x.profile_set(xrt_fe_foil_position=<deg>, xrt_foil_out_position=<deg>)` | tells E1/S4 where the Fe foil is on the filter wheel | G |
| 6 | dark runs (Jungfrau with PP closed, epix100, Zyla), after each `x.log('DARK jungfrau run 12')` etc. | pedestals recorded | r |
| 7 | AMI: load `ami2/seeded_xas/graphs/mfx_seeded_core.fc`, `_prod.fc`, `_subscan.fc` (`_cal.fc` for P/S) | live views | r |

## Phase P — pink, DCCM OUT (≈ 18:00–18:40)

| # | Type this | What it does | need |
|---|---|---|---|
| 8 | `x.e1_pink_foil()` | XRT parked at 7122.5 eV (stays there all night), pink foil in/out images. Saturated? lower Zyla exposure, rerun | r (parks XRT: do it) |
| 9 | `x.set_sample('ip_foil')` | IP foil sample setting | G |
| 10 | align the Rowland crystal **by hand** (above), attenuate pink as needed | line on the Jungfrau | man |
| 11 | `x.rowland_align()` (then `x.cal_accept('rowland')` if it offers one) | records C6 motor RBVs + 60 s check run | r |
| 12 | Amine's pink CRL test (his code); then `x.s3_crl_align((4, 5, 6), test=True, external=True)` | records that it ran; **lenses must end OUT** | man / r |
| 13 | after one lens y move during 12: `x.blade11_watch(15)` | does blade 11 come out by itself? If not: PI ruling for S3 | r |

## First use — SASE through the DCCM (≈ 18:40–18:50). These open the write locks: all three are required.

| # | Type this | What it does | need |
|---|---|---|---|
| 14 | DG1/DG2 YAGs out; `x.first_use_dccm_insert()` | DCCM IN (pink attenuation still in), MFX att → 1 at IN; opens the DCCM lock | G |
| 15 | `x.dccm_test()` | DCCM +20 eV and back | r |
| 16 | `x.first_use_vernier()` | SET1 +1 eV and back; opens the **vernier lock** (every subscan needs it) | G |
| 17 | `x.first_use_k(acr_list=(lo, hi, step, k_max))` — numbers from the ACR sheet | one SET2 request (+0.5 eV), AO805 toggles; opens the **K lock**. Fails → `x.procedure('k_manual')` | G |

## Phase S — pure SASE, DCCM IN (≈ 18:50–19:40)

| # | Type this | What it does | need |
|---|---|---|---|
| 18 | `x.beam_mode('sase')` | | G |
| 19 | `x.s7_k_offset()` → check printout → `x.cal_accept('k_offset')` | K-request scan, SASE centre on HXX:DG1/GDET → K offset | **G** |
| 20 | `x.s4_dccm_foil()` → `x.cal_accept('dccm_offset')` | DCCM scan over the XRT Fe foil edge, offset = 7111.2 − inflection (offset within ±5 eV, σ ≤ 0.1 eV). Fallbacks: `norm='inout'`; wide `segments=((7070, 7160, 1.0),)` | **G** |
| 21 | `x.set_sample('none')`; `x.s6_spec_maps()` → `x.cal_accept('xrt_map')` | XRT pixel→energy map | r |
| 22 | `x.d1_sase()` → `x.cal_accept('d1_sase')` | SASE throughput reference (needed for SASE acceptance) | G (SASE) |
| 23 | **phone ACR: start seeding** | | |

## Phase W — any mono beam while ACR seeds (≈ 19:40 → seeded)

| # | Type this | What it does | need |
|---|---|---|---|
| 24 | `x.s1_crosshairs()` → `x.cal_accept('trajectory_s1')`; if the IP camera refuses: `x.s1_crosshairs(cams=('DG1', 'DG2'))` | lenses-out YAG references | **G** |
| 25 | `x.s2_dccm_walk()` → `x.cal_accept('trajectory_s2')` | pointing at 7085/7160/7122 eV, ends at 7122 | r |
| 26 | Amine/slimbark align TFS 04,05,06 with the DCCM in (their code; pulse picker is the beam block) | | man |
| 27 | `x.s3_crl_align((4, 5, 6), external=True)` → `x.cal_accept('lenses')` | records lenses-in references (DG2 YAG, wave8) for S1' | r (S1' needs it) |
| 28 | `x.s9_focus((4, 5, 6))` → `x.cal_accept('focus')` | TFS stage z scan on the IP camera (px), parks at the waist | r |
| 29 | SEER by hand (Kapton flag in); `x.seer_check()`; `x.seer_save('ge620_20261204N')` | | man / r |
| 30 | `x.set_sample('ip_foil')`; `x.s8_lag_test()` → `x.cal_accept('lags')` | DG1/DG2 vs Jungfrau lag check | r |
| 31 | jet setup | | man |
| 32 | SASE filler: `x.set_sample('ip_foil')`; `x.acceptance(mode='sase')` → `x.cal_accept('acceptance_sase')`; `x.set_sample('ferricyanide')`; `x.sase_xanes(1)` (repeat) | SASE production while waiting | optional |

## Phase D — seeded beam (before 00:00)

| # | Type this | What it does | need |
|---|---|---|---|
| 33 | `x.beam_mode('seeded')` | | G |
| 34 | `x.s1_check()` → `x.cal_accept('trajectory_s1_seeded')` | trajectory vs S1/S3 references | r |
| 35 | `x.d1_seeded()` → `x.cal_accept('d1_seeded')` | seeded throughput, wide subscan search; ratio < 1.5 → call ACR | **G** |
| 36 | `x.d3_subscan_map()` → `x.cal_accept('subscan_map')` | subscan offset vs energy (record; map mode stays off) | r |
| 37 | `x.set_sample('ip_foil')`; `x.acceptance()` → read the PASS/FAIL table → `x.cal_accept('acceptance')` | full 51-point XANES on the IP foil, subscan at every point (~11 min) | **G** |
| 38 | `x.acceptance()`; `x.repeatability()` → `x.cal_accept('repeatability')` | second scan + repeatability numbers | r |
| 39 | `x.set_sample('ferricyanide')`; `x.xanes(1)` — repeat (≈ 30 scans by 05:00) | **production** | **G** |

## End of shift (≈ 05:05–06:00)

| # | Type this | need |
|---|---|---|
| 40 | `x.solvent_blank()` (once, any time the jet runs water) | r |
| 41 | `x.set_sample('ip_foil')`; `x.acceptance(when='end')` | r |
| 42 | `x.s4_dccm_foil(when='end')` (~5 min, drift of the DCCM offset) | r |
| 43 | `x.end_of_shift()`; `x.checklist_post()` | r |

## If something goes wrong

| Trigger | Type this |
|---|---|
| no seeded beam at **00:00** | `x.beam_mode('sase')`; `x.set_sample('ip_foil')`; `x.acceptance(mode='sase')` (if not passed); `x.cal_accept('acceptance_sase')`; `x.set_sample('ferricyanide')`; `x.sase_xanes(1)` repeat to the end |
| subscan fails a lot | `x.set_throughput_monitor('DG1')` (level 1), or `x.subscan_mode(3, 'reason')` (uses the D3 map, no subscans), or SASE production. Level 2 (AMI-driven) is not usable tonight |
| a guard refuses and you know why it's fine | rerun with `force=True, reason='...'` |
| K request hangs | alert at 60 s, fail at 600 s → call ACR; `x.procedure('k_manual')` |
| pink needed | between scans `x.dccm_out(reason='...')`; back: `x.dccm_in()`, `x.s1_check()` |
| attenuator stuck < 1 after a lens move | TFS/attenuator screen reset; S3 with `blade11_restore=True, reason='PI ruling'` |
| hutch python restarted | `x.status()` (record reloads; locks and accepts survive) |
| lag alarm | `x.log('LAG MfxDg2BmMon 1 run 45')` and keep going |
| `x.xxx` itself is broken | `x.log('...')`, do the step by hand with the beamline objects, keep the DAQ free-running, move on |

Never: insert the 750 prefocus, attenuate mono beam, pause the DAQ or add step transitions.
