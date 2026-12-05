# seeded_xas AMI-II graphs (mfx102094727, Fe K-edge seeded DCCM XAS)

Five graphs, names fixed by 02 8.8 / 03 0.1 (the names are part of the PV names):

| File | Graph | Load | What the operator watches |
|---|---|---|---|
| `graphs/mfx_seeded_core.fc` | `core` | whole shift, from phase P | gas detector, HxxDg1BmMon, MfxDg1BmMon, MfxDg2BmMon (1 s means), T = HxxDg1BmMon/gasdet, A2 constants status, A16 lag check (Rowland (epix100_0) ROI vs DG1/DG2), SEER epix100_1 line + centroid (+ XRT Zyla when its alias is given) |
| `graphs/mfx_seeded_subscan.fc` | `subscan` | from `x.first_use_vernier()` to end of shift; never re-applied during a scan | C11: the newest subscan window (T per sub-step vs detuning), AMI centre, AMI - hutch centre. Serves the level-2 exports |
| `graphs/mfx_seeded_cal.fc` | `cal` | phases P, S, W | C7 (S7) T vs E_dccm per K request + K offset table; C6 (S6) XRT/SEER centroid vs E_dccm with fits; C4 (S4) foil edge and DCCM offset (needs the XRT alias); C14 Rowland (epix100_0) image (2x2 binned) to place the HERFD ROI |
| `graphs/mfx_seeded_prod.fc` | `prod` | acceptance and production scans | P1/E1 live XANES mu = Rowland (epix100_0) ROI / I0 vs energy (primary I0 per constants, other I0 as trace 2), E1 checks (edge jump 10 sigma or 50 % of the reference, step rule, inflection record only) |
| `graphs/mfx_seeded_trouble.fc` | `trouble` | pink beam / troubleshooting only | camera image (4x4 binned, <= 2 frames/s/worker), centroid, max ADU (saturation); T1 Zyla max ADU when the XRT alias is given |

Detectors (PI 12-04): the Rowland spectrometer (HERFD signal) is on ePix100 **`epix100_0`** (704x768
calibrated frame), SEER on `epix100_1`. The Jungfrau 16M is forward scattering, not the HERFD signal, and is
in no graph by default (`--jungfrau none`; `--jungfrau jungfrau:raw:calib` adds one module image to `cal`).
**Operator: set the Rowland ROI on epix100_0 after aligning the crystal** (C14 image in `cal`; then
`rowland_roi` in the constants, or `--rowland-roi r0,r1,c0,c1` / the `rowland_roi` node `PARAMS`).
Until then the ROI is the full frame `0,704,0,768`.

## One graph for the PI: `graphs/mfx_seeded_all.fc` (graph `all`)

The PI can have only one AMI graph open, so load **`mfx_seeded_all.fc`** (copy in
`/sdf/home/l/lbgee/fc_files/seeded_1020947/`) and Apply; the five graphs above stay for staff. **Images up
by default (detector protection):** unfiltered calibrated images of Rowland `epix100_0` and SEER `epix100_1`
(2x2 binned), Jungfrau 16M (forward scattering; 8x8 binned module mosaic in module order, not the
geometry), and the XRT Zyla when `--xrt <alias>:raw:image` is given (no Zyla alias in mfx102095027 runs
229-231). Each image is decimated to <= 1 per `--img-period-s` (1 s) per worker and has a max scalar next to it
(saturation; ePix: max over every event in that 1 s, Jungfrau: max of the shipped frame only). **Filter
settings:** before the Rowland ROI sum (HERFD) and the SEER projection/centroid, node `rowland_filt` /
`seer_filt` sets pixels below `--epix-thr-kev 2.0` x `--epix-adu-per-kev 1.0` to 0 (`--epix-filter thr`,
default). The epix100 calib frame is already in keV: run 231 shows the single-photon peak at 6.9-7.0 calib
units on both ePix (noise sigma ~0.25), so 1.0 calib unit/keV. `--epix-filter var` instead masks noisy pixels
(variance over the first `--epix-n-var` 30 events > `--epix-k-var` 5 x median; sklearn VarianceThreshold
when importable, else numpy; mask once per run, frames pass unmasked until then); `var+thr` does both, `none`
neither. On shift, edit the `PARAMS` line of `rowland_filt` / `seer_filt` between runs. **Where to set the
ROI:** look at the "Rowland epix100_0 filtered image" (2x2 binned: full-res px = 2 x), then put the box in
`c['rowland_roi']` (constants), or `--rowland-roi r0,r1,c0,c1`, or the `rowland_roi` node `PARAMS` line;
SEER ROI via `--seer-roi`. Also in `all`: gasdet / HXX:DG1 / DG1 / DG2 / throughput strip charts (1 s means),
P1 live XANES (filtered Rowland ROI / DG2 vs E_dccm), C11 subscan window + summary and the `subscan_*`
exports (`<export>:ana:all:data:...`; the hutch-python profile reads `:ana:subscan:` unless repointed), and the
`constants` node. Not in `all`: A2/A16 status, E1 checks / `acc_checks`, C4/C6/C7, trouble camera.

