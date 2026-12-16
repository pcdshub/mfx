"""mfx102094427 (proposal 1020944): Fe K-edge polarized XANES with the SASE+DCCM mono beam and stochastic XANES with
pink SASE, on SFX microcrystals (equine heart myoglobin first; cytochrome c, MbCO) delivered by MESH. No seeding.

Scan code only. Every method is a scan (motors move, live signals are read, one DAQ run is recorded or not, a points
CSV and one eLog line are written) or one of the few moves and settings the scans need. Which method to use at each
step is in the plan / run document, /sdf/home/l/lbgee/seeded_2026/mfx102094427_files/PLAN_mfx102094427.md. No step
framework, calibration record, AMI constants file or procedure text lives here.

hutch-python loads this file for the active experiment mfx102094427 and builds x = User(). By hand, in mfx3:
    exec(open('experiments/102094427.py').read()); x = User()
Values set with x.profile_set / x.set_dccm_offset / x.set_sample are kept in the shift folder and come back after
an mfx3 restart (same shift).
"""
import datetime as _dt
import inspect
import re
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

from mfx.seeded_xas import basic, sase_dccm, shift3
from mfx.seeded_xas import requests as rq
from mfx.seeded_xas.profile import MFX_PROFILE, TRACK_750_246

EXP = 'mfx102094427'
BRANCH = '1020947-seeded-xas'         # PI 12-12: the experiment stays on this branch
# shift_id -> (start, end), local time US/Pacific (PI 12-12)
SHIFTS = {
    '20261212D': ('2026-12-12 06:00', '2026-12-13 00:00'),     # 18 h
    '20261215N': ('2026-12-15 18:00', '2026-12-16 06:00'),     # Mb-CO: pink stochastic first, then mono XANES (PI 12-15)
}
# 12-15 XRT calibration (shift_notes_20261215N.md, 22:30): DCCM offset true - PLC from the notch-line pixels of runs
# 104-108 (0.05751 eV/px; the PLC reads 7110.46 eV at px 991) against the pink-foil Fe edge of run 109 (7111.2 eV at
# px 991). 12-12 value: +0.30 (notch runs 2-6 + pink Fe foil run 7, edge at px 960.2; results/lbgee/xrtcal/xrt_cal.py).
# Used whenever x.set_dccm_offset has not set one this shift.
DEFAULTS = {'dccm_offset': dict(value=0.74, sigma=0.15, run=109, method='XRT notch runs 104-108 + pink Fe foil run 109',
                                reason='12-15 XRT calibration (edge 7111.2 eV at px 991, 0.05751 eV/px)', default=True)}
# pink SASE centre - SET1: 15:39 sase_scan run 54 (DCCM over the SASE) 7131.56 eV at SET1 7129.00 -> +2.56; the pink
# runs 8-27 on the run-55 XRT map give +1.7 (06:36 run 1: +7). Not the morning's '7110 eV real at SET1 7120'.
# Re-check after an ACR change (x.sase_scan with the DCCM in, or the XRT in pink).
# pink SASE centroid - SET1, 12-15 run 117 (x.stochastic, XRT map of runs 104-109): median +1.4 eV over the first 100 s;
# per SET1 point +1.7 (7107.5), +1.6 (7117.5), +1.1 (7127.5), i.e. the SASE moves about 0.88 eV per eV of SET1 (use
# x.stochastic(..., gain=0.88) for a wide sweep). 12-12 value: +2.5 (run 54 sase_scan +2.56; pink runs 8-27 +1.7).
PINK_SASE_MINUS_SET1_EV = 1.5
PROFILE = MFX_PROFILE.with_changes(
    experiment=EXP, elog_tag='sase_xas',
    seed_offset_eV=None,               # SASE follow offset SET1 - DCCM: None until x.sase_scan(apply=True) measures it
    tfs_track=TRACK_750_246,           # 750 + TFS 02,04,06 (RSWCF); anchor this shift: x.tfs_anchor(E_real, z)
    tfs_lenses_xanes=(2, 4, 6),
    # Rowland line on epix100_0: the analysis finds the line column inside this search window from the run itself
    # (12-12 runs 27/28 and 63-93: col 148 +- 3, rows 572-646; run 18: col 125) and subtracts two side bands; the
    # 12-15 script also reports any second peak (K-alpha2 would be 0.7 deg of pitch from K-alpha1; run 18, IP foil:
    # not reflected, 0.2 % of K-alpha1; peak 8.200 deg, width 0.10 deg = 1.8 eV, line col 123, rows 597-623)
    rowland_scan_cols=(60, 240), rowland_scan_rows=(500, 704),
    rowland_offline_script='/sdf/home/l/lbgee/seeded_2026/mfx102094427_files/offline/rowland_scan_offline.py',
    pink_sase_minus_set1_eV=PINK_SASE_MINUS_SET1_EV,
    # XRT map at the present XRT position (th 39.1263, tth 79.7786), 12-15: the Fe foil of the XRT filter wheel (slot
    # 36 deg) over the camera with a SET1 sweep 7080-7160 (run 109): the edge (steepest drop, 7111.2 eV by the 12-12
    # convention; Bearden 7112.0 would add 0.8 eV everywhere) at px 991 +- 2; notch runs 104-108 (DCCM in, PLC 7095-7115
    # eV in 5 eV steps, hutch beam off): 0.05751 eV/px, linear to 0.02 eV. The 12-12 run-55 map (th 39.0263: px 983.5 at
    # 7111.2 eV, 0.05817 eV/px) read 0.43 eV higher at the edge; the 12-12 morning map (th 38.8843) px 960.2.
    xrt_map_e0=7111.2, xrt_map_px0=991.0, xrt_map_disp=0.05751, xrt_map_th=39.1263, xrt_map_tth=79.7786,
    # no seeding here: the 12-06 XRT lock (ACR seeding tuning) does not apply. The XRT moves only when a scan is
    # given track='th' / 'all' (off by default); every tracked point logs th, tth, camy (the map moves with them)
    xrt_locked=False)


def shift_id_for(t=None):
    """The SHIFTS id whose window contains time t (default now), else <date>D (06-18 h) / <date>N (night); US/Pacific,
    whatever the process time zone."""
    from zoneinfo import ZoneInfo
    now = _dt.datetime.fromtimestamp(time.time() if t is None else float(t), ZoneInfo('America/Los_Angeles'))
    now = now.replace(tzinfo=None)
    for sid, (a, b) in SHIFTS.items():
        if _dt.datetime.strptime(a, '%Y-%m-%d %H:%M') <= now < _dt.datetime.strptime(b, '%Y-%m-%d %H:%M'):
            return sid
    if now.hour < 6:
        return (now - _dt.timedelta(days=1)).strftime('%Y%m%d') + 'N'
    return now.strftime('%Y%m%d') + ('D' if now.hour < 18 else 'N')


