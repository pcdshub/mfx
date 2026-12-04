# offline/: smalldata producer and per-shot loader for mfx102094727 (P2)

Contents

- `smalldata/prod_config_mfx102094727.py`: lean producer config (detector names, epicsArch alias map,
  Jungfrau / SEER / Zyla-dark ROI tables by run range). Versioned per shift (`CONFIG_VERSION`); its
  sha256 is written into every output (`seeded_xas/config_sha256`).
- `smalldata/seeded_smd.py`: the psana2 producer (MPI). Output `<exp>_Run<NNNN>.h5`.
- `smalldata/epicsArch_alias_request.md`: the alias list for DAQ staff (D36 required; proposed rows need the PI).
- `seeded_xas_analysis/`: loader library; `run_common(exp, run)` -> `RunData` (see its `INTERFACES.md`).
- `tests/`: `python -m pytest offline/tests -q` in the psana2 env (needs P1's `mfx.seeded_xas`:
  `SEEDED_XAS_MFX_PATH=<mfx checkout>` if not at the default path).

## Deployment (instructions only; nothing here has been installed)

Paths below use `EXP=mfx102094727`, `R=/sdf/data/lcls/ds/mfx/$EXP/results`.

1. Code in the results area (after the lead pushes branch `1020947-analysis`):
   ```
   git clone -b 1020947-analysis <pcdshub/mfx url> $R/seeded_xas_analysis/repo
   git clone -b 1020947-seeded-xas <pcdshub/mfx url> $R/seeded_xas_analysis/mfx      # P1 code, imported
   ```
   The loader finds P1 at `$R/seeded_xas_analysis/mfx` (or `SEEDED_XAS_MFX_PATH`). Put
   `$R/seeded_xas_analysis/repo/offline` on `PYTHONPATH` in the ARP script.
2. Producer config per shift: edit `smalldata/prod_config_mfx102094727.py` in that checkout
   (ROI tables, `PEDESTAL_RUNS`, `ZYLA_DARK_TABLE`), bump `CONFIG_VERSION`, commit. Order per shift:
   dark runs before beam (`x.log('DARK jungfrau run <n>')`, `x.log('DARK epix100 run <n>')`, Zyla dark
   frame), pedestals deployed with `scripts/makepeds.sh` (Jungfrau) and `scripts/makepeds.sh 2 epix $EXP <run>`
   (detector hard-coded `epix100`: the December SEER alias is `epix100_1` (10-26 name), so pass/adjust the
   detector name with the detector group), before the first ARP job that reads the detector.
3. Jungfrau line ROI: until a `JF_ROI_TABLE` entry covers the run (and on every `rowland_align` run)
   the producer writes the run sum `Sums/jungfrau_calib` (1 event in 120). Choose the subset with
   ```
   python -m seeded_xas_analysis.jf find-roi /sdf/data/lcls/ds/mfx/$EXP/hdf5/smalldata/${EXP}_Run<NNNN>.h5 \
       --n-modules 4 --out roi_v0.json
   ```
   and paste `roi_table_entry` into `JF_ROI_TABLE` with `first_run`, `roi_set_id='v0_<shift>'`
   (v1 at step S8). SEER: `SEER_ROI_TABLE` from step S10 (centre, 620 x 100 px, -1.6 deg start values).
4. ARP (eLog "Workflow definitions"; END_OF_RUN trigger), one job per run, script e.g.
   `$R/seeded_xas_analysis/arp_run.sh` (P4 owns the driver that calls `run_common` and the per-type
   analyses):
   ```
   #!/bin/bash
   #SBATCH --account=lcls:mfx102094727 --partition=milano --nodes=1 --ntasks=64 --time=00:20:00
   source /sdf/group/lcls/ds/ana/sw/conda2/manage/bin/psconda.sh     # psana2 env
   export PS_SRV_NODES=2
   O=$R/seeded_xas_analysis/repo/offline
   mpirun -n 64 python $O/smalldata/seeded_smd.py --exp $EXP --run $RUN_NUM
   PYTHONPATH=$O python -m <P4 driver> --exp $EXP --run $RUN_NUM
   ```
   Output goes to the standard `/sdf/data/lcls/ds/mfx/$EXP/hdf5/smalldata/` (confirm in PA-DRY that no
   other ARP producer writes the same file name; if one does, use `--out $R/seeded_xas_analysis/smd`
   and pass `smd_path=` to `run_common`).
5. `run_common` writes `results/shift_<shift_id>/sd/run<NNNN>_{shots.h5,common.json,points_table.csv}`;
   it reads the points record under `results/` (any depth), the calibration JSON
   `results/shift_<id>/calib/calib_<id>[_latest].json` and never writes it.

Latency (Tier 3, see the P2 report): producer and loader timings per stage are printed by the job and
stored in `run<NNNN>_common.json` `timing`.

## Using the standard smalldata_tools producer instead

`prod_config_mfx102094727.py` also defines `epicsArchFilePV` / `detectors` so it can be passed to
`lcls2_producers/smd_producer.py --config`, but that adds the hutch-default MFX detectors (qadc
waveforms of 50 000 samples per shot) and does not compute the Jungfrau line ROI, photon sums or the
rotated SEER projection; the loader then reads `epicsUser/<alias>` and `feespec/*` (fallback keys) and
the run gets tag `smd_incomplete_fields`.
