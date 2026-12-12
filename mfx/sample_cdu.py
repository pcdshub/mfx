"""
Sentry CDU (switched power strip) on the MFX sample table.

Server Technology Sentry Switched CDU at power-mfx-sample-tbl, served by
ioc-mfx-pdu (pdu_snmp R3.3.4, SentryPdu_16.db, PV prefix
MFX:SAMPLETBL:PWR:1). Two towers of 8 outlets: tower A ("Master", PVs
<prefix>:1:Outlet:1-8) has outlets A1-A8, tower B ("Link",
<prefix>:2:Outlet:1-8) has outlets B1-B8.

Outlets are addressed by their CDU outlet ID. Outlet names are edited on
the CDU web page and change, so they are only read live (prompt,
status(), find()) and never used to pick an outlet.

Every write switches real hutch equipment, and the IOC has no access
security. on(), off() and reboot() ask for confirmation, write 1, 2 or 3
to the outlet's SetControlAction PV, then wait until the outlet shows the
result. They write nothing, and raise CDUError, if the outlet is locked,
still being switched (reboot, delayed on/off), reports an error, or if
the IOC has no valid reading from the CDU (INVALID alarm). Each write and
its result are logged at INFO (hutch-python console and session log).

Notes
-----
SentryPdu_16.db records deliberately not used:
- TurnOn / TurnOff / CycleOffOn pass on whatever value is written to them,
  so TurnOff.put(1) turns the outlet ON.
- The Outlet:All records link to records that do not exist in this db.
- SetName renames the outlet on the CDU, SetWakeupState changes the state
  it takes when the CDU powers up.

Examples
--------
>>> sample_cdu.status()                 # table of all 16 outlets
>>> sample_cdu.a7.status()              # one outlet
>>> sample_cdu.find('newport')          # [<SentryOutlet A7 ...>]
>>> sample_cdu.a7.off()                 # Turn OFF A7 (HERA_Newport)? [y/N]
>>> sample_cdu['b3'].on(confirm=False)  # scripts: no prompt
>>> sample_cdu.outlet('A8').reboot(timeout=120)
"""

import logging
import numbers
from time import monotonic, sleep

from ophyd import Device, Component as Cpt
from ophyd.signal import EpicsSignal, EpicsSignalRO
from ophyd.utils.epics_pvs import AlarmSeverity, AlarmStatus

logger = logging.getLogger(__name__)

IOC_NAME = 'ioc-mfx-pdu'
IOC_LOG = '/cds/data/iocData/ioc-mfx-pdu/iocInfo/ioc.log'

OUTLET_IDS = tuple(f'{tower}{n}' for tower in 'AB' for n in range(1, 9))

CONNECT_TIMEOUT = 5.0   # s to wait for Channel Access connections
SWITCH_TIMEOUT = 15.0   # s to wait for an outlet to read On or Off
REBOOT_TIMEOUT = 60.0   # s for a reboot (the CDU reboot delay is 5-600 s)
POLL = 0.25             # s between status reads (the IOC reads every 0.5 s)

# action: (SetControlAction value, prompt verb, final GetStatus)
ACTIONS = {
    'on': (1, 'Turn ON', 'On'),
    'off': (2, 'Turn OFF', 'Off'),
    'reboot': (3, 'Power-cycle (reboot)', 'On'),
}

# GetControlState of an outlet that the CDU is not switching, and the
# GetStatus that goes with it. on(), off() and reboot() refuse any other
# control state: LockedOn/LockedOff, the CDU still switching the outlet
# (BUSY), or a Sentry3-MIB state the db has no string for.
SETTLED = {
    'Idle On': 'On', 'On': 'On', 'Wake On': 'On',
    'Idle Off': 'Off', 'Off': 'Off', 'Wake Off': 'Off',
}
BUSY = ('Reboot', 'Shutdown', 'PendOn', 'PendOff')

