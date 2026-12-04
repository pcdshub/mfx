"""Shared helpers for the P1-core-A tests (profile, devices, sim, requests, subscan, scan, fits)."""
import mfx.undulator_timing as ut
from mfx.seeded_xas import scan as sc
from mfx.seeded_xas.devices import Devices

REQ_LIST = (7040.0, 7200.0, 0.5, 7200.0)
LIST_1116 = (7064.0, 7144.0, 0.5, 7124.0)
SILENT = dict(print_fn=lambda *a, **k: None)


def use_list(lst=REQ_LIST):
    ut.set_acr_list(lst[0], lst[1], lst[2], k_max=lst[3])


def sim(scenario='nominal', dccm='IN', beam='seeded', **kw):
    return Devices.simulated(scenario, dccm=dccm, beam=beam, **kw)


def xanes_plan(dev, level=0, beam='seeded', o_first=None, **kw):
    """XANES plan on the sim truth: DCCM offset 1.3 eV, k_offset_dccm 6.0 eV."""
    use_list()
    w = dev.world
    koff = w.params['k_offset_dccm']
    doff = w.params['dccm_offset']
    k, c = sc.place_k(koff + doff)
    if o_first is None:
        o_first = w.o_true(7085.0 - doff)
    args = dict(kind='xanes', points=sc.xanes_points(), k_windows=[sc.KWindow(k, c)],
                beam_mode=beam, level=level, dccm_offset_eV=doff, k_offset_dccm=koff,
                o_first=o_first, sample='ferricyanide')
    args.update(kw)
    return sc.ScanPlan(**args)


def engine(dev, tmp_path, shift_id='DRYRUN20261204'):
    return sc.ScanEngine(dev, tmp_path / f'shift_{shift_id}', shift_id, **SILENT)


class FakeCA:
    """Fake EPICS layer for live-flagged Devices: records every put."""

    def __init__(self, values=None):
        self.values = dict(values or {})
        self.puts = []

    def get(self, pv, timeout=1.0, as_string=False):
        return self.values.get(pv)

    def put(self, pv, value, wait=True, timeout=2.0):
        self.puts.append((pv, value))
        self.values[pv] = value
        return 1

    def connected(self, pv, timeout=2.0):
        return pv in self.values


class FakeDCCM:
    """Stand-in for a live DCCM object: counts insert calls."""
    __module__ = 'mfx.dccm'

    def __init__(self):
        self.inserts = 0
        self.removes = 0

    def insert(self):
        self.inserts += 1

    def remove(self):
        self.removes += 1


class FakeAtt:
    """Stand-in for the hutch-python attenuator: att(T, wait), att.position."""

    def __init__(self, T=1.0):
        self.position = T
        self.calls = []

    def __call__(self, T, wait=True, timeout=None):
        self.calls.append(T)
        self.position = T


class FakeElog:
    def __init__(self):
        self.posts = []

    def post(self, msg=None, tags=None, run=None):
        self.posts.append((msg, tags, run))
