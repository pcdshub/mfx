"""Tests for the P5 read-only harness scripts (scripts/seeded_xas/).

Run on S3DF:
    cd /sdf/home/l/lbgee/seeded_2026/build/mfx && EPICS_CA_AUTO_ADDR_LIST=NO EPICS_CA_ADDR_LIST=127.0.0.1 \
        ../venv312/bin/python -m pytest tests/seeded_xas/test_harness_scripts.py -q

The subprocess tests also run both scripts under venv312 and venv612 when present.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join(ROOT, 'scripts', 'seeded_xas')
BUILD = os.path.dirname(ROOT)
VENVS = {v: os.path.join(BUILD, v, 'bin', 'python') for v in ('venv312', 'venv612')}
ENV = dict(os.environ, EPICS_CA_AUTO_ADDR_LIST='NO', EPICS_CA_ADDR_LIST='127.0.0.1')


def _load(name):
    if SCRIPTS not in sys.path:
        sys.path.insert(0, SCRIPTS)
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, f'{name}.py'))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope='module')
def t1():
    return _load('tier1_readonly')


@pytest.fixture(scope='module')
def wg(t1):
    return sys.modules['writeguard']


@pytest.fixture(scope='module', autouse=True)
def _restore_guard_after_module():
    """The guard is process-wide: restore pyepics/ophyd after this module so other test files are unaffected."""
    yield
    g = sys.modules.get('writeguard')
    if g is not None:
        g.uninstall()


def test_uninstall_restores(t1, wg):
    import epics
    wg.uninstall()
    assert not getattr(epics.caput, '__seeded_xas_guard__', False)
    assert not getattr(epics.PV.put, '__seeded_xas_guard__', False)
    wg.install()
    assert getattr(epics.caput, '__seeded_xas_guard__', False)


# ---------------------------------------------------------------------------
# write guard


def test_guard_installed_at_import(t1, wg):
    import epics
    assert getattr(epics.caput, '__seeded_xas_guard__', False)
    assert getattr(epics.ca.put, '__seeded_xas_guard__', False)
    assert getattr(epics.PV.put, '__seeded_xas_guard__', False)
    assert 'epics.caput' in wg.installed()


def test_caput_refused(wg):
    import epics
    n = len(wg.trips())
    with pytest.raises(wg.WriteRefused):
        epics.caput('MFX:USER:MCC:EPHOT:SET1', 7100.0)
    with pytest.raises(wg.WriteRefused):
        epics.ca.put(None, 1)
    assert wg.trips()[n]['target'] == 'MFX:USER:MCC:EPHOT:SET1'
    del wg._TRIPS[n:]


def test_pv_put_refused(wg):
    import epics
    n = len(wg.trips())
    pv = epics.PV('SEEDED_XAS:TEST:NOPE', connection_timeout=0.1, auto_monitor=False)
    with pytest.raises(wg.WriteRefused):
        pv.put(1, wait=True)
    assert wg.trips()[n]['target'] == 'SEEDED_XAS:TEST:NOPE'
    del wg._TRIPS[n:]


def test_ophyd_put_refused(wg):
    from ophyd.signal import EpicsSignal
    n = len(wg.trips())
    with pytest.raises(wg.WriteRefused):
        EpicsSignal.put(object(), 1)
    with pytest.raises(wg.WriteRefused):
        EpicsSignal.set(object(), 1)
    del wg._TRIPS[n:]
    import ophyd._pyepics_shim as shim
    assert getattr(shim.caput, '__seeded_xas_guard__', False)


def test_self_test_clean(wg):
    n = len(wg.trips())
    assert wg.self_test()
    assert len(wg.trips()) == n


@pytest.mark.parametrize('name', ['tier1_readonly.py', 'tier0_smoke.py'])
def test_scripts_contain_no_write_call(name):
    src = open(os.path.join(SCRIPTS, name)).read()
    assert not re.search(r'caput\s*\(', src)
    assert not re.search(r'\.put\s*\(', src)
    assert not re.search(r'\.set\s*\(', src)
    # guard is the first thing installed
    i_guard = src.index('writeguard.install()')
    assert 'import epics' not in src[:i_guard]


# ---------------------------------------------------------------------------
# Tier 1 in mock mode


def test_tier1_mock_nominal(t1):
    res = t1.run(t1.MockCA(), rate_seconds=0.1, print_fn=lambda *a: None)
    assert res['profile_error'] is None
    assert res['counts']['FAIL'] == 0, [r for r in res['rows'] if r['verdict'] == 'FAIL']
    assert res['level0']['level0_viable'] is True
    set3 = [r for r in res['rows'] if r['pv'] == 'MFX:USER:MCC:EPHOT:SET3' and r['source'] == 'curated']
    assert set3 and set3[0]['verdict'] == 'PASS' and not set3[0]['connected']
    att = [r for r in res['rows'] if r['pv'] == 'MFX:ATT:COM:R_CUR' and r['source'] == 'curated'][0]
    assert att['verdict'] == 'WARN'           # 3.3e-20 in the Step 0 picture
    st = [r for r in res['rows'] if r['pv'] == 'SP1L0:DCCM:MMS:STATE:GET_RBV'][0]
    assert st['char_value'] == 'OUT' and st['verdict'] == 'PASS'
    assert any(r['source'].startswith('profile.') for r in res['rows'])
    guard = [r for r in res['rows'] if r['row'] == 'guard'][0]
    assert guard['verdict'] == 'PASS'


def test_tier1_set3_connects_fails(t1):
    ca = t1.MockCA(absent=set())
    res = t1.run(ca, rate_seconds=0.1, print_fn=lambda *a: None)
    set3 = [r for r in res['rows'] if r['pv'] == 'MFX:USER:MCC:EPHOT:SET3']
    assert all(r['verdict'] == 'FAIL' for r in set3)
    assert res['overall'] == 'FAIL'


def test_tier1_low_rate_level0_not_viable(t1):
    ca = t1.MockCA(rates={'HXX:DG1:BMMON:SUM': 1.0})
    res = t1.run(ca, rate_seconds=0.1, print_fn=lambda *a: None)
    assert res['level0']['level0_viable'] is False
    assert 'NOT viable' in res['level0']['text']
    assert res['overall'] == 'FAIL'


def test_tier1_dccm_in_fails(t1):
    ca = t1.MockCA(values={'SP1L0:DCCM:MMS:STATE:GET_RBV': (2, '', ('UNKNOWN', 'OUT', 'IN'))})
    res = t1.run(ca, rate_seconds=0.1, print_fn=lambda *a: None)
    st = [r for r in res['rows'] if r['pv'] == 'SP1L0:DCCM:MMS:STATE:GET_RBV'][0]
    assert st['verdict'] == 'FAIL'


def test_tier1_write_attempt_is_fail(t1, wg):
    """A backend (or anything) that tries to write is refused and the run reads FAIL."""
    import epics

    class WritingCA(t1.MockCA):
        def read(self, name):
            if name == 'SIOC:SYS0:ML07:AO805':
                try:
                    epics.caput(name, 0)
                except Exception:
                    pass                       # swallowed: still a FAIL
            return super().read(name)
    n = len(wg.trips())
    res = t1.run(WritingCA(), rate_seconds=0.1, print_fn=lambda *a: None)
    guard = [r for r in res['rows'] if r['row'] == 'guard'][0]
    assert guard['verdict'] == 'FAIL' and res['overall'] == 'FAIL'
    del wg._TRIPS[n:]


def test_tier1_main_writes_json(t1, tmp_path, capsys):
    out = tmp_path / 't1.json'
    rc = t1.main(['--mock', '--rate-seconds', '0.1', '--out', str(out)])
    assert rc == 0
    d = json.loads(out.read_text())
    assert d['schema'] == 'seeded_xas_tier1-1.0' and d['backend'] == 'mock'
    assert 'SUMMARY' in capsys.readouterr().out


def test_tier1_realca_unreachable_reports_not_connected(t1):
    """Real pyepics backend against 127.0.0.1: nothing connects, nothing hangs."""
    ca = t1.RealCA()
    conn = ca.connect(['SEEDED_XAS:TEST:A', 'SEEDED_XAS:TEST:B'], 0.3)
    assert conn == {'SEEDED_XAS:TEST:A': False, 'SEEDED_XAS:TEST:B': False}
    r = ca.count_updates(['SEEDED_XAS:TEST:A'], 0.2)
    assert r['SEEDED_XAS:TEST:A']['updates'] == 0


# ---------------------------------------------------------------------------
# Tier 0 (in-process, with fake experiment files)

FAKE_EXP = '''
API = {api!r}
class User:
    def __init__(self):
        pass
    def xanes(self, n=1, k_request=None):
        pass
    def e1_pink_foil(self, att=None):
        pass
    def dry_run(self):
        {dry}
        return 'ok'
for _m in API:
    if _m not in ('xanes', 'e1_pink_foil', 'dry_run'):
        setattr(User, _m, lambda self, *a, **k: None)
'''


@pytest.fixture(scope='module')
def t0():
    return _load('tier0_smoke')


def _fake(tmp_path, t0, dry='pass'):
    p = tmp_path / '102094727.py'
    p.write_text(FAKE_EXP.format(api=t0.API, dry=dry))
    return str(p)


def test_tier0_with_fake_experiment(t0, tmp_path):
    res = t0.run(mock=True, exp_file=_fake(tmp_path, t0), log_path=str(tmp_path / 'log'))
    fails = [r for r in res['rows'] if r['verdict'] == 'FAIL']
    assert not fails, fails
    items = {r['item']: r['verdict'] for r in res['rows']}
    assert items['x.dry_run() (simulated devices)'] == 'PASS'
    assert items['fixed operator API (50 names)'] == 'PASS'
    assert items['profile dccm.dccm_class'] == 'PASS'


def test_tier0_dry_run_write_detected(t0, tmp_path, wg):
    dry = "import epics\n        try:\n            epics.caput('MFX:USER:MCC:EPHOT:SET2', 1)\n" \
          "        except Exception:\n            pass"
    n = len(wg.trips())
    res = t0.run(mock=True, exp_file=_fake(tmp_path, t0, dry), log_path=str(tmp_path / 'log'))
    assert res['overall'] == 'FAIL'
    assert any(r['item'] == 'x.dry_run() wrote no PV' and r['verdict'] == 'FAIL' for r in res['rows'])
    del wg._TRIPS[n:]


def test_tier0_missing_api_fails(t0, tmp_path):
    p = tmp_path / 'e.py'
    p.write_text('class User:\n    def dry_run(self):\n        pass\n')
    res = t0.run(mock=True, exp_file=str(p), log_path=str(tmp_path / 'log'))
    assert any(r['item'].startswith('fixed operator API') and r['verdict'] == 'FAIL' for r in res['rows'])


def test_tier0_no_experiment_file_skips(t0, tmp_path):
    res = t0.run(mock=True, exp_file=str(tmp_path / 'absent.py'))
    row = [r for r in res['rows'] if r['section'] == 'experiment'][0]
    assert row['verdict'] == 'SKIP'


# ---------------------------------------------------------------------------
# both scripts as subprocesses, in both venvs


@pytest.mark.parametrize('venv', sorted(VENVS))
def test_tier1_subprocess_mock(venv, tmp_path):
    py = VENVS[venv]
    if not os.path.exists(py):
        pytest.skip(f'{venv} not present')
    out = tmp_path / 't1.json'
    p = subprocess.run([py, os.path.join(SCRIPTS, 'tier1_readonly.py'), '--mock', '--rate-seconds', '0.2',
                        '--out', str(out)], cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    d = json.loads(out.read_text())
    assert d['level0']['level0_viable'] and d['counts']['FAIL'] == 0
    assert 'subscan level 0 VIABLE' in p.stdout


@pytest.mark.parametrize('venv', sorted(VENVS))
def test_tier0_subprocess_mock(venv, tmp_path):
    py = VENVS[venv]
    if not os.path.exists(py):
        pytest.skip(f'{venv} not present')
    t0 = _load('tier0_smoke')
    exp = _fake(tmp_path, t0)
    out = tmp_path / 't0.json'
    p = subprocess.run([py, os.path.join(SCRIPTS, 'tier0_smoke.py'), '--mock', '--exp-file', exp,
                        '--out', str(out)], cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    d = json.loads(out.read_text())
    assert d['counts']['FAIL'] == 0 and d['git']['branch']
    assert 'mfx.seeded_xas.profile' in {r['item'] for r in d['rows']}
