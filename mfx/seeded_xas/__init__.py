"""
mfx.seeded_xas: seeded DCCM Fe K-edge XAS series (experiment mfx102094727).

Shared logic behind experiments/102094727.py (D38): hutch profile, devices
(live or simulated), energy requests with the write interlock, the subscan,
the scan engine with its points record, live fits, the calibration record and
the AMI constants file. Module map and signatures: /sdf/home/l/lbgee/seeded_2026/mfx102094727_files/docs/INTERFACES.md (outside the repo)
file.

Importing the package (or any of profile, sim, subscan, fits, scan, requests,
devices) needs numpy only: hardware packages (epics, ophyd, pcdsdevices,
psdaq, hutch_python) are imported lazily, inside the functions that build live
devices. Names below are exported lazily, so ``import mfx.seeded_xas`` loads
nothing else.
"""

import importlib

SEEDED_XAS_VERSION = '0.9.0'

_EXPORTS = {
    # profile
    'HutchProfile': 'profile', 'MFX_PROFILE': 'profile',
    # devices
    'Devices': 'devices', 'Clock': 'devices',
    # sim
    'SimClock': 'sim', 'SimWorld': 'sim',
    # requests
    'VernierRequest': 'requests', 'KRequest': 'requests', 'SeedRequest': 'requests',
    'WriteInterlock': 'requests', 'InterlockError': 'requests', 'RequestError': 'requests',
    # subscan
    'Subscan': 'subscan', 'SubscanResult': 'subscan', 'log_parabola': 'subscan',
    'estimate': 'subscan', 'window': 'subscan', 'AmiExport': 'subscan',
    # scan
    'ScanEngine': 'scan', 'ScanPlan': 'scan', 'PointSpec': 'scan', 'PointsRecord': 'scan',
    'KIND_BY_METHOD': 'scan', 'xanes_grid': 'scan',
    # fits
    'edge_inflection': 'fits',
}

_MODULES = ('profile', 'devices', 'sim', 'requests', 'subscan', 'scan', 'fits',
            'calib', 'amiconst', 'seer', 'steps')

__all__ = ['SEEDED_XAS_VERSION'] + sorted(_EXPORTS)


def __getattr__(name):
    if name in _EXPORTS:
        mod = importlib.import_module(f'{__name__}.{_EXPORTS[name]}')
        return getattr(mod, name)
    if name in _MODULES:
        return importlib.import_module(f'{__name__}.{name}')
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
