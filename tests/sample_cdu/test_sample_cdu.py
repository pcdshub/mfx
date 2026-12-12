"""
Offline tests for sample_cdu: no EPICS connection, no network.

Behaviour is tested on ophyd.sim fake devices with a fake clock. PV names
come from the real classes, built on a stand-in control layer that only
records the PVs it is asked for, and are checked against
expected_pvs_SentryPdu_16.txt (the records and aliases of SentryPdu_16.db
with PRE=MFX:SAMPLETBL:PWR:1) and, if present, against
live_pvlist_sampletbl.txt (SAMPLETBL lines of the IOC's IOC.pvlist).

Run in this directory with: python -m pytest -q test_sample_cdu.py
The test also runs from a directory without sample_cdu.py (e.g.
<repo>/tests/sample_cdu/ with the two PV lists), using mfx.sample_cdu.
"""

import logging
import math
import os
import sys
import threading
from types import SimpleNamespace

import ophyd.signal
import ophyd.sim
import pytest
from ophyd import Kind
from ophyd.ophydobj import OphydObject
from ophyd.signal import EpicsSignal, EpicsSignalRO
from ophyd.sim import FakeEpicsSignal, FakeEpicsSignalRO, make_fake_device
from ophyd.utils.epics_pvs import AlarmSeverity, AlarmStatus

HERE = os.path.dirname(os.path.abspath(__file__))
if os.path.exists(os.path.join(HERE, 'sample_cdu.py')):
    sys.path.insert(0, HERE)  # sample_cdu.py sits next to this file
    import sample_cdu  # noqa: E402
else:
    from mfx import sample_cdu  # noqa: E402 (installed as mfx/sample_cdu.py)

CDUError = sample_cdu.CDUError
OUTLET_IDS = sample_cdu.OUTLET_IDS
INVALID = AlarmSeverity.INVALID

PREFIX = 'MFX:SAMPLETBL:PWR:1'
EXPECTED_PVS = os.path.join(HERE, 'expected_pvs_SentryPdu_16.txt')
LIVE_PVS = os.path.join(HERE, 'live_pvlist_sampletbl.txt')
CONTROL_A7 = f'{PREFIX}:1:Outlet:7:SetControlAction'
LOG_HINT_A7 = (f'IOC log: grep {PREFIX}:1:Outlet:7: {sample_cdu.IOC_LOG} '
               f'| tail')
COMMUNITY = "SNMP set (write) community is 'public'"

# Outlet names read from the CDU on 2026-12-12. They are edited on the CDU
# web page; the module must work whatever they are.
NAMES = {
    'A1': 'Master_1', 'A2': 'Master_2', 'A3': 'A3', 'A4': 'A4',
    'A5': 'Master_5', 'A6': 'A6', 'A7': 'HERA_Newport', 'A8': 'DoT_CLOWNS',
    'B1': 'Truest_Clowns', 'B2': 'Link_2', 'B3': 'Link_3', 'B4': 'Link_4',
    'B5': 'Super_Clowns', 'B6': 'Link_6', 'B7': 'Link_7', 'B8': '',
}

PUTS = []  # (PV name, value) of every put tried on a fake signal


class _PVFake:
    """Keeps the PV name (ophyd's fakes drop it), logs every put, and
    fakes connection, alarm state and read failures."""

    online = True  # set False to act like a PV that does not connect
    severity = AlarmSeverity.NO_ALARM  # INVALID: IOC cannot read the CDU
    alarm = AlarmStatus.NO_ALARM
    fail = None  # an exception for get() to raise (IOC gone)

    def __init__(self, read_pv, *args, **kwargs):
        super().__init__(read_pv, *args, **kwargs)
        self.pvname = read_pv

    @property
    def connected(self):
        return self.online and super().connected

    @property
    def alarm_severity(self):
        return self.severity

    @property
    def alarm_status(self):
        return self.alarm

    def get(self, *args, **kwargs):
        if self.fail is not None:
            raise self.fail
        return super().get(*args, **kwargs)

    def put(self, value, *args, **kwargs):
        PUTS.append((self.pvname, value))
        return super().put(value, *args, **kwargs)


class PVFakeSignal(_PVFake, FakeEpicsSignal):
    """FakeEpicsSignal with its PV name and a put log."""


class PVFakeSignalRO(_PVFake, FakeEpicsSignalRO):
    """FakeEpicsSignalRO with its PV name; puts are logged, then refused."""


class StubPV:
    """Control-layer PV stand-in: never connects, allows no other use."""

    def __init__(self, pvname):
        self.pvname = pvname
        self._reference_count = 0

    def __getattr__(self, attr):
        # Connecting, reading, writing or monitoring would be network I/O
        raise AssertionError(f'{self.pvname}: unexpected PV.{attr}')


