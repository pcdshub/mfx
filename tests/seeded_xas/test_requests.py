"""Requests and the write interlock (02 5.0, 5.2, 7.3, 7.8; 02 T2.9, T2.10, T2.12, T2.14, T2.33 /
05 T2.1, T2.11, T2.12, T2.13, T2.17)."""
import math

import pytest

import mfx.undulator_timing as ut
from core_helpers import LIST_1116, REQ_LIST, FakeAtt, FakeCA, FakeDCCM, FakeElog, sim, use_list
from mfx.seeded_xas import requests as rq
from mfx.seeded_xas.devices import Devices
from mfx.seeded_xas.profile import MFX_PROFILE
from mfx.seeded_xas.requests import (InterlockError, KRequest, KRequestTimeout, RequestError,
                                     SeedRequest, VernierRequest, WriteInterlock)

P = MFX_PROFILE


def yes(_prompt=''):
    return 'yes'


def live(shift_active=lambda: True, values=None):
    ca = FakeCA(values or {P.vernier_pv: 7115.5, P.k_pv: 7115.5, P.seed_pv: 7115.5,
                           P.k_done_pv: 1, P.dccm_state_rbv: 'OUT'})
    dccm = FakeDCCM()
    dev = Devices.from_profile(P, live=True, ca=ca, namespace={'dccm': dccm, 'k_positioner': object(), 'att': FakeAtt(1e-2),
                                          'at2l0': FakeAtt(1.0), 'elog': FakeElog()},
                               check_dccm_class=False, shift_active=shift_active)
    return dev, ca, dccm


# ---------------------------------------------------------------- interlock on live devices

def test_live_interlock_refuses_every_protected_write_with_zero_puts():
    dev, ca, dccm = live()
    for req, method in ((VernierRequest(dev), 'first_use_vernier'), (SeedRequest(dev), 'first_use_seed')):
        with pytest.raises(InterlockError) as e:
            req.write(7116.0)
        assert method in str(e.value)
    with pytest.raises(InterlockError) as e:
        KRequest(dev).request(7116.0)
    assert 'first_use_k' in str(e.value)
    with pytest.raises(InterlockError) as e:
        rq.insert_dccm(dev)
    assert 'first_use_dccm_insert' in str(e.value)
    assert ca.puts == [] and dccm.inserts == 0


def test_live_direct_put_of_requests_refused():
    dev, ca, _ = live()
    for pv in (P.vernier_pv, P.k_pv, P.seed_pv):
        with pytest.raises(InterlockError):
            dev.put(pv, 7116.0)
    for pv in P.ref_pvs_never_write + (P.dccm_cmd, P.dccm_state_cmd, 'MFX:HRA:MMS:02'):
        with pytest.raises(InterlockError):
            dev.put(pv, 1.0)
    assert ca.puts == []


def test_force_never_opens_a_lock():
    import inspect
    for obj in (VernierRequest.write, VernierRequest.set, KRequest.request, KRequest.place,
                WriteInterlock.check, rq.insert_dccm):
        assert 'force' not in inspect.signature(obj).parameters


def test_lock_open_but_no_shift_window_still_refuses():
    dev, ca, _ = live(shift_active=lambda: False)
    dev.interlock.open_from_first_use({'vernier': {'passed': True, 'shift_id': '20261204N'}})
    with pytest.raises(InterlockError) as e:
        VernierRequest(dev).write(7116.0)
    assert 'no shift window' in str(e.value)
    # shift_active missing altogether: refused too
    dev2, ca2, _ = live(shift_active=None)
    dev2.interlock.open_from_first_use({'vernier': {'passed': True}})
    with pytest.raises(InterlockError):
        VernierRequest(dev2).write(7116.0)
    assert ca.puts == [] and ca2.puts == []


def test_lock_opens_only_on_passed_first_use():
    dev, ca, _ = live()
    il = dev.interlock
    assert il.open_from_first_use({'vernier': {'passed': False}, 'seed': {'passed': None,
                                   'detail': 'absent'}}) == []
    with pytest.raises(InterlockError):
        il.open_lock('k', {'passed': False})
    il.open_from_first_use({'vernier': {'passed': True, 'shift_id': '20261204N'}})
    VernierRequest(dev).write(7116.0)
    assert ca.puts == [(P.vernier_pv, 7116.0)]
    assert 'open' in il.status()['vernier'] and 'closed' in il.status()['k']


