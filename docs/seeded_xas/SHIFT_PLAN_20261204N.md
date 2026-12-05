<div class="runhead">MFX shift plan 2026-12-04 (v1): seeded DCCM Fe K-edge HERFD XANES, first shift. Draft, roles only.</div>

# MFX Shift Plan, 2026-12-04 18:00 to 12-05 06:00

**First seeded XAS shift: beam alignment and crosshairs, Rowland alignment, DCCM first use, per-shift calibration, acceptance scan on the IP foil, then seeded Fe K-edge HERFD XANES on ferricyanide**

| Item | Value |
|---|---|
| Hutch / energy | MFX, Fe K edge, 7.085 to 7.160 keV. Pink beam for alignment and the Rowland setup; DCCM (SP1L0) in for every calibration and every scan. Mono beam is never attenuated. |
| Experiment | `mfx102094727` (proposal 1020947, PI Leland Gee). hutch-python loads `experiments/102094727.py`; the User instance is `x`. Shift ID `20261204N`. |
| Code | pcdshub/mfx branch `1020947-seeded-xas`, cut from `1020945-undulator-1116` (d5e5602). Includes Amine's TFS ring alignment (PR #324). `x.status()` prints the commit. None of the new code has run on hardware. |
| Beam | SASE through the DCCM first (~100 min of pure SASE asked), then self-seeded (HXRSS). Seeding deadline **00:00**: if seeded beam is not ready, SASE production to the end. |
| Lenses | **TFS 04, 05, 06** (58.8 µm), **no prefocus, TFS interlock active** (D79). Out until S3; in from S3 on. Stage parked at the S9 waist (model 168.8 mm at 7122 eV). Section 4b. |
| Detectors | Rowland spectrometer (LiNbO3 (2 3 -4), R 200 mm, Fe Kα1) on **ePix100 `epix100_0`** = the HERFD signal. SEER (Ge(620), R 250 mm) on **ePix100 `epix100_1`**. Jungfrau 16M = forward scattering. XRT spectrometer Zyla upstream. I0 = MFX:DG2 (default), DG1 recorded; throughput monitor HXX:DG1 / gas detector. |
| Energy scale | XRT Fe foil first inflection = **7111.2 eV**, always. DCCM offset (step S4) is a software constant. Nothing from an earlier shift is a calibration. |
| Scan | 51 points: 7085-7100/5, 7105-7109/1, 7110-7117/0.5, 7118-7140/1, 7145-7160/5 eV; 3 s dwell; a 5-point subscan of the vernier (SET1) at every point; ~11-12 min per scan; one K window, no K step. One free-running DAQ run per scan. |
| Sample | IP Fe foil (alignment, acceptance scans); 20 mM ferricyanide, 20 ml recirculating, Rayleigh jet; water for one solvent blank. |
| Roles | Table below. No names in this document by design, except the TFS alignment owners. |

<div class="rule"><b>Rules for tonight.</b> No attenuator with the DCCM in: YAGs and cameras use exposure and gain. The DAQ runs free; never pause it or add step transitions. Never insert the 750 prefocus. Each constant is accepted by the shift lead with <code>x.cal_accept(name)</code>. Every x. method prints <code>PASS</code>, <code>FAIL &lt;reason&gt;</code> or <code>DONE</code> and never kills the session; read the printout before the next line. Ctrl+C ends a scan cleanly. A refusal you understand can be overridden with <code>force=True, reason='...'</code> (logged), except the three first-use locks.</div>

## Goals, in priority order

| # | Goal | Success looks like | Block |
|---|---|---|---|
| A | Beam on the reference path | Crosshairs on the DG1/DG2 YAGs and the IP camera, beam centred through the hutch; DCCM-in trajectory recorded (S1) | 18:00 on |
| F | First use of the DCCM, SET1 and SET2 | DCCM goes IN and the attenuator returns to 1; SET1 ±1 eV followed; one K request acknowledged by AO805 | 18:45 |
| C | Per-shift calibration | K offset (S7), DCCM offset (S4, σ ≤ 0.1 eV), D1 throughput, lenses aligned (Amine/slimbark), crosshairs, focus | 19:00 to seeded |
| 1 | Seeded acceptance scan on the IP foil | Every point recorded, subscan fitted at ≥ 95 % of points, HERFD edge ≥ 10σ, ~13 s per point | when seeded |
| 2 | Seeded HERFD XANES on ferricyanide | ~30 full-subscan scans by 05:00 | to 05:05 |
| 3 | End-of-shift record | Solvent blank, end acceptance scan, S4e drift | 05:05 to 06:00 |

## Roles tonight

| Role | Owns tonight | Call when |
|---|---|---|
| Shift lead (MFX) | Plan, decisions, every mfx3 call, constant accepts, go/no-go, shift log | always present |
| Hutch operator | Access and search, pulse picker, attenuator in pink, YAG states, DAQ start/stop | access, beam on/off |
| ACR | Beam, K, SET1/SET2 listener, seeding setup, seeded beam declared | first use, start seeding, beam questions |
| TFS alignment (Amine Lamouchi, slimbark) | Pink CRL test in phase P, the CRL alignment of record with the DCCM in, their own code | phase P, phase W |
| XES lead | Rowland crystal alignment, epix100_0 ROI; SEER on epix100_1 | phase P, ROI doubts |
| Sample lead | Rayleigh jet, ferricyanide recirculation, water blank | jet setup |
| Analysis lead (remote) | ARP end-of-run results, acceptance numbers, live/offline comparison | after each calibration run |
| DAQ on-call | DAQ, epix100_0/1, Jungfrau, AMI | crash a restart does not fix |
| PCDS controls | hutch-python, DCCM PLC, cameras, epicsArch | controls fault |

