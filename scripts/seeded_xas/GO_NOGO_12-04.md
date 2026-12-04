# Go / no-go, 12/4 night shift (mfx102094727, 18:00-06:00, seeding deadline 00:00)

From 05 section 10, cut down to tonight. H = hard (blocks the December code), S = soft. A failed H item goes to the PI, who decides.
Run as mfxopr on mfx-control: `source mfxenv; cd <clone of 1020947-seeded-xas>`. Every command below is read-only unless marked.

| # | Item | Command / who | Gate | Result |
|---|---|---|---|---|
| 1 | Env + imports + DCCM class: pcds-6.0.1, pcdsdevices 11.2.0 from `.../mfx/dev/pcdsdevices`, every shift module imports, `mfx.dccm.DCCM`, `_HW_AVAILABLE True`, no PV write | `python scripts/seeded_xas/tier0_smoke.py --no-user` (pass A: also `./mfxpython --exp mfx102095027`, check `safe_load`) | H | [ ] |
| 2 | December file: `x = User()`, fixed API (50 names), `k_request` in `x.xanes`, `e1_pink_foil(att=1)`, help/status/procedure/checklists/cal_show, `x.dry_run()` on sim devices, no PV write | `python scripts/seeded_xas/tier0_smoke.py` (after `experiments/102094727.py` lands; log next to the JSON). Then in the session `%run scripts/seeded_xas/tier0_smoke.py --no-user` to check `type(dccm).__module__` | H | [ ] |
| 3 | Tier 1 read-only table: SET1/SET2/AO805=1, **SET3 must NOT connect**, DCCM **OUT** + IN/OUT enum strings + readbacks, wave8/GDET rates, ALV:09 ColorMode, Rowland C6 RBVs, SEER Parker RBVs, Kapton flag | `python scripts/seeded_xas/tier1_readonly.py` (about 30 s; `--rate-seconds 60` to match row 1.4). Post the table and `~/seeded_xas_tier1_<time>.json` to the eLog | H | [ ] |
| 3a | Subscan level from the rates: >= 5 updates/s on `HXX:DG1:BMMON:SUM` **and** `GDET:FEE1:241:ENRC` -> level 0. Otherwise level 2 from shift start | last lines of the Tier 1 output (`subscan level 0 VIABLE / NOT viable`). Rerun while an FEH hutch has beam | H | [ ] |
| 3b | MFX attenuator `MFX:ATT:COM:R_CUR`: Step 0 read 3.3e-20 (blades in). WARN in Tier 1. Pink work may run attenuated; `x.dccm_in()` / `x.first_use_dccm_insert()` set T=1 as soon as the state reads IN (D76). Mono beam is never attenuated | Tier 1 row 1.9; PI notes the value | H (at DCCM IN) | [ ] |
| 3c | D24 ruling: the profile's DG1/DG2 PVs are `MFX:DG?:W8:01:*` (live); `MFX:DG?:BMMON:*` are stale. Tier 1 flags any stale PV left in the profile | PI rules. Tier 1 rows marked `stale` | H | [ ] |
| 4-6 | Tier 2 (T2.1 write audit, T2.2-T2.22, sim S1-S6) green on the merged branch | S3DF agent report (`build/reports/`). `pytest tests/seeded_xas -q` on S3DF | H | [ ] |
| 8 | Tier 4 row 4.1: DCCM energy moves with the DCCM **retracted**. A PLC refusal is recorded, not a fail. **Moves the DCCM energy** | `caget SP1L0:DCCM:MMS:STATE:GET_RBV` reads OUT, then `x.dccm_test()` (December file) or `dccm.energy.move(7.122, wait=True)` | H | [ ] |
| 9 | Tier 4 row 4.2: 2 min free-running run with every detector (Jungfrau 16M, epix100, Zyla, Mfx/Hxx BmMon, gasdet, EBeam, timing) | DAQ staff; run number to the eLog | H | [ ] |
| 10 | SEER: epix100 powered and in the partition. Parker RBVs posted (Tier 1 rows 1.11). `x.seer_save('test_1204')`, then `x.seer_restore('test_1204')` answered **no** | PI, DAQ | H | [ ] |
| 12 | **epicsArch (ask DAQ staff, not blocking tonight):** epicsArch has no AO805, DCCM CmdkeV/EstEnergy_RBV/state, AT2L0 T, SEER Parker RBVs or Kapton flag, records XRT `.VAL` only, and samples at 1 Hz. Ask to add the Step 0 s.2.3 lines (needs a DAQ restart). Offline shot assignment uses the points record, so the shift can run without them | DAQ staff; PI approves the lines in `build/step0_facts.md` 2.3 | S tonight (05 says H; points record covers it) | [ ] |
| 13 | AMI-II graphs load. AMI constants file from `User()` pasted (or typed from `x.cal_show(ami=True)`) | DAQ / S3DF agent | S (H if 3a is NOT viable) | [ ] |
| 14 | ACR sheet `06_acr_request_sheet.md` **sent**: pure SASE through phase P, first use and phase S, then the hutch calls for seeding (~100 min). First SET2 = one request to SET2 + 0.5 eV. Seeding deadline 00:00. D57 fallback + PCDS contact printed | PI | H | [ ] |
| 15 | Defaults recorded: coupled seed control (SET3 absent, `x.first_use_seed()` skipped); TFS 04,05,06, no prefocus, no `x.lens_ab()`; Fe Ka1; S4 `norm='xrt_line_over_hxx'`; IP camera `MFX:ALV:09`, scale px only; Rowland = `MFX:SPEC:C6:X/ROT/TILT` | `x.status()` "OPEN parameters" | H | [ ] |
| 16 | Dark runs: Jungfrau 16M (pedestals deployed), epix100 (`scripts/makepeds.sh 2 epix mfx102094727 <run>`), Zyla. Log each with `x.log('DARK <det> run <n>')` | DAQ, PI | H | [ ] |
| 17 | `x.status()` reads shift `20261204N` (not TEST) and deadline 00:00. Else `x.set_shift('20261204N', reason='...')` (allowed from 12:00) | `x.status()` | H | [ ] |
| 18 | S3 code: Amine/slimbark merge by 15:00 (else `tfs.align` of fed1e45). D75 check: pulse picker only with the DCCM IN (`PP_BLOCK` in `tfs/transfocator.py`, `tfs/align.py`) | `git log --oneline -5 -- tfs/`, `grep -n PP_BLOCK tfs/*.py` | S (D75 part H) | [ ] |
| P1 | **Results dir write access (ask data management now):** mfxopr cannot write `/sdf/data/lcls/ds/mfx/mfx102094727/results` (Errno 13 on 11-16). Ask DM to add mfxopr / the experiment group, or have a group member pre-create a subdirectory with an ACL for mfxopr. Otherwise the code writes to `home_fallback` `~/shift_20261204N` and prints the path. Copy that folder to results after the shift | `test -w /sdf/data/lcls/ds/mfx/mfx102094727/results && echo writable \|\| echo NOT-writable`. DM | S (fallback works) | [ ] |
| P2 | AMI constants mirror path: `mkdir -p /sdf/home/m/mfxopr/seeded_xas`, then a read test from an AMI node (profile `ami_constants_mirror`) | mfxopr, DAQ | S | [ ] |