def test_first_use_context_allows_only_its_path():
    dev, ca, _ = live()
    with dev.interlock.first_use('vernier'):
        VernierRequest(dev).write(7116.0)
        with pytest.raises(InterlockError):
            SeedRequest(dev).write(7116.0)
    with pytest.raises(InterlockError):
        VernierRequest(dev).write(7116.5)
    assert ca.puts == [(P.vernier_pv, 7116.0)]
    dev2, ca2, _ = live(shift_active=lambda: False)
    with pytest.raises(InterlockError):
        with dev2.interlock.first_use('vernier'):
            pass


def test_sim_bypasses_interlock():
    dev = sim()
    assert not dev.live
    VernierRequest(dev).write(7116.0)
    assert dev.interlock.status()['k'] == 'sim (bypassed)'


# ---------------------------------------------------------------- SET1 / SET3

def test_vernier_set_from_below_ordering():
    dev = sim()
    w = dev.world
    vr = VernierRequest(dev)
    vr.write(7120.0)
    n = len(w.set1.puts)
    vr.set(7118.0, from_below=True)           # downward: approach 1 eV below first
    vr.set(7119.5, from_below=True)           # upward: direct
    vals = [v for _, v in w.set1.puts[n:]]
    assert vals == [7117.0, 7118.0, 7119.5]
    assert vr.get() == pytest.approx(7119.5)


def test_vernier_ignored_write_raises():
    dev = sim('set1_ignored')
    with pytest.raises(RequestError) as e:
        VernierRequest(dev).write(7120.0)
    assert 'ignored' in str(e.value)


def test_request_write_below_half_eV_reaches_pv():
    """compat 3.3: every write reaches the PV, also < 0.5 eV from the previous one."""
    dev = sim()
    vr = VernierRequest(dev)
    vr.write(7120.0)
    vr.write(7120.2)
    assert vr.get() == pytest.approx(7120.2)
    assert [v for _, v in dev.world.set1.puts][-2:] == [7120.0, 7120.2]


# ---------------------------------------------------------------- SET2

def test_k_request_handshake_and_skip():
    use_list()
    dev = sim()
    w = dev.world
    k = KRequest(dev)
    r = k.request(7116.0)
    assert r['sent'] and 0 < r['ack_s'] < 1 and 10 < r['done_s'] < 30
    n = len(w.k.puts)
    r2 = k.request(7116.0)                     # within 0.05 eV: not resent
    assert not r2['sent'] and len(w.k.puts) == n


def test_k_request_above_cap_not_sent():
    use_list(LIST_1116)
    try:
        dev = sim()
        with pytest.raises(ValueError):
            KRequest(dev).request(7130.0)
        assert dev.world.k.puts == []
    finally:
        use_list()


def test_k_no_ack_raises_at_20s():
    use_list()
    dev = sim('k_no_ack')
    t0 = dev.clock.time()
    with pytest.raises(RuntimeError) as e:
        KRequest(dev).request(7116.0)
    assert 'AO805 stayed 1' in str(e.value)
    assert 20 <= dev.clock.time() - t0 < 25


def test_k_never_done_alerts_at_60_and_120s_with_hold_rows():
    use_list()
    dev = sim('k_never_done')
    holds = []
    k = KRequest(dev, on_hold=lambda msg, t: holds.append((t, msg)), max_wait_s=130.0)
    with pytest.raises(KRequestTimeout):
        k.request(7116.0)
    assert len(k.alerts) == 2 and len(holds) == 2
    t_write = dev.world.k.puts[0][0]
    assert holds[0][0] - t_write == pytest.approx(60.0, abs=0.3)
    assert holds[1][0] - t_write == pytest.approx(120.0, abs=0.3)
    assert 'K REQUEST 7116.0 eV NOT DONE after 60 s: caget SIOC:SYS0:ML07:AO805, call ACR' in k.alerts[0]
    assert any('NOT DONE' in p['msg'] for p in dev.world.elog.posts)