## Contents

Part 1. Procedures: 1 Shift at a glance · 2 Before the shift · 3 Pre-experiment checklist · 4 Start of shift: code · 4a Seeing the detectors: one AMI graph · 4b Lenses (CRLs) · 5 18:00 beam alignment and crosshairs (pink) · 6 Rowland alignment and the pink CRL test · 7 18:45 DCCM in, first use · 8 19:00 pure SASE calibration (S7, S4, S6, D1) · 9 Phase W: alignment with the DCCM in, SASE filler · 10 Seeded block and production · 11 When things fail · 12 06:00 end of shift and post-experiment checklist.
Part 2. Reference: A What the code does automatically · B PVs and devices · C Constants and guards · D Risks and assumptions · E What each step does.

<div class="pb"></div>

# Part 1. Procedures

## 1. Shift at a glance

Phases open on beam state, not clock; times are targets. SASE production fills any wait for seeding.

| Time | Block | mfx3 calls (x = experiment file) | Section |
|---|---|---|---|
| 17:00 | Code and checks | `git checkout`, mfx3, `x.status()`, `x.checklist_pre()`, `x.dry_run()`, darks | 3, 4 |
| 18:00 | Beam alignment, pink | YAGs in, crosshairs, beam centred (by hand, camViewer) | 5 |
| 18:20 | Rowland, pink CRL test | `x.e1_pink_foil()`, `x.set_sample('ip_foil')`, Rowland by hand, `x.rowland_align()`, Amine's pink test, `x.s3_crl_align((4, 5, 6), test=True, external=True)` | 6 |
| 18:45 | DCCM in, first use | `x.first_use_dccm_insert()`, `x.dccm_test()`, `x.first_use_vernier()`, `x.first_use_k(acr_list=...)` | 7 |
| 19:00 | Pure SASE calibration | `x.s7_k_offset()`, `x.s4_dccm_foil()`, `x.s6_spec_maps()`, `x.d1_sase()`; **ACR: start seeding** | 8 |
| 19:45 | Phase W | `x.s1_crosshairs()`, `x.s2_dccm_walk()`, Amine's S3, `x.s3_crl_align((4, 5, 6), external=True)`, `x.s9_focus((4, 5, 6))`, SEER, `x.s8_lag_test()`, jet; SASE filler `x.acceptance(mode='sase')`, `x.sase_xanes(1)` | 9 |
| seeded, before 00:00 | Seeded block | `x.beam_mode('seeded')`, `x.s1_check()`, `x.d1_seeded()`, `x.d3_subscan_map()`, `x.acceptance()` ×2, `x.repeatability()` | 10 |
| to 05:05 | Production | `x.set_sample('ferricyanide')`, `x.xanes(1)` repeated | 10 |
| 05:05 | End of shift | `x.solvent_blank()`, `x.acceptance(when='end')`, `x.s4_dccm_foil(when='end')`, `x.end_of_shift()` | 12 |

`x.procedure('P')` (also `'first_use'`, `'S'`, `'W'`, `'D'`, `'end'`, `'sase'`, `'ladder'`, `'pink'`, `'k_manual'`, `'seer'`) prints the short step list for a block in the mfx3 terminal.

## 2. Before the shift: asks to ACR and DAQ

| Item | Ask | Why |
|---|---|---|
| Pure SASE | ~100 min of SASE through the DCCM from beam start before the seed crystal goes in | phase P, first use and phase S need SASE |
| Hutch writes | MFX writes SET1 (vernier, every subscan point) and SET2 (K, once per window); SET3 does not exist | coupled seed control tonight |
| ACR list | K request list and cap covering 7085-7160 eV real (K window ±40 eV around ~7122 eV) | `x.first_use_k(acr_list=(lo, hi, step, k_max))` takes these numbers |
| Girder dead band | ~1 µm so K steps take ~11-18 s | K steps are rare tonight |
| Seeded beam | Declared at least ~10 min before 00:00 | seeding deadline |
| epicsArch (DAQ staff) | Add AO805, DCCM setpoint/readback, DCCM state, AT2L0, XRT RBVs (list in `build/step0_facts.md` §2.3); needs a DAQ restart | not blocking: points files carry the same; AMI bins on the DCCM TH1 angle meanwhile |
| Data management | Add mfxopr to the experiment group (results dir) | else results go to `/sdf/home/m/mfxopr/seeded_xas/...` |

## 3. Pre-experiment checklist

Everything here happens before beam. A short form prints in mfx3 with `x.checklist_pre()`.

**Code and controls (by 17:30)**

