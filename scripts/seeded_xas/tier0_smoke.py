#!/usr/bin/env python
"""Tier 0 smoke test for mfx102094727 (05 section 4.2, compat report section 6).

Writes no PV: the write guard (writeguard.py) is installed first; any caput /
PV.put / EpicsSignal.put or .set raises and is reported FAIL. Files: the JSON
report, the dry-run log, and whatever ``User()`` itself writes (its results /
home-fallback folder).

Run on mfx-control as mfxopr after ``source mfxenv``, from the checkout to test:

    python scripts/seeded_xas/tier0_smoke.py                 # imports, versions, DCCM class, User + dry_run
    python scripts/seeded_xas/tier0_smoke.py --no-user       # imports and versions only
    python scripts/seeded_xas/tier0_smoke.py --mock          # S3DF/tests: CA to 127.0.0.1, no hutch expectations

Inside a hutch-python session (``%run scripts/seeded_xas/tier0_smoke.py``) it also checks
``type(dccm).__module__ == 'mfx.dccm'`` on the session's ``dccm``.

Output: PASS/WARN/FAIL table, JSON in ~/seeded_xas_tier0_<timestamp>.json (or --out).
Exit code 1 if any FAIL.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
if '--mock' in sys.argv:                      # before epics is imported anywhere
    os.environ['EPICS_CA_AUTO_ADDR_LIST'] = 'NO'
    os.environ['EPICS_CA_ADDR_LIST'] = '127.0.0.1'
import writeguard  # noqa: E402

writeguard.install()

import argparse  # noqa: E402
import contextlib  # noqa: E402
import datetime  # noqa: E402
import importlib  # noqa: E402
import inspect  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import pkgutil  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(_HERE))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

PASS, WARN, FAIL, SKIP = 'PASS', 'WARN', 'FAIL', 'SKIP'

# 05 4.2 step 1 expected versions (pcds-6.0.1); pcds-6.1.0 also accepted with WARN
EXPECTED = {'python': '3.12.10', 'numpy': '2.2.5', 'scipy': '1.15.2', 'ophyd': '1.10.0',
            'bluesky': '1.14.0', 'epics': '3.5.7', 'pcdsdevices': '11.2.0'}

# modules the shift uses; a failure in any is a stop (FAIL)
SHIFT_MODULES = ['pcdsdevices.device_types', 'mfx.dccm', 'mfx.exafs', 'mfx.undulator_timing',
                 'mfx.xrt_spec', 'mfx.energy_calib', 'tfs.transfocator', 'tfs.align', 'tfs.lens',
                 'tfs.utils', 'tfs.transfocator_scan']
# recorded and continue (05 4.2 step 1)
OPTIONAL_MODULES = ['transfocate', 'xopt', 'mfx.notch_scan', 'mfx.energy_control', 'mfx.vernier']

# 05 4.2 step 3 (B): fixed operator API
API = ['help', 'status', 'set_shift', 'procedure', 'checklist_pre', 'checklist_post', 'dry_run',
       'cal_show', 'cal_accept', 'log', 'first_use_dccm_insert', 'dccm_test', 'first_use_vernier',
       'first_use_k', 'first_use_seed', 'set_monitor', 'set_throughput_monitor', 'seed_control',
       'subscan_mode', 'map_mode', 'beam_mode', 'set_sample', 'e1_pink_foil', 'rowland_align',
       'dccm_in', 'dccm_out', 's7_k_offset', 's4_dccm_foil', 'd1_sase', 's1_crosshairs',
       's2_dccm_walk', 's3_crl_align', 's9_focus', 's10_seer_align', 's5_xrt_position',
       's6_spec_maps', 's8_lag_test', 'acceptance', 'sase_xanes', 'seer_save', 'seer_restore',
       'seer_check', 's1_check', 'd1_seeded', 'd3_subscan_map', 'repeatability', 'xanes',
       'solvent_blank', 'end_of_shift', 'lens_ab']
SUPERSEDED = ['next', 'seer_table', 'seer_swap_table']

_BAD_DCCM = re.compile(r'^\s*(from\s+pcdsdevices\.dccm\s+import\s+.*\bDCCM\b|.*pcdsdevices\.dccm\.DCCM\s*\()')


class Report:
    def __init__(self):
        self.rows = []

    def add(self, section, item, verdict, detail=''):
        self.rows.append({'section': section, 'item': item, 'verdict': verdict, 'detail': str(detail)})
        return verdict


def _ver(mod):
    return getattr(mod, '__version__', '?')


def check_versions(rep, mock):
    versions = {'python': sys.version.split()[0], 'executable': sys.executable}
    for name in ('numpy', 'scipy', 'ophyd', 'bluesky', 'epics', 'pcdsdevices'):
        try:
            m = importlib.import_module(name)
            versions[name] = _ver(m)
            versions[name + '_file'] = getattr(m, '__file__', '?')
        except Exception as e:
            versions[name] = f'IMPORT FAILED {type(e).__name__}: {e}'
    for name in ('transfocate', 'xopt'):
        try:
            m = importlib.import_module(name)
            versions[name] = _ver(m)
            versions[name + '_file'] = getattr(m, '__file__', '?')
        except Exception as e:
            versions[name] = f'not importable ({type(e).__name__})'
    for k, exp in EXPECTED.items():
        got = versions.get(k, '?')
        if str(got).startswith('IMPORT FAILED'):
            rep.add('versions', k, FAIL, got)
        elif got == exp:
            rep.add('versions', k, PASS, got)
        else:
            rep.add('versions', k, WARN, f'{got} (pcds-6.0.1 expects {exp})')
    pf = versions.get('pcdsdevices_file', '')
    if '/mfx/dev/pcdsdevices' in pf:
        rep.add('versions', 'pcdsdevices path', PASS, pf)
    else:
        rep.add('versions', 'pcdsdevices path', WARN if mock else FAIL,
                f'{pf} (hutch expects .../hutch-python/mfx/dev/pcdsdevices/...)')
    for k in ('transfocate', 'xopt'):
        f = versions.get(k + '_file')
        rep.add('versions', f'{k} path', PASS if f else WARN, f or versions[k])
    # /dev pcdsdevices tag (read-only git describe)
    devp = '/cds/group/pcds/pyps/apps/hutch-python/mfx/dev/pcdsdevices'
    if os.path.isdir(devp):
        tag = _git(['describe', '--tags'], devp)
        versions['dev_pcdsdevices_tag'] = tag
        rep.add('versions', '/dev pcdsdevices tag', PASS if tag.startswith('v11.2.0') else WARN, tag)
    mfxenv = os.path.join(REPO_ROOT, 'mfxenv')
    if os.path.exists(mfxenv):
        txt = open(mfxenv).read()
        ok = re.search(r'^export CONDA_ENVNAME="pcds-6\.0\.1"', txt, re.M) and \
            re.search(r'^export NFS_BASE="/cds/group/pcds/pyps/conda/py312"', txt, re.M)
        rep.add('versions', 'mfxenv pcds-6.0.1 / py312', PASS if ok else FAIL, mfxenv)
    return versions


def _git(args, cwd):
    try:
        return subprocess.run(['git'] + args, cwd=cwd, capture_output=True, text=True,
                              timeout=10).stdout.strip() or '?'
    except Exception as e:
        return f'? ({type(e).__name__})'


def check_git(rep):
    info = {'root': REPO_ROOT, 'branch': _git(['rev-parse', '--abbrev-ref', 'HEAD'], REPO_ROOT),
            'commit': _git(['rev-parse', '--short', 'HEAD'], REPO_ROOT),
            'describe': _git(['log', '-1', '--format=%h %ci %s'], REPO_ROOT),
            'dirty': _git(['status', '--porcelain', '--untracked-files=no'], REPO_ROOT)}
    info['dirty'] = '' if info['dirty'] == '?' else info['dirty']
    br = info['branch']
    rep.add('git', 'branch', PASS if br == '1020947-seeded-xas' else WARN, f"{br} @ {info['describe']}")
    rep.add('git', 'working tree', PASS if not info['dirty'] else WARN,
            'clean' if not info['dirty'] else 'modified: ' + ' '.join(info['dirty'].split()[1::2])[:200])
    try:
        import mfx
        mf = os.path.dirname(os.path.dirname(os.path.abspath(mfx.__file__)))
        info['mfx_imported_from'] = mf
        rep.add('git', 'mfx imported from this checkout', PASS if os.path.samefile(mf, REPO_ROOT) else FAIL,
                mf)
    except Exception as e:
        rep.add('git', 'mfx imported from this checkout', FAIL, f'{type(e).__name__}: {e}')
    return info


def _import(name):
    t = time.time()
    importlib.import_module(name)
    return time.time() - t


def check_imports(rep, mock):
    for name in SHIFT_MODULES:
        try:
            dt = _import(name)
            rep.add('imports', name, PASS, f'{dt:.2f} s')
        except Exception as e:
            rep.add('imports', name, FAIL, f'{type(e).__name__}: {e}')
    try:
        import mfx.seeded_xas as sx
        rep.add('imports', 'mfx.seeded_xas', PASS, f"version {getattr(sx, 'SEEDED_XAS_VERSION', '?')}")
        for m in sorted(pkgutil.iter_modules(sx.__path__), key=lambda m: m.name):
            name = f'mfx.seeded_xas.{m.name}'
            try:
                dt = _import(name)
                rep.add('imports', name, PASS, f'{dt:.2f} s')
            except Exception as e:
                rep.add('imports', name, FAIL, f'{type(e).__name__}: {e}')
    except Exception as e:
        rep.add('imports', 'mfx.seeded_xas', FAIL, f'{type(e).__name__}: {e}')
    for name in OPTIONAL_MODULES:
        try:
            dt = _import(name)
            rep.add('imports', name + ' (optional)', PASS, f'{dt:.2f} s')
        except Exception as e:
            rep.add('imports', name + ' (optional)', WARN, f'{type(e).__name__}: {e} (record and continue)')
    try:
        import mfx.exafs as ex
        hw = getattr(ex, '_HW_AVAILABLE', None)
        rep.add('imports', 'mfx.exafs._HW_AVAILABLE', PASS if hw else FAIL, f'{hw} (False: fix F5)')
    except Exception as e:
        rep.add('imports', 'mfx.exafs._HW_AVAILABLE', FAIL, f'{type(e).__name__}: {e}')


def check_dccm(rep, exp_file):
    try:
        from mfx.dccm import DCCM
        rep.add('dccm', 'from mfx.dccm import DCCM', PASS, f'{DCCM.__module__}.{DCCM.__name__}')
    except Exception as e:
        rep.add('dccm', 'from mfx.dccm import DCCM', FAIL, f'{type(e).__name__}: {e}')
    try:
        from mfx.seeded_xas.profile import MFX_PROFILE
        cls = MFX_PROFILE.dccm.dccm_class
        rep.add('dccm', 'profile dccm.dccm_class', PASS if cls == 'mfx.dccm.DCCM' else FAIL, cls)
    except Exception as e:
        rep.add('dccm', 'profile dccm.dccm_class', FAIL, f'{type(e).__name__}: {e}')
    # static: no pcdsdevices.dccm.DCCM anywhere the shift loads (code lines, comments ignored)
    files = [os.path.join(REPO_ROOT, 'mfx', 'beamline.py')]
    sxd = os.path.join(REPO_ROOT, 'mfx', 'seeded_xas')
    if os.path.isdir(sxd):
        files += [os.path.join(sxd, f) for f in sorted(os.listdir(sxd)) if f.endswith('.py')]
    if exp_file and os.path.exists(exp_file):
        files.append(exp_file)
    bad = []
    for f in files:
        try:
            for i, line in enumerate(open(f), 1):
                code = line.split('#', 1)[0]
                if _BAD_DCCM.match(code):
                    bad.append(f'{os.path.relpath(f, REPO_ROOT)}:{i}')
        except OSError:
            pass
    rep.add('dccm', 'no pcdsdevices.dccm.DCCM in beamline/seeded_xas/experiment', PASS if not bad else FAIL,
            ', '.join(bad) or f'{len(files)} files scanned')
    bl = os.path.join(REPO_ROOT, 'mfx', 'beamline.py')
    if os.path.exists(bl):
        has = 'from mfx.dccm import DCCM' in open(bl).read()
        rep.add('dccm', 'mfx/beamline.py builds mfx.dccm.DCCM', PASS if has else FAIL, bl)
    # live hutch-python session: the session's dccm object
    ns = _ipython_ns()
    if ns is not None and 'dccm' in ns:
        mod = type(ns['dccm']).__module__
        rep.add('dccm', "type(dccm).__module__ (session)", PASS if mod == 'mfx.dccm' else FAIL, mod)
        try:
            d = ns['dccm']
            tos = [p.timeout for p in (d.energy, d.energy_with_vernier, d.energy_with_acr_status,
                                       d.crys_01, d.crys_02)]
            rep.add('dccm', 'DCCM positioner timeouts (session)', PASS if all(t == 300.0 for t in tos) else WARN,
                    tos)
        except Exception as e:
            rep.add('dccm', 'DCCM positioner timeouts (session)', WARN, f'{type(e).__name__}: {e}')
    else:
        rep.add('dccm', "type(dccm).__module__ (session)", SKIP, 'not in a hutch-python session')


def _ipython_ns():
    try:
        ip = get_ipython()            # noqa: F821  (defined inside IPython)
        return ip.user_ns
    except Exception:
        return None


def _load_experiment(path):
    ns = {'__name__': 'experiment_102094727', '__file__': path}
    code = compile(open(path).read(), path, 'exec')
    exec(code, ns)
    return ns


def check_experiment(rep, exp_file, user_kwargs, run_dry, log_path, verbose):
    if not exp_file or not os.path.exists(exp_file):
        rep.add('experiment', 'experiments/102094727.py', SKIP,
                f'{exp_file} not present: pass B pending (pass A = ./mfxpython --exp mfx102095027 by hand)')
        return {}
    out = {'file': exp_file}
    buf = io.StringIO()
    tee = _Tee(buf, sys.stdout) if verbose else buf
    t = time.time()
    try:
        with contextlib.redirect_stdout(tee):
            ns = _load_experiment(exp_file)
        rep.add('experiment', 'load file', PASS, f'{time.time() - t:.1f} s')
    except Exception as e:
        rep.add('experiment', 'load file', FAIL, f'{type(e).__name__}: {e}')
        _write_log(log_path, buf.getvalue() + traceback.format_exc())
        return out
    User = ns.get('User')
    if User is None:
        rep.add('experiment', 'User class', FAIL, 'no User in file')
        return out
    try:
        t = time.time()
        with contextlib.redirect_stdout(tee):
            x = User(**user_kwargs)
        rep.add('experiment', f'x = User(**{user_kwargs})', PASS, f'{time.time() - t:.1f} s')
    except Exception as e:
        rep.add('experiment', f'x = User(**{user_kwargs})', FAIL, f'{type(e).__name__}: {e}')
        _write_log(log_path, buf.getvalue() + traceback.format_exc())
        return out
    missing = [m for m in API if not callable(getattr(x, m, None))]
    rep.add('experiment', f'fixed operator API ({len(API)} names)', PASS if not missing else FAIL,
            'all callable' if not missing else f'missing {missing}')
    sup = [m for m in SUPERSEDED if hasattr(x, m)]
    rep.add('experiment', 'no superseded methods (next, seer_table, seer_swap_table)', PASS if not sup else FAIL,
            sup or 'none')
    try:
        ok = 'k_request' in inspect.signature(x.xanes).parameters
        rep.add('experiment', "'k_request' in x.xanes signature (D52)", PASS if ok else FAIL, ok)
    except Exception as e:
        rep.add('experiment', "'k_request' in x.xanes signature (D52)", FAIL, f'{type(e).__name__}: {e}')
    try:
        d = inspect.signature(x.e1_pink_foil).parameters['att'].default
        rep.add('experiment', 'x.e1_pink_foil att default None (leave attenuator as set)', PASS if d is None else FAIL, d)
    except Exception as e:
        rep.add('experiment', 'x.e1_pink_foil att default None', FAIL, f'{type(e).__name__}: {e}')
    src = open(exp_file).read()
    bad = [s for s in ('track_tchk_results.json', 'Ge(660)', 'ge660') if s in src]
    rep.add('experiment', 'no ~/track_tchk_results.json, no Ge(660)', PASS if not bad else FAIL, bad or 'clean')
    for meth in ('help', 'status', 'procedure', 'checklist_pre', 'checklist_post', 'cal_show'):
        fn = getattr(x, meth, None)
        if not callable(fn):
            continue
        try:
            with contextlib.redirect_stdout(tee):
                fn()
            rep.add('experiment', f'x.{meth}()', PASS, '')
        except Exception as e:
            rep.add('experiment', f'x.{meth}()', FAIL, f'{type(e).__name__}: {e}')
            buf.write(traceback.format_exc())
    if run_dry and callable(getattr(x, 'dry_run', None)):
        t = time.time()
        n_trips = len(writeguard.trips())
        try:
            with contextlib.redirect_stdout(tee):
                r = x.dry_run()
            rep.add('experiment', 'x.dry_run() (simulated devices)', PASS,
                    f'{time.time() - t:.1f} s; returned {type(r).__name__}')
        except Exception as e:
            rep.add('experiment', 'x.dry_run() (simulated devices)', FAIL,
                    f'{type(e).__name__}: {e} after {time.time() - t:.1f} s')
            buf.write(traceback.format_exc())
        if len(writeguard.trips()) > n_trips:
            rep.add('experiment', 'x.dry_run() wrote no PV', FAIL, writeguard.trips()[n_trips:])
    elif run_dry:
        rep.add('experiment', 'x.dry_run()', FAIL, 'no dry_run method')
    _write_log(log_path, buf.getvalue())
    out['log'] = log_path
    return out


class _Tee(io.TextIOBase):
    def __init__(self, *streams):
        self.streams = streams

    def write(self, s):
        for st in self.streams:
            st.write(s)
        return len(s)

    def flush(self):
        for st in self.streams:
            st.flush()


def _write_log(path, text):
    try:
        with open(path, 'w') as f:
            f.write(text)
    except OSError:
        pass


def run(mock=False, exp_file=None, user=True, run_dry=True, user_kwargs=None, log_path=None, verbose=False):
    rep = Report()
    t0 = time.time()
    rep.add('guard', 'write guard installed', PASS if writeguard.self_test() else FAIL,
            ', '.join(writeguard.installed()))
    versions = check_versions(rep, mock)
    git = check_git(rep)
    check_imports(rep, mock)
    if exp_file is None:
        exp_file = os.path.join(REPO_ROOT, 'experiments', '102094727.py')
    check_dccm(rep, exp_file)
    exp = {}
    if user:
        exp = check_experiment(rep, exp_file, user_kwargs or {}, run_dry,
                               log_path or os.devnull, verbose)
    else:
        rep.add('experiment', 'User / dry_run', SKIP, '--no-user')
    tr = writeguard.trips()
    rep.add('guard', 'no PV write attempted', PASS if not tr else FAIL,
            'none' if not tr else [(t['entry'], t['target']) for t in tr])
    counts = {k: sum(1 for r in rep.rows if r['verdict'] == k) for k in (PASS, WARN, FAIL, SKIP)}
    return {'schema': 'seeded_xas_tier0-1.0', 'experiment': 'mfx102094727', 'mock': mock,
            'host': os.uname().nodename, 'user': os.environ.get('USER'),
            'time': datetime.datetime.now().isoformat(timespec='seconds'),
            'duration_s': round(time.time() - t0, 1), 'versions': versions, 'git': git,
            'experiment_file': exp, 'guard_trips': tr, 'counts': counts,
            'overall': FAIL if counts[FAIL] else (WARN if counts[WARN] else PASS), 'rows': rep.rows}


def print_report(res, print_fn=print):
    v, g = res['versions'], res['git']
    print_fn(f"Tier 0 smoke test  {res['time']}  host {res['host']}{'  (MOCK)' if res['mock'] else ''}")
    print_fn(f"python {v.get('python')} ({v.get('executable')})  numpy {v.get('numpy')}  scipy {v.get('scipy')}  "
             f"ophyd {v.get('ophyd')}  bluesky {v.get('bluesky')}  pyepics {v.get('epics')}")
    print_fn(f"pcdsdevices {v.get('pcdsdevices')} {v.get('pcdsdevices_file')}")
    print_fn(f"transfocate {v.get('transfocate_file', v.get('transfocate'))}   xopt {v.get('xopt_file', v.get('xopt'))}")
    print_fn(f"checkout {g.get('root')}  branch {g.get('branch')}  commit {g.get('commit')}")
    print_fn(f"{'section':11} {'verdict':7} {'item':60} detail")
    for r in res['rows']:
        print_fn(f"{r['section']:11} {r['verdict']:7} {r['item'][:60]:60} {r['detail'][:150]}")
    c = res['counts']
    print_fn('')
    print_fn(f"SUMMARY {res['overall']}: {c[PASS]} PASS, {c[WARN]} WARN, {c[FAIL]} FAIL, {c[SKIP]} SKIP "
             f"({res['duration_s']} s)")
    for r in res['rows']:
        if r['verdict'] == FAIL:
            print_fn(f"  FAIL {r['section']}: {r['item']}: {r['detail'][:300]}")
    print_fn('eLog (tag test): post the versions/paths lines above, sp1l0 present yes/no, '
             'and the ColorMode_RBV values from Tier 1.')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--mock', action='store_true', help='CA to 127.0.0.1; hutch path checks become WARN')
    ap.add_argument('--exp-file', default=None, help='experiment file (default experiments/102094727.py)')
    ap.add_argument('--no-user', action='store_true', help='skip User() and x.dry_run()')
    ap.add_argument('--no-dry-run', action='store_true', help='construct User() but skip x.dry_run()')
    ap.add_argument('--user-kwargs', default='{}', help='JSON dict passed to User(**kw)')
    ap.add_argument('--verbose', action='store_true', help='echo User()/dry_run output (always in the log)')
    ap.add_argument('--out', default=None, help='JSON path (default ~/seeded_xas_tier0_<timestamp>.json)')
    a = ap.parse_args(argv)
    stamp = datetime.datetime.now().strftime('%Y%m%dT%H%M%S') + ('_mock' if a.mock else '')
    out = a.out or os.path.expanduser(f'~/seeded_xas_tier0_{stamp}.json')
    log_path = os.path.splitext(out)[0] + '_dryrun.log'
    res = run(mock=a.mock, exp_file=a.exp_file, user=not a.no_user, run_dry=not a.no_dry_run,
              user_kwargs=json.loads(a.user_kwargs), log_path=log_path, verbose=a.verbose)
    print_report(res)
    with open(out, 'w') as f:
        json.dump(res, f, indent=1, default=str)
    print(f'JSON: {out}' + (f'   User/dry-run log: {log_path}' if res['experiment_file'] else ''))
    return 1 if res['overall'] == FAIL else 0


if __name__ == '__main__':
    sys.exit(main())
