# ARP end-of-run job for mfx102094727 seeded XAS (P4)

`run_job.sh` (ARP executable) -> P2 producer `smalldata/seeded_smd.py` -> `seeded_xas_job.py` (driver):
P2 `run_common` (PA0, PA-SC 1-8, PA2, PA1), PA-V (lite), then the analyses named by the points-sidecar
dispatch key (`kind`, `when`, `mode`; table `seeded_xas_analysis.points.DISPATCH`):

| dispatch key | analyses built here | fragment(s) written |
|---|---|---|
| `s4_dccm_foil:start` | PA-S4 | `dccm_offset` |
| `s4_dccm_foil:end` (S4e) | PA-S4e (offset, drift vs this shift's accepted start value) | none (sd file + post only, D56) |
| `s7_k_offset` | PA-S7 | `k_offset` |
| `acceptance:seeded[:when]` | PA-D4, PA-TT | `acceptance` |
| `acceptance:sase[:when]` | PA-D4S, PA-TT | `acceptance_sase` |
| `xanes`, `sase_xanes` | PA-X1 (+ X5-lite normalisation and merge of this shift's scans), PA-TT | none |
| `s8_lag_test` | PA2 monitors (P2) | `lags` |
| `d1_*`, `d3_subscan_map` | PA-TT only (PA-D1, PA-D3 not built) | none |
| every run with a points record | PA-SC 3 clock | `clock` (record-only block) |
| anything else / no points record | PA1 only | none |

Outputs, all under `--out-root` (default `/sdf/data/lcls/ds/mfx/<exp>/results`), files `o+r`:
- `shift_<id>/calib/fragments/run<NNNN>_<name>.json`: 02 8.2 entries, `source='sd'`, `status='pending'`,
  validated with P1 `calib.validate_entry` before an atomic write. Accept on shift with
  `x.cal_accept('<name>', source='sd')`.
- `shift_<id>/sd/run<NNNN>_<kind>.json` (every value of the run, the job report),
  `run<NNNN>_<kind>_summary.txt` (the eLog text), and P2's `run<NNNN>_{shots.h5,common.json,points_table.csv}`.

Points records, subscan logs and the calibration JSON are read from `--points-root` (default
`/sdf/home/m/mfxopr/seeded_xas/<exp>/results` when that folder exists, else the experiment results dir).

**Important (OPEN, see report):** hutch python reads fragments from *its own* shift folder
(`<hutch shift_dir>/calib/fragments`). If hutch python writes under the mfxopr home, `x.cal_show()` sees the
ARP fragments only if `--out-root` is that same root (needs ARP-user write access there) or the fragments
folder is symlinked / copied. Default here: experiment results dir.

## ARP job definition (eLog -> Workflow -> Definitions), to be entered by the PI

| field | value |
|---|---|
| Name | `seeded_xas` |
| Executable | `/sdf/data/lcls/ds/mfx/mfx102094727/results/seeded_xas_analysis/repo/offline/arp/run_job.sh` |
| Parameters | `--post --cores 64 --queue milano` (add `--points-root /sdf/home/m/mfxopr/seeded_xas/mfx102094727/results` if auto-detection must be forced) |
| Location | `S3DF` |
| Trigger | `END_OF_RUN` |
| As user | the experiment's ARP user (must read `--points-root` and write `--out-root`) |

The repo path assumes the lead's deployment (`git clone -b 1020947-analysis ... $R/seeded_xas_analysis/repo`,
P1 code at `$R/seeded_xas_analysis/mfx` or `SEEDED_XAS_MFX_PATH`). `run_job.sh` submits itself with
`sbatch --wait` (account `lcls:<exp>`, 1 node, `--cores` tasks, 25 min), runs the producer, then the
driver. Leave `--post` out for a first night-time check: everything then runs and only prints the post.
If smalldata is produced by a separate ARP job, add `--no-producer` (the driver then needs the h5 to exist;
`seeded_xas_job.py --wait-smd 600` polls for it).

## Run one run by hand

```
source /sdf/group/lcls/ds/ana/sw/conda2/manage/bin/psconda.sh
O=/sdf/data/lcls/ds/mfx/mfx102094727/results/seeded_xas_analysis/repo/offline
# smalldata already produced, dry run (no eLog), write into a scratch root:
python $O/arp/seeded_xas_job.py --run 42 --out-root /sdf/data/lcls/ds/mfx/mfx102094727/scratch/p4_test
# the full ARP chain in a batch job, as ARP does (still dry run without --post):
RUN_NUM=42 $O/arp/run_job.sh
# inline on an interactive node, no producer:
RUN_NUM=42 $O/arp/run_job.sh --local --no-producer --out-root /tmp/p4
```
Driver options: `--exp`, `--run` (or `$EXPERIMENT`, `$RUN_NUM`), `--points-root`, `--out-root`, `--smd`,
`--calib`, `--post`, `--n-boot` (default 200), `--wait-smd S`. Exit code 1 when any analysis failed
(the report still lists every result).

## eLog post

One post per run (only with `--post`), tags `seeded_xas,<step>` (S4, S7, D4, X1, ...), with the dispatch
key, each analysis' result line, fragment paths, the accept hint, latency (run end -> post, PA-LAT; a
warning above 11 min), PA-V flags, `attenuated_mono` (D70) and the run tags. Transport: the logbook web
service `new_elog_entry` with Kerberos (ASSUMED, untested off shift); `$ELOG_URL_TEMPLATE` overrides the URL.
A failed post prints `FAIL eLog post: ...` and never fails the job.

## Tests

`python -m pytest offline/tests/test_p4_arp.py -q` (psana2 env). Synthetic shots from P2's `synth.py`
with `p4synth.py` signals (XRT Fe foil, HERFD edge, SASE envelope and seeded subscan peak) on the simulator
points records in `/sdf/home/l/lbgee/seeded_2026/build/samples/points/` plus a generated S7 record.