- ☐ **Branch.** `1020947-seeded-xas` checked out in the hutch clone, mfx3 restarted (section 4). `python -c "import tfs.transfocator as T; print(T.PP_BLOCK)"` prints True.
- ☐ **Environment** pcds-6.0.1 (`mfxenv`), /dev pcdsdevices v11.2.0.
- ☐ **Shift ID.** `x.status()` shows `20261204N`; a red TEST block means run `x.set_shift('20261204N')`.
- ☐ **Read-only PV check:** `python scripts/seeded_xas/tier1_readonly.py`; SET3 must not connect; HXX:DG1 and GDET ≥ 5 updates/s (subscan level 0); `MFX:DG1:W8:01:SUM`, `MFX:DG2:W8:01:SUM` live.
- ☐ **XRT filter wheel.** `caget STEP:XRT1:446:MOTR.RBV`; Fe foil and out angles from the XRT screen; `x.profile_set(xrt_fe_foil_position=<deg>, xrt_foil_out_position=<deg>)`.
- ☐ **Dry run.** `x.dry_run()` passes (simulated devices, moves nothing).
- ☐ **Prefocus** `MFX:DIA:XFLS` OUT. TFS lenses out.
- ☐ **DCCM** reads OUT; attenuator as the pink work needs.

**Detectors and analysis**

- ☐ **Darks:** epix100_0 (Rowland), epix100_1 (SEER), Zyla, Jungfrau (pulse picker closed). After each: `x.log('DARK epix100_0 run <n>')` etc.
- ☐ **AMI:** load `mfx_seeded_all.fc` (section 4a); detector images up. Paste the AMI constants file into its `constants` node whenever hutch python prints `AMI constants ... paste into ...` (between runs).
- ☐ **ARP:** end-of-run job per `offline/arp/README.md`.
- ☐ **Kapton flag** (SEER scatter target) control known; IP foil and jet positions known.

## 4. Start of shift: code

Operator machine, terminal 1:

```
cd /cds/group/pcds/pyps/apps/hutch-python/mfx
git fetch
git checkout 1020947-seeded-xas
git log -1 --oneline          # note the commit in the elog
mfx3
```

If git complains about ownership: `git config --global --add safe.directory /cds/group/pcds/pyps/apps/hutch-python/mfx`. If another experiment is active: `exec(open('experiments/102094727.py').read()); x = User()`.

Terminal 2, backup log (leave running all shift):

```
camonitor MFX:USER:MCC:EPHOT:SET1 MFX:USER:MCC:EPHOT:SET2 SIOC:SYS0:ML07:AO805 \
  SP1L0:DCCM:MMS:STATE:GET_RBV SP1L0:DCCM:CTC:CRYS:01:EstEnergy_RBV MFX:ATT:COM:R_CUR \
  | tee ~/seeded_20261204.log
```

In mfx3, before beam:

```
x.help()                 # method list in shift order
x.status()               # shift 20261204N, deadline 00:00, results folder, constants
x.checklist_pre()
x.dry_run()              # whole sequence on simulated devices, moves nothing
x.procedure('P')         # also 'first_use', 'S', 'W', 'D', 'end'
```

## 4a. Seeing the detectors: one AMI graph

Load **one** file in the AMI client on mfx-daq: **`/sdf/home/l/lbgee/fc_files/seeded_1020947/mfx_seeded_all.fc`** (also on the branch, `ami2/seeded_xas/graphs/`). If it runs slowly, load `mfx_seeded_all_nojungfrau.fc` instead (same graph without the Jungfrau image, which costs the most to decode).

| Part of the graph | What it shows |
|---|---|
| **Detector images (up by default, unfiltered)** | Rowland `epix100_0` (2×2 binned), SEER `epix100_1` (2×2), Jungfrau 16M (8×8 binned, modules tiled, not true geometry); about one image per second; a max scalar next to each for saturation. Watch these for detector protection at every beam change. |
| **ePix noise filter (spectroscopy path)** | after the images, pixels below **2 keV** are set to 0 on both ePix100s (the psana calibrated frame is already in keV: photon peak ~7 keV, noise σ ~0.25 keV). Optional variance mode (sklearn VarianceThreshold, noisy-pixel mask computed once per run): regenerate with `--epix-filter var`. A filtered Rowland image is shown for placing the ROI. |
| **Spectroscopy** | Rowland ROI sum (filtered) = HERFD signal; SEER projection and centroid (filtered) |
| **Beam** | gas detector, HXX:DG1, DG1, DG2 strip charts; throughput HXX:DG1 / GDET |
| **Scan** | live XANES: Rowland ROI / DG2 vs DCCM energy (from TH1, uncalibrated); newest subscan window |
| **constants** | the paste node (below) |

**Rowland alignment view.** Use the `epix100_0` image to steer the C6 motors by hand. Set the ROI on the line in the `rowland_roi` node PARAMS (`r0,r1,c0,c1`, Apply between runs); the default is the full frame.

**Constants.** When hutch python prints `AMI constants <file> ... paste into ...`, paste that file into the `constants` node (between runs). Until then the graph uses defaults (I0 = DG2, gas detector cut 0.02 mJ).

Not yet verified live: that the images update at the expected rate (replay loaded without errors but the image fetch was not confirmed). If images do not appear, open a plain AMI image view of `epix100_0:raw:calib`, `epix100_1:raw:calib`, `jungfrau:raw:image`.

## 4b. Lenses (CRLs): what goes in, when, and how

<div class="rule"><b>THE PREFOCUS LENS IS NOT USED. EVER. TONIGHT.</b> Never insert <code>mfx_prefocus</code> (<code>MFX:DIA:XFLS</code>, 750 µm). Do not run <code>tfs.find_best_combo()</code>, <code>tfs.focus_at()</code> or <code>tfs.set()</code>: they pick the 750 prefocus by default at 7.1 keV. <code>tfs.try_combo(energy=7122, tfs=[4, 5, 6])</code> prints "750 um prefocusing lens is recommended": ignore it. The scans, S3 and S9 refuse while the prefocus reads anything but OUT.</div>