class Clock:
    """Fake time for sample_cdu; each sleep() plays one queued IOC step."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = 0
        self.steps = []  # (outlet, status, control state), or a function

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.sleeps += 1
        if self.steps:
            step = self.steps.pop(0)
            if callable(step):
                step()
            else:
                set_state(*step)


def set_state(outlet, status, ctrl_state):
    """Set GetStatus and GetControlState, as the IOC would."""
    outlet.outlet_status.sim_put(status)
    outlet.ctrl_state.sim_put(ctrl_state)


def respond(outlet, clock, *steps):
    """
    Fake CDU: after a put to the outlet, play steps, one per poll: a
    (status, control state) pair, or a function to call.
    """
    def putter(value, *args, **kwargs):
        clock.steps.extend(step if callable(step) else (outlet, *step)
                           for step in steps)
    outlet.control.sim_set_putter(putter)


def answer(monkeypatch, reply, then=None):
    """
    Make input() call then() (if given), then return reply (or raise it);
    return the prompts shown.
    """
    shown = []

    def fake_input(prompt=''):
        shown.append(prompt)
        if then is not None:
            then()
        if isinstance(reply, BaseException):
            raise reply
        return reply
    monkeypatch.setattr('builtins.input', fake_input)
    return shown


def no_prompt(prompt=''):
    raise AssertionError(f'unexpected prompt {prompt!r}')


def ids(outlets):
    return [outlet.outlet_id for outlet in outlets]


def actions(outlet):
    return [outlet.on, outlet.off, outlet.reboot]


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(sample_cdu, 'monotonic', clock.monotonic)
    monkeypatch.setattr(sample_cdu, 'sleep', clock.sleep)
    return clock


@pytest.fixture(autouse=True)
def no_earlier_writes(monkeypatch):
    """Each test starts with no recent write to any outlet."""
    monkeypatch.setattr(sample_cdu, '_last_write', {})


@pytest.fixture
def logged(caplog):
    """Function returning what sample_cdu has logged (INFO and up)."""
    name = sample_cdu.logger.name
    caplog.set_level(logging.INFO, logger=name)
    return lambda: [rec.getMessage() for rec in caplog.records
                    if rec.name == name]


@pytest.fixture
def cdu(monkeypatch, clock):
    """Fake CDU in the state read on 2026-12-12: all 16 outlets On."""
    monkeypatch.setattr(ophyd.sim, 'fake_device_cache',
                        {EpicsSignal: PVFakeSignal,
                         EpicsSignalRO: PVFakeSignalRO})
    monkeypatch.setattr('builtins.input', no_prompt)
    cdu = make_fake_device(sample_cdu.SentryCDU16)(PREFIX, name='sample_cdu')
    for outlet in cdu.outlets:
        outlet.id.sim_put(outlet.outlet_id)
        outlet.outlet_name.sim_put(NAMES[outlet.outlet_id])
        outlet.wakeup.sim_put('On')
        set_state(outlet, 'On', 'Idle On')
    PUTS.clear()
    return cdu


@pytest.fixture
def real_cdu(monkeypatch, clock):
    """
    The real SentryCDU16 on a control layer that only records PV names.

    Returns the device and the list of PV names it created.
    """
    created = []

    def get_pv(pvname, **kwargs):
        created.append(pvname)
        return StubPV(pvname)

    layer = SimpleNamespace(
        name='stub', get_pv=get_pv, thread_class=threading.Thread,
        release_pvs=lambda *pvs, **kwargs: None,
        get_dispatcher=lambda: SimpleNamespace(
            get_thread_context=lambda name: None))
    monkeypatch.setattr(ophyd.signal, 'get_cl', lambda: layer)
    monkeypatch.setattr('builtins.input', no_prompt)
    return sample_cdu.SentryCDU16(PREFIX, name='sample_cdu'), created


# PV names (real classes)

def test_every_pv_is_in_the_db(real_cdu):
    cdu, created = real_cdu
    with open(EXPECTED_PVS) as pv_file:
        expected = set(pv_file.read().split())
    assert len(expected) == 702  # 683 records + 19 aliases
    assert len(created) == len(set(created)) == 16 * 6
    assert set(created) <= expected
    assert set(created) == {walk.item.pvname for walk in cdu.walk_signals()}


def test_every_pv_is_in_the_live_ioc_list(real_cdu):
    """live_pvlist_sampletbl.txt: SAMPLETBL lines of the IOC's IOC.pvlist."""
    if not os.path.exists(LIVE_PVS):
        pytest.skip('no live_pvlist_sampletbl.txt')
    cdu, created = real_cdu
    with open(LIVE_PVS) as pv_file:
        live = {line.split(',')[0] for line in pv_file if line.strip()}
    assert set(created) <= live


def test_only_these_records_are_used(real_cdu):
    cdu, created = real_cdu
    assert {pv.rsplit(':', 1)[1] for pv in created} == {
        'GetID', 'GetName', 'GetStatus', 'GetControlState', 'WakeupState',
        'SetControlAction'}
    assert not [pv for pv in created if ':All:' in pv or ':ALL:' in pv]
    # SetControlAction is the only writable signal, and is not read
    writable = [walk.item for walk in cdu.walk_signals()
                if isinstance(walk.item, EpicsSignal)]
    assert sorted(sig.setpoint_pvname for sig in writable) == sorted(
        f'{outlet.prefix}:SetControlAction' for outlet in cdu.outlets)
    assert {sig.kind for sig in writable} == {Kind.omitted}


@pytest.mark.parametrize('outlet_id', OUTLET_IDS)
def test_outlet_id_to_pvs(real_cdu, outlet_id):
    cdu, _ = real_cdu
    tower = {'A': '1', 'B': '2'}[outlet_id[0]]
    base = f'{PREFIX}:{tower}:Outlet:{outlet_id[1]}'
    outlet = cdu.outlet(outlet_id)
    assert outlet is getattr(cdu, outlet_id.lower())
    assert outlet.outlet_id == outlet_id
    assert outlet.prefix == base
    assert outlet.id.pvname == f'{base}:GetID'
    assert outlet.outlet_name.pvname == f'{base}:GetName'
    assert outlet.outlet_status.pvname == f'{base}:GetStatus'
    assert outlet.ctrl_state.pvname == f'{base}:GetControlState'
    assert outlet.wakeup.pvname == f'{base}:WakeupState'
    assert outlet.control.setpoint_pvname == f'{base}:SetControlAction'