def _pick_results_root(profile, shift_id):
    """The candidate root that already holds this shift's session values (an mfx3 restart after an ACL change keeps the
    shift in one folder), else the first writable candidate (probe: mkdir shift_<id> + a probe file)."""
    roots = profile.results_roots()

    def held(root):
        try:
            return (root / f"shift_{shift_id}" / User.SESSION_FILE).is_file()
        except OSError:
            return False
    have = [r for r in roots if held(r)]
    errs = []
    for root in have + [r for r in roots if r not in have]:
        dd = root / f"shift_{shift_id}"
        try:
            dd.mkdir(parents=True, exist_ok=True)
            pr = dd / '.write_probe'
            pr.write_text('ok')
            pr.unlink()
        except OSError as e:
            errs.append(f"{root}: {type(e).__name__}")
            continue
        others = [str(r) for r in have if r != root]
        if others:
            print(f"\033[1;31mWARNING this shift's values are also under {others} and are NOT used (not writable): "
                  f"check x.status() and set them again\033[0m")
        return root
    raise OSError("no writable results root: " + '; '.join(errs))


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return float('nan')


def _jsonable(o):
    return float(o) if hasattr(o, '__float__') else str(o)


_RUN_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (sase_scan|basic XANES|xanes|stochastic|static|rowland_scan|"
                       r"seer_scan) ?(run\d+|norec\S*)?")
XANES_CENTRE_EV = 7132.0          # middle of the heme window; the SASE / band reference for x.next()
# The follow offset (SET1 - DCCM) has been stable for hours (PI 12-12): x.next() asks for a new sase_scan only when
# none is set or the undulator K moved since the last one (an ACR retune moves the SASE: 1 eV ~ dK 2.3e-4 at K 2.54)
K_CHANGE_MAX = 3e-4
# Rowland: the K-alpha1 maximum of the C6 pitch depends on the position of the emitting volume (12-11: IP foil 8.11
# deg, jet 8.20 deg) and, weakly, on the Fe spin state; a pitch off the maximum lowers the K-alpha intensity and
# weights the K-alpha1 line differently (HERFD-type distortion of the XANES). PI 12-15: scan the pitch on every
# sample in place, and again after anything that moves the source (DCCM in/out, nozzle or jet re-alignment).
ROWLAND_TOL_DEG = 0.02            # the pitch in use may differ from the scanned maximum by this much (about 0.4 eV)
ROWLAND_SCAN_PINK_EV = 7142.0     # SET1 for the pink pitch scan: SASE about 2.5 eV higher, all above the edge
ROWLAND_SCAN_MONO_EV = 7140.0     # mono energy for the pitch scan: on the Mb-CO / ferric white-line plateau
ROWLAND_FINE = dict(half=0.3, step=0.02, dwell=3.0)
ROWLAND_COARSE = dict(half=1.0, step=0.05, dwell=2.0)


def _rowland_records(x):
    """This shift's Rowland pitch records by sample label (x.rowland_scan / x.rowland_check save them)."""
    v = x.session_values.get('_rowland') or {}
    return dict(v) if isinstance(v, dict) else {}


def rowland_state(x, live=True):
    """(record for the present sample or None, live pitch or None, list of problems). Problems: no scan on this
    sample this shift; the DCCM state changed since the scan (the beam trajectory and the jet position with it);
    the live pitch differs from the scanned maximum by more than ROWLAND_TOL_DEG."""
    smp = sase_dccm._sample(x)
    rec = _rowland_records(x).get(smp) if smp else None
    pitch = st = None
    if live:
        try:
            d = x.dev
            pitch = _f(d.get(x.profile.rowland_motors['tilt'] + '.RBV'))
            st = d.dccm_state()
        except Exception:
            pitch = None
    probs = []
    if smp and rec is None:
        probs.append(f"no Rowland pitch scan on sample '{smp}' this shift")
    if rec is not None:
        if st is not None and rec.get('dccm') not in (None, '?') and st != rec.get('dccm'):
            probs.append(f"the DCCM was {rec.get('dccm')} at the Rowland scan and is {st} now (the trajectory and the jet position changed)")
        if pitch is not None and pitch == pitch and abs(pitch - float(rec['pitch'])) > ROWLAND_TOL_DEG:
            probs.append(f"the C6 pitch reads {pitch:.3f} deg but the scan on this sample found {float(rec['pitch']):.3f}")
    return rec, pitch, probs


def _shift_log(x):
    """(datetime, text) lines of this shift's log.txt."""
    out = []
    try:
        for ln in open(x.shift_dir / 'log.txt'):
            try:
                out.append((_dt.datetime.strptime(ln[:19], '%Y-%m-%d %H:%M:%S'), ln[20:].rstrip('\n')))
            except ValueError:
                continue
    except OSError:
        pass
    return out