**Set: TFS 04, 05, 06** (250 + 200 + 125 µm, combined radius **58.8 µm**), **no prefocus** (`mfx_prefocus` / `MFX:DIA:XFLS` OUT), TFS interlock **active, not bypassed** (D79). Legal over 7050-8120 eV (trips only above ~8.19 keV); transmission ~20 %; spot ~2 µm at the waist.

| When | Lenses |
|---|---|
| Phase P (pink): crosshairs, E1, Rowland | **all out** |
| Pink CRL test (Amine) | his code inserts/aligns; **ends all out** |
| First use, phase S (S7, S4, S6, D1), S1, S2 | **all out** |
| S3 of record (Amine, DCCM in) | his `tfs.align` leaves exactly **04, 05, 06 in** |
| S9 onward (focus, S10, S8, acceptance, production) | **04, 05, 06 in**, stage parked at the S9 waist |

Stage (`tfs.translation`, `MFX:TFS:MMS:21`), model for 04,05,06: **168.8 mm at 7122 eV** (196.5 mm at 7100, 215.3 mm at 7085, 120.9 mm at 7160). It stays at the S9 waist for the whole scan (no tracking tonight).

In mfx3 (read-only checks first):

```
tfs.try_combo(energy=7122, tfs=[4, 5, 6])   # calculation only: prints radius 58.8 um, focal length; moves nothing
tfs.bypass.get()                            # must be 0 (interlock not bypassed, D79)
tfs.beam_energy.get()                       # interlock energy (MFX:LENS:BEAM:ENERGY), should read ~7.1 keV
mfx_prefocus.position                       # must be 'OUT'
```

By hand, only if Amine's code is not doing it (DCCM in: pulse picker is the beam block, never the attenuator):

```
tfs.translation.mv(168.8)                   # stage first (model waist at 7122 eV)
pp.close()                                  # beam block
tfs.tfs_04.insert(); tfs.tfs_05.insert(); tfs.tfs_06.insert()
# wait for the attenuator readback MFX:ATT:COM:R_CUR to read 1 (blade 11), then
pp.open()
tfs.remove_all()                            # all TFS lenses out
```


<div class="pb"></div>

## 5. 18:00: beam alignment and crosshairs (pink, DCCM out)

Goal: beam centred through the hutch and crosshairs on the YAGs before anything else. Pink beam, attenuated as needed (allowed with the DCCM out). No x. call needed; this is by hand on the camera screens.

1. **Beam to MFX**, pink, 7.1 keV, DCCM OUT, all TFS lenses out, prefocus out. MFX attenuator low enough for the YAGs.
2. **DG1 YAG in** (`MFX:GIGE:DG1:YAG`): beam on the screen; set exposure and gain. Mark the beam centre as the crosshair in camViewer. Note centroid (px) in the shift log.
3. **DG2 YAG in** (`MFX:GIGE:DG2:YAG`): same; note the centroid. If the beam is far off, ask ACR / the hutch mirror owner to steer; do not chase it with hutch motors.
4. **IP camera** (`Inline_Alvium`, `MFX:ALV:09`, px only, no µm scale): beam or IP YAG at the interaction point; mark the crosshair; note the centroid.
5. **Basic alignment check**: beam passes the DG1, DG2 and IP apertures centred; DG1/DG2 wave8 positions (`MFX:DG1:W8:01:XPOS/YPOS`, `MFX:DG2:W8:01:XPOS/YPOS`) steady; gas detector and HXX:DG1 reading. Log the values.
6. YAGs out when done (DG1/DG2 YAGs must be out before the DCCM goes in).

These pink crosshairs are a starting guess. The reference trajectory of record is DCCM in (section 9, `x.s1_crosshairs()`): the DCCM repoints the beam.

## 6. 18:20: Rowland alignment and the pink CRL test (pink)

1. **E1, XRT park** (~3 min): `x.e1_pink_foil()` parks the XRT at 7122.5 eV (it stays parked all night) and records pink foil-out/in Zyla images. It leaves the MFX attenuator as you set it (do not pass `att=1` in pink). If the foil-out image is saturated, lower the Zyla exposure or gain and rerun.
2. `x.set_sample('ip_foil')`; IP Fe foil into the beam.
3. **Rowland crystal, by hand** (XES lead): von Hamos crystal-6 motors `MFX:SPEC:C6:X`, `:ROT`, `:TILT`. Watch the Fe Kα1 line on the **epix100_0** image in `mfx_seeded_all.fc` (section 4a). Attenuate pink as needed. There is no automated Rowland alignment; nothing here moves by itself.
4. **Rowland ROI**: once the line sits still, set the ROI on epix100_0 in the `rowland_roi` node PARAMS and give the ROI to the analysis lead.
5. `x.rowland_align()`: records the C6 motor readbacks and takes a 60 s check run.
6. **Pink CRL test** (~20 min, Amine/slimbark, their code). Lenses must end **out**. Then `x.s3_crl_align((4, 5, 6), test=True, external=True)` records that it ran (moves nothing).
7. During their test, right after one lens y move: `x.blade11_watch(15)` (read only). If blade 11 stays in, the S3 of record needs a PI ruling (section 11).

## 7. 18:45: DCCM in and first use (SASE through the DCCM)

These three calls open the write locks for the DCCM, SET1 and SET2. Nothing later works without them.