def test_import_and_construction_do_no_io(real_cdu, clock):
    cdu, created = real_cdu
    # StubPV fails on any use but creation, so no PV was touched here
    assert created
    assert not any(walk.item.connected for walk in cdu.walk_signals())
    assert clock.sleeps == 0
    assert not [name for name, value in vars(sample_cdu).items()
                if isinstance(value, OphydObject)]
    assert repr(cdu.a7) == f'<SentryOutlet A7 {PREFIX}:1:Outlet:7>'
    assert repr(cdu) == (f'<SentryCDU16 sample_cdu {PREFIX}, '
                         f'outlets a1-a8 b1-b8>')


def test_ioc_not_up_gives_clear_error(real_cdu, clock):
    cdu, _ = real_cdu
    calls = [lambda: cdu.a7.off(confirm=False), cdu.a7.reboot, cdu.status,
             cdu.a7.status, lambda: cdu.find('clown')]
    for call in calls:
        start = clock.now
        with pytest.raises(CDUError) as err:
            call()
        assert clock.now - start == pytest.approx(sample_cdu.CONNECT_TIMEOUT,
                                                  abs=0.06)
        msg = str(err.value)
        assert 'not connected after 5 s' in msg
        assert 'Is ioc-mfx-pdu running?' in msg and '~20 min' in msg
        assert sample_cdu.IOC_LOG in msg


# Switching (fake device)

@pytest.mark.parametrize('action, value, start, steps, final', [
    ('on', 1, ('Off', 'Idle Off'),
     [('On (Wait)', 'PendOn'), ('On', 'Idle On')], 'On'),
    ('off', 2, ('On', 'Idle On'),
     [('Off (Wait)', 'PendOff'), ('Off', 'Idle Off')], 'Off'),
    ('reboot', 3, ('On', 'Idle On'),
     [('On', 'Reboot'), ('Off', 'Reboot'), ('Off', 'Reboot'),
      ('On (Wait)', 'Reboot'), ('On', 'Idle On')], 'On'),
])
def test_action_writes_its_value_and_waits(cdu, clock, logged, action, value,
                                           start, steps, final):
    set_state(cdu.a7, *start)
    respond(cdu.a7, clock, *steps)
    assert getattr(cdu.a7, action)(confirm=False) == final
    assert PUTS == [(CONTROL_A7, value)]
    # Returned at the first poll that showed the result
    assert clock.sleeps == len(steps)
    # The write and its result are logged at INFO: console and session log
    assert logged() == [
        f'A7 (HERA_Newport): writing {value} ({action}) to {CONTROL_A7}',
        f'A7 (HERA_Newport): {final}']


@pytest.mark.parametrize('outlet_id', OUTLET_IDS)
def test_off_writes_to_its_own_outlet_only(cdu, clock, outlet_id):
    outlet = cdu[outlet_id]
    respond(outlet, clock, ('Off', 'Idle Off'))
    assert outlet.off(confirm=False) == 'Off'
    assert PUTS == [(f'{outlet.prefix}:SetControlAction', 2)]
    assert [other.outlet_status.get() for other in cdu.outlets
            if other is not outlet] == ['On'] * 15


def test_wait_false_returns_once_the_cdu_took_the_command(cdu, clock, logged):
    # The IOC still shows the old state for one poll after the write
    respond(cdu.a7, clock, ('On', 'Idle On'), ('Off (Wait)', 'PendOff'),
            ('Off', 'Idle Off'))
    assert cdu.a7.off(confirm=False, wait=False) is None
    assert PUTS == [(CONTROL_A7, 2)]
    assert clock.sleeps == 2  # not waiting for 'Off'
    assert logged() == [
        f'A7 (HERA_Newport): writing 2 (off) to {CONTROL_A7}',
        "A7 (HERA_Newport): taken by the CDU (status 'Off (Wait)', control "
        "state 'PendOff'), not waiting for Off"]


@pytest.mark.parametrize('action, start', [
    ('on', ('Off', 'Idle Off')),
    ('off', ('On', 'Idle On')),
    ('reboot', ('On', 'Idle On')),
])
def test_wait_false_still_reports_an_ignored_write(cdu, clock, action, start):
    set_state(cdu.a7, *start)
    with pytest.raises(CDUError) as err:
        getattr(cdu.a7, action)(confirm=False, wait=False)
    assert 'Nothing changed, so the CDU ignored the write' in str(err.value)
    assert COMMUNITY in str(err.value)
    assert len(PUTS) == 1


def test_no_second_command_while_a_reboot_is_running(cdu, clock):
    """reboot(wait=False) then off(wait=False) must not write both."""
    respond(cdu.a7, clock, ('On', 'Idle On'), ('On', 'Reboot'))
    cdu.a7.reboot(confirm=False, wait=False)
    with pytest.raises(CDUError, match='still switching it'):
        cdu.a7.off(confirm=False, wait=False)
    assert PUTS == [(CONTROL_A7, 3)]


def test_no_false_already_after_wait_false(cdu, clock, logged):
    """on() right after off(wait=False) must not report 'already On'."""
    respond(cdu.a7, clock, ('On', 'Idle On'), ('Off (Wait)', 'PendOff'))
    cdu.a7.off(confirm=False, wait=False)
    with pytest.raises(CDUError, match='still switching it'):
        cdu.a7.on(confirm=False)
    assert PUTS == [(CONTROL_A7, 2)]
    assert not [msg for msg in logged() if 'already' in msg]


def test_on_wait_false(cdu, clock, logged):
    set_state(cdu.b8, 'Off', 'Idle Off')
    respond(cdu.b8, clock, ('On (Wait)', 'PendOn'))
    assert cdu.b8.on(confirm=False, wait=False) is None
    assert PUTS == [(f'{PREFIX}:2:Outlet:8:SetControlAction', 1)]
    assert logged()[-1] == ("B8 (no name): taken by the CDU (status "
                            "'On (Wait)', control state 'PendOn'), not "
                            "waiting for On")