# What a GetStatus other than On or Off means (Sentry3-MIB outletStatus);
# on(), off() and reboot() refuse to switch an outlet in one of these
STATUS_PROBLEMS = {
    'Off (Wait)': 'the CDU is still switching it',
    'On (Wait)': 'the CDU is still switching it',
    'Off (Err)': 'the CDU senses a different state than it set',
    'On (Err)': 'the CDU senses a different state than it set',
    'Off (Fuse)': 'the CDU reports a fuse error on its branch circuit',
    'On (Fuse)': 'the CDU reports a fuse error on its branch circuit',
    'No Comm': 'the CDU has lost communication with its tower',
    'Reading': 'the CDU is still reading its state',
}


class CDUError(RuntimeError):
    """The CDU could not be reached, or did not do what was asked."""


def _ask(question):
    """Ask a yes/no question; only 'y' or 'yes' (any case) means yes."""
    try:
        answer = input(f'{question} [y/N] ')
    except EOFError:  # no terminal
        return False
    return answer.strip().lower() in ('y', 'yes')


def _invalid(sig):
    """True if the last reading of sig had an INVALID alarm."""
    return sig.alarm_severity == AlarmSeverity.INVALID


def _set_failed(control):
    """True if the IOC's last SNMP set through this record failed."""
    try:
        control.get()  # refreshes its alarm state
    except Exception:
        return False
    return _invalid(control) and control.alarm_status == AlarmStatus.WRITE


def _log_hint(prefix):
    """Where to look in the IOC log, which also has other CDUs' errors."""
    return f'IOC log: grep {prefix}: {IOC_LOG} | tail'


def _unconnected(signals):
    """Wait up to CONNECT_TIMEOUT for signals to connect; return the rest."""
    deadline = monotonic() + CONNECT_TIMEOUT
    missing = [sig for sig in signals if not sig.connected]
    while missing and monotonic() < deadline:
        sleep(0.05)
        missing = [sig for sig in missing if not sig.connected]
    return missing


def _not_connected(what, missing):
    """CDUError for PVs that did not connect, pointing at the IOC."""
    return CDUError(
        f'{what}: {len(missing)} PV(s) not connected after '
        f'{CONNECT_TIMEOUT:g} s (e.g. {missing[0].pvname}). Is {IOC_NAME} '
        f'running? After a restart it can take ~20 min before its PVs '
        f'answer, and Channel Access does not reach it from S3DF or psdev. '
        f'IOC log: {IOC_LOG}')


def _read(outlets, attrs, what):
    """
    Live values of the named signals of each outlet, one row per outlet;
    None where a PV is not connected. Raises CDUError if none connect.
    """
    signals = [getattr(outlet, attr) for outlet in outlets for attr in attrs]
    missing = _unconnected(signals)
    if len(missing) == len(signals):
        raise _not_connected(what, missing)
    values = []
    for sig in signals:
        try:
            values.append(None if sig in missing else sig.get())
        except TimeoutError:  # disconnected since the check
            values.append(None)
    n = len(attrs)
    return [values[i:i + n] for i in range(0, len(values), n)]


def _print_status(name, prefix, outlets):
    """Print ID, live name, status and control state of the outlets."""
    attrs = ('outlet_name', 'outlet_status', 'ctrl_state')
    table = [('ID', 'Name', 'Status', 'Control')]
    missing = invalid = False
    for outlet, row in zip(outlets, _read(outlets, attrs, name)):
        cells = [outlet.outlet_id]
        for attr, value in zip(attrs, row):
            if value is None:
                missing = True
                cells.append('?')
            elif _invalid(getattr(outlet, attr)):
                invalid = True
                cells.append(f'{value}*')
            else:
                cells.append(str(value))
        table.append(cells)
    widths = [max(len(row[col]) for row in table) for col in range(4)]
    print(f'{name} ({prefix})')
    for row in table:
        print('  '.join(value.ljust(width)
                        for value, width in zip(row, widths)).rstrip())
    if missing:
        print(f'? = PV not connected (is {IOC_NAME} up? '
              f'IOC log: {IOC_LOG})')
    if invalid:
        print('* = INVALID alarm: no valid reading from the CDU (or No '
              'Comm with the tower); the value may be stale')