```
x.first_use_dccm_insert()                     # DG1/DG2 YAGs out first; DCCM IN with the pink
                                              # attenuation still in; att -> 1 at IN
x.dccm_test()                                 # DCCM +20 eV and back (VERDICT MOVED)
x.first_use_vernier()                         # SET1 +1 eV and back: opens the vernier lock
x.first_use_k(acr_list=(lo, hi, step, k_max)) # numbers from ACR; one SET2 request (+0.5 eV),
                                              # AO805 toggles: opens the K lock
```

`x.first_use_seed()` reports SET3 absent (expected). If `x.first_use_k()` fails: `x.procedure('k_manual')`; ACR sets K by hand and K-writing methods run with `force=True, reason='k_manual ...'`.

## 8. 19:00: pure SASE calibration (DCCM in)

```
x.beam_mode('sase')
x.s7_k_offset();   x.cal_accept('k_offset')     # SASE centre vs K request on HXX:DG1/GDET
x.s4_dccm_foil();  x.cal_accept('dccm_offset')  # XRT Fe-foil edge: offset = 7111.2 - inflection
x.set_sample('none')
x.s6_spec_maps();  x.cal_accept('xrt_map')      # XRT pixel -> energy map (one DCCM-step run)
x.d1_sase();       x.cal_accept('d1_sase')      # SASE throughput reference
```

S4 pass: offset within ±5 eV, σ ≤ 0.1 eV. Fallbacks: `x.s4_dccm_foil(norm='inout')`; wider grid `x.s4_dccm_foil(segments=((7070, 7160, 1.0),))`. **Then phone ACR: start seeding.**

<div class="pb"></div>

## 9. Phase W: alignment with the DCCM in, SASE filler (19:45 to seeded)

Mono beam: no attenuator; YAGs by exposure and gain only.

```
x.s1_crosshairs();      x.cal_accept('trajectory_s1')  # DCCM-in reference trajectory (lenses out)
# if the IP camera refuses:  x.s1_crosshairs(cams=('DG1', 'DG2'))
x.s2_dccm_walk();       x.cal_accept('trajectory_s2')  # pointing at 7085, 7160, 7122 eV; ends at 7122
# Amine/slimbark: CRL alignment of record, TFS 04,05,06, DCCM in, their code
x.s3_crl_align((4, 5, 6), external=True); x.cal_accept('lenses')  # records lenses-in references
x.s9_focus((4, 5, 6));  x.cal_accept('focus')          # stage z scan on the IP camera, park at waist
# SEER by hand: Kapton flag in; Parker stages MFX:USR:MMS:08/09 in <= 0.5 mm steps
x.seer_check();  x.seer_save('ge620_20261204N')
x.s6_spec_maps()                                       # again for the SEER map, if SASE
x.set_sample('ip_foil'); x.s8_lag_test(); x.cal_accept('lags')   # DG1/DG2 vs epix100_0 lag
# jet setup (sample lead)
```

**SASE production filler** while waiting for seeding:

```
x.set_sample('ip_foil');  x.acceptance(mode='sase');  x.cal_accept('acceptance_sase')
x.set_sample('ferricyanide');  x.sase_xanes(1)        # repeat
```

## 10. Seeded block and production (before 00:00, then to 05:05)

```
x.beam_mode('seeded')
x.s1_check();        x.cal_accept('trajectory_s1_seeded')  # trajectory vs S1 and S3 references
x.d1_seeded();       x.cal_accept('d1_seeded')             # seeded/SASE ratio < 1.5: call ACR
x.d3_subscan_map();  x.cal_accept('subscan_map')           # record only; map mode stays off
x.set_sample('ip_foil')
x.acceptance();      x.cal_accept('acceptance')            # the gate (~11 min)
x.acceptance();      x.repeatability(); x.cal_accept('repeatability')
x.set_sample('ferricyanide')
x.xanes(1)                                                 # repeat to ~05:05 (~30 scans)
```

**Acceptance pass rule** (printed as a table): every point recorded; subscan fitted at ≥ 95 % of points, none at a window end after the retry; throughput near the D1 seeded level; DG1/DG2 correlate with the epix100_0 ROI at lag 0; S1' trajectory in tolerance; HERFD edge jump ≥ 10σ of the pre-edge noise (later scans ≥ 50 % of the first); ~13 s per point. `x.xanes()` refuses ferricyanide until an acceptance scan has passed this shift.

**During each scan, watch** (all in `mfx_seeded_all.fc`): detector images and max ADU, live XANES (filtered epix100_0 ROI / DG2), subscan window, gas detector / DG2 / SEER. Between scans paste any new AMI constants. Per-run elog line: run, scan type, sample, beam mode, subscan flags, anything odd.

## 11. When things fail