def test_k_place_from_below_then_no_repeat():
    use_list()
    dev = sim()
    k = KRequest(dev)
    recs = k.place(7114.5)
    assert [r['target'] for r in recs] == [7109.5, 7114.5]
    assert k.place(7114.5) == []                # already there from below
    assert [v for _, v in dev.world.k.puts] == [7109.5, 7114.5]


def test_k_manual_rule():
    use_list()
    dev = sim()
    k = KRequest(dev)
    with pytest.raises(RequestError):          # SET2 still 7115.5 vs wanted 7114.0
        k.manual(7114.0, yes)
    r = k.manual(7115.5, yes)
    assert r['k_manual'] and dev.world.k.puts == []
    with pytest.raises(RequestError):
        k.manual(7115.5, lambda p: 'no')


# ---------------------------------------------------------------- first use

def test_first_use_k_default_one_step_above_set2():
    dev = sim()
    rec = rq.first_use_k(dev, yes, acr_list=REQ_LIST)
    assert rec['passed'], rec
    assert [v for _, v in dev.world.k.puts] == [7116.0]
    r = rec['detail']['requests'][0]
    assert r['t_ack'] is not None and r['t_done'] is not None     # AO805 1 -> 0 -> 1
    assert rec['detail']['acr_list_eV'] == [7040.0, 7200.0, 0.5]


def test_first_use_k_target_equal_to_set2_refused_before_write():
    dev = sim()
    rec = rq.first_use_k(dev, yes, acr_list=REQ_LIST, target=7115.5)
    assert not rec['passed'] and 'equals SET2' in rec['detail']['reason']
    assert dev.world.k.puts == []
    rec = rq.first_use_k(dev, yes, acr_list=REQ_LIST, target=7115.7)
    assert not rec['passed'] and 'off the ACR list' in rec['detail']['reason']
    rec = rq.first_use_k(dev, yes, acr_list=LIST_1116, target=7130.0)
    assert not rec['passed'] and 'cap' in rec['detail']['reason']
    assert dev.world.k.puts == []
    use_list()


def test_first_use_k_below_set2_two_requests_and_failures():
    dev = sim()
    rec = rq.first_use_k(dev, yes, acr_list=REQ_LIST, target=7110.0)
    assert rec['passed'] and [v for _, v in dev.world.k.puts] == [7105.0, 7110.0]
    bad = sim('k_no_ack')
    rec = rq.first_use_k(bad, yes, acr_list=REQ_LIST)
    assert not rec['passed'] and 'AO805' in rec['detail']['reason']


def test_first_use_k_live_opens_lock_only_on_pass():
    dev, ca, _ = live()
    assert not dev.interlock.is_open('k')
    rec = rq.first_use_k(dev, lambda p: 'no', acr_list=REQ_LIST)
    assert not rec['passed'] and ca.puts == [] and not dev.interlock.is_open('k')


def test_first_use_vernier_pass_and_ignored():
    dev = sim()
    rec = rq.first_use_vernier(dev, yes)
    assert rec['passed']
    vals = [v for _, v in dev.world.set1.puts]
    assert vals == [7116.5, 7115.5]            # +1 eV and back, no approach write
    bad = sim('set1_ignored')
    rec = rq.first_use_vernier(bad, yes)
    assert not rec['passed'] and 'ignored' in rec['detail']['reason']


def test_first_use_seed_absent_and_present():
    dev = sim('no_set3')
    rec = rq.first_use_seed(dev, yes)
    assert rec == dict(passed=None, t_utc=rec['t_utc'], detail='absent')
    assert dev.world.writes == [] or all(w['target'] != P.seed_pv for w in dev.world.writes)
    dev2 = sim()
    rec2 = rq.first_use_seed(dev2, yes)
    assert rec2['passed'] and [v for _, v in dev2.world.set3.puts] == [7116.5, 7115.5]
    dev3 = sim()
    assert not rq.first_use_seed(dev3, lambda p: 'no')['passed']
    assert dev3.world.set3.puts == []


# ---------------------------------------------------------------- DCCM insertion (D76) / removal (D59)

def _att_writes(w):
    return [x for x in w.writes if x['target'] == P.att_mfx_rdes_pv and x.get('source') == 'code']