def test_wait_false_that_finished_logs_the_result(cdu, clock, logged):
    respond(cdu.a7, clock, ('Off', 'Idle Off'))
    assert cdu.a7.off(confirm=False, wait=False) is None
    assert logged()[-1] == 'A7 (HERA_Newport): Off'


def test_wait_false_gives_up_after_take_timeout(cdu, clock):
    """An ignored write is reported after 10 s, not the 60 s reboot one."""
    with pytest.raises(CDUError) as err:
        cdu.a7.reboot(confirm=False, wait=False)
    msg = str(err.value)
    assert msg.startswith('A7 (HERA_Newport): no sign of the command 10 s '
                          f'after writing 3 (reboot) to {CONTROL_A7}')
    assert 'Nothing changed' in msg and COMMUNITY in msg
    assert 'do not reboot again' not in msg  # the CDU ignored it
    assert clock.now <= sample_cdu.TAKE_TIMEOUT + sample_cdu.POLL


def test_wait_false_error_status_is_explained(cdu, clock):
    respond(cdu.a7, clock, ('Off (Fuse)', 'Idle Off'))
    with pytest.raises(CDUError) as err:
        cdu.a7.off(confirm=False, wait=False)
    msg = str(err.value)
    assert (f"wrote 2 (off) to {CONTROL_A7}; the CDU now reports status "
            "'Off (Fuse)' (the CDU reports a fuse error on its branch "
            "circuit), control state 'Idle Off'.") in msg
    assert LOG_HINT_A7 in msg


# Writes made moments ago (IOC_LAG)

def test_next_switch_waits_for_the_last_write_to_show(cdu, clock, logged):
    """After Ctrl-C right after the write, on() must not see the old state."""
    def ctrl_c():
        raise KeyboardInterrupt
    respond(cdu.a7, clock, ctrl_c, ('Off (Wait)', 'PendOff'),
            ('Off', 'Idle Off'))
    with pytest.raises(KeyboardInterrupt):
        cdu.a7.off(confirm=False)
    # On the old reading ('On', 'Idle On') this would be 'already On'
    with pytest.raises(CDUError, match='still switching it'):
        cdu.a7.on(confirm=False)
    assert PUTS == [(CONTROL_A7, 2)]
    assert clock.now >= sample_cdu.IOC_LAG
    assert not [msg for msg in logged() if 'already' in msg]


def test_switch_after_a_finished_one_goes_ahead(cdu, clock):
    respond(cdu.a7, clock, ('Off', 'Idle Off'))
    assert cdu.a7.off(confirm=False) == 'Off'
    respond(cdu.a7, clock, ('On', 'Idle On'))
    assert cdu.a7.on(confirm=False) == 'On'
    assert PUTS == [(CONTROL_A7, 2), (CONTROL_A7, 1)]


def test_other_outlets_do_not_wait(cdu, clock):
    respond(cdu.a7, clock, ('Off', 'Idle Off'))
    cdu.a7.off(confirm=False)
    start = clock.now
    respond(cdu.b3, clock, ('Off', 'Idle Off'))
    assert cdu.b3.off(confirm=False) == 'Off'
    assert clock.now - start == pytest.approx(sample_cdu.POLL)


def test_already_in_state_does_nothing(cdu, clock, logged):
    set_state(cdu.a7, 'Off', 'Idle Off')
    set_state(cdu.b4, 'Off', 'Off')
    assert cdu.a7.off() == 'Off'  # no prompt: input() would fail the test
    assert cdu.b4.off() == 'Off'
    assert cdu.b3.on() == 'On'
    assert PUTS == []
    assert logged() == ['A7 (HERA_Newport) is already Off.',
                        'B4 (Link_4) is already Off.',
                        'B3 (Link_3) is already On.']


@pytest.mark.parametrize('action, value, status, ctrl', [
    ('on', 1, 'On', 'Wake On'), ('off', 2, 'Off', 'Wake Off')])
def test_wake_state_is_written_not_skipped(cdu, clock, action, value, status,
                                           ctrl):
    """Only Idle On/Off and On/Off count as 'already'; a write is harmless."""
    set_state(cdu.a7, status, ctrl)
    assert getattr(cdu.a7, action)(confirm=False) == status
    assert PUTS == [(CONTROL_A7, value)]


# Confirmation prompt

@pytest.mark.parametrize('reply', ['y', 'Y', 'yes', 'YES', 'Yes', ' y ',
                                   'yes\n'])
def test_yes_switches(cdu, clock, monkeypatch, reply):
    shown = answer(monkeypatch, reply)
    respond(cdu.a7, clock, ('Off', 'Idle Off'))
    assert cdu.a7.off() == 'Off'
    assert shown == ['Turn OFF A7 (HERA_Newport)? [y/N] ']
    assert PUTS == [(CONTROL_A7, 2)]


@pytest.mark.parametrize('reply', ['', 'n', 'N', 'no', 'ye', 'yy', 'yes!',
                                   'yes please', 'y es', 'ok', '1', 'true',
                                   'oui', EOFError()])
def test_anything_else_cancels(cdu, clock, monkeypatch, logged, reply):
    shown = answer(monkeypatch, reply)
    for action in (cdu.a7.off, cdu.a7.reboot):
        assert action() is None
    assert len(shown) == 2
    assert PUTS == []
    assert cdu.a7.outlet_status.get() == 'On'
    assert logged() == ['Cancelled: A7 not changed.'] * 2


