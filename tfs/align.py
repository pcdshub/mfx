"""
Align TFS lenses on the beam with DG2's YAG, one lens at a time. Run it without the prefocus lens in: with it,
the beam at the TFS can be narrower than the apertures and cast no ring.

    from tfs.align import *
    cam = gigE_camera_accessor("MFX:GIGE:DG2:YAG")
    combo = tfs.find_best_combo(enable_prefocus=False, avoid_forbidden=True)
    align_lenses(tfs, combo.lenses, cam)

A lens's aperture edge casts a ring on DG2 that moves with the lens, and the lens is centred when its ring is
centred on the spot, where the beam hits DG2 with all lenses out. The optics gives the ring's size and how far
it moves per mm of lens (_expected_ring). The lens takes five shots, where it is and 0.2 mm each way in x and
in y, and the ring is the circle that moves with it through them (_ring_fit): marks on the YAG, the beam's own
edges and partners' rings don't, and drop out. The lens then moves by how far the ring is from the spot, and
once more by what a frame shows after that move, as motors land off target. A lens with no ring stays where it
was and keeps its IN_SET.

A lens illegal alone is aligned with partners in, already aligned and at least as wide as it, so that its own
edge casts its ring (tfs_08 behind tfs_06). Behind a narrower partner it shows no ring of its own: at the hutch
and in the sim, aligning on the partner's ring instead left it 0.2-0.5 mm off (tfs_06 behind tfs_05). Camera x/y
are taken to be along motor x/y.

Every y move faults the lens interlock, which puts attenuator blade 11 in: each image waits for the interlock
to clear and puts the transmission and pulse picker back. A lens reads In only within IN_DELTA of IN_SET, so
IN_DELTA is 1 mm while aligning.

Beam block (D75, D78; PP_BLOCK): the pulse picker is closed before every lens or motor move (CLOSED
within PP_TIMEOUT s, else RuntimeError before the move). _beam_back is the one place that reopens it.
With the DCCM IN (or its state unreadable) no attenuator is written at all: _beam_back waits for the
transmission readback to return to 1 (>= ATT_OPEN_MIN; blade 11 is taken out by the TFS PLC itself)
before restoring the pulse picker, and if it does not within ATT_BACK_TIMEOUT s it leaves the picker
closed and raises. With the DCCM OUT (pink) _beam_back re-applies the saved transmission as before.
"""
import contextlib
import io
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path

import numpy as np
from epics import caget, caput
from scipy import fft, ndimage, optimize, stats

from tfs.transfocator_scan import gigE_camera_accessor

__all__ = ["gigE_camera_accessor", "align_lens", "align_lenses"]

INTERLOCK = "MFX:LENS:BEAM"
BLADE = "MFX:ATT:11"  # the attenuator blade the interlock puts in
ALIGN_DELTA = 1.0  # mm, IN_DELTA while a lens is being aligned
SPOT_FRAMES = 50  # frames averaged for the spot and the all-lenses-out image (10 s at 5 Hz)

PP_BLOCK = True  # D75 marker: the pulse picker is the beam block during lens moves (x.s3_crl_align checks it)
DCCM_STATE = "SP1L0:DCCM:MMS:STATE:GET_RBV"  # mbbi: 0 UNKNOWN, 1 OUT, 2 IN
DCCM_STATE_IN = 2
PP_TIMEOUT = 10.0  # s, for the pulse picker to read CLOSED before a move
ATT_OPEN_MIN = 0.99  # transmission readback that counts as 1 (att_mfx_open_min)
ATT_BACK_TIMEOUT = 10.0  # s, for the readback to return to 1 after a lens move, DCCM IN (D78)
ATT_ALERT = ("attenuator readback not 1 after lens move (blade 11 still in?); reset from the TFS/attenuator "
             "screen, or with a PI ruling rerun with blade11_restore=True, reason='<PI ruling>' (sets T=1 only)")
ATT_RESTORE_T = 1.0  # blade11_restore: the only transmission ever written with the DCCM IN (never lower)
_BLADE11 = {"restore": False, "reason": None}  # align_lenses/align_lens `blade11_restore`, `reason`


# -- image analysis -----------------------------------------------------------------------------


def _centroid(image, threshold=0.1):
    """Beam centroid (col, row) in pixels, background subtracted."""
    image = image - np.median(image)
    image[image < threshold * image.max()] = 0
    if not image.sum() > 0:
        raise RuntimeError("no beam on the camera: check the beam, the pulse picker, the YAG and the attenuator")
    rows, cols = np.indices(image.shape)
    return np.array([(cols * image).sum(), (rows * image).sum()]) / image.sum()


def _edges(image):
    """
    The gradient (along columns, along rows) of the log of the frame: DG2 shows the beam times what the lenses do
    to it, and the log makes that a sum, so a lens's edge steps the same in the beam's core and in its tails.
    """
    rows, cols = np.gradient(np.log1p(np.clip(image.astype(float), 0, None)))
    return np.array([cols, rows])


def _still(shots):
    """
    What does not move with the lens in `shots` [(frame, where the lens is)], three at least, taken with the lens
    in different places: the median of their _edges, and how much each pixel's edges vary about it (MAD squared),
    their noise. A ring is at a pixel in one or two of them, so neither holds it.
    """
    edges = np.array([_edges(image) for image, _ in shots])
    static = np.median(edges, axis=0)
    return static, np.mean((1.4826 * np.median(np.abs(edges - static), axis=0)) ** 2, axis=0)