def test_insert_waits_for_in_and_sets_att_to_1_after_in():
    dev = sim(dccm='OUT', att=1e-2)
    w = dev.world
    out = rq.insert_dccm(dev, first_use=True)
    assert out['passed'] and out['sent_insert'] and out['state_in']
    assert out['time_to_in_s'] == pytest.approx(25.0, abs=0.5)
    assert out['att_mfx_before'] == pytest.approx(1e-2)
    assert out['att_mfx_after'] >= 0.99 and out['att_to_1_s'] is not None
    i_ins = next(i for i, x in enumerate(w.writes) if x['kind'] == 'insert')
    att = [i for i, x in enumerate(w.writes) if x['target'] == P.att_mfx_rdes_pv]
    assert att and min(att) > i_ins                     # no attenuator write before insert()
    assert w.writes[i_ins]['att_T'] == pytest.approx(1e-2)
    a = _att_writes(w)[0]
    assert a['value'] == 1.0 and a['dccm_state'] == 'IN'
    assert not math.isnan(out['att_at2l0'])


def test_insert_already_in_no_command_no_lock_att_to_1():
    dev, ca, dccm = live(values={P.dccm_state_rbv: 'IN', P.k_done_pv: 1})
    out = rq.insert_dccm(dev)
    assert out['state_in'] and not out['sent_insert'] and dccm.inserts == 0
    dev2 = sim(dccm='IN', att=1e-2)
    out2 = rq.insert_dccm(dev2)
    assert not out2['sent_insert'] and out2['att_mfx_after'] >= 0.99
    dev3 = sim(dccm='IN', att=1.0)
    rq.insert_dccm(dev3)
    assert _att_writes(dev3.world) == []                # already at 1: no write


def test_insert_short_and_att_stuck():
    dev = sim('insert_short', dccm='OUT', att=1e-2)
    out = rq.insert_dccm(dev, timeout=60)
    assert not out['passed'] and not out['state_in'] and 'DCCM/PMPS screen' in out['reason']
    assert _att_writes(dev.world) == []                 # attenuation stays in
    dev2 = sim('att_stuck', dccm='OUT', att=1e-2)
    out2 = rq.insert_dccm(dev2)
    assert out2['state_in'] and not out2['att_ok'] and not out2['passed']
    assert 'att(1)' in out2['reason']
    assert not any(x['kind'] == 'remove' for x in dev2.world.writes)


def test_insert_unreadable_state_refused():
    dev = sim('state_unreadable', dccm='OUT')
    out = rq.insert_dccm(dev)
    assert not out['passed'] and 'unreadable' in out['reason']
    assert not any(x['kind'] == 'insert' for x in dev.world.writes)


def test_remove_lowers_attenuator_first_never_raises():
    dev = sim(dccm='IN', att=1.0)
    w = dev.world
    out = rq.remove_dccm(dev, att_t=1e-2)
    assert out['passed'] and out['sent_remove']
    i_rm = next(i for i, x in enumerate(w.writes) if x['kind'] == 'remove')
    att = [i for i, x in enumerate(w.writes) if x['target'] == P.att_mfx_rdes_pv]
    assert att and max(att) < i_rm and w.writes[att[0]]['value'] == pytest.approx(1e-2)
    dev2 = sim(dccm='IN', att=1e-3)
    rq.remove_dccm(dev2, att_t=1e-2)
    assert _att_writes(dev2.world) == []                # already lower: never raised
    dev3 = sim(dccm='OUT')
    out3 = rq.remove_dccm(dev3)
    assert out3['passed'] and not out3['sent_remove']
    dev4 = sim('remove_short', dccm='IN')
    out4 = rq.remove_dccm(dev4, timeout=60)
    assert not out4['passed'] and 'remove from the DCCM/PMPS screen' in out4['reason']


def test_remove_refuses_when_attenuator_stays_high(monkeypatch):
    dev = sim(dccm='IN', att=1.0)
    monkeypatch.setattr(dev, 'set_att', lambda T, wait=True, timeout=None: 1.0)
    out = rq.remove_dccm(dev, att_t=1e-2)
    assert not out['passed'] and not out['sent_remove'] and 'DCCM left in' in out['reason']