| Trigger | Do |
|---|---|
| No seeded beam at **00:00** | `x.beam_mode('sase')`; SASE acceptance if none passed; `x.set_sample('ferricyanide')`; `x.sase_xanes(1)` to the end. Seeded work moves to 12/6. |
| Seeded beam lost | Ctrl+C the scan, `x.log('...')`, SASE filler; after recovery `x.s1_check()`, `x.d1_seeded()` |
| Subscan fits fail | `x.set_throughput_monitor('DG1')` (level 1); `x.subscan_mode(3, 'reason')` (D3 map, no subscans); SASE production. Level 2 (AMI-driven) is not usable tonight. |
| A guard refuses and you know why it is fine | rerun with `force=True, reason='...'` |
| K request hangs | alert at 60 s, fails at 600 s; `caget SIOC:SYS0:ML07:AO805`; call ACR; `x.procedure('k_manual')` |
| Attenuator readback stays < 1 after a lens move (picker held closed, alert) | reset from the TFS/attenuator screen; with a PI ruling Amine's code runs with `blade11_restore=True, reason='...'` (sets T = 1 only) |
| Need pink for troubleshooting | between scans `x.dccm_out(reason='...')`; back with `x.dccm_in()`, then `x.s1_check()` |
| DCCM move timeout | first and large moves get 300 s; check the DCCM PLC screen; rerun |
| mfx3 restarted | `x.status()` reloads this shift's record (locks, accepts); re-paste AMI constants |
| Lag alarm | `x.log('LAG MfxDg2BmMon 1 run <n>')`, keep taking data |
| An x. method is broken | `x.log('...')`, do the step by hand with the beamline objects, keep the DAQ free-running, move on |
| DAQ crash | Ctrl+C in mfx3, restart the DAQ, full rollcall (epix100_0, epix100_1, Zyla, Jungfrau, wave8s), rerun the call |

## 12. 06:00 end of shift and post-experiment checklist

```
x.solvent_blank()                  # once per shift, any time the jet runs water
x.set_sample('ip_foil');  x.acceptance(when='end')
x.s4_dccm_foil(when='end')         # S4e, ~5 min: drift of the DCCM offset
x.end_of_shift();  x.checklist_post()
```

- ☐ `x.end_of_shift()` wrote the final calibration file; results folder path in the elog.
- ☐ Lenses and DCCM state as the next user needs (ask ACR); Kapton flag state noted.
- ☐ camonitor log copied next to the results.
- ☐ Branch commit and any mid-shift commits in the elog.

<div class="pb"></div>

# Part 2. Reference

## A. What the code does automatically

| Step | Automatic? |
|---|---|
| Crosshairs in pink (section 5) | No. camViewer by hand. |
| Rowland alignment | No. C6 motors by hand on the epix100_0 line; `x.rowland_align()` records RBVs + one check run. |
| CRL alignment (S3) | Amine/slimbark's code (`tfs/align.py`, PR #324); `x.s3_crl_align(..., external=True)` records the references, moves nothing. |
| SEER alignment | No. Parker stages by hand; `x.seer_check()` check run. |
| S1 / S1' / S2 | Grab YAG centroids; you set exposure/gain and move YAGs when asked. |
| Subscan at every point | Yes, inside `x.acceptance()`, `x.xanes()`, `x.sase_xanes()`. |
| K offset, DCCM offset, D1, D3 | Yes: scan + fit; the shift lead accepts. |
| Attenuator to 1 at DCCM insertion | Yes (`x.first_use_dccm_insert()`, `x.dccm_in()`); `x.dccm_out()` lowers it to 1e-2 before removal. No other attenuator write with the DCCM in. |

## B. PVs and devices

| Name | What | Status |
|---|---|---|
| `MFX:USER:MCC:EPHOT:SET1` / `SET2` | vernier / K request (hutch writes) | SET3 absent (confirmed) |
| `SIOC:SYS0:ML07:AO805` | K done, 0 moving, 1 done | confirmed |
| `SP1L0:DCCM:MMS:STATE:GET_RBV` | DCCM state, 1 OUT / 2 IN | confirmed |
| `SP1L0:DCCM:CTC:CRYS:01:EstEnergy_RBV`, `:CmdkeV` | DCCM energy readback / setpoint, keV | confirmed |
| `HXX:DG1:BMMON:SUM`, `GDET:FEE1:241:ENRC` | throughput monitor / gas detector, ~120 Hz | archiver |
| `MFX:DG1:W8:01`, `MFX:DG2:W8:01` (`:SUM`, `:XPOS`, `:YPOS`) | DG1/DG2 wave8 (BLD MfxDg1BmMon / MfxDg2BmMon) | old `MFX:DG?:BMMON` PVs are dead |
| `MFX:GIGE:DG1:YAG`, `MFX:GIGE:DG2:YAG`, `MFX:ALV:09` | DG1, DG2 YAG cameras; IP inline camera (px only) | confirmed |
| `MFX:SPEC:C6:X / ROT / TILT` | Rowland analyzer (von Hamos crystal 6) | confirmed |
| `epix100_0` / `epix100_1` / `jungfrau` | Rowland HERFD / SEER / forward scattering | PI 12-04 |
| `MFX:USR:MMS:08`, `:09` | SEER Parker stages | confirmed |
| `MFX:USR:ao1:4` | Kapton flag (read only) | IN value unknown |
| `STEP:XRT1:446:MOTR` | XRT filter wheel (Fe foil), degrees | foil angle to read |
| `MFX:ATT:COM:R_CUR`, `AT2L0:CALC:SYS:ActualTransmission_RBV` | MFX attenuator transmission; AT2L0 (read only) | confirmed |
| `MFX:DIA:XFLS` | prefocus, must read OUT (D79) | scans refuse otherwise |

## C. Constants and guards

Constants accepted tonight with `x.cal_accept(name)`: `rowland`, `k_offset`, `dccm_offset`, `xrt_map`, `d1_sase`, `trajectory_s1`, `trajectory_s2`, `lenses`, `focus`, `seer_positions`, `xrt_position`, `seer_map`, `lags`, `acceptance_sase`, `trajectory_s1_seeded`, `d1_seeded`, `subscan_map`, `acceptance`, `repeatability`. `x.cal_show()` lists pending and accepted values with their shift ID; `x.cal_show(ami=True)` prints the AMI constants.