def _threshold(shots, places, chance=0.01):
    """
    The score a ring needs. With none there, a shot's score is about normal (0, 1), and the median over `shots`
    beats z when most of them do: z such that this happens by chance anywhere in `places` (centres times radii
    searched) with probability `chance`.
    """
    most = shots // 2 + 1
    return optimize.brentq(lambda z: places * stats.binom.sf(most - 1, shots, stats.norm.sf(z)) - chance, 0.0, 40.0)


def _ring_fit(shots, radii, gains=None, near=None, within=None, still=None):
    """
    The ring [(col, row, radius, score)] that moves with the lens through `shots` [(frame, (x, y) mm of the lens)],
    where it is in the first; [] if none. A ring is a lit disc's edge, where the light falls going out. Each shot's
    _edges, less what does not move (`still`; by default _still of the shots, from three on), are summed along each
    circle against the way out, over their noise, shifted back by the lens's move from the first shot (`gains`:
    2x2, px per mm of x and y), and the median over the shots taken. The best circle is the ring if it scores over
    _threshold. Centres are in the frame, within `within` px of `near` if given.
    """
    radii = np.asarray(radii, float)
    width = float(np.min(np.diff(radii))) if len(radii) > 1 else 1.0  # each radius covers its share
    first = np.asarray(shots[0][1], float)
    pad = int(np.ceil(radii.max() + width)) + 1  # so that no circle wraps round the frame's edges in the FFT
    frame = np.pad(np.ones(shots[0][0].shape, bool), pad)
    shape = frame.shape
    rows, cols = np.indices(shape)
    across = [cols - shape[1] // 2, rows - shape[0] // 2]
    distance = np.hypot(*across)
    centres = frame if near is None else frame & (np.hypot(cols - pad - near[0], rows - pad - near[1]) <= within)
    if still is None and len(shots) >= 3:
        still = _still(shots)
    static, noise = still if still is not None else (0.0, np.ones(shots[0][0].shape))
    edges = np.array([np.pad(_edges(image) - static, ((0, 0), (pad, pad), (pad, pad))) for image, _ in shots])
    noise = fft.rfft2(np.pad(noise, pad))
    moves = [np.zeros(2) if gains is None else np.asarray(gains) @ (np.asarray(at, float) - first) for _, at in shots]
    need = _threshold(len(shots), centres.sum() * len(radii))
    spectra = [[fft.rfft2(edge) for edge in shot] for shot in edges]
    best, best_radius = np.full(shape, -np.inf), np.zeros(shape)
    for radius in radii:
        weight = np.clip(1 - np.abs(distance - radius) / width, 0, 1)
        spread = np.sqrt(np.clip(fft.irfft2(noise * fft.rfft2(fft.ifftshift(weight ** 2)), shape), 1e-12, None))
        out = [fft.rfft2(fft.ifftshift(weight * d / np.maximum(distance, 1))) for d in across]  # convolving
        # with these sums the gradient against the way out from the centre
        layers = []
        for (along_cols, along_rows), move in zip(spectra, moves):
            score = fft.irfft2(along_cols * out[0] + along_rows * out[1], shape) / spread
            middle = np.median(score[frame])
            score = (score - middle) / (1.4826 * np.median(np.abs(score[frame] - middle)))
            layers.append(ndimage.shift(score, (-move[1], -move[0]), order=1))
        score = np.median(layers, axis=0)
        better = score > best
        best[better], best_radius[better] = score[better], radius
    best[~centres] = -np.inf
    row, col = np.unravel_index(np.argmax(best), shape)
    if best[row, col] <= need:
        return []
    return [(col - pad + _vertex(best[row, col - 1:col + 2]), row - pad + _vertex(best[row - 1:row + 2, col]),
             best_radius[row, col], best[row, col])]


def _vertex(y):
    """Where the parabola through three values one pixel apart peaks, from the middle one."""
    curve = y[0] - 2 * y[1] + y[2] if len(y) == 3 and np.all(np.isfinite(y)) else 0.0
    return float(np.clip(0.5 * (y[0] - y[2]) / curve, -0.5, 0.5)) if curve < 0 else 0.0


# -- where a ring should be: the optics ---------------------------------------------------------

DG2_Z = 397.095  # m, DG2's YAG in tfs z (source at 0): LCLS z 1021.74 m
DG2_PIXEL = 4.1e-6  # m on the YAG per camera pixel: 2026-11-20's raw frames, rings moving 242-245 px per mm of
# lens and 168/166/160 px for tfs_02/04/06 (1.4 mm apertures). The 2026-11-16 frames, rebuilt from a screen
# recording, come out 9% bigger (3.76 um).


# The TFS lenses built as stacks, with their elements' radius [um]: an aperture is its elements' (MFX transfocator
# and CRL reference, 2026-12-01, where tfs_07's make-up is assumed)
STACKS = {"tfs_04": 500, "tfs_06": 500, "tfs_07": 500}


def _aperture(lens):
    """
    A TFS lens's aperture radius [m]: 2 R0 = 63.2 um sqrt(R [um]) of its elements, Confluence's "Working Transfocator
    Combinations".
    """
    return 31.6e-6 * np.sqrt(float(STACKS.get(getattr(lens, "attr_name", None), lens.radius)))


def _ray(lenses, energy, slope, offsets):
    """
    A paraxial ray from the source (tfs z 0, on axis) at `slope` through thin `lenses`, each `offsets[lens]` m
    off the axis: its height [m] at each lens, and on DG2.
    """
    y, z, at = 0.0, 0.0, {}
    for lens in sorted(lenses, key=lambda lens: float(lens.z)):
        y += slope * (float(lens.z) - z)
        z, at[lens] = float(lens.z), y
        slope -= (y - offsets.get(lens, 0.0)) / lens.focus(energy)
    return at, y + slope * (DG2_Z - z)


def _expected_ring(ring_lens, moved, lenses, energy):
    """
    The ring of `ring_lens`'s aperture on DG2 with `lenses` in at `energy` [eV]: its radius [px], and how many px
    it moves per mm of `moved`. The rays through the aperture's edges, thin lenses as in MFX's LensConnect.
    """
    on_axis, through = _ray(lenses, energy, 1.0, {}), _ray(lenses, energy, 0.0, {moved: 1e-3})
    edges = []
    for height in (-_aperture(ring_lens), _aperture(ring_lens)):
        height += 1e-3 if ring_lens is moved else 0.0
        slope = (height - through[0][ring_lens]) / on_axis[0][ring_lens]
        edges.append(through[1] + slope * on_axis[1])
    return abs(edges[1] - edges[0]) / 2 / DG2_PIXEL, (edges[0] + edges[1]) / 2 / DG2_PIXEL


def _check_bright(image, min_counts=20):
    """Stop if the beam's peak is less than `min_counts` over the background: rings are lost in the noise."""
    peak = float(image.max() - np.median(image))
    if peak < min_counts:
        raise RuntimeError(f"DG2 peak {peak:.0f} counts over the background, too dim to align on: "
                           f"raise the transmission and run again")


# -- camera and motors --------------------------------------------------------------------------


def _fresh_image(camera, average=5, timeout=10.0):
    """
    The mean of `average` frames taken after this call. The camera serves its
    last frame, which can predate a move, so the first new frame is skipped.
    """
    _beam_back()
    counter = camera.camera_pv + ":IMAGE1:ArrayCounter_RBV"
    deadline = time.monotonic() + timeout
    last = caget(counter) + 1
    frames = []
    while len(frames) < average:
        if time.monotonic() > deadline:
            raise TimeoutError(f"{camera.camera_pv}: {len(frames)} of {average} new frames in {timeout} s")
        count = caget(counter)
        if count > last:
            frames.append(camera.get_image().astype(float))
            last = count
        else:
            time.sleep(0.01)
    image = np.mean(frames, axis=0)
    _note("frames", image)
    return image


def _wait_for(pv, value, timeout=30.0):
    """Wait until `pv` reads `value`."""
    deadline = time.monotonic() + timeout
    while caget(pv) != value:
        if time.monotonic() > deadline:
            raise TimeoutError(f"{pv} not {value} after {timeout} s")
        time.sleep(0.02)


def _wait_stopped(motor):
    """Wait for the motor record's done-moving flag (.DMOV)."""
    _wait_for(motor.prefix + ".DMOV", 1)
    _note("moves", motor.name, _readback(motor))


_RECORD = None  # while align_lenses runs: the frames it took and where the motors stopped


def _note(kind, *values):
    if _RECORD is not None:
        _RECORD[kind].append((time.time(), *values))


class _Tee(io.StringIO):
    """Prints, and keeps a copy."""

    def __init__(self, out):
        super().__init__()
        self.out = out

    def write(self, text):
        self.out.write(text)
        return super().write(text)

    def flush(self):  # input() flushes its prompt: without this it stays unseen in the buffer
        self.out.flush()


@contextlib.contextmanager
def _recording():
    """
    Record the frames (_fresh_image), the motors' stops (_wait_stopped) and what is printed, and zip them to
    ~/tfs_align_<date>_<time>.zip at the end, however it ends: frames.npz, moves.csv, printed.txt.
    """
    global _RECORD
    _RECORD, printed = {"frames": [], "moves": []}, _Tee(sys.stdout)
    try:
        with contextlib.redirect_stdout(printed):
            yield
    finally:
        record, _RECORD = _RECORD, None
        path = Path.home() / f"tfs_align_{time.strftime('%Y%m%d_%H%M%S')}.zip"
        frames = io.BytesIO()
        np.savez(frames, times=np.array([t for t, _ in record["frames"]]),
                 frames=np.array([image for _, image in record["frames"]], dtype=np.float32))
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as saved:
            saved.writestr("frames.npz", frames.getvalue())
            saved.writestr("moves.csv", "time,motor,readback\n" + "".join(f"{t:.3f},{motor},{at:.4f}\n"
                                                                          for t, motor, at in record["moves"]))
            saved.writestr("printed.txt", printed.getvalue())
        print(f"saved {len(record['frames'])} frames and {len(record['moves'])} motor stops to {path}")


_SAVED = {}  # the transmission and pulse picker state when the alignment started
_DCCM = {"in": None}  # align_lenses/align_lens `dccm_in`: None reads DCCM_STATE, else a bool or a callable


def _devices():
    """The MFX attenuator and pulse picker."""
    from mfx.db import mfx_attenuator as att, mfx_pulsepicker as pp

    return att, pp


def _dccm_in():
    """True if the DCCM reads IN or its state cannot be read (D78: then no attenuator write)."""
    source = _DCCM["in"]
    try:
        if source is None:
            state = caget(DCCM_STATE, timeout=2.0)
            return state is None or int(state) != 1  # 1 OUT; 2 IN, 0 UNKNOWN or no answer count as IN
        value = source() if callable(source) else source
        return value is None or bool(value)
    except Exception as error:  # noqa: BLE001  unreadable counts as IN
        print(f"DCCM state unreadable ({error}): taken as IN, no attenuator write")
        return True


def _att_readback(att):
    try:
        return float(att.position)
    except Exception:  # noqa: BLE001
        return float("nan")


def _pp_command(pp, cmd):
    """
    pp.open / pp.close with wait=False, in a daemon thread joined for at most PP_TIMEOUT s: pcdsdevices
    runs reset(wait=True) first, which has no timeout (a picker stuck in FLIP-FLOP/BURST would hang here).
    The caller polls pp.position for the result.
    """
    import threading

    def work():
        try:
            getattr(pp, cmd)(wait=False)
        except TypeError:
            getattr(pp, cmd)()
        except Exception as error:  # noqa: BLE001  the polling loop reports the state
            print(f"pulse picker {cmd} failed: {error!r}")

    thread = threading.Thread(target=work, name=f"tfs_align_pp_{cmd}", daemon=True)
    thread.start()
    thread.join(PP_TIMEOUT)


def _block_beam():
    """
    D75: close the pulse picker before a lens or motor move; wait up to PP_TIMEOUT s for CLOSED. Not
    CLOSED raises before the move, the beam left as it is. No attenuator write. Never blocks longer than
    about 2 x PP_TIMEOUT (close is sent with wait=False, then polled).
    """
    _, pp = _devices()
    if pp.position == "CLOSED":
        return
    deadline = time.monotonic() + PP_TIMEOUT
    _pp_command(pp, "close")
    while pp.position != "CLOSED":
        if time.monotonic() > deadline:
            raise RuntimeError(f"pulse picker reads {pp.position}, not CLOSED, {PP_TIMEOUT:g} s after close(): "
                               f"no lens move made; check the pulse picker from its screen and run again")
        time.sleep(0.05)


def _save_beam():
    """Save the transmission and the pulse picker's state, which _beam_back puts back."""
    att, pp = _devices()

    _SAVED.update(att=float(caget(att.prefix + ":COM:R_DES")), pp=pp.position)
    print(f"saved: att {_SAVED['att']:.3g}, pulse picker {_SAVED['pp']}; beam block: pulse picker (D75)")


def _wait_att_back(att):
    """DCCM IN (D78): wait for the transmission readback to return to 1, writing nothing. Raises if it does not."""
    deadline = time.monotonic() + ATT_BACK_TIMEOUT
    while not _att_readback(att) >= ATT_OPEN_MIN:
        if time.monotonic() > deadline:
            message = (f"ALERT: {ATT_ALERT} (transmission {_att_readback(att):.3g} after {ATT_BACK_TIMEOUT:g} s; "
                       f"pulse picker kept closed; DCCM IN: no attenuator write)")
            print(message)
            raise RuntimeError(message)
        time.sleep(0.05)


def _blade11_state(att=None):
    """Blade 11 state string ('IN'/'OUT'/...; None if unreadable): the attenuator's filter11 if it has one,
    else caget MFX:ATT:11:STATE."""
    try:
        blade = getattr(att, "filter11", None) if att is not None else None
        if blade is not None:
            return str(blade.state.get(as_string=True))
    except Exception:  # noqa: BLE001
        pass
    try:
        value = caget(BLADE + ":STATE", as_string=True)
        return None if value is None else str(value)
    except Exception:  # noqa: BLE001
        return None


def _set_blade11_restore(blade11_restore, reason):
    """Validate and store the opt-in; True requires a non-empty reason (a PI ruling), which is logged."""
    if blade11_restore:
        if not reason or not str(reason).strip():
            raise ValueError("blade11_restore=True needs reason='<PI ruling>' (D78 departure: the attenuator is "
                             "set to T=1 after a lens move with the DCCM IN)")
        message = (f"PI RULING blade11_restore: after each lens move with the DCCM IN the attenuator is set to "
                   f"T={ATT_RESTORE_T:g} (never lower) if its readback is < {ATT_OPEN_MIN}: {reason}")
        print(message)
        _elog_post(message)
    _BLADE11.update(restore=bool(blade11_restore), reason=reason if blade11_restore else None)


def _elog_post(message):
    """Best effort: post to the hutch eLog (the hutch-python `elog`), never raises."""
    try:
        from IPython import get_ipython

        ip = get_ipython()
        elog = ip.user_ns.get("elog") if ip is not None else None
        if elog is not None:
            elog.post(msg=message, tags="seeded_xas,tfs,pi_ruling")
    except Exception as error:  # noqa: BLE001
        print(f"eLog post failed: {error!r}")


def _restore_blade11(att):
    """
    blade11_restore (opt-in, PI ruling): DCCM IN, after a lens move with the interlock clear, if the readback is
    below ATT_OPEN_MIN set the attenuator to ATT_RESTORE_T = 1 only (never lower). _wait_att_back then waits
    for the readback.
    """
    readback = _att_readback(att)
    if readback >= ATT_OPEN_MIN:
        return False
    print(f"blade11_restore: readback {readback:.3g}, blade 11 {_blade11_state(att)}: att.mv({ATT_RESTORE_T:g}) "
          f"(PI ruling: {_BLADE11['reason']})")
    att.mv(ATT_RESTORE_T, wait=True, timeout=30.0)
    return True


def _beam_back():
    """
    Wait for the lens interlock to clear, then put the pulse picker back as saved. DCCM IN (or unreadable):
    no attenuator write; wait for the transmission readback to return to 1 (blade 11 out by the TFS PLC),
    else the pulse picker stays closed and it raises (D78). DCCM OUT: take blade 11 out if it is in, by
    re-applying the saved transmission, as lens_minder does after a lens move.
    """
    att, pp = _devices()

    _wait_for(INTERLOCK + ":FAULTED", 0)
    if _dccm_in():
        if _BLADE11["restore"]:
            _restore_blade11(att)
        _wait_att_back(att)
    else:
        deadline = time.monotonic() + 30.0
        while att.done.get() != att.done_value:  # COM:STATUS: the interlock may still be putting blade 11 in
            if time.monotonic() > deadline:  # 2026-11-20: now and then for more than 30 s, cause unknown
                print("attenuator still moving after 30 s, waiting for it (Ctrl-C stops the alignment)")
                deadline = time.monotonic() + 30.0
            time.sleep(0.05)
        if caget(BLADE + ":STATE", as_string=True) == "IN":
            att.mv(_SAVED.get("att", caget(att.prefix + ":COM:R_DES")), wait=True)
            while caget(BLADE + ":STATE", as_string=True) != "OUT":
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{BLADE} not OUT after 30 s")
                time.sleep(0.05)
    state = _SAVED.get("pp")
    if state in ("OPEN", "CLOSED") and pp.position != state:
        print(f"pulse picker {pp.position}, back to {state}")
        deadline = time.monotonic() + PP_TIMEOUT
        _pp_command(pp, "open" if state == "OPEN" else "close")
        while pp.position != state:
            if time.monotonic() > deadline:
                message = (f"ALERT: pulse picker reads {pp.position}, not {state}, {PP_TIMEOUT:g} s after the "
                           f"command; check the pulse picker from its screen (mode IDLE?)")
                print(message)
                raise RuntimeError(message)
            time.sleep(0.05)


def _readback(motor):
    """Where the motor is (.RBV). A lens motor's `position` is its setpoint."""
    return float(caget(motor.prefix + ".RBV"))


def _move(motor, target):
    _block_beam()
    motor.mv(target, wait=True)
    _wait_stopped(motor)


def _insert(lens):
    """Insert, then wait for y to stop: lens.insert(wait=True) returns as soon as the lens reads In."""
    _block_beam()
    lens.insert(wait=True)
    _wait_stopped(lens.y)


def _remove(lens):
    _block_beam()
    lens.remove(wait=True)
    _wait_stopped(lens.y)


def _together(task, items):
    """task(item) for every item at once, each in its own thread: ladders travel together."""
    if items:
        _block_beam()  # once, before the threads (each move checks it again)
    with ThreadPoolExecutor(max_workers=max(1, len(items))) as pool:
        list(pool.map(task, items))


def _put_back(removed):
    """Move each lens back to its saved x and y. lens.insert would move it to IN_SET instead."""
    for lens, (x, y) in removed.items():
        _move(lens.x, x)
        _move(lens.y, y)


_FAULTS = {"state_fault": "lens position unknown", "min_fault": "energy below the minimum for the lenses in",
           "lens_required_fault": "a TFS lens is required with the lenses in",
           "table_fault": "effective radius in a disallowed area"}


def _interlock_faults(tfs):
    """The TFS interlock's active faults, by MFX's descriptions; empty if it is not faulted."""
    if not tfs.interlock.faulted.get():
        return []
    return [text for name, text in _FAULTS.items() if getattr(tfs.interlock, name).get()] or ["faulted"]


def _check_interlock(tfs):
    """Stop before anything moves if the TFS interlock is already faulted."""
    faults = _interlock_faults(tfs)
    if faults:
        raise RuntimeError(f"TFS interlock faulted: {', '.join(faults)}")


def _in_record(lens):
    """The lens's states record, MFX:TFS:XFLS:nn, with its IN_SET and IN_DELTA."""
    return "MFX:TFS:XFLS:" + lens.prefix.rsplit(":", 1)[1]


# The interlock PLC's rules for each prefocus lens radius: its table, and the energies [eV] from which it may
# be in and up to which it needs a TFS lens in with it. Without a prefocus lens: NO_LENS.
_PREFOCUS = {750: ("LENS1_750", 5960, 8020), 428: ("LENS2_428", 8280, 10020), 333: ("LENS3_333", 9500, 11110)}
NONE_IN = 10000.0  # um, the PLC's effective radius with no TFS lens in


def _radius(lenses):
    """The TFS lenses' effective radius 1/sum(1/R) in um, as the interlock computes it."""
    radii = [float(lens.radius) for lens in lenses if float(lens.radius) > 0]
    return 1 / sum(1 / r for r in radii) if radii else NONE_IN


def _trip_range(prefocus, energy):
    """The interlock's trip range (low, high) in um at `energy`, interpolated in transfocate's table as the
    PLC does; None outside the table."""
    from transfocate.table.info import data

    table = data[_PREFOCUS[int(prefocus.radius)][0] if prefocus else "NO_LENS"]
    e = table["energy"].to_numpy()
    if not e[0] <= energy <= e[-1]:
        return None
    return float(np.interp(energy, e, table["trip_min"])), float(np.interp(energy, e, table["trip_max"]))


def _trips(lenses, energy, prefocus=None):
    """Why the interlock would fault with the TFS `lenses` and `prefocus` in at `energy`, or None."""
    if prefocus is not None:
        _, minimum, needs_tfs = _PREFOCUS[int(prefocus.radius)]
        if energy < minimum:
            return f"{energy:.0f} eV is below the prefocus lens's minimum, {minimum} eV"
        if energy <= needs_tfs and not lenses:
            return "the prefocus lens needs a TFS lens in"
    trip, radius = _trip_range(prefocus, energy), _radius(lenses)
    if trip is not None and trip[1] > trip[0] and trip[0] <= radius <= trip[1]:
        return f"{radius:.1f} um is in the trip range {trip[0]:.1f}-{trip[1]:.1f} um"
    return None


def _plan(lenses, energy, prefocus=None, spares=()):
    """
    ([(lens, partners)], helpers): the lenses legal alone first, each aligned alone (no partners), then each
    of the others with the fewest lenses already aligned, at least as wide as it, legal in with and without it
    (partners). If none do, a lens legal alone and as wide from `spares` is aligned first to be one (a helper,
    out at the end). Prints it. Raises before anything moves if a step would fault the interlock, or the lenses
    with `prefocus` at the end would.
    """
    if _trips([], energy):
        raise RuntimeError(f"all lenses out would fault the interlock: {_trips([], energy)}")
    plan = [(lens, ()) for lens in lenses if not _trips([lens], energy)]
    aligned, helpers = [lens for lens, _ in plan], []
    spares = sorted((lens for lens in spares if lens not in lenses and not _trips([lens], energy)),
                    key=lambda lens: float(lens.radius))  # the strongest first: fewer helpers
    todo = [lens for lens in lenses if lens not in aligned]
    while todo:
        step = next(((lens, partners) for lens in todo for n in range(1, len(aligned) + 1)
                     for partners in combinations([p for p in aligned if _aperture(p) >= _aperture(lens)], n)
                     if not _trips(partners, energy) and not _trips([*partners, lens], energy)), None)
        if step is None:
            helper = next((spare for spare in spares if any(_aperture(spare) >= _aperture(lens) for lens in todo)),
                          None)
            if helper is None:
                raise RuntimeError(f"{todo[0].attr_name} would fault the interlock with any of the lenses as wide "
                                   f"in ({_trips([todo[0]], energy)} alone)")
            spares.remove(helper)
            plan.append((helper, ()))
            aligned.append(helper)
            helpers.append(helper)
            continue
        plan.append(step)
        aligned.append(step[0])
        todo.remove(step[0])
    end = _trips(lenses, energy, prefocus)
    if end:
        raise RuntimeError(f"the lenses in together would fault the interlock: {end}")
    low, high = _trip_range(None, energy) or (0, 0)
    print(f"plan at {energy:.0f} eV, no prefocus lens, trip range {low:.1f}-{high:.1f} um:")
    for lens, partners in plan:
        with_ = f"with {', '.join(p.attr_name for p in partners)} in ({_radius([lens, *partners]):.1f} um)" \
            if partners else f"alone ({_radius([lens]):.0f} um)"
        print(f"  {lens.attr_name} {with_}{', a helper: out at the end' if lens in helpers else ''}")
    if prefocus is not None:
        print(f"  then {prefocus.attr_name} in with them")
    return plan, helpers


def _in_windows(lenses, delta):
    """Set each lens's IN_DELTA to `delta`. Returns {lens: (IN_SET, IN_DELTA)} as they were."""
    before = {lens: (caget(_in_record(lens) + ":IN_SET"), caget(_in_record(lens) + ":IN_DELTA")) for lens in lenses}
    for lens, (_, old) in before.items():
        caput(_in_record(lens) + ":IN_DELTA", max(old, delta), wait=True)
    print(f"IN_DELTA {delta:g} while aligning; was {_deltas(before)}")
    return before


def _restore_windows(before):
    for lens, (_, delta) in before.items():
        caput(_in_record(lens) + ":IN_DELTA", delta, wait=True)
    print(f"IN_DELTA back: {_deltas(before)}")


def _deltas(before):
    """Each lens's IN_DELTA as saved, for the printout: "tfs_03 0.2, tfs_05 0.5"."""
    return ", ".join(f"{lens.attr_name} {delta:g}" for lens, (_, delta) in before.items())


def _finish(aligned, before, write_in_set):
    """
    Show each lens's IN_SET and its aligned y, ask before writing them (unless `write_in_set` is
    True or False), then put the lenses in: at their aligned x and y, or with n at their old IN_SET.
    """
    for lens, (_, y) in aligned.items():
        print(f"{lens.attr_name}  IN_SET {before[lens][0]:.4f} -> {y:.4f}")
        if abs(y - before[lens][0]) > _aperture(lens) * 1e3:  # the beam was at its edge or outside at IN_SET
            print(f"  that is more than {lens.attr_name}'s aperture radius ({_aperture(lens) * 1e3:.2f} mm) "
                  f"from its IN_SET: check it on camViewer before writing")
    if write_in_set is None:
        write_in_set = input("Write these IN_SETs? [y/n] ").strip().lower().startswith("y")
    if write_in_set:
        for lens, (_, y) in aligned.items():
            caput(_in_record(lens) + ":IN_SET", round(y, 4), wait=True)
        _together(lambda lens: _put_back({lens: aligned[lens]}), list(aligned))
        print(f"in: {', '.join(lens.attr_name for lens in aligned)} at their aligned x and y")
    else:
        _together(_insert, list(aligned))
        print(f"in: {', '.join(lens.attr_name for lens in aligned)} at their aligned x and old IN_SET")
        moves = [f"tfs.{lens.attr_name}.y.mv({y:.4f})" for lens, (_, y) in aligned.items()
                 if round(y, 4) != round(before[lens][0], 4)]
        if moves:
            print("to put them at their aligned y without writing IN_SET:\n  " + "\n  ".join(moves))


# -- the ring ---------------------------------------------------------------------------------


def _pick_ring(lens, camera, step, targets, lenses, energy, frames=10, size=0.1):
    """
    The ring to align `lens` on: (ring, px it moves per mm of x and of y, a function that finds it in a new frame,
    where it should go), or Nones if there is none. `targets` ({lens: where its ring should go}). Five shots of `frames` frames: where the lens is, and `step` mm each way in x and y.
    Behind partners, the lens's own ring is looked for from its aperture's size up to theirs: tfs_08's is the hole
    in its holder (2026-11-20: 132 px), not its 0.45 mm aperture.
    """
    (ring_lens, target), = targets.items()
    radius, gain = _expected_ring(ring_lens, lens, lenses, energy)
    partners = [other for other in lenses if other is not lens]
    if ring_lens is lens and partners:
        outer = min(_expected_ring(partner, partner, partners, energy)[0] for partner in partners)
        radii = np.arange((1 - size) * radius, max(outer, (1 + size) * radius), 2.0)  # partners as wide: outer ~ it
    else:
        radii = np.arange((1 - size) * radius, (1 + size) * radius, 2.0)
    start = [_readback(lens.x), _readback(lens.y)]
    shots = [(_fresh_image(camera, frames), np.array(start))]
    for axis, motor in enumerate([lens.x, lens.y]):
        for sign in (1, -1):
            _move(motor, start[axis] + sign * step)
            shots.append((_fresh_image(camera, frames), np.array([_readback(lens.x), _readback(lens.y)])))
        _move(motor, start[axis])
    gains = np.diag([gain, gain])
    still = _still(shots)  # what does not move, from these shots alone: later ones gather at the centre
    found = _ring_fit(shots, radii, gains, still=still)
    print(f"{lens.attr_name}: expect {ring_lens.attr_name}'s ring, r {radii[0]:.0f} to {radii[-1]:.0f} px, moving "
          f"{abs(gain):.0f} px/mm")
    if not found:
        return None, None, None, None
    col, row, r, score = found[0]
    print(f"  the ring: ({col:.1f}, {row:.1f}) r {r:.0f}, score {score:.1f}")
    ring = np.array(found[0][:3])

    def find(image):
        """The ring in `image`, taken where the lens is now, with every shot before it."""
        shots.insert(0, (image, np.array([_readback(lens.x), _readback(lens.y)])))
        found = _ring_fit(shots, np.arange(ring[2] - 4, ring[2] + 5, 2.0), gains, still=still)
        return np.array(found[0][:3]) if found else None

    return ring, [gain, gain], find, np.asarray(target)


def _ring_steps(lens, camera, spot, ring, gains, find, corrections=2):
    """
    Move the lens so its ring's centre goes on `spot`: by where the ring is, then again by where a frame shows it
    after that move (motors land off target), and a last frame for where it ended. Returns that ring, or None if
    it is lost or a move would take y out of the lens's IN window (the interlock would fault).
    """
    in_set, in_delta = caget(_in_record(lens) + ":IN_SET"), caget(_in_record(lens) + ":IN_DELTA")
    for _ in range(corrections):
        x, y = (_readback(motor) + (spot[axis] - ring[axis]) / gains[axis] for axis, motor in enumerate([lens.x, lens.y]))
        if abs(y - in_set) > in_delta:
            print(f"{lens.attr_name}: its ring puts y at {y:.4f}, outside IN_SET {in_set:.4f} +/- {in_delta:g}; stopped")
            return None
        _move(lens.x, x)
        _move(lens.y, y)
        ring = find(_fresh_image(camera))
        if ring is None:
            return None
    return ring


def _align_ring(lens, camera, spot, step=0.2, expect=None):
    """
    Move `lens` so its ring (_pick_ring, with `expect`) is on `spot`. Returns True if it found the ring and kept it to the end. Otherwise (no ring,
    lost, or a move out of the IN window) the lens goes back to where it started and it returns False.
    """
    start = _readback(lens.x), _readback(lens.y)
    ring, gains, find, spot = _pick_ring(lens, camera, step, **expect)
    if ring is None or 0 in gains:
        print(f"{lens.attr_name}: no ring")
        return False
    ring = _ring_steps(lens, camera, spot, ring, gains, find)
    if ring is None:
        _move(lens.x, start[0])
        _move(lens.y, start[1])
        print(f"{lens.attr_name}: ring lost, back to x {start[0]:.4f}, y {start[1]:.4f}")
        return False
    off = ring[:2] - spot
    print(f"{lens.attr_name}: ring at ({ring[0]:.1f}, {ring[1]:.1f}), {off[0]:+.1f}, {off[1]:+.1f} px from its target, "
          f"x {_readback(lens.x):.4f}, y {_readback(lens.y):.4f}")
    return True


def align_lens(tfs, lens, camera, write_in_set=None, dccm_in=None, blade11_restore=False, reason=None,
               **kwargs):
    """
    Align one TFS lens (e.g. tfs.tfs_06), as align_lenses does, then put the lenses that were in back,
    each at its x and y. Raises before anything moves if the lens alone would fault the interlock:
    align it with align_lenses and a lens legal alone. `dccm_in`, `blade11_restore`, `reason` as for
    align_lenses.
    """
    _set_blade11_restore(blade11_restore, reason)  # raises before anything moves without a reason
    removed = {other: (_readback(other.x), _readback(other.y))
               for other in tfs.tfs_lenses if other is not lens and not other.removed}
    prefocus = [p for p in tfs.xrt_lenses if p.inserted]
    align_lenses(tfs, [lens], camera, write_in_set, partners=False, dccm_in=dccm_in,
                 blade11_restore=blade11_restore, reason=reason, _logged=True, **kwargs)
    _DCCM["in"] = dccm_in
    _BLADE11.update(restore=bool(blade11_restore), reason=reason if blade11_restore else None)
    try:
        _put_back(removed)
        for p in prefocus:
            _block_beam()
            p.insert(wait=True)
        _beam_back()
    finally:
        _DCCM["in"] = None
        _BLADE11.update(restore=False, reason=None)


# -- a combo ------------------------------------------------------------------------------------


def align_lenses(tfs, lenses, camera, write_in_set=None, partners=True, dccm_in=None, blade11_restore=False,
                 reason=None, _logged=False, **kwargs):
    """
    Align each TFS lens in `lenses` (a combo's lenses) and leave exactly them in, with the combo's prefocus lens,
    if any. It prints the plan, checked against the interlock's rules at the beam energy, and stops there if a
    step would fault it: a lens illegal alone goes with the fewest lenses already aligned that make it legal, or
    a helper lens from outside the combo, out at the end. It prints where each lens was, so a run stopped halfway
    can be put back by hand, and asks before writing the aligned y to IN_SET (`write_in_set` True or False skips
    the question). Its frames, motor stops and printout go to a zip in ~.

    Beam block (D75, D78): the pulse picker is closed before every move. `dccm_in` (None: read
    SP1L0:DCCM:MMS:STATE:GET_RBV each time, 2 = IN; or a bool, or a callable returning one): with the
    DCCM IN or unreadable no attenuator is written, and the pulse picker reopens only once the
    transmission readback is back at 1; after 10 s it stays closed and this raises.

    `blade11_restore` (default False = D78: write nothing, wait): opt-in for the case the TFS PLC does not take
    blade 11 out by itself. True needs `reason` (the PI ruling; printed and posted to the eLog): with the DCCM
    IN, after each lens move with the interlock clear, if the readback is below 0.99 the attenuator is set to
    transmission 1.0 (never lower), then the readback must reach 0.99 before the pulse picker reopens.
    """
    if not _logged:
        _set_blade11_restore(blade11_restore, reason)  # raises before anything moves without a reason
    _DCCM["in"] = dccm_in
    _BLADE11.update(restore=bool(blade11_restore), reason=reason if blade11_restore else None)
    try:
        with _recording():
            _align_lenses(tfs, lenses, camera, write_in_set, partners, **kwargs)
    finally:
        _DCCM["in"] = None
        _BLADE11.update(restore=False, reason=None)


def _align_lenses(tfs, lenses, camera, write_in_set, partners, **kwargs):
    energy = float(tfs.beam_energy.get())
    prefocus = next((lens for lens in lenses if lens in tfs.xrt_lenses), None)
    lenses = [lens for lens in lenses if lens in tfs.tfs_lenses]
    _check_interlock(tfs)
    plan, helpers = _plan(lenses, energy, prefocus, tfs.tfs_lenses)
    if not partners and (helpers or any(partners for _, partners in plan)):
        raise RuntimeError(f"{lenses[0].attr_name} alone would fault the interlock: align it with "
                           f"align_lenses and a lens legal alone")
    _save_beam()
    for lens in tfs.tfs_lenses + tfs.xrt_lenses:
        if not lens.removed:
            print(f"before: {lens.attr_name} in at x {_readback(lens.x):.4f}, y {_readback(lens.y):.4f}"
                  if lens in tfs.tfs_lenses else f"before: {lens.attr_name} in")
    before = _in_windows(lenses + helpers, ALIGN_DELTA)
    try:
        for lens in tfs.xrt_lenses:
            if not lens.removed:
                _block_beam()
                lens.remove(wait=True)
        _together(_remove, [lens for lens in tfs.tfs_lenses if not lens.removed])
        reference = _fresh_image(camera, SPOT_FRAMES, timeout=SPOT_FRAMES)  # all lenses out
        _check_bright(reference)
        spot = _centroid(reference)
        print(f"all lenses out; spot ({spot[0]:.1f}, {spot[1]:.1f}) from {SPOT_FRAMES} frames, for every lens")
        aligned = {}
        for lens, partners in plan:
            expect = dict(targets={lens: spot}, lenses=[lens], energy=energy)
            if partners:
                _together(lambda partner: _put_back({partner: aligned[partner]}), list(partners))
                expect.update(lenses=[*partners, lens])
            _insert(lens)
            ok = _align_ring(lens, camera, spot, expect=expect, **kwargs)
            aligned[lens] = _readback(lens.x), _readback(lens.y) if ok else before[lens][0]  # not aligned: old IN_SET
            _remove(lens)
            _together(_remove, list(partners))
        for helper in helpers:
            x, y = aligned.pop(helper)
            print(f"{helper.attr_name} (a helper) aligned at x {x:.4f}, y {y:.4f}; its IN_SET left at {before[helper][0]:.4f}")
        _finish(aligned, before, write_in_set)
        if prefocus is not None:
            _block_beam()
            prefocus.insert(wait=True)
            print(f"in: {prefocus.attr_name}")
    finally:
        _restore_windows(before)
    _beam_back()