**Never before beam:** first-use methods (`x.first_use_*`), phase methods, `x.dccm_out()`, `x.seer_check()`, `x.seer_restore(...)` answered yes, `x.end_of_shift()`, `x.lens_ab()`. No DCCM insertion, no SET1/SET2 writes, no undulator moves.

## First use at beam start (Tier 5, D74 order). Every call posts its verdict

0. Before beam: dark runs done (item 16), `x.status()` shows `20261204N` (item 17).
1. **Phase P, pink, DCCM OUT:** `x.e1_pink_foil()` (att=1. If the Zyla saturates in AMI T1, lower its exposure/gain and repeat) -> `x.rowland_align()` (attenuator as needed in pink) -> `x.s3_crl_align((4, 5, 6), test=True)` (Amine/slimbark, ~20 min, record only, ends with lenses out). Foil check: HXX:DG1/GD shows no step at the E1 filter changes. A step goes to the PI, and S4 then uses `norm='inout'`.
2. `x.first_use_dccm_insert()`: watch the state reach IN. The code sets the MFX attenuator to 1 at IN and reads AT2L0. If it fails: insert from the PMPS screen, then `x.dccm_in()`.
3. `x.dccm_test()`: +20 eV and back, MOVED (SASE, DCCM in).
4. `x.first_use_vernier()`: SET1 +1 eV and back. Note whether AO805 toggles.
5. `x.first_use_k(acr_list=(lo, hi, step, k_max))`, with ACR's confirmed list: one request to SET2 + 0.5 eV (7116.0 after the 7115.5 hand-over). AO805 must leave 1 within 20 s and return within 30 s. If the `k` lock stays closed: `x.procedure('k_manual')`.
6. (SET3 row skipped tonight: coupled seed control.)
7. **Phase S (SASE):** `x.dccm_in()` (already IN, so no command), `x.s7_k_offset()`, `x.s4_dccm_foil()`, `x.s6_spec_maps()`, `x.d1_sase()`. When D1-SASE passes, **tell ACR to start seeding**.
8. **Phase W:** `x.s1_crosshairs()`, `x.s2_dccm_walk()`, `x.s3_crl_align((4, 5, 6))` (DCCM in, alignment of record), `x.s9_focus((4, 5, 6))`, `x.s10_seer_align()`, `x.s5_xrt_position()`, `x.s6_spec_maps()` (SEER map), `x.s8_lag_test()`, jet. Then SASE production filler: `x.acceptance(mode='sase')` before `x.sase_xanes(n)`.
9. **Phase D (seeded, before 00:00):** `x.beam_mode('seeded')`, `x.s1_check()`, `x.d1_seeded()`, `x.d3_subscan_map()`, `x.acceptance()` twice + `x.repeatability()`, then `x.xanes(n)`. If seeding is not ready by 00:00: SASE production for the rest of the shift.
10. **End:** `x.solvent_blank()`, `x.acceptance(when='end')`, `x.s4_dccm_foil(when='end')`, `x.end_of_shift()`.

PI signature / time: ____________________