def test_prompt_shows_action_id_and_live_name(cdu, clock, monkeypatch):
    shown = answer(monkeypatch, 'n')
    set_state(cdu.b8, 'Off', 'Idle Off')
    cdu.b8.on()
    cdu.a7.off()
    cdu.a7.outlet_name.sim_put('Renamed_On_Web')  # renamed on the CDU
    cdu.a7.reboot()
    assert shown == ['Turn ON B8 (no name)? [y/N] ',
                     'Turn OFF A7 (HERA_Newport)? [y/N] ',
                     'Power-cycle (reboot) A7 (Renamed_On_Web)? [y/N] ']
    assert PUTS == []


@pytest.mark.parametrize('action, during, error', [
    # Switched off on the web page while the reboot prompt was open
    ('reboot', ('Off', 'Idle Off'), 'changed while the prompt was open'),
    ('off', ('Off', 'Idle Off'), 'changed while the prompt was open'),
    ('off', ('On', 'LockedOn'), 'unlock'),
    ('off', ('Off', 'Reboot'), 'still switching it'),
    ('reboot', ('On', 'PendOff'), 'still switching it'),
])
def test_change_while_the_prompt_is_open_is_not_written(
        cdu, clock, monkeypatch, action, during, error):
    shown = answer(monkeypatch, 'y', then=lambda: set_state(cdu.a7, *during))
    with pytest.raises(CDUError, match=error):
        getattr(cdu.a7, action)()
    assert len(shown) == 1
    assert PUTS == []


def test_rename_while_the_prompt_is_open_is_not_written(cdu, clock,
                                                        monkeypatch):
    """Renamed on the CDU web page while the prompt was open."""
    shown = answer(monkeypatch, 'y',
                   then=lambda: cdu.a7.outlet_name.sim_put('Pump'))
    with pytest.raises(CDUError) as err:
        cdu.a7.off()
    assert shown == ['Turn OFF A7 (HERA_Newport)? [y/N] ']
    msg = str(err.value)
    assert msg.startswith('A7 (HERA_Newport) changed while the prompt was '
                          'open (now A7 (Pump), ')
    assert 'not switching' in msg
    assert PUTS == []


def test_stale_name_is_marked_in_the_prompt(cdu, clock, monkeypatch):
    shown = answer(monkeypatch, 'n')
    cdu.a7.outlet_name.severity = INVALID
    cdu.a7.off()
    assert shown == ['Turn OFF A7 (HERA_Newport, name may be out of date)? '
                     '[y/N] ']
    assert PUTS == []


def test_invalid_reading_after_the_prompt_is_not_written(cdu, clock,
                                                         monkeypatch):
    def lose_cdu():
        cdu.a7.outlet_status.severity = INVALID
    answer(monkeypatch, 'y', then=lose_cdu)
    with pytest.raises(CDUError, match='INVALID alarm'):
        cdu.a7.off()
    assert PUTS == []


# Arguments are checked before anything else

@pytest.mark.parametrize('call', [
    lambda outlet: outlet.off(0),
    lambda outlet: outlet.off(False),
    lambda outlet: outlet.on(True),
    lambda outlet: outlet.reboot(120),  # meant as a timeout
])
def test_switch_arguments_are_keyword_only(cdu, clock, call):
    with pytest.raises(TypeError, match='positional argument'):
        call(cdu.a7)
    assert PUTS == []
    assert clock.sleeps == 0


@pytest.mark.parametrize('kwargs', [
    dict(confirm=None), dict(confirm=0), dict(confirm=1),
    dict(confirm='no'), dict(wait=None), dict(wait=0)])
def test_confirm_and_wait_must_be_true_or_false(cdu, clock, kwargs):
    for action in actions(cdu.a7):
        with pytest.raises(TypeError, match='True or False'):
            action(**kwargs)
    assert PUTS == []
    assert clock.sleeps == 0


@pytest.mark.parametrize('timeout', [None, '30', 0, -5, math.nan, [15],
                                     1, 1.99])  # < IOC_LAG: too short
def test_bad_timeout_is_refused_before_anything(cdu, clock, timeout):
    for action in actions(cdu.a7):
        with pytest.raises(ValueError, match='timeout must be a number'):
            action(confirm=False, timeout=timeout)
    assert PUTS == []
    assert clock.sleeps == 0


# Waiting for the result

@pytest.mark.parametrize('action, start', [
    ('on', ('Off', 'Idle Off')),
    ('off', ('On', 'Idle On')),
    ('reboot', ('On', 'Idle On')),
])
def test_no_change_points_at_snmp_community(cdu, clock, action, start):
    """The write is accepted but the CDU ignores it (wrong community)."""
    set_state(cdu.a7, *start)
    with pytest.raises(CDUError) as err:
        getattr(cdu.a7, action)(confirm=False)
    msg = str(err.value)
    assert 'Nothing changed, so the CDU ignored the write: ' in msg
    assert COMMUNITY in msg
    assert LOG_HINT_A7 in msg
    assert CONTROL_A7 in msg
    timeout = (sample_cdu.REBOOT_TIMEOUT if action == 'reboot'
               else sample_cdu.SWITCH_TIMEOUT)
    assert timeout <= clock.now <= timeout + sample_cdu.POLL
    assert len(PUTS) == 1


def test_failed_snmp_set_is_named(cdu, clock):
    """The IOC's SNMP set fails: SetAction gets an INVALID WRITE alarm."""
    def set_fails(value, *args, **kwargs):
        cdu.a7.control.severity = INVALID
        cdu.a7.control.alarm = AlarmStatus.WRITE
    cdu.a7.control.sim_set_putter(set_fails)
    with pytest.raises(CDUError) as err:
        cdu.a7.off(confirm=False)
    msg = str(err.value)
    assert ("(SetControlAction has an INVALID WRITE alarm: the IOC's SNMP "
            "set to the CDU failed)") in msg
    assert COMMUNITY in msg


