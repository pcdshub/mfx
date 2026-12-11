"""
D75/D78 beam block in tfs/ (02 9.3, 05 F11 / T2.24): with the DCCM IN, tfs.align and tfs.lens_minder
close the pulse picker before each lens move, write no attenuator, and reopen the pulse picker only once
the attenuator transmission readback is back at 1 (blade 11 out by the TFS PLC); readback stuck: the
picker stays closed and the operator is alerted. With the DCCM OUT the 1116 behaviour stays.

No EPICS: fakes for the pulse picker, the attenuator, the lens motors and the DCCM state.
"""
import time

import pytest

import tfs.align as align
import tfs.transfocator as transfocator
from tfs.lens import LENS_MOTOR_PVS

BLADE11_S = 0.15  # s the fake TFS PLC keeps blade 11 in after a lens move


class World:
    """Shared event log and the fake TFS PLC's blade 11."""

    def __init__(self, stuck=False):
        self.events = []  # (time, kind, detail)
        self.stuck = stuck
        self.blade_out_at = 0.0  # monotonic time blade 11 comes out by itself

    def log(self, kind, detail=None):
        self.events.append((time.monotonic(), kind, detail))

    def lens_moved(self):
        """The PLC puts blade 11 in during the move and takes it out BLADE11_S later (never if stuck)."""
        self.log("lens_move")
        self.blade_out_at = float("inf") if self.stuck else time.monotonic() + BLADE11_S

    def blade_in(self):
        return time.monotonic() < self.blade_out_at

    def kinds(self):
        return [kind for _, kind, _ in self.events]


class Sig:
    def __init__(self, value):
        self.value = value

    def get(self, **_):
        return self.value


class FakeAtt:
    prefix = "MFX:ATT"
    done_value = 0
    moving = False

    def __init__(self, world):
        self.world, self.writes = world, []
        self.done, self.setpoint = Sig(0), Sig(1.0)
        self.base = 1.0  # transmission requested by code

    @property
    def position(self):
        return min(self.base, 0.01) if self.world.blade_in() else self.base

    def _write(self, value):
        self.writes.append(value)
        self.world.log("att_write", value)
        self.base = value
        self.world.blade_out_at = 0.0  # re-applying the transmission takes blade 11 out (1116 path)

    def mv(self, value, wait=True, **_):
        self._write(value)

    move = set = mv

    def __call__(self, value):
        self._write(value)


class FakePP:
    def __init__(self, world, state="OPEN", stuck=False):
        self.world, self.position, self.stuck = world, state, stuck
        self.mode = Sig(0)  # IDLE

    def close(self, wait=False, **_):
        self.world.log("pp_close")
        if not self.stuck:
            self.position = "CLOSED"

    def open(self, wait=False, **_):
        self.world.log("pp_open", self.world.att.position)
        self.position = "OPEN"

    def flipflop(self):
        raise AssertionError("not used")

    burst = follower = flipflop


def make_world(stuck=False, pp_stuck=False):
    world = World(stuck)
    world.att = FakeAtt(world)
    world.pp = FakePP(world, stuck=pp_stuck)
    return world


def check_d78(world):
    """Each lens move is preceded by a pp close; each reopen happens with the readback at 1."""
    kinds = world.kinds()
    assert world.att.writes == []
    for i, kind in enumerate(kinds):
        if kind == "lens_move":
            before = [k for k in kinds[:i] if k in ("pp_close", "pp_open")]
            assert before and before[-1] == "pp_close", kinds
            assert world.pp.position == "CLOSED" or "pp_open" in kinds[i:]
    for _, kind, readback in world.events:
        if kind == "pp_open":
            assert readback >= 0.99


# -- tfs.align --------------------------------------------------------------------------------------


class FakeMotor:
    def __init__(self, world, prefix):
        self.world, self.prefix, self.name, self.pos = world, prefix, prefix, 0.0

    def mv(self, target, wait=True):
        self.pos = target
        self.world.lens_moved()


class FakeLens:
    def __init__(self, world, n):
        self.world = world
        self.x = FakeMotor(world, f"MFX:TFS:MMS:{2 * n - 1:02d}")
        self.y = FakeMotor(world, f"MFX:TFS:MMS:{2 * n:02d}")

    def insert(self, wait=True):
        self.world.lens_moved()

    remove = insert


