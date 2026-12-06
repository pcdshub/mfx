"""
seeded_xas_analysis: shared per-shot loader and per-run QA for mfx102094727 (seeded DCCM XAS).

Modules (04 PA-SC, PA1, PA2, PA-JF):
  io      points record / sidecar / calibration JSON / subscan log / smalldata h5 readers
  points  points-1.0 table, measurement windows, dispatch key
  clock   host-clock offset estimator (lower envelope)
  assign  shot -> window assignment, edge guard, label check
  chain   shot chain flags 1-6, v1 and v2
  lags    PA2 off-by-one test, BYKIK, pedestals
  jf      Jungfrau photonization, line-ROI finder, pedestal provenance
  qa      PA1 point table, event log, retake list
  common  run_common(...) -> RunData (the entry point P4 calls)

See INTERFACES.md for the signatures P4 builds on.
"""

__version__ = '0.1.0'
ANALYSIS_VERSION = __version__

# chain filter version; must equal the committed AMI .fc version string of P3 (04 0.6).
# ASSUMED until P3 publishes its string.
FILTER_VERSION = 'chain-1.0'