def test_set_record_never_processed_is_not_a_failure(cdu, clock):
    """After an IOC start SetAction reads INVALID/UDF until written."""
    cdu.a7.control.severity = INVALID
    cdu.a7.control.alarm = AlarmStatus.UDF
    respond(cdu.a7, clock, ('Off', 'Idle Off'))
    assert cdu.a7.off(confirm=False) == 'Off'  # does not block switching
    respond(cdu.a7, clock)  # CDU ignores the next write
    with pytest.raises(CDUError) as err:
        cdu.a7.on(confirm=False)
    assert 'SNMP set to the CDU failed' not in str(err.value)
    assert COMMUNITY in str(err.value)


def test_stuck_in_wait_state_is_not_blamed_on_snmp(cdu, clock):
    respond(cdu.a7, clock, ('Off (Wait)', 'PendOff'))
    with pytest.raises(CDUError) as err:
        cdu.a7.off(confirm=False, timeout=5)
    msg = str(err.value)
    assert 'not Off 5 s after writing 2 (off)' in msg
    assert "status 'Off (Wait)', control state 'PendOff'" in msg
    assert 'public' not in msg
    assert LOG_HINT_A7 in msg
    assert clock.now == 5


def test_error_status_after_the_write_is_explained(cdu, clock):
    respond(cdu.a7, clock, ('Off (Fuse)', 'Idle Off'))
    with pytest.raises(CDUError) as err:
        cdu.a7.off(confirm=False)
    msg = str(err.value)
    assert ("status 'Off (Fuse)', control state 'Idle Off' (the CDU reports "
            "a fuse error on its branch circuit).") in msg
    assert 'public' not in msg


def test_done_needs_a_settled_control_state(cdu, clock):
    respond(cdu.a7, clock, ('Off', 'PendOff'), ('Off', 'Idle Off'))
    assert cdu.a7.off(confirm=False) == 'Off'
    assert clock.sleeps == 2


@pytest.mark.parametrize('action', ['off', 'reboot'])
def test_reading_status_is_no_sign_of_a_switch(cdu, clock, action):
    """A 'Reading' poll must not hide the hint, nor end a reboot."""
    respond(cdu.a7, clock, ('Reading', 'Idle On'), ('On', 'Idle On'))
    with pytest.raises(CDUError) as err:
        getattr(cdu.a7, action)(confirm=False)
    assert 'Nothing changed' in str(err.value)
    assert COMMUNITY in str(err.value)


def test_invalid_readings_while_waiting_are_not_trusted(cdu, clock):
    """The IOC loses the CDU after the write; its values may be stale."""
    def lose_cdu():
        cdu.a7.outlet_status.severity = INVALID
        set_state(cdu.a7, 'Off', 'Idle Off')  # would look done if trusted
    respond(cdu.a7, clock, lose_cdu)
    with pytest.raises(CDUError) as err:
        cdu.a7.off(confirm=False)
    msg = str(err.value)
    assert 'INVALID alarm' in msg and 'outlet state is unknown' in msg
    assert 'public' not in msg
    assert LOG_HINT_A7 in msg


def test_waiting_goes_on_after_an_invalid_reading(cdu, clock):
    def blip():
        cdu.a7.outlet_status.severity = INVALID

    def back():
        cdu.a7.outlet_status.severity = AlarmSeverity.NO_ALARM
        set_state(cdu.a7, 'Off', 'Idle Off')
    respond(cdu.a7, clock, blip, back)
    assert cdu.a7.off(confirm=False) == 'Off'
    assert clock.sleeps == 2


def test_ioc_lost_while_waiting_says_the_write_was_sent(cdu, clock):
    def ioc_dies():
        cdu.a7.outlet_status.fail = TimeoutError('IOC gone')
    respond(cdu.a7, clock, ioc_dies)
    with pytest.raises(CDUError) as err:
        cdu.a7.off(confirm=False)
    msg = str(err.value)
    assert f'wrote 2 (off) to {CONTROL_A7}, then lost the IOC' in msg
    assert 'IOC gone' in msg and 'outlet state is unknown' in msg
    assert isinstance(err.value.__cause__, TimeoutError)
    assert PUTS == [(CONTROL_A7, 2)]


def test_reboot_is_not_done_while_in_reboot_state(cdu, clock):
    respond(cdu.a7, clock, ('On', 'Reboot'), ('On', 'Reboot'),
            ('Off', 'Reboot'), ('On', 'Idle On'))
    assert cdu.a7.reboot(confirm=False) == 'On'
    assert clock.sleeps == 4


def test_reboot_seen_in_control_state_only(cdu, clock):
    """The off phase fell between two polls."""
    respond(cdu.a7, clock, ('On', 'Reboot'), ('On', 'Idle On'))
    assert cdu.a7.reboot(confirm=False) == 'On'
    assert clock.sleeps == 2


def test_reboot_longer_than_timeout(cdu, clock):
    respond(cdu.a7, clock, ('Off', 'Reboot'))  # still off at the timeout
    with pytest.raises(CDUError) as err:
        cdu.a7.reboot(confirm=False, timeout=10)
    msg = str(err.value)
    assert 'reboot delay' in msg
    # Retrying would power-cycle the outlet a second time
    assert 'may still be running' in msg and 'do not reboot again' in msg
    assert 'status()' in msg
    assert 'reboot(timeout' not in msg
    assert 'public' not in msg