def assess(x):
    """(done, todo) for x.next(): done = lines on this shift so far; todo = (why, command, callable or None) in the
    order to do them. Live readings that fail are skipped (the log alone then decides)."""
    p = x.profile
    log = _shift_log(x)
    now = _dt.datetime.now()
    runs = {}
    last_follow = last_k = None
    for t, txt in log:
        m = _RUN_LINE.match(f"{t:%Y-%m-%d %H:%M:%S} {txt}")
        if m:
            runs.setdefault(m.group(2), []).append((t, m.group(3) or '', txt))
        if txt.startswith('sase_scan') and 'follow offset' in txt or txt.startswith('follow offset SET1 - DCCM') \
                or "'seed_offset_eV'" in txt:
            last_follow = t
            mk = re.search(r'KAct (\d+\.\d+)', txt)
            if mk:
                last_k = float(mk.group(1))
    done = []
    end = SHIFTS.get(x.shift_id, (None, None))[1]
    if end:
        left = (_dt.datetime.strptime(end, '%Y-%m-%d %H:%M') - now).total_seconds() / 3600
        done.append(f"shift {x.shift_id}: {left:.1f} h left")
    for kind in ('sase_scan', 'xanes', 'basic XANES', 'stochastic', 'static', 'rowland_scan', 'seer_scan'):
        if kind in runs:
            r = runs[kind]
            done.append(f"{kind}: {len(r)} ({'... ' if len(r) > 4 else ''}{', '.join(q[1] for q in r[-4:] if q[1])}; "
                        f"last {r[-1][0]:%H:%M})")
    smp = sase_dccm._sample(x)
    so = getattr(p, 'seed_offset_eV', None)
    anc = getattr(p, 'tfs_focus_anchor', None)
    done.append(f"sample {smp or 'NOT SET'}; follow offset {'%+.2f eV' % so if so is not None else 'not measured'}"
                + (f" ({(now - last_follow).total_seconds() / 60:.0f} min ago)" if last_follow and so is not None else '')
                + f"; DCCM offset {sase_dccm.dccm_offset(x):+.2f} eV; TFS anchor {anc or 'not set'}")
    st = set1 = sp = att = pp = kact = None
    lock = None
    try:
        d = x.dev
        st = d.dccm_state()
        set1 = rq.VernierRequest(d, d.clock).get()
        sp = float(d.dccm_setpoint_eV())
        att = float(d.att_T())
        pp = d.pp_state()
        lock = d.interlock.is_open('vernier')
        kact = float(d.get(sase_dccm.KACT_PV))
    except Exception as e:
        done.append(f"live state not fully readable ({type(e).__name__}): the advice below uses the log")
    done.append(f"now: DCCM {st}, " + (f"DCCM {sp + sase_dccm.dccm_offset(x):.2f} eV true, " if sp is not None and st == 'IN' else '')
                + (f"SET1 {set1:.2f}, " if set1 is not None else '') + (f"MFX attenuator T {att:.3g}, " if att is not None else '')
                + f"picker {pp}")
    todo = []
    c = XANES_CENTRE_EV
    if lock is False:
        todo.append(("SET1 writes stay locked until this shift's first check (beam on)", 'x.vernier_check()', x.vernier_check))
    if smp is None:
        todo.append(("the eLog lines and the points files carry the sample label", "x.set_sample('<label>')", None))
    if pp is not None and str(pp).upper() != 'OPEN':
        todo.append((f"the pulse picker reads {pp}", "mfx_pulsepicker.open() (or type open at the scan's beam check)", None))
    # Rowland pitch on the present sample (PI 12-15): the K-alpha1 maximum moves with the jet position and the sample.
    # Comes after the band is set (the scan needs flux above the edge) and before any production run.
    def rowland_todo(st_now):
        rrec, rpitch, rprobs = rowland_state(x)
        if smp is None or not rprobs:
            return None
        if rrec is None:
            e_scan = ROWLAND_SCAN_MONO_EV if st_now == 'IN' else ROWLAND_SCAN_PINK_EV
            return (rprobs[0] + ': the K-alpha1 maximum depends on where the jet is; off it the intensity drops and the '
                    'XANES shifts (HERFD-type weighting of the line). With the beam above the edge, fine scan +-0.3 deg in '
                    '0.02, 3 s (coarse half=1.0, step=0.05 first if no line is found); the pitch is set and recorded',
                    f"x.goto({e_scan:.0f}); x.rowland_scan(half=0.3, step=0.02, dwell=3)",
                    lambda e=e_scan: (x.goto(e), x.rowland_scan(half=0.3, step=0.02, dwell=3.0))[1])
        return ('; '.join(rprobs) + ': verify the K-alpha1 maximum (+-0.16 deg, about 1.5 min plus the analysis)',
                'x.rowland_check()', x.rowland_check)
    if st == 'IN':
        if att is not None and att < 0.99:
            todo.append((f"DCCM in: the MFX attenuator should be at 1 (reads {att:.3g})", 'att(1)', None))
        if not anc:
            todo.append(("tfs=True needs this shift's focus; this morning's: 7123 eV at stage 155 mm",
                         'x.tfs_anchor(7123, 155)', lambda: x.tfs_anchor(7123, 155)))
        dk = (kact - last_k) if (kact is not None and last_k is not None and kact == kact) else None
        if so is None or (dk is not None and abs(dk) > K_CHANGE_MAX):
            todo.append(("no follow offset yet: SET1 would equal the DCCM setpoint" if so is None else
                         f"the undulator K moved by {dk:+.4f} since the follow offset was measured (KAct {last_k:.4f} -> "
                         f"{kact:.4f}, about {abs(dk) / 2.3e-4:.0f} eV of SASE shift)", f'x.sase_scan(centre={c:.0f}, apply=True)',
                         lambda: x.sase_scan(centre=c, apply=True)))
        elif sp is not None and set1 is not None and abs(set1 - (sp + so)) > 2.0:
            todo.append((f"the band is off the SASE: DCCM {sp + sase_dccm.dccm_offset(x):.1f} eV but SET1 {set1:.1f} (a "
                         f"basic_xanes leaves the DCCM at its last point)", f'x.goto({c:.0f})', lambda: x.goto(c)))
        rt = rowland_todo(st)
        if rt:
            todo.append(rt)
        n = len(runs.get('xanes', [])) + len(runs.get('basic XANES', []))
        todo.append((f"{n} mono XANES runs so far. basic_xanes: 51 points 7085-7160 eV (0.5 eV over the pre-edge and "
                     f"edge), 3 s, about 4.2 min, TFS fixed; dwell up to 8 s fits one run. The shots during the moves "
                     f"count too: bin them by the XRT line energy offline. Then x.goto({c:.0f}) before the next run",
                     "x.basic_xanes()", lambda: x.basic_xanes()))
    elif st == 'OUT':
        rt = rowland_todo(st)
        if rt:
            todo.append(rt)
        n = len(runs.get('stochastic', [])) + len(runs.get('static', []))
        todo.append((f"{n} pink stochastic / static runs so far; SET1 swept back and forth for 8 min per run. 12-12: at T 1 "
                     f"(1.2 mJ) 8-14 % of the shots hit the jet and the XRT saturated on 87-97 % of them; at T 0.1 85-94 % hit "
                     f"and 10 x more shots indexed. By hand first: MFX attenuator T 0.1, and check the XRT hproj maximum < 9e5",
                     'x.stochastic(e_lo=7100, e_hi=7165, step=5, dwell=2, runs=3)',
                     lambda: x.stochastic(e_lo=7100, e_hi=7165, step=5, dwell=2, runs=3)))
        todo.append(("mono instead: SASE on 7132, then the DCCM in (asks once), re-centre DG1 / DG2 / IP and the jet",
                     f'x.goto({c - getattr(p, "pink_sase_minus_set1_eV", 2.5):.1f}); x.dccm_in({c:.0f})', None))
    else:
        todo.append(("the DCCM state is not readable", 'x.status()', x.status))
    return done, todo