@pytest.fixture
def align_world(monkeypatch):
    def setup(stuck=False, pp_stuck=False, dccm=2):
        world = make_world(stuck, pp_stuck)
        motors = {}

        def caget(pv, as_string=False, timeout=None):
            if pv == align.DCCM_STATE:
                return dccm
            if pv == align.INTERLOCK + ":FAULTED":
                return 0
            if pv == align.BLADE + ":STATE":
                return "IN" if world.blade_in() else "OUT"
            if pv.endswith(":COM:R_DES"):
                return world.att.base
            if pv.endswith(".DMOV"):
                return 1
            if pv.endswith(".RBV"):
                return motors.get(pv[:-4], 0.0)
            raise AssertionError(f"unexpected caget {pv}")

        monkeypatch.setattr(align, "caget", caget)
        monkeypatch.setattr(align, "_devices", lambda: (world.att, world.pp))
        monkeypatch.setattr(align, "ATT_BACK_TIMEOUT", 0.5)
        monkeypatch.setattr(align, "PP_TIMEOUT", 0.3)
        monkeypatch.setattr(align, "_DCCM", {"in": None})
        world.lens = FakeLens(world, 4)
        return world

    return setup


def test_markers():
    assert align.PP_BLOCK is True and transfocator.PP_BLOCK is True
    assert align.ATT_BACK_TIMEOUT == 10.0 and align.PP_TIMEOUT == 10.0 and align.ATT_OPEN_MIN == 0.99


def test_align_dccm_in_pp_only(align_world):
    world = align_world(dccm=2)  # read from the DCCM state PV: 2 = IN
    align._save_beam()
    align._move(world.lens.x, 0.1)
    align._beam_back()
    align._insert(world.lens)
    align._beam_back()
    align._together(align._remove, [world.lens])
    align._beam_back()
    assert world.kinds().count("lens_move") == 3
    assert world.kinds().count("pp_open") == 3
    check_d78(world)
    assert world.pp.position == "OPEN"


def test_align_reopen_waits_for_readback(align_world):
    world = align_world()
    align._DCCM["in"] = lambda: True
    align._save_beam()
    align._move(world.lens.y, 0.1)
    t_move = world.events[-1][0]
    align._beam_back()
    t_open = [t for t, kind, _ in world.events if kind == "pp_open"][0]
    assert t_open - t_move >= BLADE11_S * 0.9
    check_d78(world)


def test_align_readback_stuck_keeps_pp_closed(align_world, capsys):
    world = align_world(stuck=True)
    align._save_beam()
    align._move(world.lens.y, 0.1)
    t0 = time.monotonic()
    with pytest.raises(RuntimeError, match="attenuator readback not 1 after lens move"):
        align._beam_back()
    assert 0.5 <= time.monotonic() - t0 < 1.5
    assert world.pp.position == "CLOSED"
    assert "pp_open" not in world.kinds()
    assert world.att.writes == []
    assert "reset from the TFS/attenuator screen" in capsys.readouterr().out


def test_align_unreadable_dccm_counts_as_in(align_world):
    world = align_world(dccm=None)
    align._save_beam()
    align._move(world.lens.y, 0.1)
    align._beam_back()
    check_d78(world)


def test_align_pp_stuck_raises_before_move(align_world):
    world = align_world(pp_stuck=True)
    align._save_beam()
    with pytest.raises(RuntimeError, match="not CLOSED"):
        align._move(world.lens.y, 0.1)
    assert "lens_move" not in world.kinds()


def test_align_dccm_out_keeps_1116_att_restore(align_world):
    world = align_world(dccm=1)  # OUT, pink
    world.att.base = 0.01  # operator's pink attenuation
    align._save_beam()
    align._move(world.lens.y, 0.1)
    align._beam_back()
    assert world.kinds()[:2] == ["pp_close", "lens_move"]  # pulse picker closed in pink too (9.3)
    assert world.att.writes == [0.01]  # 1116: blade 11 out by re-applying the saved transmission
    assert world.pp.position == "OPEN"


def test_align_lenses_passes_dccm_in(align_world, monkeypatch):
    world = align_world(dccm=1)  # PV says OUT, the argument wins
    seen = {}

    def fake(*args, **kwargs):
        seen["dccm"] = align._dccm_in()

    monkeypatch.setattr(align, "_align_lenses", fake)
    monkeypatch.setattr(align, "_recording", __import__("contextlib").nullcontext)
    align.align_lenses(None, [], None, dccm_in=True)
    assert seen["dccm"] is True and align._DCCM["in"] is None