What gates what: every subscan needs the vernier lock (`x.first_use_vernier()`); K writes need the K lock (`x.first_use_k()`); `x.acceptance()` needs `dccm_offset`, `k_offset`, `trajectory_s1` and `d1_seeded` (SASE: `d1_sase`); `x.xanes()` needs a passed `acceptance` this shift, a jet sample and `dccm_offset`, `k_offset`. Everything else records only.

## D. Risks and assumptions

| Risk | Effect | Mitigation |
|---|---|---|
| New code never run on hardware | a step fails on first use | read every printout; `force=True, reason=`; fall back to the beamline objects by hand |
| Blade 11 not removed by the TFS PLC after lens moves | S3 stalls, picker held closed | `x.blade11_watch(15)` in the pink test; PI ruling for `blade11_restore=True` |
| Seeding late | no seeded data | SASE production from the filler; deadline 00:00 |
| epicsArch at 1 Hz without DCCM energy | AMI energy axis from TH1 (uncalibrated); AMI-driven subscan unusable | points files carry the exact record; ask DAQ for the aliases |
| mfxopr cannot write the results dir | files in the mfxopr home | `x.status()` shows the folder; ARP reads it from there |
| DG1/DG2 PVs changed in November | I0 reads dead PVs | profile uses `MFX:DG?:W8:01`; Tier 1 confirms |
| IP camera has no µm scale | S9 and S1 in px | fine for tonight |

Assumptions: Fe Kα1 on the Rowland (OPEN 4); day-shift hours for 12/6 and 12/11 06:00-18:00; XRT foil angle read at 17:30; jet diameter from the sample lead.

<div class="pb"></div>

## E. What each step does

Read from the code on the branch. "Run" = one free-running DAQ run; every run opens the pulse picker at its start. Every DCCM move approaches from below (extra stop 2 eV under the target on the first point and on downward moves); moves under 0.05 eV are skipped.

**Subscan at each point** (inside `x.acceptance()`, `x.xanes()`, `x.d1_seeded()`, `x.d3_subscan_map()`): (1) the DCCM moves to the point. (2) Window = 5 SET1 requests at E_DCCM + o_prev + (−2, −1, 0, +1, +2) eV, o_prev = the previous point's offset (point 0: D3 map, else D1, else 0). (3) SET1 to 1 eV below the window (approach, no read). (4) Each of the 5 requests: SET1 written and checked (readback within 0.005 eV in 1 s), 0.5 s settle, 1 s channel-access mean of HXX:DG1 / gas detector (repeated once if the gas detector is low). (5) Fewer than 3 good reads: hold for beam (up to 60 s) and repeat; 3 holds → flag `no_beam`. (6) Maximum at a window end: shift the window 2 eV that way and retry once; again at an end → flag `edge_after_retry`. Otherwise 3-point log-parabola on the maximum and its neighbours. (7) SET1 to centre − 1 eV, then centre; offset = centre − E_DCCM carries to the next point. (8) 3 s production dwell. ~13 s per point, ~11 min per 51-point scan.

**x.e1_pink_foil()** — DCCM must be OUT. Parks the XRT at 7122.5 eV if it is not there. One run (~3 min) at the present energy: XRT filter wheel out/in/out/in on the Fe foil, 30 s each, one Zyla frame per state, ends out. Leaves the MFX attenuator as set. Records the Zyla maxima (not judged). Nothing to accept.

**x.rowland_align()** — Needs sample `ip_foil`. Reads the C6 motor positions and takes one 60 s run (DCCM out: nothing moves; DCCM in: at 7130 eV real). Record only. **It does not align anything.** Proposes `rowland`.

**x.first_use_dccm_insert()** — Asks "DG1/DG2 YAGs out and ACR told?". Inserts the DCCM with the attenuator as found; the moment the state reads IN it sets the MFX attenuator to 1. Polls 60 s. No run. Opens the DCCM lock.

**x.dccm_test()** — Prints the DCCM PLC state and both crystal readbacks; moves +20 eV, waits 3 s, returns (from below). No run. Verdict MOVED if the readback changed.

**x.first_use_vernier()** — Asks "ACR informed, beam on?". SET1 +1 eV and back, each write verified; 1 s throughput reads before, up and back. No run, a few seconds. Opens the vernier lock (every subscan needs it).

**x.first_use_k(acr_list=...)** — Asks for confirmation; one SET2 request one list step above the present SET2 (or `target=`); passes if AO805 acknowledges within 20 s and completes within 30 s. No run. Opens the K lock.

**x.s7_k_offset()** — DCCM in, SASE. Places one K request (nearest list point to 7122 − 6.4 eV), SET1 untouched. One run: DCCM ±40 eV in 2 eV steps (41 points, 1 s each, ~2 min). Gaussian + constant on HXX:DG1/GDET vs DCCM energy = SASE centre. Pass: fit ok, centre inside, FWHM 8-30 eV. Proposes `k_offset`.

**x.s4_dccm_foil()** — DCCM in, SASE. Asks to park the XRT only if off the park. Foil in once; one run on the DCCM axis, 7090-7140 eV with 0.25 eV steps over 7105-7118 eV (90 points, 2 s each, ~4-5 min); each point reads the XRT line (3 Zyla frames) over HXX:DG1. Inflection from a Gaussian on dμ/dE; offset = 7111.2 − inflection. Pass: |offset| ≤ 5 eV, σ ≤ 0.1 eV. Proposes `dccm_offset`. `norm='inout'` moves the foil in/out at every point (~2× longer). `when='end'`: ±5 eV around the accepted edge, record only.