class SentryOutlet(Device):
    """
    One outlet of a Sentry CDU (pdu_snmp SentryPdu_16.db records).

    Parameters
    ----------
    prefix : str
        Outlet PV prefix, e.g. 'MFX:SAMPLETBL:PWR:1:1:Outlet:7'.
    outlet_id : str
        CDU outlet ID of these PVs, e.g. 'A7'. on(), off() and reboot()
        refuse to switch if GetID reads something else.

    Methods
    -------
    on(*, confirm=True, wait=True, timeout=15)
        Turn the outlet on.
    off(*, confirm=True, wait=True, timeout=15)
        Turn the outlet off.
    reboot(*, confirm=True, wait=True, timeout=60)
        Power-cycle the outlet: off, then on after the CDU reboot delay.
    status()
        Print the outlet's ID, live name, status and control state.
    """

    id = Cpt(
        EpicsSignalRO, ':GetID',
        string=True,
        kind='config',
        doc="CDU outlet ID, e.g. 'A7' (IOC reads it every 5 s)"
    )

    outlet_name = Cpt(
        EpicsSignalRO, ':GetName',
        string=True,
        kind='config',
        doc='Outlet name set on the CDU web page (IOC reads it every 5 s)'
    )

    outlet_status = Cpt(
        EpicsSignalRO, ':GetStatus',
        string=True,
        kind='normal',
        doc="'On', 'Off', 'On (Wait)', 'Off (Err)', ... (read every 0.5 s)"
    )

    ctrl_state = Cpt(
        EpicsSignalRO, ':GetControlState',
        string=True,
        kind='normal',
        doc="'Idle On', 'Reboot', 'PendOff', 'LockedOn', ... (every 0.5 s)"
    )

    wakeup = Cpt(
        EpicsSignalRO, ':WakeupState',
        string=True,
        kind='config',
        doc="State after the CDU powers up: 'Last', 'Off' or 'On'"
    )

    control = Cpt(
        EpicsSignal, ':SetControlAction',
        kind='omitted',
        doc='Write 1 on, 2 off, 3 reboot; use on(), off(), reboot()'
    )

    # Tab completion: the outlet API, not ophyd internals (nor control)
    _tab = ('on', 'off', 'reboot', 'status', 'outlet_id', 'id',
            'outlet_name', 'outlet_status', 'ctrl_state', 'wakeup')

    def __init__(self, prefix='', *, outlet_id, **kwargs):
        self.outlet_id = outlet_id
        super().__init__(prefix, **kwargs)

    def __repr__(self):
        return f'<{type(self).__name__} {self.outlet_id} {self.prefix}>'

    def __dir__(self):
        return list(self._tab)

    def on(self, *, confirm=True, wait=True, timeout=SWITCH_TIMEOUT):
        """
        Turn the outlet on.

        Parameters
        ----------
        confirm : bool, optional
            Ask "Turn ON A7 (<live name>)? [y/N]" first; only y or yes
            goes ahead. Use confirm=False in scripts.
        wait : bool, optional
            Wait until the outlet reads 'On'. If False, return right after
            the write.
        timeout : float, optional
            Seconds to wait for 'On'.

        Returns
        -------
        str or None
            Final status ('On'), or None if cancelled or wait=False.

        Raises
        ------
        CDUError
            Nothing written: IOC not connected, GetID mismatch, outlet
            locked, still being switched or in an error state, INVALID
            reading, or a change while the prompt was open. Written: not
            'On' within timeout, or IOC lost while waiting.
        """
        return self._switch('on', confirm, wait, timeout)

    def off(self, *, confirm=True, wait=True, timeout=SWITCH_TIMEOUT):
        """
        Turn the outlet off.

        Same parameters, return value and errors as on(), with 'Off'.
        """
        return self._switch('off', confirm, wait, timeout)

    def reboot(self, *, confirm=True, wait=True, timeout=REBOOT_TIMEOUT):
        """
        Power-cycle the outlet: off, then on after the CDU reboot delay.

        The outlet must be On (use on() for an outlet that is off). With
        wait=True this returns once the outlet has gone off and is On
        again. The reboot delay (5-600 s) is a CDU setting that the IOC
        does not read; pass a longer timeout if it is near or above 60 s.

        Same parameters, return value and errors as on().
        """
        return self._switch('reboot', confirm, wait, timeout)

    def status(self):
        """Print the outlet's ID, live name, status and control state."""
        _print_status(self.name, self.prefix, [self])

    def _check(self):
        """
        Read the outlet; raise CDUError unless it can be switched.

        Returns its label 'A7 (<live name>)', status and control state.
        """
        missing = _unconnected([self.id, self.outlet_name, self.outlet_status,
                                self.ctrl_state, self.control])
        if missing:
            raise _not_connected(f'Outlet {self.outlet_id}', missing)
        cdu_id = self.id.get().strip()
        name = self.outlet_name.get() or 'no name'
        status, ctrl = self.outlet_status.get(), self.ctrl_state.get()
        label = f'{self.outlet_id} ({name})'

        # The IOC keeps the last value when it cannot read the CDU
        stale = [sig.pvname for sig in (self.id, self.outlet_status,
                                        self.ctrl_state) if _invalid(sig)]
        if stale and status != 'No Comm':
            raise CDUError(
                f'{label}: {stale[0]} has an INVALID alarm, so the IOC has '
                f'no valid reading from the CDU (CDU off the network or '
                f'restarting?) and the outlet state is unknown: not '
                f'switching. {_log_hint(self.prefix)}')
        # Refuse if these PVs are not the outlet the prompt names
        if cdu_id.upper() != self.outlet_id.upper():
            raise CDUError(
                f'{self.id.pvname} reads {cdu_id!r}, not '
                f'{self.outlet_id!r}: not switching (IOC still starting, '
                f'or wrong PV prefix?)')
        if ctrl.startswith('Locked'):
            raise CDUError(f'{label} is {ctrl} on the CDU: unlock it on '
                           f'the CDU web page first.')
        if ctrl in BUSY:
            why = ('the CDU is still switching it (reboot, shutdown or '
                   'delayed on/off)')
        elif ctrl not in SETTLED:
            why = 'this module does not handle that control state'
        elif status in STATUS_PROBLEMS:
            why = STATUS_PROBLEMS[status]
        elif status != SETTLED[ctrl]:
            why = 'status and control state disagree (still switching?)'
        else:
            return label, status, ctrl
        raise CDUError(
            f'{label} is {status!r}, control state {ctrl!r}: {why}. Not '
            f'switching; check it with status() or on the CDU web page, and '
            f'try again once it is settled On or Off.')

    def _switch(self, action, confirm, wait, timeout):
        """Check, confirm and write one action, then wait for its result."""
        # Argument mistakes must not reach the hardware
        if not (isinstance(confirm, bool) and isinstance(wait, bool)):
            raise TypeError(f'confirm and wait must be True or False, not '
                            f'{confirm!r} and {wait!r}')
        if not (isinstance(timeout, numbers.Real) and timeout > 0):
            raise ValueError(f'timeout must be a number of seconds > 0, '
                             f'not {timeout!r}')
        value, verb, target = ACTIONS[action]

        label, status, ctrl = self._check()
        if action == 'reboot' and status != 'On':
            raise CDUError(f'{label} is {status}, not On: only an outlet '
                           f'that is On can be rebooted (use on() to turn '
                           f'it on).')
        if action != 'reboot' and ctrl in (target, f'Idle {target}'):
            logger.info('%s is already %s.', label, target)
            return status
        if confirm:
            if not _ask(f'{verb} {label}?'):
                logger.info('Cancelled: %s not changed.', self.outlet_id)
                return None
            # The prompt may have been open for a long time: check again
            label, *now = self._check()
            if now != [status, ctrl]:
                raise CDUError(
                    f'{label} changed while the prompt was open (now '
                    f'{now[0]!r}, control state {now[1]!r}): not switching. '
                    f'Run it again.')

        logger.info('%s: writing %d (%s) to %s', label, value, action,
                    self.control.pvname)
        self.control.put(value)
        if not wait:
            return None
        status = self._wait_for(action, label, status, ctrl, timeout)
        logger.info('%s: %s', label, status)
        return status

    def _wait_for(self, action, label, status0, ctrl0, timeout):
        """Poll the outlet until it shows the action's result; return it."""
        value, _, target = ACTIONS[action]
        moved = False  # any sign yet that the CDU acted on the write
        deadline = monotonic() + timeout
        while True:
            try:
                status, ctrl = self.outlet_status.get(), self.ctrl_state.get()
            except Exception as exc:
                raise CDUError(
                    f'{label}: wrote {value} ({action}) to '
                    f'{self.control.pvname}, then lost the IOC while waiting '
                    f'({exc}). The outlet state is unknown: check status(). '
                    f'{_log_hint(self.prefix)}') from exc
            invalid = _invalid(self.outlet_status) or _invalid(self.ctrl_state)
            if not invalid:  # INVALID readings can be stale: skip them
                settled = SETTLED.get(ctrl) == status
                if action == 'reboot':
                    # Done once the outlet went off (or into the 'Reboot'
                    # control state) and is settled On again
                    moved = (moved or ctrl == 'Reboot'
                             or status.startswith('Off'))
                    done = moved and settled and status == 'On'
                else:
                    # Transient states such as 'Off (Wait)' just keep
                    # waiting; a 'Reading' status is no sign of a switch
                    moved = (moved or ctrl != ctrl0
                             or status not in (status0, 'Reading'))
                    done = settled and status == target
                if done:
                    return status
            if monotonic() >= deadline:
                break
            sleep(POLL)

        msg = (f'{label}: not {target} {timeout:g} s after writing {value} '
               f'({action}) to {self.control.pvname}; status {status!r}, '
               f'control state {ctrl!r}')
        if status in STATUS_PROBLEMS:
            msg += f' ({STATUS_PROBLEMS[status]})'
        msg += '.'
        if invalid:
            msg += (' These readings have an INVALID alarm: the IOC has no '
                    'valid reading from the CDU, so the outlet state is '
                    'unknown.')
        elif not moved:
            msg += ' Nothing changed, so the CDU ignored the write'
            if _set_failed(self.control):
                msg += (" (SetControlAction has an INVALID WRITE alarm: the "
                        "IOC's SNMP set to the CDU failed)")
            msg += (": EPICS writes only work if the CDU's SNMP set (write) "
                    "community is 'public' (CDU web page, SNMP settings).")
        elif action == 'reboot':
            msg += (' The CDU reboot delay (5-600 s) may be longer than the '
                    'timeout: try reboot(timeout=...).')
        raise CDUError(f'{msg} {_log_hint(self.prefix)}')