# -- tfs.lens_minder ----------------------------------------------------------------------------------

POLL = 0.0123  # lens_minder's poll sleep: the fake stops the loop after a few polls


@pytest.fixture
def minder(monkeypatch):
    def run(stuck=False, pp_stuck=False, dccm=True, polls=3, recover_after=None, **kwargs):
        world = make_world(stuck, pp_stuck)
        pv = LENS_MOTOR_PVS[4]["y"]
        motor = {"rbv": 1.0, "val": 0.0}  # 1 mm off its setpoint

        class Signal:
            def __init__(self, read_pv, **_):
                self.field = read_pv.rsplit(".", 1)[1]
                assert read_pv.startswith(pv)

            def wait_for_connection(self, timeout=None):
                pass

            def get(self):
                return 1 if self.field == "DMOV" else motor[self.field.lower()]

            def put(self, value, wait=False):
                if self.field == "VAL":
                    motor["val"] = motor["rbv"] = value
                    world.lens_moved()

        monkeypatch.setattr(transfocator, "EpicsSignal", Signal)
        monkeypatch.setattr(transfocator, "EpicsSignalRO", Signal)
        real_sleep, count = time.sleep, [0]

        def sleep(s):
            if s == POLL:
                count[0] += 1
                if recover_after and count[0] == recover_after:
                    world.stuck, world.blade_out_at = False, 0.0  # operator resets blade 11
                    motor["rbv"] = 1.0  # and the lens drifts again
                if count[0] >= polls:
                    raise KeyboardInterrupt
            real_sleep(min(s, 0.02))

        monkeypatch.setattr(time, "sleep", sleep)
        args = dict(lenses=(4,), poll_s=POLL, att=world.att, pulsepicker=world.pp, dccm_in=dccm,
                    pp_timeout=0.3, att_back_timeout=0.5)
        args.update(kwargs)
        t0 = time.monotonic()
        world.n_fix = transfocator.MFXTransfocator.lens_minder(None, **args)
        world.duration = time.monotonic() - t0
        return world

    return run


def test_minder_dccm_in_pp_only(minder):
    world = minder(dccm=True)
    assert world.n_fix == 1
    assert world.kinds() == ["pp_close", "lens_move", "pp_open"]
    check_d78(world)
    t_move = [t for t, k, _ in world.events if k == "lens_move"][0]
    t_open = [t for t, k, _ in world.events if k == "pp_open"][0]
    assert t_open - t_move >= BLADE11_S * 0.9


def test_minder_dccm_unreadable_is_pp_only(minder):
    world = minder(dccm=lambda: None)
    check_d78(world)
    assert world.n_fix == 1


def test_minder_att_block_true_refused_with_dccm_in(minder):
    world = minder(dccm=True, att_block=True)
    check_d78(world)


def test_minder_close_beam_false_dccm_in_no_att_write(minder):
    world = minder(dccm=True, close_beam=False)
    assert world.att.writes == []
    assert "pp_close" not in world.kinds()


def test_minder_readback_stuck_alert_and_halt(minder, capsys):
    world = minder(stuck=True, dccm=True, polls=4)
    assert world.kinds() == ["pp_close", "lens_move"]  # never reopened
    assert world.pp.position == "CLOSED"
    assert world.att.writes == []
    assert world.n_fix == 0
    out = capsys.readouterr().out
    assert "ALERT" in out and "reset from the TFS/attenuator screen" in out
    assert world.duration < 0.5 + 1.0  # alert within the timeout + 1 s


def test_minder_resumes_after_readback_back(minder):
    world = minder(stuck=True, dccm=True, polls=6, recover_after=2)
    # first correction halted with the picker closed; after the reset a second correction runs
    assert world.kinds().count("lens_move") == 2
    assert world.att.writes == []


def test_minder_pp_stuck_skips_move(minder):
    world = minder(pp_stuck=True, dccm=True, polls=2)
    assert "lens_move" not in world.kinds()
    assert world.att.writes == []