## Constants (02 8.8): how they get in

Every graph except `trouble` has a PythonEditor node named **`constants`** (input `eventid`). After each
`AMI constants <path> (<trigger>): paste into core, subscan, cal, prod, trouble` line from hutch python:
between runs, open the `constants` node of every loaded graph, replace its whole text with the file
`results/shift_<shift_id>/ami/ami_constants_<shift_id>.py`, Apply. Never during a scan; never edit the
file. Until the first paste the graphs show "constants missing" (A2) and use defaults (gd cut 0.02 mJ,
HxxDg1BmMon, log-parabola, level 0, I0 = MfxDg2BmMon, E_dccm axis).
Applying `prod` clears its running spectrum (03 R24). Applying `subscan` between scans is fine;
`subscan_seq` keeps rising.

File instead of paste (lead override 4): regenerate with `--constants json:<mirror path>`; the node then
re-reads `ami_constants_current.json` when its mtime changes (os.stat every 2 s). Only once a path readable
from the AMI workers is confirmed.

## What each plot means

- **T** = throughput monitor / gas detector (HxxDg1BmMon default). BLD `totalIntensityJoules` values are shown
  as recorded; titles always give the full BLD name.
- **C11 window**: x = request - DCCM setpoint (eV) of the 5 sub-steps of the newest complete window; y = ratio
  of means monitor/gasdet per sub-step after the label guards (first 0.5 s and last 1/f_arch s dropped) and
  the shot chain. Summary: `seq`, centre (request value, eV), `ok`, fewest shots per sub-step, hutch centre
  (the dwell request) and AMI - hutch (last, rms, max, n).
- **P1 XANES**: per E_dccm bin mean(ROI)/mean(I0); energy = E_dccm + DCCM offset of this shift (title
  says E_dccm before S4). Shot chain: DCCM settled (node `dccm_e`, see `--dccm-energy`), gasdet > gd_min_mJ,
  I0 > 0. E_dccm comes from node `dccm_e` in every graph (TH1 by default; the Ophyd energy PVs are stale).
- **E1 checks**: check 6 jump (mean mu 7140-7160 minus pre-edge line at 7150; sigma = rms of the line over
  7085-7109) >= 10 sigma, or >= 50 % of `acceptance_ref_jump` once that key is in; check 7 no step > 4 sigma
  outside 7108-7125 eV. The inflection is a record, never a gate. `x.xanes()` decides on hutch python's
  verdict, not on AMI.
- **A16 lag**: r(lag) of per-setpoint mean-subtracted DG1/DG2 against the Rowland (epix100_0) ROI, lags -2..2 pulses.
  ALARM if lag 0 does not correlate but another lag does: tag the run, production goes on (D55).
- **A2**: missing = not accepted this shift (`''` in `shift_of`); STALE = a value from another shift.

## Exports (PvExport, `<export>:ana:<graph>:data:<alias>`)

`subscan`: `subscan_center` (float eV), `subscan_seq` (int), `subscan_dccm` (float eV), `subscan_ok` (int),
`subscan_rec_hxx/dg1/dg2` (float64[18], 03 3.3), `subscan_diff` (float64[4]).
`core`: `tput_10s`, `t_last_event` (UNIX s), `alarm_stale_cal`, `alarm_not_accepted`, `alarm_lag`, `lag_table`.
`prod`: `acc_checks` (float64[13]; only checks 6, 7, overall-of-these, inflection, jump, sigma, jump/ref are
computed, the rest NaN). Heartbeat PVs are automatic. No Caput/Pvput node anywhere.

## Changing detectors, ROIs, aliases

`python ami2/seeded_xas/make_graphs.py --help`. Examples: `--rowland-det epix100_0 --rowland-roi 300,360,0,768`
(row0, row1, col0, col1 on the epix100_0 calibrated frame; `c['rowland_roi']` in the constants overrides it
when present), `--rowland-bkg ...`, `--jungfrau none` (default), `--seer epix100_1:raw:calib --seer-roi 0,704,0,768`, `--xrt <zyla alias>:raw:image`, `--vern vern_set
--kset k_set --dccm-sp dccm_sp --dccm-rbv dccm_rbv` (03 0.2 names once the December epicsArch has them),
`--f-arch 2` (measured epicsArch rate).
`--dccm-energy th1` (default) bins on E_dccm from `--dccm-th1 DCCM_th1` (TH1.RBV, Si(111) d = 3.13560 A,
axis "E_dccm from TH1 (uncal.)", 0.05 eV bins, settled = < 0.05 eV change between consecutive epicsArch
samples); `--dccm-energy sp` uses `--dccm-sp`/`--dccm-rbv` (default `dccm_sp`/`dccm_rbv`, keV if < 100). A source given as `none` drops its items. On shift, the ROI can also
be edited in the `rowland_roi` node's `PARAMS` line between runs. Rerun the generator after editing `nodes/*.py`;
`tests/test_nodes.py` fails if the committed `.fc` files are stale.

Tests: `python -m pytest ami2/seeded_xas/tests -q` (psana env; P1 clone and samples paths via `MFX_CLONE`,
`AMI_SAMPLES`).