class _Accepted:
    """The one record lookup the reused scans make, x.rec.accepted('dccm_offset'), answered from this shift's
    session values (x.set_dccm_offset)."""

    def __init__(self, user):
        self._u = user

    def accepted(self, name):
        v = self._u.session_values.get('_' + name)
        if isinstance(v, dict) and 'value' in v:
            return v
        return dict(DEFAULTS[name]) if name in DEFAULTS else None


class User:
    """mfx102094427 scans; x.help() lists them."""

    SESSION_FILE = 'session_values.json'

    def __init__(self, live=True, results_root=None, shift_id=None, profile=None, ask=None, devices=None):
        self._base_profile = profile or (devices.profile if devices is not None else PROFILE)
        self.profile = self._base_profile
        self._live = bool(live)
        self._ask = ask or input
        self._dev = devices                    # tests inject Devices.simulated(...); live devices are built lazily
        self.shift_id = shift_id or shift_id_for()
        self.results_root = Path(results_root) if results_root else _pick_results_root(self.profile, self.shift_id)
        self.shift_dir = self.results_root / f"shift_{self.shift_id}"
        self.shift_dir.mkdir(parents=True, exist_ok=True)
        self.settings = SimpleNamespace(sample='none', beam_mode='sase', tput_mon='DG1')
        self.rec = _Accepted(self)
        self.session_values = {}
        self._restore_session_values()
        print(f"{EXP}: shift {self.shift_id}, results {self.shift_dir}; x.help() lists the scans")

    # ---- plumbing -------------------------------------------------------------------------------------------------
    def _restore_session_values(self):
        f = self.shift_dir / self.SESSION_FILE
        self.session_values = {}
        if not f.exists():
            return
        try:
            vals = json.loads(f.read_text())
        except Exception as e:
            print(f"WARNING {f} unreadable ({e!r}); session values not restored")
            return
        prof, bad = {}, []
        for k, v in vals.items():
            if k.startswith('_'):
                continue
            try:
                self.profile.section_of(k)
            except Exception:
                bad.append(k)
                continue
            prof[k] = tuple(tuple(i) if isinstance(i, list) else i for i in v) if isinstance(v, list) else v
        try:
            self.profile = self.profile.with_changes(**prof)
        except Exception as e:
            print(f"WARNING session values not restored ({e!r})")
            return
        self.session_values = dict(vals)
        if isinstance(vals.get('_sample'), str):
            self.settings.sample = vals['_sample']
        if self._dev is not None:
            self._dev.profile = self.profile
        extra = [k for k in vals if k.startswith('_')]
        print(f"restored this shift's values ({f.name}): " + ', '.join(f"{k}={v}" for k, v in prof.items())
              + (f"; also {', '.join(extra)}" if extra else '') + (f"; unknown fields ignored: {bad}" if bad else ''))

    def _save(self, fields):
        """Merge fields into the shift's session file: re-read it first (another mfx3 window may have saved since),
        write a temporary file and rename it (never a torn file)."""
        def js(v):
            return [js(i) for i in v] if isinstance(v, (tuple, list)) else v
        f = self.shift_dir / self.SESSION_FILE
        try:
            disk = json.loads(f.read_text()) if f.exists() else {}
        except Exception:
            disk = {}
        merged = dict(disk)                    # the file wins over this window's older copy ...
        for k, v in self.session_values.items():
            merged.setdefault(k, v)            # ... which adds what the file does not have
        merged.update({k: js(v) for k, v in fields.items()})
        self.session_values = merged
        try:
            tmp = f.with_name(f".{f.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self.session_values, indent=1, default=_jsonable))
            os.replace(tmp, f)
        except Exception as e:
            print(f"WARNING session values not saved ({e!r}): they are lost at an mfx3 restart")

    @property
    def dev(self):
        """Live devices, built on first use; write locks re-opened from this shift's first uses."""
        if self._dev is None:
            if not self._live:
                raise RuntimeError("this User was built with live=False: no live devices")
            from mfx.seeded_xas.devices import Devices
            self._dev = Devices.from_profile(self.profile, live=True, shift_active=lambda: True)
            opened = self._dev.interlock.open_from_first_use(self.session_values.get('_first_use') or {})
            if opened:
                print(f"write locks open from this shift's first use: {opened}")
        return self._dev

    def _post(self, msg, tag=None):
        """eLog post with the current DAQ run; returns None when posted, else the reason."""
        if self._dev is not None:
            try:
                run = self._dev.get_run()
            except Exception:
                run = None
            return self._dev.post(msg, tag=tag, run=run, quiet=True)
        try:
            from mfx.seeded_xas.devices import post_elog
            post_elog(msg, tags=self.profile.elog_tag if not tag else f"{self.profile.elog_tag},{tag}", expected=EXP)
            return None
        except Exception as e:
            return f"{type(e).__name__}: {e}"

    def _run(self, name, fn, *a, **kw):
        try:
            return fn(self, *a, **kw)
        except KeyboardInterrupt:
            print(f"{name}: stopped (Ctrl-C)")
        except Exception as e:
            print(f"FAIL {name}: {type(e).__name__}: {e}")
        return None

    # ---- session ----------------------------------------------------------------------------------------------
    def help(self):
        """This list (the run document says which scan to use at each step)."""
        for name in _METHODS:
            fn = getattr(self, name)
            doc = (inspect.getdoc(fn) or '').split('\n')[0]
            print(f"  x.{name}{inspect.signature(fn)}\n      {doc}")

    def next(self, run=True):
        """What was done this shift and what to do next (from the shift log and the live state); offers to run the
        next step: nothing runs without a typed yes. Steps that are the operator's call are listed as by hand."""
        done, todo = assess(self)
        print("Done this shift:")
        for line in done:
            print(f"  {line}")
        if not todo:
            print("Next: nothing pending")
            return None
        print("Next:")
        for i, (why, label, fn) in enumerate(todo):
            print(f"  {i + 1}. {label}{'' if fn else '   [by hand]'}\n       {why}")
        why, label, fn = todo[0]
        if not run or fn is None:
            return todo
        if str(self._ask(f"run {label} now? type yes: ")).strip().lower() != 'yes':
            print("next: not run")
            return todo
        return fn()

    def log(self, note):
        """eLog line with the current DAQ run; also printed and kept in the shift folder's log.txt."""
        msg = str(note)
        print(msg)
        err = self._post(msg)
        try:
            with open(self.shift_dir / 'log.txt', 'a') as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
        except Exception:
            pass
        if err is not None:
            print(f"WARNING eLog post failed ({err}); the line is in {self.shift_dir / 'log.txt'}")

    def profile_set(self, **fields):
        """Set profile values for this shift (e.g. seed_offset_eV=27): saved, restored after an mfx3 restart, logged."""
        try:
            old = {k: getattr(self.profile, k) for k in fields}
            self.profile = self.profile.with_changes(**fields)
            if self._dev is not None:
                self._dev.profile = self.profile
            self._save(fields)
            self.log(f"PROFILE {fields} (was {old})")
        except Exception as e:
            print(f"FAIL profile_set: {type(e).__name__}: {e}")

    def set_sample(self, name):
        """Sample label for the eLog lines and the points CSVs (e.g. 'mb_eq_xtal', 'mb_eq_sol', 'ip_foil')."""
        self.settings.sample = str(name)
        self._save({'_sample': str(name)})
        self.log(f"SAMPLE {name}")
        rec = _rowland_records(self).get(str(name))
        if rec is None:
            print(f"\033[1;33mRowland: no pitch scan on '{name}' this shift. Before the first run on it, with the beam above "
                  f"the edge: x.rowland_scan(half=0.3, step=0.02, dwell=3) (coarse first if the line is lost: half=1.0, "
                  f"step=0.05). The K-alpha1 maximum moves with the jet position and the sample.\033[0m")
        else:
            print(f"Rowland pitch for '{name}' this shift: {float(rec['pitch']):.3f} deg (run {rec.get('run')}, DCCM "
                  f"{rec.get('dccm')}); x.rowland_check() verifies it after the sample is back in the beam")

    def set_dccm_offset(self, value_eV, sigma_eV, run, method=None, reason=None):
        """DCCM offset (true - PLC, eV) for this shift, e.g. (0.66, 0.10, 12, 'XRT Fe foil, DCCM in'). Value, sigma, run
        and the method (or reason=, as offline/xrt_foil_fine.py prints it) are required: no default is ever accepted."""
        method = method if method is not None else reason
        if not method:
            raise TypeError("set_dccm_offset needs the method (or reason=): how the offset was measured")
        rec = dict(value=float(value_eV), sigma=float(sigma_eV), run=run, method=str(method),
                   t=time.strftime('%Y-%m-%d %H:%M:%S'))
        self._save({'_dccm_offset': rec})
        self.log(f"DCCM offset {rec['value']:+.3f} +- {rec['sigma']:.3f} eV (run {run}, {method}): scans put the "
                 f"DCCM at E - offset")
        return rec

    def set_follow(self, offset_eV, reason='by hand'):
        """SASE follow offset SET1 - DCCM (eV) by hand; x.sase_scan(apply=True) measures it."""
        self.profile_set(seed_offset_eV=float(offset_eV))
        try:
            k = f", KAct {float(self.dev.get(sase_dccm.KACT_PV)):.4f}"
        except Exception:
            k = ''
        self.log(f"follow offset SET1 - DCCM = {float(offset_eV):+.2f} eV ({reason}{k})")

    def status(self):
        """One screen, read only: shift, DAQ, beam, DCCM, SET1/SET2/KAct, follow and DCCM offsets, XRT, TFS, Rowland,
        SEER, sample, write locks."""
        p, lines = self.profile, [f"{EXP} shift {self.shift_id}; results {self.shift_dir}"]
        try:
            d = self.dev
        except Exception as e:
            lines.append(f"  live devices: unavailable ({type(e).__name__}: {e})")
            print('\n'.join(lines))
            return

        def rd(label, fn):
            try:
                lines.append(f"  {label}: {fn()}")
            except Exception as e:
                lines.append(f"  {label}: ? ({type(e).__name__}: {e})")
        rd('DAQ state', lambda: d.daq.getState())
        rd('DCCM', lambda: f"{d.dccm_state()}, {d.dccm_rbv_eV()[0]:.2f} eV (PLC); DCCM offset "
                           f"{sase_dccm.dccm_offset(self):+.2f} eV")
        rd('SET1 / SET2 / KAct', lambda: f"{_f(d.get(p.vernier_pv)):.2f} / {_f(d.get(p.k_pv)):.2f} eV / "
                                         f"{_f(d.get(sase_dccm.KACT_PV)):.4f}")
        rd('follow offset SET1 - DCCM', lambda: (f"{p.seed_offset_eV:+.2f} eV" if p.seed_offset_eV is not None else
                                                 "not measured (x.sase_scan(apply=True))"))
        rd('gas detector', lambda: f"{_f(d.get(p.gas_detector_pv)):.3f} mJ")
        rd('DG1', lambda: f"{_f(d.get(p.throughput_monitors['DG1'])):.0f} (pedestal {p.dg1_pedestal:.0f})")
        rd('pulse picker', lambda: d.pp_state())
        rd('MFX attenuator T', lambda: f"{d.att_T():.3g}")
        rd('XRT', lambda: '; '.join(basic.xrt_where(self, quiet=True)['lines']))
        rd('XRT crystal offset', lambda: f"{p.xrt_crystal_offset_deg:+.3f} deg (GUI-energy convention)")
        rd('TFS', lambda: self._tfs_line())
        rd('Rowland C6 pitch', lambda: f"{_f(d.get(p.rowland_motors['tilt'] + '.RBV')):.3f} deg (window "
                                       f"{p.rowland_pitch_window})")
        rd('Rowland on this sample', lambda: self._rowland_line())
        rd('SEER stages', lambda: ', '.join(f"{k} {_f(d.get(v + '.RBV')):.3f}" for k, v in p.seer_parker.items()))
        rd('sample', lambda: self.settings.sample)
        rd('write locks', lambda: d.interlock.status())
        print('\n'.join(lines))

    def _rowland_line(self):
        rec, pitch, probs = rowland_state(self)
        if rec is None:
            return ('NOT scanned on this sample this shift: x.rowland_scan(half=0.3, step=0.02, dwell=3) at the K-alpha '
                    'maximum first' if sase_dccm._sample(self) else 'no sample set')
        txt = (f"{float(rec['pitch']):.3f} deg (FWHM {rec.get('fwhm') or '?'}, run {rec.get('run')}, {rec.get('t', '')[11:16]}, "
               f"DCCM {rec.get('dccm')}, {rec.get('energy_eV') or '?'} eV)")
        return txt + ('; ' + '; '.join(probs) + ': x.rowland_check()' if probs else '; OK')

    def _tfs_line(self):
        t, p = self.dev.tfs, self.profile
        parts = [f"stage {float(t.translation.position):.2f} mm"]
        for label, get in (('R_TFS', lambda: f"{float(t.tfs_radius.get()):.2f} um"),
                           ('bypass', lambda: t.interlock.bypass.get()),
                           ('FAULTED', lambda: t.interlock.faulted.get()),
                           ('nominal IP', lambda: f"{t.nominal_sample} m")):
            try:
                parts.append(f"{label} {get()}")
            except Exception:
                parts.append(f"{label} ?")
        parts.append(f"anchor {p.tfs_focus_anchor}; track lenses {p.tfs_lenses_xanes} with the 750")
        return ', '.join(parts)

    # ---- moves the scans need ---------------------------------------------------------------------------------
    def vernier_check(self, delta_eV=1.0):
        """SET1 + delta_eV and back with readback: the first use of SET1 this shift; opens the SET1 write lock."""
        try:
            rec = dict(rq.first_use_vernier(self.dev, self._ask, delta_eV=delta_eV), shift_id=self.shift_id)
        except Exception as e:
            print(f"FAIL vernier_check: {type(e).__name__}: {e}")
            return None
        if rec.get('passed'):
            fu = dict(self.session_values.get('_first_use') or {})
            fu['vernier'] = rec
            self._save({'_first_use': fu})
        det = rec.get('detail') or {}
        self.log(f"vernier_check: SET1 +{delta_eV:g} eV and back: "
                 + ('PASS, SET1 write lock open' if rec.get('passed') else f"FAIL ({det.get('reason')})")
                 + f" (SET1 {det.get('set1_start')})")
        return rec

    def first_use_vernier(self, delta_eV=1.0):
        """Same as x.vernier_check() (the name the SET1 write lock's message gives)."""
        return self.vernier_check(delta_eV)

    def goto(self, e_eV, seed=True, backlash=1.0, track=None, tfs=False):
        """Go to a true photon energy: DCCM IN: DCCM to E - DCCM offset and SET1 to DCCM + follow offset (seed=False
        leaves SET1), both from below; DCCM OUT: SET1 to E. track='th'/'all': the XRT follows; tfs=True: the TFS
        stage to the focus for E (both off by default)."""
        return self._run('goto', basic.goto, e_eV, seed=seed, backlash=backlash, track=track, tfs=tfs)

    def dccm_in(self, e_eV=None, timeout=60.0):
        """Insert the DCCM (the MFX attenuator goes to 1 once IN, D76); with e_eV (true eV) the DCCM then moves there
        from below. The first insertion this shift asks to confirm (YAGs out, ACR told) and opens its write lock."""
        try:
            d = self.dev
            first = d.dccm_state() != 'IN' and not d.interlock.is_open('dccm_insert')
        except Exception as e:
            print(f"FAIL dccm_in: {type(e).__name__}: {e}")
            return None
        if first and str(self._ask("DG1/DG2 YAGs out and ACR told the DCCM goes in (it serves every HXR hutch)? "
                                   "Type yes: ")).strip().lower() != 'yes':
            print("dccm_in: not confirmed")
            return None
        try:
            out = rq.insert_dccm(d, timeout=timeout, first_use=first)
        except Exception as e:
            print(f"FAIL dccm_in: {type(e).__name__}: {e}")
            return None
        if first and out.get('state_in'):
            rec = dict(passed=True, t_utc=d.clock.iso(), shift_id=self.shift_id)
            d.interlock.open_lock('dccm_insert', rec)
            fu = dict(self.session_values.get('_first_use') or {})
            fu['dccm_insert'] = rec
            self._save({'_first_use': fu})
        self.log(f"DCCM {'IN' if out.get('state_in') else 'NOT IN'} (insert sent: {out.get('sent_insert')}); MFX "
                 f"attenuator {out.get('att_mfx_before')} -> {out.get('att_mfx_after')}"
                 + (f"; {out.get('reason')}" if out.get('reason') else ''))
        mv = None
        if out.get('state_in') and e_eV is not None:
            try:
                mv = basic.dccm_from_below(d, float(e_eV) - sase_dccm.dccm_offset(self))
                self.log(f"DCCM at {mv.get('rbv_eV', float('nan')):.2f} eV (PLC) for {float(e_eV):.2f} eV true")
            except BaseException as e:
                self.log(f"DCCM move to {float(e_eV):.2f} eV true FAILED ({type(e).__name__}: {e}): x.goto(E) to retry")
                if isinstance(e, KeyboardInterrupt):
                    raise
        return dict(out, move=mv)

    def dccm_out(self, att_t=1e-2, timeout=60.0):
        """Remove the DCCM: the MFX attenuator first goes to min(present, att_t) (D59, never raised), then the
        removal and a poll for OUT. Asks to confirm (YAGs out, ACR told)."""
        if float(att_t) > 1e-2:
            print(f"dccm_out: att_t={att_t:g} refused: the attenuator must be at <= 1e-2 before the DCCM comes out (D59)")
            return None
        try:
            d = self.dev
            st = d.dccm_state()
        except Exception as e:
            print(f"FAIL dccm_out: {type(e).__name__}: {e}")
            return None
        if st == 'OUT':
            print("dccm_out: the DCCM is already OUT")
            return None
        if str(self._ask("DG1/DG2 YAGs out and ACR told the DCCM comes out? Type yes: ")).strip().lower() != 'yes':
            print("dccm_out: not confirmed")
            return None
        try:
            out = rq.remove_dccm(d, att_t=att_t, timeout=timeout)
        except Exception as e:
            print(f"FAIL dccm_out: {type(e).__name__}: {e}")
            return None
        self.log(f"DCCM {'OUT' if out.get('passed') else 'removal FAILED'}; MFX attenuator {out.get('att_before')} -> "
                 f"{out.get('att_after')}" + (f"; {out.get('reason')}" if out.get('reason') else ''))
        return out

    # ---- scans --------------------------------------------------------------------------------------------------
    def overlap(self, half=None, step=0.5, read_s=1.0, monitor=None, record=True, **kw):
        """Vernier (SET1) over the DCCM at a fixed DCCM energy (DCCM IN): monitor / GD against SET1. Seeded beam: the
        line peak; SASE: the band centre from the half-maximum crossings (half defaults to 20 eV, step 1 eV). SET1 is
        left at the peak / centre and the follow offset SET1 - DCCM is stored (x.goto, basic_xanes, x.xanes use it).
        monitor: 'dg1' (default), 'dg2' or 'hxx' (the HXX IPM, upstream of the hutch). One DAQ run (record=True)."""
        return self._run('overlap', basic.overlap, half=half, step=step, read_s=read_s, monitor=monitor, record=record, **kw)

    def sase_scan(self, half=30.0, step=2.0, read_s=1.0, centre=None, record=True, apply=False, **kw):
        """DCCM over the top of the SASE (DCCM IN, SET1 fixed): SASE centre and FWHM; apply=True sets the follow offset.
        track='th'/'all': the XRT follows the DCCM; tfs=True: the TFS stage keeps the focus (both off by default)."""
        return self._run('sase_scan', sase_dccm.sase_scan, half=half, step=step, read_s=read_s, centre=centre,
                         record=record, apply=apply, **kw)

    def rowland_scan(self, half=1.0, step=0.05, dwell=1.0, centre=None, record=True, set_peak=True, **kw):
        """Rowland C6 pitch scan, peak set or back. Signal: the K-alpha line found on epix100_0 inside cols 60-240
        (cols=, roi_rows=) of the recorded run, minus side bands, / DG1, analysed on S3DF over ssh after the scan
        (user=; asked if not set); cols=None: the AMI export. A peak that is set is recorded for the present sample
        (x.status, x.next): scan on every sample in place, and again after the DCCM goes in or out or the jet moves."""
        r = self._run('rowland_scan', basic.rowland_scan, half=half, step=step, dwell=dwell, centre=centre,
                      record=record, set_peak=set_peak, **kw)
        self._rowland_record(r)
        return r

    def _rowland_record(self, r):
        """Save a set peak of x.rowland_scan for the present sample (this shift's session file) and log it."""
        if not r or r.get('peak') is None or r.get('target') != r.get('peak') or r.get('edge') or r.get('outside') \
                or r.get('motor') not in (None, self.profile.rowland_motors['tilt']):
            return None
        smp = sase_dccm._sample(self) or 'NOT SET'
        st = energy = None
        try:
            d = self.dev
            st = d.dccm_state()
            if st == 'IN':
                energy = float(d.dccm_setpoint_eV()) + sase_dccm.dccm_offset(self)
            else:
                energy = float(rq.VernierRequest(d, d.clock).get()) + float(getattr(self.profile, 'pink_sase_minus_set1_eV', 2.5) or 0.0)
        except Exception:
            pass
        rows = r.get('rows') or []
        at = min(rows, key=lambda q: abs(q['pos'] - r['peak'])) if rows else {}
        rec = dict(sample=smp, pitch=float(r['peak']), fwhm=(round(float(r['fwhm']), 3) if r.get('fwhm') else None),
                   run=r.get('run'), t=time.strftime('%Y-%m-%d %H:%M:%S'), dccm=st,
                   energy_eV=(round(energy, 1) if energy is not None else None),
                   line_row=(round(float(at.get('row')), 1) if at and at.get('row') == at.get('row') else None),
                   line_col=(round(float(at.get('col')), 1) if at and at.get('col') == at.get('col') else None))
        recs = _rowland_records(self)
        recs[smp] = rec
        self._save({'_rowland': recs})
        self.log(f"ROWLAND sample {smp}: C6 pitch {rec['pitch']:.3f} deg at the K-alpha maximum (FWHM {rec['fwhm'] or '?'} deg, "
                 f"run {rec['run']}, DCCM {st}, {rec['energy_eV'] or '?'} eV; line row {rec['line_row']} col {rec['line_col']})")
        return rec

    def rowland_check(self, half=0.16, step=0.02, dwell=3.0, tol=ROWLAND_TOL_DEG, min_contrast=1.2, **kw):
        """Short Rowland pitch scan around the pitch in use (default +-0.16 deg in 0.02, 3 s, about 1.5 min plus the
        analysis): the peak is set and the move from the pitch in use is logged; a move above `tol` (0.02 deg, about
        0.4 eV of K-alpha) means the jet or the beam moved since the last scan. Run it after a sample change, after
        x.dccm_in / x.dccm_out and after any jet re-alignment; use x.rowland_scan(half=0.3, ...) when the peak is at the
        edge of the check. min_contrast is lower than the scan's 1.5 because the window sits on the peak."""
        rec0, pitch0, _ = rowland_state(self)
        r = self.rowland_scan(half=half, step=step, dwell=dwell, set_peak=True, min_contrast=min_contrast, **kw)
        if not r:
            return None
        start = r.get('start', pitch0)
        if r.get('peak') is None:
            self.log(f"rowland_check: no peak within +-{half:g} deg of {start:.3f}: pitch back; x.rowland_scan(half=0.3, step=0.02, dwell=3) (coarse: half=1.0, step=0.05)")
        elif r.get('edge'):
            self.log(f"rowland_check: the maximum is at the edge of the +-{half:g} deg window: pitch back at {start:.3f}; x.rowland_scan(half=0.3, step=0.02, dwell=3)")
        else:
            dq = float(r['peak']) - float(start)
            verdict = 'OK' if abs(dq) <= float(tol) else 'MOVED (the jet or the beam moved since the last scan; the production ROI rows may have moved too)'
            self.log(f"rowland_check: K-alpha maximum {dq:+.3f} deg from the pitch in use ({start:.3f} -> {float(r['peak']):.3f}, "
                     f"about {dq / 0.0546:+.1f} eV; tolerance {float(tol):g}): {verdict}")
        return r

    def rowland_set(self, pitch, **kw):
        """Rowland C6 pitch to `pitch` from below (inside the pitch window), e.g. a peak analysed by hand; logged."""
        return self._run('rowland_set', basic.rowland_set, pitch, **kw)

    def seer_scan(self, axis='y', half=1.0, step=0.1, dwell=2.0, centre=None, record=True, set_peak=True, **kw):
        """SEER stage alignment scan (axis 'y' / 'z' or motor=) on the AMI export seer_frame (mfx_jet_min_seer.fc)."""
        return self._run('seer_scan', basic.seer_scan, axis=axis, half=half, step=step, dwell=dwell, centre=centre,
                         record=record, set_peak=set_peak, **kw)

    def stochastic(self, e_lo=7100.0, e_hi=7165.0, step=5.0, dwell=10.0, runs=1, minutes=8.0, order='triangle', **kw):
        """Stochastic XANES, DCCM OUT: SET1 walked so the SASE centre sweeps e_lo..e_hi (true eV) in step, dwell s per
        point (triangle: up and down), in `runs` recorded runs of <= minutes; SET1 back at the end. gain=, offset=;
        track='th'/'all': the XRT follows the SASE (off by default)."""
        return self._run('stochastic', sase_dccm.stochastic, e_lo=e_lo, e_hi=e_hi, step=step, dwell=dwell, runs=runs,
                         minutes=minutes, order=order, **kw)

    def stochastic_fixed(self, seconds=480.0, runs=1, e=None, label='', **kw):
        """Basic stochastic XANES, DCCM OUT, nothing moves: runs of `seconds` (<= 8.5 min) at the present SET1, or at
        the SET1 for a SASE centre e (true eV) first."""
        return self._run('stochastic_fixed', sase_dccm.stochastic_fixed, seconds=seconds, runs=runs, e=e, label=label,
                         **kw)

    def static(self, seconds=60.0, label='', n=1, record=True):
        """n recorded runs of `seconds` with nothing moving (blanks, references, waits while ACR tunes); < 8.5 min."""
        return self._run('static', shift3.static, seconds=seconds, label=label, n=n, record=record)

    def xanes(self, grid='heme', dwell=9.0, cycles=1, tfs=False, track=None, **kw):
        """Mono XANES (DCCM IN): `cycles` runs over a named grid ('heme' 42 points 7100-7165 eV, 'heme_dichroic' 16;
        x.grids()) or a list; each run refused over 8.5 min; tfs=True TFS tracking, track='th' XRT tracking (both
        off by default); sase_every=k re-measures the follow offset every k cycles; parks at the grid centre."""
        return self._run('xanes', sase_dccm.xanes, grid=grid, dwell=dwell, cycles=cycles, tfs=tfs, track=track, **kw)

    def grids(self, dwell=9.0):
        """The named XANES grids: points, range, run length at `dwell` (with and without TFS tracking)."""
        return sase_dccm.grids(self, dwell=dwell)

    def basic_xanes(self, grid=None, dwell=3.0, record=True, dccm=None, track=None, e_ref=None, seed_follow=True,
                    check_beam=True, tfs=None, tfs_clamp=False):
        """One recorded run over an energy grid (true eV): DCCM IN: DCCM + SET1 (follow offset); DCCM OUT: SET1 only."""
        return self._run('basic_xanes', basic.basic_xanes, grid=grid, dwell=dwell, record=record, dccm=dccm,
                         track=track, e_ref=e_ref, seed_follow=seed_follow, check_beam=check_beam, tfs=tfs,
                         tfs_clamp=tfs_clamp)

    # ---- XRT spectrometer -----------------------------------------------------------------------------------------
    def xrt_where(self):
        """XRT axes now, the reference / map check (read only)."""
        return self._run('xrt_where', basic.xrt_where)

    def xrt_set_reference(self, energy, reason='centred by hand'):
        """Store the present XRT position as the reference, centred at energy (true eV)."""
        return self._run('xrt_set_reference', basic.xrt_set_reference, energy, reason=reason)

    def xrt_set_map(self, e0, px0, disp=0.05793, source=''):
        """Store the pixel map E = e0 + disp (px - px0) for the present XRT position (e.g. Fe edge px = 7111.2 eV)."""
        return self._run('xrt_set_map', basic.xrt_set_map, e0, px0, disp=disp, source=source)

    def xrt_energy(self, px):
        """True energy of XRT pixel(s) from the stored map (warns if the arm moved since)."""
        return self._run('xrt_energy', basic.xrt_energy, px)

    def xrt_goto_guess(self, e_eV=7120.0, offset_deg=None, move=True):
        """XRT to the GUI position for e_eV (SET1 energy) with the crystal offset (profile: -1.818 deg, 12-12)."""
        return self._run('xrt_goto_guess', shift3.xrt_goto_guess, e_eV, offset_deg=offset_deg, move=move)

    def xrt_rock(self, half=0.15, step=0.01, dwell=1.0, axis='th', set_peak=True):
        """XRT crystal rock (Zyla total / GD), peak set from below; SL1L0 at 25 um by hand first."""
        return self._run('xrt_rock', shift3.xrt_rock, half=half, step=step, dwell=dwell, axis=axis, set_peak=set_peak)

    def xrt_calibrate_foil(self, frames=100, apply=True):
        """Pink Fe-foil XRT map (DCCM OUT; filter wheel waits up to 8 min). Note: it overwrites the session crystal
        offset with the foil-implied one; x.profile_set(xrt_crystal_offset_deg=...) keeps a hand value."""
        return self._run('xrt_calibrate_foil', shift3.xrt_calibrate_foil, frames=frames, apply=apply)

    def xrt_calibrate(self, e_eV=7120.0, offset_deg=None, rock=True, recentre_tol_eV=100.0, frames=100,
                      set1_foil=7115.0):
        """Whole pink XRT calibration (guess, [op] slits, rock, [op] open, foil); the old th re-centre is off."""
        return self._run('xrt_calibrate', shift3.xrt_calibrate, e_eV=e_eV, offset_deg=offset_deg, rock=rock,
                         recentre_tol_eV=recentre_tol_eV, frames=frames, set1_foil=set1_foil)

    def xrt_foil_scan(self, grid=None, dwell=2.0, tfs=None):
        """DCCM-in XRT Fe-foil runs (foil out, then in) for the DCCM offset offline (offline/xrt_foil_fine.py); the XRT
        never moves; tfs=True: the TFS stage follows the energy."""
        return self._run('xrt_foil_scan', basic.xrt_foil_scan, grid=grid, dwell=dwell, tfs=tfs)

    # ---- transfocator ----------------------------------------------------------------------------------------------
    def tfs_anchor(self, e_eV, z_mm=None):
        """This shift's best focus on the sample (true eV, stage mm; z_mm None = stage now): anchors the 750 track."""
        return self._run('tfs_anchor', basic.tfs_anchor, e_eV, z_mm=z_mm)

    def tfs_where(self, e_eV=None):
        """TFS stage now and the tracked target at e_eV (true eV; default SET1: give e_eV with the DCCM in)."""
        return self._run('tfs_where', basic.tfs_where, e_eV=e_eV)


_METHODS = ('next', 'status', 'help', 'log', 'set_sample', 'profile_set', 'set_dccm_offset', 'set_follow', 'vernier_check',
            'goto', 'dccm_in', 'dccm_out', 'overlap', 'sase_scan', 'rowland_scan', 'rowland_check', 'rowland_set', 'seer_scan', 'stochastic',
            'stochastic_fixed', 'xanes', 'grids', 'static', 'basic_xanes',
            'xrt_where', 'xrt_set_reference', 'xrt_set_map', 'xrt_energy', 'xrt_goto_guess', 'xrt_rock',
            'xrt_calibrate_foil', 'xrt_calibrate', 'xrt_foil_scan', 'tfs_anchor', 'tfs_where')