def test_minder_dccm_out_1116_att_block(minder):
    world = minder(dccm=False)
    assert world.att.writes and world.att.writes[0] == 0.0  # att(0)
    assert world.att.writes[-1] == 1.0  # restored
    assert world.kinds().index("pp_close") < world.kinds().index("lens_move")
    assert world.n_fix == 1


def test_minder_att_block_false_pp_only_even_dccm_out(minder):
    world = minder(dccm=False, att_block=False)
    check_d78(world)


# -- review M6: the pulse picker never blocks unbounded ---------------------------------------------


class HangingPP(FakePP):
    """pcdsdevices close/open with reset(wait=True) stuck (mode never IDLE)."""

    def close(self, wait=False, **_):
        self.world.log("pp_close")
        time.sleep(30)

    open = close


def test_block_beam_bounded_when_close_hangs(align_world):
    world = align_world(dccm=2)
    world.pp = HangingPP(world)
    t0 = time.monotonic()
    with pytest.raises(RuntimeError, match="not CLOSED"):
        align._block_beam()
    assert time.monotonic() - t0 < 3 * align.PP_TIMEOUT + 1.0
    assert "lens_move" not in world.kinds()


def test_beam_back_reopen_bounded(align_world):
    world = align_world(dccm=2)
    align._save_beam()
    world.pp.position = "CLOSED"
    world.pp = HangingPP(world, state="CLOSED")
    t0 = time.monotonic()
    with pytest.raises(RuntimeError, match="not OPEN"):
        align._beam_back()
    assert time.monotonic() - t0 < 3 * align.PP_TIMEOUT + 1.0


# -- review B2: blade11_restore opt-in (PI ruling) ---------------------------------------------------


def test_align_blade11_restore_needs_reason():
    with pytest.raises(ValueError, match="reason"):
        align.align_lenses(None, [], None, dccm_in=True, blade11_restore=True)
    assert align._BLADE11["restore"] is False


def test_align_blade11_restore_sets_T1_only(align_world, monkeypatch):
    world = align_world(stuck=True, dccm=2)  # the PLC never takes blade 11 out
    align._BLADE11.update(restore=True, reason="PI ruling test")
    try:
        align._save_beam()
        align._move(world.lens.y, 0.1)
        align._beam_back()
    finally:
        align._BLADE11.update(restore=False, reason=None)
    assert world.att.writes == [1.0]  # T=1 only, never lower
    assert world.pp.position == "OPEN"
    t_w = [t for t, k, _ in world.events if k == "att_write"][0]
    t_o = [t for t, k, _ in world.events if k == "pp_open"][0]
    assert t_o >= t_w
    for _, kind, rb in world.events:
        if kind == "pp_open":
            assert rb >= 0.99


def test_align_blade11_restore_no_write_when_readback_1(align_world):
    world = align_world(dccm=2)
    align._BLADE11.update(restore=True, reason="PI ruling test")
    try:
        align._save_beam()
        align._beam_back()          # no lens move: readback 1, nothing written
    finally:
        align._BLADE11.update(restore=False, reason=None)
    assert world.att.writes == []


def test_align_lenses_blade11_flag_passed_and_cleared(align_world, monkeypatch):
    align_world(dccm=2)
    seen = {}
    monkeypatch.setattr(align, "_align_lenses", lambda *a, **k: seen.update(dict(align._BLADE11)))
    monkeypatch.setattr(align, "_recording", __import__("contextlib").nullcontext)
    align.align_lenses(None, [], None, dccm_in=True, blade11_restore=True, reason="ruling")
    assert seen == {"restore": True, "reason": "ruling"}
    assert align._BLADE11 == {"restore": False, "reason": None}


def test_alert_mentions_blade11_restore(align_world, capsys):
    world = align_world(stuck=True)
    align._save_beam()
    align._move(world.lens.y, 0.1)
    with pytest.raises(RuntimeError, match="blade11_restore"):
        align._beam_back()
    assert "blade11_restore=True" in capsys.readouterr().out


def test_minder_blade11_restore(minder):
    world = minder(stuck=True, dccm=True, blade11_restore=True, reason="PI ruling test")
    assert world.att.writes == [1.0]
    assert world.kinds()[:2] == ["pp_close", "lens_move"] and "pp_open" in world.kinds()
    assert world.n_fix == 1


def test_minder_blade11_restore_needs_reason(minder):
    with pytest.raises(ValueError, match="reason"):
        minder(stuck=True, dccm=True, blade11_restore=True)