class SentryCDU16(Device):
    """
    Sentry Switched CDU with two towers of 8 outlets (SentryPdu_16.db).

    The outlets are components named after their CDU outlet IDs: a1-a8
    (tower A, PVs <prefix>:1:Outlet:1-8) and b1-b8 (tower B, PVs
    <prefix>:2:Outlet:1-8). outlet('A7') and cdu['a7'] look one up by ID
    in any case; find(text) searches the live outlet names.

    Parameters
    ----------
    prefix : str
        PV prefix of the CDU, 'MFX:SAMPLETBL:PWR:1' for the sample table.
    name : str
        Device name, e.g. 'sample_cdu'.

    Methods
    -------
    status()
        Print ID, live name, status and control state of every outlet.
    find(text)
        Outlets whose live name contains text.
    outlet(outlet_id)
        Outlet by CDU outlet ID, e.g. 'A7'.

    Examples
    --------
    >>> sample_cdu = SentryCDU16('MFX:SAMPLETBL:PWR:1', name='sample_cdu')
    >>> sample_cdu.status()
    >>> sample_cdu.a7.off()
    >>> [outlet.outlet_id for outlet in sample_cdu.find('clowns')]
    ['A8', 'B1', 'B5']
    """

    a1 = Cpt(SentryOutlet, ':1:Outlet:1', outlet_id='A1')
    a2 = Cpt(SentryOutlet, ':1:Outlet:2', outlet_id='A2')
    a3 = Cpt(SentryOutlet, ':1:Outlet:3', outlet_id='A3')
    a4 = Cpt(SentryOutlet, ':1:Outlet:4', outlet_id='A4')
    a5 = Cpt(SentryOutlet, ':1:Outlet:5', outlet_id='A5')
    a6 = Cpt(SentryOutlet, ':1:Outlet:6', outlet_id='A6')
    a7 = Cpt(SentryOutlet, ':1:Outlet:7', outlet_id='A7')
    a8 = Cpt(SentryOutlet, ':1:Outlet:8', outlet_id='A8')
    b1 = Cpt(SentryOutlet, ':2:Outlet:1', outlet_id='B1')
    b2 = Cpt(SentryOutlet, ':2:Outlet:2', outlet_id='B2')
    b3 = Cpt(SentryOutlet, ':2:Outlet:3', outlet_id='B3')
    b4 = Cpt(SentryOutlet, ':2:Outlet:4', outlet_id='B4')
    b5 = Cpt(SentryOutlet, ':2:Outlet:5', outlet_id='B5')
    b6 = Cpt(SentryOutlet, ':2:Outlet:6', outlet_id='B6')
    b7 = Cpt(SentryOutlet, ':2:Outlet:7', outlet_id='B7')
    b8 = Cpt(SentryOutlet, ':2:Outlet:8', outlet_id='B8')

    def __repr__(self):
        return (f'<{type(self).__name__} {self.name} {self.prefix}, '
                f'outlets a1-a8 b1-b8>')

    def __dir__(self):
        # Tab completion: the CDU API and the outlets, not ophyd internals
        return ['status', 'find', 'outlet', 'outlets', *self.component_names]

    def __iter__(self):
        """Iterate over the outlets, A1 to B8."""
        return iter(self.outlets)

    @property
    def outlets(self):
        """The 16 outlets in ID order, A1 to B8."""
        return [getattr(self, outlet_id.lower()) for outlet_id in OUTLET_IDS]

    def outlet(self, outlet_id):
        """
        Outlet by CDU outlet ID, e.g. 'A7' or 'b3' (not by name).

        Raises
        ------
        KeyError
            Not one of A1-A8, B1-B8.
        """
        key = str(outlet_id).strip().upper()
        if key not in OUTLET_IDS:
            raise KeyError(f'No outlet {outlet_id!r}: use an outlet ID, '
                           f'A1-A8 or B1-B8 (find() searches the names)')
        return getattr(self, key.lower())

    __getitem__ = outlet

    def find(self, text):
        """
        Outlets whose live CDU name contains text (case-insensitive).

        Returns
        -------
        list of SentryOutlet
            In ID order; outlets whose name PV is not connected are left out.
        """
        rows = _read(self.outlets, ('outlet_name',), self.name)
        return [outlet for outlet, (name,) in zip(self.outlets, rows)
                if name is not None and text.lower() in name.lower()]

    def status(self):
        """Print ID, live name, status and control state of every outlet."""
        _print_status(self.name, self.prefix, self.outlets)