def test_reboot_warning_survives_invalid_readings(cdu, clock):
    def lose_cdu():
        cdu.a7.outlet_status.severity = INVALID
    respond(cdu.a7, clock, ('Off', 'Reboot'), lose_cdu)
    with pytest.raises(CDUError) as err:
        cdu.a7.reboot(confirm=False, timeout=10)
    msg = str(err.value)
    assert 'INVALID alarm' in msg
    assert 'may still be running' in msg and 'do not reboot again' in msg
    assert 'public' not in msg


def test_reboot_unseen_during_an_outage_is_not_blamed_on_snmp(cdu, clock):
    """The IOC loses the CDU right after the write; the reboot runs unseen."""
    def lose_cdu():
        cdu.a7.outlet_status.severity = INVALID

    def back():
        cdu.a7.outlet_status.severity = AlarmSeverity.NO_ALARM
    respond(cdu.a7, clock, lose_cdu, back)
    with pytest.raises(CDUError) as err:
        cdu.a7.reboot(confirm=False, timeout=10)
    msg = str(err.value)
    assert 'the CDU may have acted unseen' in msg
    assert 'Nothing changed' not in msg and 'public' not in msg
    assert 'do not reboot again' in msg


def test_reboot_that_ended_off_is_not_called_running(cdu, clock):
    respond(cdu.a7, clock, ('Off', 'Reboot'), ('Off', 'Idle Off'))
    with pytest.raises(CDUError) as err:
        cdu.a7.reboot(confirm=False, timeout=10)
    msg = str(err.value)
    assert ("The reboot was sent and has ended (control state 'Idle Off')"
            in msg)
    assert 'may still be running' not in msg


def test_reboot_warning_when_the_ioc_is_lost(cdu, clock):
    def ioc_dies():
        cdu.a7.outlet_status.fail = TimeoutError('IOC gone')
    respond(cdu.a7, clock, ('Off', 'Reboot'), ioc_dies)
    with pytest.raises(CDUError) as err:
        cdu.a7.reboot(confirm=False)
    msg = str(err.value)
    assert 'then lost the IOC' in msg and 'do not reboot again' in msg


# Refusals before any write

def test_reboot_of_an_off_outlet_is_refused(cdu, clock):
    set_state(cdu.a7, 'Off', 'Idle Off')
    with pytest.raises(CDUError, match=r'only an outlet that is On'):
        cdu.a7.reboot()
    assert PUTS == []


@pytest.mark.parametrize('cdu_id', ['B7', 'A1', '', 'A77'])
def test_wrong_outlet_id_is_refused(cdu, clock, cdu_id):
    cdu.a7.id.sim_put(cdu_id)
    with pytest.raises(CDUError, match='not switching'):
        cdu.a7.off()
    assert PUTS == []


def test_outlet_id_check_ignores_case_and_spaces(cdu, clock):
    cdu.a7.id.sim_put(' a7 ')
    respond(cdu.a7, clock, ('Off', 'Idle Off'))
    assert cdu.a7.off(confirm=False) == 'Off'


@pytest.mark.parametrize('status, ctrl', [('On', 'LockedOn'),
                                          ('Off', 'LockedOff')])
def test_locked_outlet_is_refused(cdu, clock, status, ctrl):
    set_state(cdu.a7, status, ctrl)
    for action in actions(cdu.a7):
        with pytest.raises(CDUError, match='unlock'):
            action()
    assert PUTS == []


@pytest.mark.parametrize('status, ctrl', [
    ('Off', 'Reboot'), ('On', 'Reboot'), ('On (Wait)', 'Reboot'),
    ('Off', 'PendOn'), ('On', 'PendOff'), ('Off (Wait)', 'PendOff'),
    ('On', 'Shutdown')])
def test_outlet_being_switched_is_refused(cdu, clock, logged, status, ctrl):
    """E.g. off() in a reboot's off phase: the CDU would turn it back on."""
    set_state(cdu.a7, status, ctrl)
    for action in actions(cdu.a7):
        with pytest.raises(CDUError, match='still switching it'):
            action()
    assert PUTS == []
    assert logged() == []  # in particular no 'is already Off'


@pytest.mark.parametrize('ctrl', ['Illegal Value', '', '13'])
def test_unknown_control_state_is_refused(cdu, clock, ctrl):
    """Sentry3-MIB states 12-17 have no string in the db."""
    set_state(cdu.a7, 'On', ctrl)
    for action in actions(cdu.a7):
        with pytest.raises(CDUError, match='does not handle'):
            action()
    assert PUTS == []


@pytest.mark.parametrize('status, ctrl, why', [
    ('On (Wait)', 'Idle On', 'still switching it'),
    ('Off (Wait)', 'Idle Off', 'still switching it'),
    ('On (Err)', 'Idle On', 'senses a different state than it set'),
    ('Off (Err)', 'Idle On', 'senses a different state than it set'),
    ('On (Fuse)', 'Idle On', 'fuse error on its branch circuit'),
    ('Off (Fuse)', 'Idle Off', 'fuse error on its branch circuit'),
    ('Reading', 'Idle On', 'still reading its state'),
    ('No Comm', 'Idle On', 'lost communication with its tower'),
    ('On', 'Idle Off', 'status and control state disagree'),
])
def test_problem_status_is_refused(cdu, clock, status, ctrl, why):
    set_state(cdu.a7, status, ctrl)
    if status == 'No Comm':
        cdu.a7.outlet_status.severity = INVALID  # SXSV in the db
    for action in actions(cdu.a7):
        with pytest.raises(CDUError, match=why):
            action()
    assert PUTS == []


@pytest.mark.parametrize('signal, record', [
    ('outlet_status', 'GetStatus'), ('ctrl_state', 'GetControlState'),
    ('id', 'GetID')])
