"""Write guard for the read-only Tier 0 / Tier 1 scripts (mfx102094727).

``install()`` replaces every channel-access write entry point we know of with
a function that raises ``WriteRefused`` and records the attempt:

- pyepics: ``epics.caput``, ``epics.ca.put``, ``epics.pv.PV.put`` (= ``epics.PV.put``)
- ophyd (if importable): ``EpicsSignal.put`` / ``EpicsSignal.set``,
  ``EpicsSignalBase.put`` / ``.set`` where defined, and the control-layer
  ``ophyd.cl.caput``

A tripped guard is a test failure even if the caller caught the exception:
``trips()`` returns every refused attempt, and both scripts report FAIL when
it is non-empty. ``self_test()`` checks the guard without any network traffic
(the patched function raises before pyepics is reached).
"""

import sys
import traceback

_TRIPS = []
_INSTALLED = []
_ORIGINALS = []          # (owner, attr, original) for uninstall()


class WriteRefused(RuntimeError):
    """Raised by every patched write entry point."""


def _make_refuser(label):
    def _refuse(*args, **kwargs):
        target = args[0] if args else kwargs.get('pvname', '?')
        # PV.put / EpicsSignal.put: args[0] is the object; name it
        for attr in ('pvname', 'name'):
            if hasattr(target, attr):
                target = getattr(target, attr)
                break
        stack = ''.join(traceback.format_stack(limit=6)[:-1])
        _TRIPS.append({'entry': label, 'target': str(target), 'stack': stack})
        raise WriteRefused(f'read-only script: {label} refused (target {target!r})')
    _refuse.__seeded_xas_guard__ = True
    return _refuse


def _patch(owner, attr, label):
    _ORIGINALS.append((owner, attr, owner.__dict__.get(attr, getattr(owner, attr, None))
                       if isinstance(owner, type) else getattr(owner, attr, None)))
    setattr(owner, attr, _make_refuser(label))


def uninstall():
    """Restore every patched entry point (tests only; the scripts never uninstall)."""
    while _ORIGINALS:
        owner, attr, orig = _ORIGINALS.pop()
        setattr(owner, attr, orig)
    del _INSTALLED[:]


def install():
    """Install the guard; returns the list of patched entry points. Idempotent."""
    if _INSTALLED:
        return list(_INSTALLED)
    try:
        import epics
        import epics.ca
        import epics.pv
        orig_caput, orig_put = epics.caput, epics.ca.put
        _patch(epics, 'caput', 'epics.caput')
        # modules that already did `from epics import caput` / `from epics.ca import put`
        for mname, mod in list(sys.modules.items()):
            if mod is None or mod is epics:
                continue
            try:
                if getattr(mod, 'caput', None) is orig_caput:
                    _patch(mod, 'caput', f'{mname}.caput')
                    _INSTALLED.append(f'{mname}.caput')
                if mod is not epics.ca and getattr(mod, 'put', None) is orig_put:
                    _patch(mod, 'put', f'{mname}.put')
                    _INSTALLED.append(f'{mname}.put')
            except Exception:
                pass
        _patch(epics.ca, 'put', 'epics.ca.put')
        _patch(epics.pv.PV, 'put', 'epics.PV.put')
        if getattr(epics, 'PV', None) is not epics.pv.PV:   # pragma: no cover
            _patch(epics.PV, 'put', 'epics.PV.put')
        _INSTALLED.extend(['epics.caput', 'epics.ca.put', 'epics.PV.put'])
    except ImportError:
        _INSTALLED.append('epics (not importable)')
    try:
        import ophyd.signal as osig
        for cls_name in ('EpicsSignalBase', 'EpicsSignal'):
            cls = getattr(osig, cls_name, None)
            if cls is None:
                continue
            for meth in ('put', 'set'):
                if meth in cls.__dict__:
                    _patch(cls, meth, f'ophyd.{cls_name}.{meth}')
                    _INSTALLED.append(f'ophyd.{cls_name}.{meth}')
        try:
            import ophyd.cl as ocl
            if hasattr(ocl, 'caput'):
                _patch(ocl, 'caput', 'ophyd.cl.caput')
                _INSTALLED.append('ophyd.cl.caput')
        except Exception:
            pass
    except Exception:
        _INSTALLED.append('ophyd (not importable)')
    return list(_INSTALLED)


def self_test():
    """True if a caput and a PV.put both raise WriteRefused (no network)."""
    n0 = len(_TRIPS)
    ok = True
    try:
        import epics
    except ImportError:
        return True
    try:
        epics.caput('SEEDED_XAS:GUARD:SELFTEST', 1)
        ok = False
    except WriteRefused:
        pass
    try:
        epics.pv.PV.put(object(), 1)
        ok = False
    except WriteRefused:
        pass
    del _TRIPS[n0:]          # the self test is not a trip
    return ok


def trips():
    return list(_TRIPS)


def installed():
    return list(_INSTALLED)
