# epicsArch alias request for mfx102094727 (to DAQ staff; PI agreement for the "proposed" rows)

Existing PVs only (D35); a change needs a DAQ restart before beam. Alias names as 03 0.2 / 04 1.2.
The producer (`prod_config_mfx102094727.py` `EPICS`) also accepts the names already in the 11-16
epicsArch (third column), so the loader works on today's file, but with the readback and setpoint
of the ophyd pseudo positioner instead of the PLC records: **request the D36 rows**.

Checked on mfx102095027 run 197 (2026-11-16, `detnames -e`).

| Alias | PV | 11-16 epicsArch (alias: PV) | Status |
|---|---|---|---|
| `dccm_rbv` | SP1L0:DCCM:CTC:CRYS:01:EstEnergy_RBV (keV) | `dccm_E`: SP1L0:DCCM:energy:OphydReadback | D36, **missing** |
| `dccm_sp` | SP1L0:DCCM:CTC:CRYS:01:CmdkeV_RBV (keV; record name to confirm with cainfo, 02 3.10) | `dccm_E_setpoint`: SP1L0:DCCM:energy:OphydSetpoint | D36, **missing** |
| `vern_set` | MFX:USER:MCC:EPHOT:SET1 | `user_set_vernier`: same PV | D36, present under another alias (either alias works) |
| `k_set` | MFX:USER:MCC:EPHOT:SET2 | `user_set_k`: same PV | D36, present under another alias |
| `seed_set` | MFX:USER:MCC:EPHOT:SET3 (only if it exists, OPEN 2) | none | D36, conditional |
| `k_done` | SIOC:SYS0:ML07:AO805 | none | D36, **missing** |
| `xrt_th`, `xrt_tth`, `xrt_dist`, `xrt_camy` | STEP:XRT1:442, 443, 444, 447 RBV | `XRT_crystal_angle`, `XRT_camera_angle`, `XRT_camera_distance`, `Camera_Y`: :MOTR.VAL (setpoints, not RBV) | D36, RBV **missing** |
| `tfs_lens` | TFS lens states (MFX:LENS:TFS:02..10:STATE present as `lens_tfs02..10`) | `lens_radius_tfs`: MFX:LENS:BEAM:TFS_RADIUS | D36, present (states + radius) |
| `tfs_z` | MFX:TFS:MMS:21.RBV | `lens_z`: same PV | D36, present under another alias |
| `att_mfx` | MFX attenuator transmission (MFX:ATT:COM:R_CUR) | `atten_trans1`: same PV | D36, present under another alias |
| `att_at2l0` | AT2L0 transmission (PV to confirm in Tier 1) | blade RBVs `at2l0_SolidAttenuator_01..19` only | D36, **missing** (transmission PV) |
| `dccm2_rbv` | SP1L0:DCCM:CTC:CRYS:02:EstEnergy_RBV | none | proposed |
| `dccm_state` | SP1L0:DCCM:MMS:STATE:GET_RBV | none | proposed (chain flag 2; fallback HXX > 5% of run median, D64) |
| `xrt_filter` | XRT:HXS:FILTER | `Camera_Filter`: STEP:XRT1:446:MOTR.VAL (not the same device) | proposed |
| `seer_z`, `seer_y` | MFX:USR:MMS:08.RBV, MFX:USR:MMS:09.RBV | none | proposed |
| `kapton_flag` | shutter 4 state (PV to confirm) | none | proposed |
| `ip_target`, `dccm_temp` | IP target (PV unknown); LFE:SP1L0:TCT:01 | none | proposed |
| `rowland_*` | von Hamos crystal-6 motor RBVs (PVs to collect, OPEN 14) | none | proposed |
| `jet_p`, `jet_flow` | jet pump pressure, flow (to confirm) | none | proposed |

Without `dccm_sp`/`dccm_rbv` on the PLC records the clock estimator uses SET1/SET2 writes only
(`vern_set`, `k_set`), which still gives Delta, and the label check runs on SET1/SET2.