def test_invalid_reading_is_refused(cdu, clock, logged, signal, record):
    """The IOC keeps the last value, with an INVALID alarm, when it cannot
    read the CDU: A7 may well be On by now."""
    set_state(cdu.a7, 'Off', 'Idle Off')
    getattr(cdu.a7, signal).severity = INVALID
    for action in actions(cdu.a7):
        with pytest.raises(CDUError) as err:
            action()
        msg = str(err.value)
        assert f'{PREFIX}:1:Outlet:7:{record} has an INVALID alarm' in msg
        assert 'not switching' in msg and LOG_HINT_A7 in msg
    assert PUTS == []
    assert logged() == []  # in particular no 'is already Off'


def test_switching_needs_every_pv_connected(cdu, clock):
    cdu.a7.control.online = False
    with pytest.raises(CDUError, match=CONTROL_A7):
        cdu.a7.off()
    assert PUTS == []


# Lookup, find, status table

def test_lookup_by_outlet_id_in_any_case(cdu):
    assert cdu.outlet('A7') is cdu.a7
    assert cdu.outlet('a7') is cdu.a7
    assert cdu['B3'] is cdu.b3
    assert cdu['b3'] is cdu.b3
    assert cdu[' b3 '] is cdu.b3
    assert ids(cdu) == list(OUTLET_IDS)
    assert cdu.outlets == [getattr(cdu, oid.lower()) for oid in OUTLET_IDS]


@pytest.mark.parametrize('key', ['A0', 'A9', 'B9', 'C1', 'AA1', '',
                                 'HERA_Newport', 7, None])
def test_lookup_rejects_anything_else(cdu, key):
    with pytest.raises(KeyError):
        cdu.outlet(key)
    with pytest.raises(KeyError):
        cdu[key]


def test_find_uses_live_names(cdu):
    assert ids(cdu.find('clown')) == ['A8', 'B1', 'B5']
    assert ids(cdu.find('CLOWNS')) == ['A8', 'B1', 'B5']
    assert ids(cdu.find('Newport')) == ['A7']
    assert ids(cdu.find('link')) == ['B2', 'B3', 'B4', 'B6', 'B7']
    assert cdu.find('no such outlet') == []
    cdu.b8.outlet_name.sim_put('More_Clowns')  # renamed on the CDU
    assert ids(cdu.find('clown')) == ['A8', 'B1', 'B5', 'B8']


def test_find_skips_unconnected_names(cdu):
    cdu.b1.outlet_name.online = False
    assert ids(cdu.find('clown')) == ['A8', 'B5']


STATUS_TABLE = """\
sample_cdu (MFX:SAMPLETBL:PWR:1)
ID  Name           Status     Control
A1  Master_1       On         Idle On
A2  Master_2       On         Idle On
A3  A3             On         Idle On
A4  A4             On         Idle On
A5  Master_5       On         Idle On
A6  A6             On         Idle On
A7  HERA_Newport   Off        Idle Off
A8  DoT_CLOWNS     On         Idle On
B1  Truest_Clowns  On         Idle On
B2  Link_2         On (Wait)  PendOn
B3  Link_3         On         Idle On
B4  Link_4         On         Idle On
B5  Super_Clowns   On         Idle On
B6  Link_6         On         Idle On
B7  Link_7         On         Idle On
B8                 On         Idle On
"""


def test_status_table(cdu, capsys):
    set_state(cdu.a7, 'Off', 'Idle Off')
    set_state(cdu.b2, 'On (Wait)', 'PendOn')
    cdu.status()
    assert capsys.readouterr().out == STATUS_TABLE


def test_status_table_marks_unconnected_pvs(cdu, capsys):
    cdu.b2.outlet_status.online = False
    cdu.status()
    lines = capsys.readouterr().out.splitlines()
    assert lines[11].split() == ['B2', 'Link_2', '?', 'Idle', 'On']
    assert lines[-1].startswith('? = PV not connected (is ioc-mfx-pdu up?')


def test_status_table_marks_invalid_values(cdu, capsys):
    cdu.b2.outlet_status.severity = INVALID
    cdu.status()
    lines = capsys.readouterr().out.splitlines()
    assert lines[11].split() == ['B2', 'Link_2', 'On*', 'Idle', 'On']
    assert lines[-1].startswith('* = INVALID alarm: no valid reading')
    assert not [line for line in lines if line.startswith('? =')]


def test_outlet_status_prints_its_row(cdu, capsys):
    set_state(cdu.a7, 'Off', 'Idle Off')
    cdu.a7.status()
    assert capsys.readouterr().out == (
        f'sample_cdu_a7 ({PREFIX}:1:Outlet:7)\n'
        'ID  Name          Status  Control\n'
        'A7  HERA_Newport  Off     Idle Off\n')


def test_tab_completion_shows_the_api(cdu):
    assert {'on', 'off', 'reboot', 'status', 'outlet_status'} <= set(
        dir(cdu.a7))
    assert 'control' not in dir(cdu.a7)  # the raw write PV
    assert set(dir(cdu)) == {'status', 'find', 'outlet', 'outlets',
                             *(oid.lower() for oid in OUTLET_IDS)}
    assert all(hasattr(cdu.a7, attr) for attr in dir(cdu.a7))
    assert all(hasattr(cdu, attr) for attr in dir(cdu))


def test_signal_kinds(cdu):
    assert set(cdu.a7.read()) == {'sample_cdu_a7_outlet_status',
                                  'sample_cdu_a7_ctrl_state'}
    assert set(cdu.a7.read_configuration()) == {
        'sample_cdu_a7_id', 'sample_cdu_a7_outlet_name',
        'sample_cdu_a7_wakeup'}
    assert cdu.a7.read()['sample_cdu_a7_outlet_status']['value'] == 'On'