**x.s6_spec_maps()** — Asks "Kapton flag in and epix100 in the partition?". One run, 7085-7160 eV real in 5 eV (16 points, 5 s, 5 Zyla frames each, ~2 min), K placed, SET1 follows (SASE). Linear XRT pixel → energy map. Proposes `xrt_map`; the SEER map comes from ARP.

**x.d1_sase()** — One run at 7090, 7122, 7155 eV real, 12 s each (~1 min), SET1 follows. SASE throughput reference. Proposes `d1_sase`, then tells you to have ACR start seeding.

**x.s1_crosshairs()** — DCCM in. Asks "exposure/gain set, no attenuator?", then "Put the DG1 / DG2 / IP YAG in" one at a time (50 frames each; you set the camViewer crosshair), "All YAGs out". One 30 s run at 7122 eV, then a 5 s wave8 mean. Proposes `trajectory_s1` (the reference trajectory).

**x.s2_dccm_walk()** — Asks for the DG2 YAG in. One run at 7085, 7160, 7122 eV (ends at 7122): 50 DG2 frames + wave8 at each. Record only; flags a wave8 move > 0.1 mm. Proposes `trajectory_s2`.

**x.s3_crl_align((4, 5, 6), external=True)** — Moves nothing, no run. After Amine's alignment with exactly 04,05,06 in: asks "alignment finished, DG2 YAG in?", grabs 50 DG2 frames, "Take the DG2 YAG out", 10 s wave8 mean and DG2/DG1 ratio. Fails if the attenuator reads below 1. Proposes `lenses` (the lenses-in references for S1'). With `test=True` (pink) it only logs the test.

**x.s9_focus((4, 5, 6))** — Asks for IP camera exposure/gain. Moves only the TFS stage: coarse ±40 mm around the model z in 4 mm (10 frames each), fine ±12 mm in 1.5 mm, parabola fit, park at the waist; 50-frame reference + wave8. No run. Proposes `focus`. If the waist is at a scan end it asks for a rerun with `z=` shifted.

**x.s10_seer_align()** — Prints the manual SEER procedure (Kapton flag in; Parker stages by hand ≤ 0.5 mm) and runs one `x.seer_check()`. `x.s10_seer_align(done=True)` saves the positions and proposes `seer_positions`.

**x.seer_check()** — One 60 s run at 7122 eV on the Kapton flag for the SEER elastic line (judge it on epix100_1 in AMI).

**x.s8_lag_test()** — Asks "BYKIK drops on (ACR)?". One 360 s run at 7130 eV on the IP foil. The lag verdict comes from ARP (the combined AMI graph has no lag panel).

**x.s1_check()** — Seeded, lenses as in S3. YAG prompts as in S1, no run; compares DG1/HXX with S1, DG2 with the S3 lenses-in reference, IP with S9. Pass: every wave8 within 0.1 mm. Proposes `trajectory_s1_seeded`.

**x.d1_seeded()** — Seeded. One run at 7090, 7122, 7155 eV: the first energy does a wide search (17 SET1 steps, ±8 eV, 1 s each), then subscans; 12 s dwell each (~2-3 min). Pass: every subscan ok and seeded/SASE ≥ 1.5. Proposes `d1_seeded`.

**x.d3_subscan_map()** — One run, full subscans at 7085-7155 eV every 10 eV plus 7160 (9 points, ~2 min). Smooth map of the subscan offset vs energy. Proposes `subscan_map` (record; map mode stays off tonight).

**x.acceptance()** — The 51-point production scan on the IP foil, one run, subscan at every point (~11 min; `mode='sase'`: SET1 follows, ~5 min). Checks: all points recorded; ≥ 95 % of subscans fitted; throughput ≥ 0.7 of the D1 level; wave8 within 0.1 mm; edge jump (first scan ≥ 10σ, later ≥ 50 % of the first); time per point within 20 %. Lag and ROI checks come from AMI/ARP. Prints the table; you accept `acceptance` (or `acceptance_sase`).

**x.repeatability()** — No run. Compares the subscan offsets of the last two seeded acceptance scans: rms ≤ 0.15 eV, max ≤ 0.3 eV, drift < 0.2 eV/h. Proposes `repeatability`.

**x.xanes(n)** — `n` runs of the 51-point scan on ferricyanide, full subscan, ~11 min each; stops the series at the first incomplete scan. Refuses before a passed acceptance this shift.

**x.sase_xanes(n)** — Same grid, SET1 follows the DCCM, no subscan, ~5 min per scan.

**x.solvent_blank()** — Sets sample `blank`, asks you to paste the AMI constants, runs one `xanes` (seeded) or `sase_xanes`, restores the sample.

**x.end_of_shift()** — No run. Finalises the calibration record and prints the summary (DCCM offset start/end/drift, pass/fail counts).

**x.dccm_in() / x.dccm_out()** — `dccm_in`: inserts, attenuator to 1 at IN, DCCM to 7122 eV real (300 s timeout); then run `x.s1_check()`. `dccm_out`: asks "YAGs out? ACR told?", lowers the attenuator to ≤ 1e-2, removes the DCCM.
