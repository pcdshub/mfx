"""
Experiment mfx102094727 (proposal 1020947): seeded DCCM Fe K-edge HERFD XAS.

Shifts (D73): 2026-12-04 18:00 - 12-05 06:00 (night, seeding deadline 00:00);
12-06 and 12-11 06:00-18:00 (ASSUMED). Plan: 01_experiment_plan_20261204 (printed);
the operator API below is fixed by 02_experiment_file_spec.md section 5.

hutch-python loads this file when mfx102094727 is the active experiment and
exposes the User instance as `x`. By hand in mfx3, from the repo root on the
branch 1020947-seeded-xas:

    exec(open('experiments/102094727.py').read()); x = User()

Start with x.help(), x.status(), x.checklist_pre(), x.dry_run().

This file is thin: every method delegates to mfx.seeded_xas.steps and catches
every exception (it prints `FAIL <reason>` and never kills the session). Live
devices are built on first use; on a machine without EPICS / hutch-python
User() still loads and x.dry_run() runs on simulated devices.
"""
import getpass
import logging
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

from mfx.seeded_xas import calib, steps
from mfx.seeded_xas import amiconst
from mfx.seeded_xas.calib import GuardError, StaleCalibration, CalibError
from mfx.seeded_xas.profile import MFX_PROFILE
from mfx.seeded_xas.steps import (StepError, StepResult, XANES_K_CENTER_EV, E1_STATE_S,  # noqa: F401
                                  S7_HALF_EV, S7_STEP_EV, S7_READ_S, S4_DWELL_S, D1_ENERGIES_EV,
                                  D1_DWELL_S, D3_ENERGIES_EV, S6_GRID_EV, S6_DWELL_S, S8_ENERGY_EV,
                                  S8_RUN_S, SEER_CHECK_S, SUBSCAN_WIDE_HALF_EV, LENS_AB_EV,
                                  S2_ENERGIES_EV, S5_ENERGIES_EV, REFERENCE_EDGE_EV)

logger = logging.getLogger(__name__)

# ---- 4.1 shift identity -------------------------------------------------------
EXP = 'mfx102094727'                      # D73
BRANCH = '1020947-seeded-xas'
# shift_id -> (start, end), local time US/Pacific. 12/4 night DECIDED (D73);
# day shifts ASSUMED (D73). Wrong hours are fixed here, never by moving the deadline.
SHIFTS = {
    '20261204N': ('2026-12-04 18:00', '2026-12-05 06:00'),   # DECIDED (D73), deadline 00:00
    '20261206D': ('2026-12-06 06:00', '2026-12-06 18:00'),   # ASSUMED
    '20261211D': ('2026-12-11 06:00', '2026-12-11 18:00'),   # ASSUMED
}
SEEDING_DEADLINE_H = 6.0                  # D31
TEST_ID_WARN_H = 6.0                      # loud TEST-id line from shift start - 6 h (review MINOR 1)


def test_id_warning(shift_id, now=None):
    """Loud line when a TEST id is active within TEST_ID_WARN_H hours before a SHIFTS start
    (e.g. 2026-12-04 12:00-18:00 for 20261204N): every first_use and protected write is refused
    under a TEST id. Never switches the id itself. None otherwise."""
    import datetime as _dt
    if not calib.is_test_id(shift_id):
        return None
    t = calib.to_local(time.time() if now is None else now)
    for sid in sorted(SHIFTS):
        a, _ = calib.shift_window(sid, SHIFTS)
        if a - _dt.timedelta(hours=TEST_ID_WARN_H) <= t < a:
            bar = '!' * 78
            return (f"\033[1;31m{bar}\n!!! TEST shift id {shift_id} is active, shift {sid} starts "
                    f"{a:%m-%d %H:%M}: every first_use and protected write is REFUSED.\n!!! Run "
                    f"x.set_shift('{sid}') now (not switched automatically).\n{bar}\033[0m")
    return None
FULL_SUBSCAN_ONLY_SHIFTS = ('20261204N',)  # D15 (N5)
REPO = Path(__file__).resolve().parent.parent if '__file__' in globals() else Path.cwd()

_PROC = {
    'first_use': """First use (12/4, after phase P, SASE through the DCCM; D42, D74, D76):
  x.first_use_dccm_insert()   DG1/DG2 YAGs out; inserts with the pink attenuation still in; att -> 1 at IN
  x.dccm_test()               DCCM energy +20 eV and back (VERDICT MOVED)
  x.first_use_vernier()       SET1 +1 eV and back
  x.first_use_k(acr_list=(lo, hi, step, k_max))   one K request to SET2 + 0.5 eV (AO805 toggles)
  x.first_use_seed()          only if SET3 exists (not on 12/4)""",
    'P': """Phase P, pink beam, DCCM OUT (D6, D74, D77):
  x.e1_pink_foil()            XRT parked at 7122.5 eV, Fe foil out/in/out/in, att=1 (D71); Zyla max recorded (D66)
  x.set_sample('ip_foil'); x.rowland_align()     pink may be attenuated by the operator (D70)
  x.s3_crl_align((4, 5, 6), test=True)          ~20 min pink CRL test (Amine Lamouchi, slimbark); ends lenses out
  x.blade11_watch(15)         read only, right after one lens y move: does blade 11 come out by itself (D78)?
                              if it stays IN: PI ruling, then x.s3_crl_align((4,5,6), blade11_restore=True, reason=...)""",
    'S': """Phase S, pure SASE, DCCM in:
  x.dccm_in(); x.beam_mode('sase')
  x.s7_k_offset(); x.cal_accept('k_offset')
  x.s4_dccm_foil(); x.cal_accept('dccm_offset')   (norm='inout' fallback; wide: segments=((7070, 7160, 1.0),))
  x.set_sample('none'); x.s6_spec_maps(); x.cal_accept('xrt_map')
  x.d1_sase(); x.cal_accept('d1_sase')            then tell ACR: start seeding (D74)""",
    'W': """Phase W, any mono beam while ACR sets up seeding (no attenuator with the DCCM IN, D70):
  x.s1_crosshairs(); x.cal_accept('trajectory_s1')
  x.s2_dccm_walk()            (7085, 7160, 7122) eV in that order (D62); x.cal_accept('trajectory_s2')
  x.s3_crl_align((4, 5, 6))   alignment of record, DCCM IN, pulse-picker-only beam block (D75); x.cal_accept('lenses')
                              (blade11_restore=True, reason='<PI ruling>' if blade 11 does not come out by itself)
  x.s9_focus((4, 5, 6)); x.cal_accept('focus')
  x.s10_seer_align() ... x.s10_seer_align(done=True); x.cal_accept('seer_positions')
  x.s5_xrt_position(); x.cal_accept('xrt_position')
  x.s6_spec_maps() again for the SEER map if SASE is still there (D77)
  x.set_sample('ip_foil'); x.s8_lag_test()
  jet setup; SASE production filler: x.procedure('sase')""",
    'seer': """SEER (Ge(620) only, D46): x.seer_check() one check run; x.seer_save(tag); x.seer_restore(tag)
  (pulse picker CLOSED, typed yes, Parker stages only, <= 0.5 mm steps). Earlier positions are a starting guess (D5).""",
    'D': """Phase D, seeded beam:
  x.beam_mode('seeded'); x.s1_check(); x.cal_accept('trajectory_s1_seeded')
  x.d1_seeded(); x.cal_accept('d1_seeded')       (ratio < 1.5: call ACR; before the seeding deadline)
  x.d3_subscan_map(); x.cal_accept('subscan_map')
  x.set_sample('ip_foil'); x.acceptance(); (shift lead confirms AMI/ARP) x.cal_accept('acceptance')
  x.acceptance(); x.repeatability(); x.cal_accept('repeatability')   (map mode stays off on 12/4)
  x.set_sample('ferricyanide'); x.xanes(n)""",
    'ladder': """Subscan ladder (D14): x.subscan_mode(level, reason)
  0 HXX:DG1 / GD by CA (default)   1 DG1 or DG2 (x.set_throughput_monitor(name))
  2 AMI-driven (profile ami_subscan_* PVs)   3 subscan map, no subscans (accepted map)   4 SASE (x.beam_mode('sase'))""",
    'map': """Map mode (D15): needs x.repeatability() passed and accepted this shift; sentinels 7100/7117/7140 eV;
  a miss > 0.2 eV turns it off. 12/4 runs full subscan on every scan (x.map_mode(True, reason, force=True) only by PI ruling).""",
    'sase': """SASE production (D22, D31): x.beam_mode('sase'); x.set_sample('ip_foil'); x.acceptance(mode='sase');
  x.cal_accept('acceptance_sase'); x.set_sample('ferricyanide'); x.sase_xanes(n).
  Seeding deadline (shift end - 6 h; 00:00 on 12/4): if seeded beam is not ready, SASE production for the rest of the shift.""",
    'end': """End of shift (D56): x.solvent_blank() (once per shift), x.set_sample('ip_foil'), x.acceptance(when='end'),
  x.s4_dccm_foil(when='end') (S4e), x.end_of_shift(), x.checklist_post(). No E1 or S7 repeat.""",
    'pink': """DCCM out for troubleshooting: x.dccm_out(reason='...') (between scans; lowers the MFX attenuator to
  1e-2 before the removal). Back: x.dccm_in() (inserts with that attenuation, att -> 1 at IN, D76), then x.s1_check().""",
    'k_manual': """K by hand (first_use_k failed, D52): ACR sets the K that the method prints; the K-writing method runs
  with force=True, reason='k_manual ...', waits for your 'yes', checks SET2 and AO805, tags the run k_manual.""",
    'lens_ab': """x.lens_ab(): withdrawn (D79): no prefocus lens, TFS interlock active. Always refuses.""",
    'xrt': """XRT: E1 parks the arm at 7122.5 eV; it stays parked for every XANES (D44). x.s5_xrt_position() asks before a re-park.""",
    'tfs': """TFS: 12/4 lenses 04,05,06, no prefocus (D28); stage at the S9 waist for a whole scan (D50).
  lens_minder in a second mfx3 session only with tfs.transfocator.PP_BLOCK True (D75): tfs.lens_minder(lenses=(4, 5, 6)).""",
}

_CHECK_PRE = """Pre-shift checklist (short form of plan section 2):
 [ ] branch 1020947-seeded-xas checked out, commit noted; mfxenv pcds-6.0.1 / py312; /dev pcdsdevices v11.2.0
 [ ] fallback environment only by the D57 rule (shift lead, logged)
 [ ] x.status() clean; shift id 20261204N (else x.set_shift('20261204N')); deadline 00:00 shown
 [ ] OPEN parameters: IP camera Inline_Alvium = MFX:ALV:09 (scale px only), Rowland C6 motors MFX:SPEC:C6:X/ROT/TILT
 [ ] XRT filter wheel STEP:XRT1:446:MOTR.RBV read; Fe foil / out angles known (deg): x.profile_set(xrt_fe_foil_position=<deg>, xrt_foil_out_position=<deg>)
 [ ] DG1/DG2 monitor PVs MFX:DG?:W8:01:SUM live (D24 question to the PI)
 [ ] results folder writable (x.status() prints which candidate is used); kinit
 [ ] x.dry_run() PASS
 [ ] epicsArch aliases (D36) present; Tier 1 table done (CA rates: subscan level 0, OPEN 6)
 [ ] ACR list sent; girder dead band ~1 um asked (D16)
 [ ] IP camera colour mode (compat 2.2); DG1/DG2 YAGs out before the first DCCM insertion (pink attenuation stays in, D76)
 [ ] lens_minder ready in a second session only with the D75 block on the branch (PP_BLOCK), else not with the DCCM IN
 [ ] SEER: Kapton flag (shutter 4) control, epix100 in the partition; S3DF queue (OPEN 9)
 [ ] dark runs: Jungfrau 16M (pulse picker closed), epix100, Zyla dark; each x.log('DARK <detector> run <n>')
 [ ] AMI constants mirror path (optional): x.profile_set(ami_constants_mirror='/sdf/home/m/mfxopr/seeded_xas/ami_constants_current.json')"""

_CHECK_POST = """Post-shift checklist:
 [ ] x.end_of_shift() wrote the final calibration JSON (validator clean)
 [ ] lens_minder stopped (Ctrl+C)
 [ ] DCCM and XRT state for the next user (ask ACR); Kapton flag state
 [ ] points records, subscan logs, step files and alignment zips under results/shift_<id>/"""

_HELP = """mfx102094727 seeded DCCM XAS. Methods in shift order (x.procedure(block) for the steps):
 overview   x.help() x.status() x.set_shift(id) x.procedure(block) x.checklist_pre() x.checklist_post()
            x.dry_run(scenario='nominal') x.cal_show(name=None, ami=False) x.cal_accept(name, source='live')
            x.log(note)   ('DARK <det> run <n>', 'LAG <mon> <lag> run <n>')
 first use  x.first_use_dccm_insert() x.dccm_test() x.first_use_vernier() x.first_use_k(acr_list=...) x.first_use_seed()
 settings   x.set_monitor(i0='DG2') x.set_throughput_monitor(name) x.seed_control(mode) x.subscan_mode(level, reason)
            x.map_mode(on, reason) x.beam_mode('seeded'|'sase') x.set_sample(name)
 phase P    x.e1_pink_foil(att=1) x.rowland_align() x.s3_crl_align((4, 5, 6), test=True) x.blade11_watch(15)
 phase S    x.dccm_in() x.dccm_out(reason=...) x.s7_k_offset() x.s4_dccm_foil() x.s6_spec_maps() x.d1_sase()
 phase W    x.s1_crosshairs() x.s2_dccm_walk() x.s3_crl_align((4, 5, 6)) x.s9_focus((4, 5, 6)) x.s10_seer_align()
            x.s5_xrt_position() x.s8_lag_test() x.acceptance(mode='sase') x.sase_xanes(n)
 SEER       x.seer_check() x.seer_save(tag) x.seer_restore(tag)
 goto       x.goto(E)  DCCM to E - offset, SET1 to DCCM + seed offset (true energy E)
 overlap    x.overlap(half=5, step=0.5)  SET1 scan over the fixed DCCM, sets SET1 to the peak
 basic      x.basic_xanes(grid=None, dwell=3, track=None|'th'|'all', tfs=None|True|False)  51 points, no guards, DCCM in or out
 rowland    x.rowland_scan(half=1.0, step=0.05, dwell=1.0)  C6 pitch scan around the present pitch, peak, set
 sample     x.sample_change(name)  set sample, K-alpha (Rowland) pitch scan at the emission energy, overlap
 fine       x.fine_xanes(cycles=6, dwell=4.0, tfs=None)  ferricyanide A+B in ONE run per cycle (~70 pts), overlap first
 TFS        x.tfs_anchor(E, z=None) after the focus scan; x.tfs_where(E); scans tfs=True (or profile_set(tfs_track_scans=True))
 XRT cal    x.xrt_calibrate(7120)  (pink: best guess; the code closes the FEE slits sl1l0 -> rock -> puts them
            back -> Fe foil -> map, which follows tth); parts: x.xrt_goto_guess(E) x.xrt_rock(slit_mm=0)
            x.xrt_calibrate_foil(); x.xrt_line() where the beam is (read only); x.fee_slits() widths, x.fee_slits(mm)
 seeding    x.seed_quality(label='sase') once with SASE, then x.seed_quality() while ACR tunes (DCCM out; posts to the eLog, elog=False prints only)
 static     x.static(seconds=60, label='', n=1)  recorded run(s), nothing moves; DG1/GD + setpoints + eLog
 shift 3    x.seed_check()  crystal/chicane vs 12-06; x.ab_compare()  seeded vs SASE through the DCCM (ACR switches)
            x.exafs_plan(k_max=8) / x.exafs()  EXAFS in K segments (stretch goal); the code writes K (SET2) per segment
 XRT        x.xrt_where() x.xrt_set_reference(E) x.xrt_center(E, move=True) x.xrt_set_map(e0, px0) x.xrt_energy(px)
            x.xrt_foil_scan()  Fe foil out/in fine scan on the XRT (DCCM in; OK during a hutch access)
 phase D    x.s1_check() x.d1_seeded() x.d3_subscan_map() x.acceptance() x.repeatability() x.xanes(n, k_request=None)
 end        x.solvent_blank() x.acceptance(when='end') x.s4_dccm_foil(when='end') x.end_of_shift()
 lens A/B   x.lens_ab()  (withdrawn, D79: no prefocus)
 extra      x.profile_set(field=value)  Tier 1 profile fills on shift (logged)
AMI constants mirror (default None): x.profile_set(ami_constants_mirror='/sdf/home/m/mfxopr/seeded_xas/ami_constants_current.json')
  (mfxopr must mkdir /sdf/home/m/mfxopr/seeded_xas first; AMI nodes read /sdf/home/m/mfxopr)"""


def _git(*args):
    try:
        return subprocess.run(['git', '-C', str(REPO)] + list(args), capture_output=True, text=True,
                              timeout=3).stdout.strip()
    except Exception:
        return '?'


def _pick_results_root(profile, shift_id):
    """First writable candidate root (probe: mkdir shift_<id> + a probe file)."""
    errs = []
    for root in profile.results_roots():
        d = root / f"shift_{shift_id}"
        try:
            d.mkdir(parents=True, exist_ok=True)
            pr = d / '.write_probe'
            pr.write_text('ok')
            pr.unlink()
            return root, errs
        except OSError as e:
            errs.append(f"{root}: {type(e).__name__}")
    raise OSError("no writable results root: " + '; '.join(errs))


class User:
    """Seeded DCCM XAS, mfx102094727. x.help() lists the methods."""

    def __init__(self, live=True, results_root=None, shift_id=None, profile=None, ask=None, devices=None):
        self.profile = profile or (devices.profile if devices is not None else MFX_PROFILE)
        self._base_profile = self.profile     # session values of a shift are applied on top of this
        self._live = bool(live)
        self._ask = ask or input
        self._dev = devices          # tests inject Devices.simulated(...); live devices are built lazily
        self._dev_error = None
        self._sess = None
        self._explicit_shift = shift_id is not None
        self.shift_id = shift_id or calib.current_shift(time.time(), SHIFTS)
        self._root_forced = results_root
        self._open_record()
        self.code = dict(branch=_git('rev-parse', '--abbrev-ref', 'HEAD'), commit=_git('rev-parse', '--short', 'HEAD'))
        self.watch = None
        try:
            self.watch = amiconst.RefJumpWatch.for_record(self.writer).start()
        except Exception as e:
            print(f"WARNING RefJumpWatch not started: {e!r}")
        print(f"mfx102094727 seeded XAS: shift {self.shift_id}, results {self.results_root}"
              f"{'  (fallback candidate)' if self.results_fallback else ''}; x.help()")
        if calib.is_test_id(self.shift_id):
            hint = calib.upcoming_shift_hint(time.time(), SHIFTS)
            if hint:
                print(f"TEST shift id: run {hint}")
            loud = test_id_warning(self.shift_id)
            if loud:
                print(loud)

    # ---- plumbing -----------------------------------------------------------
    def _open_record(self):
        if self._root_forced is not None:
            root = Path(self._root_forced)
            (root / f"shift_{self.shift_id}").mkdir(parents=True, exist_ok=True)
        else:
            root, _ = _pick_results_root(self.profile, self.shift_id)
        self.results_root = root
        self.results_fallback = self._root_forced is None and root != self.profile.results_roots()[0]
        self.shift_dir = root / f"shift_{self.shift_id}"
        self.rec = calib.CalibrationRecord.open(self.shift_dir, self.shift_id, post=self._post)
        self.rec.extra_fragment_dirs = self.profile.fragment_dirs(self.shift_id)
        self.settings = self.rec.restore_settings()
        self.writer = amiconst.AmiConstWriter.for_profile(
            self.profile, lambda: self.rec, lambda: self.settings, post=self._post,
            scan_running_fn=lambda: bool(self._sess is not None and self._sess.engine.running))
        self.rec.on_ami_trigger = self.writer.request
        self._restore_session_values()
        try:
            self.profile.to_json(self.shift_dir / self.profile.hutch_json_name())
        except Exception as e:
            print(f"WARNING hutch json: {e!r}")
        self.writer.request('User()')

    SESSION_FILE = 'session_values.json'

    def _restore_session_values(self):
        """Profile values set on THIS shift with x.profile_set (seed offset, XRT reference/map, TFS anchor, AMI
        export, ...) come back after an mfx3 restart. Per shift folder: nothing carries over between shifts."""
        import json
        self.session_values = {}
        f = self.shift_dir / self.SESSION_FILE
        if not f.exists():
            return
        try:
            vals = json.loads(f.read_text())
        except Exception as e:
            print(f"WARNING {f} unreadable ({e!r}); session values not restored")
            return
        ok, bad = {}, []
        for k, v in vals.items():
            try:
                self.profile.section_of(k)
            except Exception:
                bad.append(k)
                continue
            ok[k] = tuple(tuple(i) if isinstance(i, list) else i for i in v) if isinstance(v, list) else v
        try:
            self.profile = self.profile.with_changes(**ok)
        except Exception as e:
            print(f"WARNING session values not restored ({e!r})")
            return
        self.session_values = dict(vals)
        if self._dev is not None:
            self._dev.profile = self.profile
        if 'ami_constants_mirror' in ok:
            self.writer.mirror = ok['ami_constants_mirror']
        print(f"restored this shift's values ({f.name}): " + ', '.join(f"{k}={v}" for k, v in ok.items())
              + (f"; unknown fields ignored: {bad}" if bad else ''))

    def _save_session_values(self, fields):
        import json
        def js(v):
            return [js(i) for i in v] if isinstance(v, (tuple, list)) else v
        self.session_values = dict(getattr(self, 'session_values', {}) or {})
        self.session_values.update({k: js(v) for k, v in fields.items()})
        try:
            (self.shift_dir / self.SESSION_FILE).write_text(json.dumps(self.session_values, indent=1))
        except Exception as e:
            print(f"WARNING session values not saved ({e!r}): they will be lost at an mfx3 restart")

    def _post(self, msg, tag=None, run=None, quiet=False):
        """eLog post; returns None when posted, else the reason. Works before live devices are built."""
        if self._dev is not None:
            return self._dev.post(msg, tag=tag, run=run, quiet=quiet)
        if not quiet:
            print(msg)
        try:
            from mfx.seeded_xas.devices import post_elog
            tags = self.profile.elog_tag if not tag else f"{self.profile.elog_tag},{tag}"
            post_elog(msg, tags=tags, run=run)
            return None
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            print(f"WARNING eLog post failed ({err}); the note is in the calibration record only")
            return err

    def _shift_active(self):
        if not calib.TIME_GUARDS:
            return True                       # PI 12-04: writes are never refused by time of day
        if calib.is_test_id(self.shift_id):
            return False
        return self._explicit_shift or calib.current_shift(time.time(), SHIFTS) == self.shift_id

    @property
    def dev(self):
        """Live devices, built on first use (lazy; hutch-python / EPICS needed)."""
        if self._dev is None:
            if not self._live:
                raise StepError("this User was built with live=False: no live devices (x.dry_run() only)")
            from mfx.seeded_xas.devices import Devices
            try:
                self._dev = Devices.from_profile(self.profile, live=True, shift_active=self._shift_active)
            except Exception as e:
                self._dev_error = f"{type(e).__name__}: {e}"
                raise StepError(f"live devices unavailable ({self._dev_error}); in a hutch-python session "
                                f"on mfx-control this works; x.dry_run() runs on simulated devices")
            fu = dict(self.rec.data.get('first_use') or {})
            try:
                import json
                p = self.results_root / 'first_use.json'
                if p.exists():
                    for k, v in (json.loads(p.read_text()).get('first_use') or {}).items():
                        fu.setdefault(k, v)
            except Exception:
                pass
            opened = self._dev.interlock.open_from_first_use(fu)
            if opened:
                print(f"write locks open from first use: {opened}")
            self._restore_machine()
        return self._dev

    def _restore_machine(self):
        """After a session restart the ACR list / K cap in mfx.undulator_timing are back at their module
        defaults: restore them from this shift's record (set by x.first_use_k) (review MINOR 8)."""
        try:
            m = self.rec.data.get('machine') or {}
            acr, kmax = m.get('acr_list_eV'), m.get('k_max_eV')
            if not acr or len(acr) != 3:
                return None
            import mfx.undulator_timing as ut
            if tuple(float(v) for v in acr) == tuple(ut.ACR_LIST_EV) and (kmax is None or kmax == ut.K_MAX_EV):
                return None
            out = ut.set_acr_list(*acr, k_max=kmax)
            print(f"ACR list / K max restored from this shift's record: {out}")
            return out
        except Exception as e:
            print(f"WARNING ACR list not restored from the record: {e!r} (x.first_use_k(acr_list=...) sets it)")
            return None

    def _session(self):
        if self._sess is None:
            s = steps.Session(self.dev, self.rec, self.settings, self.shift_dir, self.shift_id, ask=self._ask,
                              shifts=SHIFTS, code=self.code, writer=self.writer, results_root=self.results_root)
            self._sess = s
        self._sess.rec, self._sess.settings = self.rec, self.settings
        return self._sess

    def _do(self, name, fn, *args, **kw):
        try:
            r = fn(self._session(), *args, **kw)
            if isinstance(r, StepResult) and not r.posted:
                print(r.text)
            return r
        except (GuardError, StepError, CalibError, StaleCalibration) as e:
            msg = f"FAIL {name}: {e}"
        except KeyboardInterrupt:
            msg = f"ABORTED {name} (Ctrl+C); nothing undone, DCCM and requests where they are"
        except Exception as e:
            logger.error(traceback.format_exc())
            msg = f"FAIL {name}: {type(e).__name__}: {e}"
        try:
            self._post(msg, tag=name)
        except Exception:
            print(msg)
        return StepResult(name, False, text=msg)

    # ---- 5.1 overview -------------------------------------------------------
    def help(self):
        """Print the method list in shift order."""
        print(_HELP)

    def procedure(self, block=None):
        """Print the short step list for a block: 'P', 'first_use', 'S', 'W', 'D', 'end', 'sase', 'ladder',
        'pink', 'k_manual', 'seer'. No argument lists the blocks."""
        if block not in _PROC:
            print("blocks: " + ', '.join(repr(b) for b in _PROC))
            return
        print(_PROC[block])

    def checklist_pre(self):
        """Print the pre-shift checklist."""
        print(_CHECK_PRE)

    def checklist_post(self):
        """Print the post-shift checklist."""
        print(_CHECK_POST)

    def status(self, elog=False):
        """Read-only overview: shift id, seeding deadline, results folder, settings, steps, accepted and pending
        constants, write locks, and live PVs (SET1/SET2/AO805, DCCM, XRT, TFS, attenuator, pulse picker, monitors).
        Writes nothing; elog=True also posts the printout to the eLog (tag status)."""
        if elog:
            import contextlib, io, re
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self._status()
            text = buf.getvalue()
            print(text, end='')
            plain = re.sub(r'\x1b\[[0-9;]*m', '', text)
            err = self._post(plain, tag='status', quiet=True)
            print("eLog: status posted" if err is None else f"eLog: status NOT posted: {err}")
            return
        self._status()

    def _status(self):
        def show(label, fn):
            try:
                print(f"  {label:28s} {fn()}")
            except Exception as e:
                print(f"  {label:28s} ? ({type(e).__name__})")
        now = time.time()
        loud = test_id_warning(self.shift_id, now)
        if loud:
            print(loud)
        print(f"mfx102094727 seeded XAS status  {time.strftime('%Y-%m-%d %H:%M:%S')}")
        show('experiment / branch / commit', lambda: f"{EXP} / {self.code.get('branch')} / {self.code.get('commit')}")

        def shift_line():
            sid = self.shift_id
            if calib.is_test_id(sid):
                h = calib.upcoming_shift_hint(now, SHIFTS)
                return f"\033[31m{sid} (TEST id: {h or 'x.set_shift(<id>)'})\033[0m"
            a, b = calib.shift_window(sid, SHIFTS)
            return f"{sid}  {a:%m-%d %H:%M} - {b:%m-%d %H:%M}"
        show('shift id', shift_line)

        def deadline():
            dl = calib.seeding_deadline(self.shift_id, SHIFTS)
            if dl is None:
                return 'none (PI 12-10: no seeding deadline)' if not calib.SEEDING_DEADLINE_ON else 'n/a (TEST id)'
            left = (dl - calib.to_local(now)).total_seconds() / 3600
            if not calib.TIME_GUARDS:
                return (f"{dl:%m-%d %H:%M} ({'passed' if left < 0 else '%.1f h left' % left}; time guards OFF: "
                        f"information only, nothing is refused; beam {self.settings.beam_mode})")
            if left < 0:
                return (f"\033[31m{dl:%H:%M} PASSED: SASE production for the rest of the shift (D31); beam "
                        f"{self.settings.beam_mode}\033[0m")
            return f"{dl:%m-%d %H:%M} ({left:.1f} h left)"
        show('seeding deadline', deadline)
        show('results folder', lambda: f"{self.shift_dir}" + ('  \033[31m(fallback candidate: mfxopr cannot write '
                                                               'the experiment dir)\033[0m' if self.results_fallback else ''))
        show('settings', lambda: ', '.join(f"{k}={v}" for k, v in self.settings.to_dict().items()))
        p = self.profile
        show('OPEN parameters', lambda: f"SHIFTS 12/4 {SHIFTS['20261204N']}; IP camera {p.yag_cam_names.get('IP')} = "
             f"{p.yag_cams.get('IP')} (um/px {p.yag_um_per_px.get('IP')}); Rowland {p.rowland_motors}; XRT foil "
             f"{p.xrt_fe_foil_position}/{p.xrt_foil_out_position} ({p.xrt_foil_location})")
        show('steps', lambda: ', '.join(f"{k}:{v.get('status')}" for k, v in (self.rec.data.get('steps') or {}).items())
             or 'none run')
        show('constants accepted', lambda: ', '.join(
            f"{n}={(self.rec.accepted(n) or {}).get('value')}" for n in calib.CONSTANTS if self.rec.accepted(n))
            or 'none')
        show('pending', lambda: ', '.join(self.rec.data.get('pending') or {}) or 'none')

        def ami():
            i = amiconst.last_write_info(self.shift_dir, self.shift_id, now)
            return 'none' if not i else f"{i['trigger']} {i['age_s'] / 60:.0f} min ago ({i['path']}); mirror " \
                f"{p.ami_constants_mirror}"
        show('AMI constants file', ami)
        show('RefJumpWatch', lambda: 'alive' if (self.watch and self.watch.alive) else 'not running')
        try:
            d = self.dev
        except Exception as e:
            print(f"  {'live devices':28s} unavailable: {e}")
            return
        show('write locks', lambda: d.interlock.status())
        if not d.connected(p.dccm_state_rbv, 1.0):
            print(f"  {'live PVs':28s} \033[31mnot reachable by CA ({p.dccm_state_rbv}): no live state "
                  f"lines (S3DF? run on mfx-control)\033[0m")
            return
        g = lambda pv: d.get(pv, timeout=1.0)   # noqa: E731
        show('SET1 / SET2 / SET3', lambda: f"{g(p.vernier_pv)} / {g(p.k_pv)} / "
             f"{g(p.seed_pv) if d.connected(p.seed_pv, 1.0) else 'absent'}")
        show('REF1 / REF2 / AO805', lambda: f"{g(p.ref_pvs_never_write[0])} / {g(p.ref_pvs_never_write[1])} / {g(p.k_done_pv)}")
        show('ACR list / K max', lambda: _acr())
        show('vernier limit / range', lambda: f"{g(p.vernier_limit_pv)} / {g(p.scan_range_pv)}")
        show('DCCM state / energy', lambda: f"{d.dccm_state()} / {d.dccm_rbv_eV()} eV")
        show('DCCM PLC State/Done/Error', lambda: f"{g(p.dccm_plc_state)} / {g(p.dccm_done)} / {g(p.dccm_error)}")
        show('XRT arm / filter', lambda: f"{steps._xrt_rbv(self._session())} / " + (
            f"{p.xrt_filter_pv} {g(p.xrt_filter_pv)}" if p.xrt_filter_pv else
            f"{p.xrt_filter_motor}:MOTR.RBV {g(p.xrt_filter_motor + ':MOTR.RBV')} deg"))
        show('Zyla exposure / gain', lambda: f"{g(p.xrt_exposure_pvs['exposure_s'])} / {g(p.xrt_exposure_pvs['gain'])}")
        show('TFS lenses / stage', lambda: f"{steps._lenses_in(self._session())} / {g(p.tfs_stage_pv + '.RBV')}")
        show('D75 PP_BLOCK', lambda: _pp(steps._pp_block_markers(self._session())))

        def att():
            T = d.att_T()
            red = d.dccm_state() == 'IN' and not (T >= p.att_mfx_open_min)
            return (f"\033[31m" if red else '') + f"MFX {T:.3g}, AT2L0 {d.at2l0_T():.3g}" + ('\033[0m' if red else '')
        show('transmission', att)
        show('pulse picker', d.pp_state)
        show('monitors (instant)', lambda: ', '.join(f"{k} {g(v)}" for k, v in p.throughput_monitors.items())
             + f", GD {g(p.gas_detector_pv)}")
        show('wave8 x/y', d.wave8_xy)

        def env():
            import numpy
            try:
                import pcdsdevices
                pv = f"{pcdsdevices.__version__} {os.path.dirname(pcdsdevices.__file__)}"
            except Exception:
                pv = 'not importable'
            return f"python {sys.version.split()[0]}, numpy {numpy.__version__}, pcdsdevices {pv}"
        show('environment', env)

    def set_shift(self, shift_id, force=False, reason=''):
        """Set the shift id explicitly (e.g. '20261204N') when a TEST id is shown; opens that shift's record."""
        try:
            if self._sess is not None and self._sess.engine.running:
                raise StepError("a scan is running")
            root, _ = (Path(self._root_forced), None) if self._root_forced else _pick_results_root(self.profile, shift_id)
            new_dir = Path(root) / f"shift_{shift_id}"
            new = calib.switch_shift(self.rec, shift_id, new_dir, now=time.time(), shifts=SHIFTS, force=force,
                                     reason=reason, post=self._post)
            self.rec, self.shift_id, self.shift_dir, self.results_root = new, shift_id, new_dir, Path(root)
            self.results_fallback = self._root_forced is None and Path(root) != self.profile.results_roots()[0]
            self.rec.extra_fragment_dirs = self.profile.fragment_dirs(shift_id)
            self.settings = self.rec.restore_settings()
            self._explicit_shift = True
            self._sess = None
            self.profile = self._base_profile          # the old shift's session values do not carry over
            self._restore_session_values()
            if self._dev is not None:
                self._dev.profile = self.profile
            self.profile.to_json(new_dir / self.profile.hutch_json_name())
            self.writer.request(f'set_shift {shift_id}')
            a, b = calib.shift_window(shift_id, SHIFTS)
            dl = calib.seeding_deadline(shift_id, SHIFTS)
            print(f"DONE shift {shift_id}: {a:%m-%d %H:%M} - {b:%m-%d %H:%M}, seeding deadline "
                  + (f"{dl:%m-%d %H:%M}" if dl is not None else 'none'))
        except Exception as e:
            print(f"FAIL set_shift: {e}")

    def dry_run(self, scenario='nominal'):
        """Whole D74 sequence on simulated devices in a temp folder; PASS/FAIL per step."""
        try:
            out = steps.dry_run(scenario, code=self.code)
            print(f"dry run files: {out['root']}")
            return {k: v for k, v in out.items() if k != 'session'}
        except Exception as e:
            logger.error(traceback.format_exc())
            print(f"FAIL dry_run: {type(e).__name__}: {e}")
            return dict(passed=False, error=str(e))

    def cal_show(self, name=None, ami=False):
        """Show pending and accepted constants with their shift id. ami=True prints the AMI constants in node order."""
        try:
            self.rec.show(name, ami=ami, settings=self.settings)
        except Exception as e:
            print(f"FAIL cal_show: {e}")

    def cal_accept(self, name, source='live', by=None, force=False, reason=''):
        """Accept a pending constant (shift lead). The value then gates later steps and goes to the AMI constants file."""
        try:
            if name in ('repeatability',) and source == 'live':
                pass
            return self.rec.accept(name, source=source, by=by or getpass.getuser(), force=force, reason=reason)
        except Exception as e:
            print(f"FAIL cal_accept {name}: {e}")

    def set_dccm_offset(self, offset_eV=0.61, sigma_eV=0.7, run=21, reason='IP Fe foil PFY first inflection = 7111.2 eV'):
        """Set the DCCM offset (E_true = DCCM readback + offset) from a measurement outside S4, e.g. the IP foil
        (12-04: run 21, inflection 7110.59 on the DCCM axis -> +0.61 eV). Proposes and accepts 'dccm_offset' for this
        shift (logged with its source); scans then use it for the energy axis and DCCM setpoints."""
        try:
            from mfx.seeded_xas import steps as _st
            s = self._session()
            _st._propose(s, 'dccm_offset', float(offset_eV), 'eV', sigma=float(sigma_eV),
                         method=dict(kind='ip_foil_pfy_inflection', reference_eV=7111.2, note=reason),
                         runs=[int(run)] if run is not None else [], offset_eV=float(offset_eV),
                         inflection_dccm_eV=7111.2 - float(offset_eV), normalization_option='ip_foil_pfy')
            r = self.rec.accept('dccm_offset', source='live', by=getpass.getuser(), force=True, reason=reason)
            self._post(f"DCCM offset set to {offset_eV:+.2f} +- {sigma_eV:.2f} eV from {reason} (run {run})",
                       tag='dccm_offset')
            return r
        except Exception as e:
            print(f"FAIL set_dccm_offset: {type(e).__name__}: {e}")

    def log(self, note):
        """Write a note to the record and the eLog. Parsed forms: 'DARK <detector> run <n>', 'LAG <monitor> <lag> run <n>'."""
        try:
            run = None
            if self._sess is not None and self._sess.engine.running:
                self._sess.engine.note(note)
            if self._dev is not None:
                try:
                    run = self._dev.get_run()
                except Exception:
                    run = None
            ev = self.rec.log_note(note, run=run)
            err = self._post(note, tag='note', run=run, quiet=True)
            kind = (ev or {}).get('type', 'note') if isinstance(ev, dict) else 'note'
            print(f"DONE log ({kind}{', run %s' % run if run is not None else ''}): {note!r} -> record "
                  f"{self.rec.latest_path}; eLog "
                  + (f"posted (tags {self.profile.elog_tag}, note)" if err is None else f"NOT posted: {err}"))
        except Exception as e:
            print(f"FAIL log: {type(e).__name__}: {e}")

    def profile_set(self, **fields):
        """Tier 1 profile fills on shift (e.g. xrt_fe_foil_position=...); logged; the session restarts its engine."""
        try:
            old = {k: getattr(self.profile, k) for k in fields}
            self.profile = self.profile.with_changes(**fields)
            if self._dev is not None:
                self._dev.profile = self.profile
            if 'ami_constants_mirror' in fields:
                self.writer.mirror = fields['ami_constants_mirror']
            self._sess = None
            self.profile.to_json(self.shift_dir / self.profile.hutch_json_name())
            self._save_session_values(fields)
            self.rec.event('note', detail=f"profile_set {fields} (was {old})")
            self._post(f"PROFILE {fields} (was {old})", tag='profile')
        except Exception as e:
            print(f"FAIL profile_set: {e}")

    # ---- 5.2 first use ------------------------------------------------------
    def first_use_dccm_insert(self, timeout=60.0):
        """First DCCM insertion (SASE). Asks 'YAGs out, ACR told?'; inserts with the pink attenuation in;
        sets the MFX attenuator to 1 the moment the state reads IN. No run. Opens the DCCM lock."""
        return self._do('first_use_dccm_insert', steps.first_use_dccm_insert, timeout=timeout)

    def dccm_test(self, delta_eV=20.0, move=True, timeout=60.0, settle=3.0, walk=False, sweep=False, record=False,
                  force=False, reason=''):
        """Print DCCM PLC state and crystal readbacks; move +delta_eV (20) and back (from below). Verdict MOVED.
        move=False only prints. No run."""
        return self._do('dccm_test', steps.dccm_test, delta_eV=delta_eV, move=move, timeout=timeout, settle=settle,
                        walk=walk, sweep=sweep, record=record, force=force, reason=reason)

    def first_use_vernier(self, delta_eV=1.0, follow_s=1.0):
        """First SET1 write: +1 eV and back, each write verified, 1 s throughput reads. No run.
        Opens the vernier lock (every subscan needs it)."""
        return self._do('first_use_vernier', steps.first_use_vernier, delta_eV=delta_eV, follow_s=follow_s)

    def first_use_k(self, acr_list=None, target=None):
        """First SET2 write: one K request one ACR-list step above SET2 (or target=). Passes if AO805 acknowledges
        within 20 s and completes within 30 s. acr_list=(lo, hi, step, k_max) from ACR. Opens the K lock."""
        return self._do('first_use_k', steps.first_use_k, acr_list=acr_list, target=target)

    def first_use_seed(self, delta_eV=1.0, follow_s=1.0):
        """SET3 first use; reports SET3 absent on 12/4 (coupled seed control)."""
        return self._do('first_use_seed', steps.first_use_seed, delta_eV=delta_eV, follow_s=follow_s)

    # ---- 5.3 settings -------------------------------------------------------
    def set_monitor(self, i0='DG2'):
        """Choose I0 for the next runs: 'DG2' (default) or 'DG1'."""
        return self._do('set_monitor', steps.set_monitor, i0=i0)

    def set_throughput_monitor(self, name, force=False, reason=''):
        """Choose the subscan throughput monitor: 'HXX' (default), 'DG1' or 'DG2' (ladder level 1)."""
        return self._do('set_throughput_monitor', steps.set_throughput_monitor, name, force=force, reason=reason)

    def seed_control(self, mode):
        """'coupled' (12/4) or 'independent' (only if SET3 exists and first_use_seed passed)."""
        return self._do('seed_control', steps.seed_control, mode)

    def subscan_mode(self, level, reason):
        """Subscan ladder level 0-4 with a reason: 0 CA default, 1 DG1/DG2 monitor, 2 AMI-driven, 3 map, 4 SASE."""
        return self._do('subscan_mode', steps.subscan_mode, level, reason)

    def map_mode(self, on, reason='', force=False):
        """Map mode on/off with a reason; refused on 12/4 without force (full subscan every scan)."""
        return self._do('map_mode', steps.map_mode, on, reason=reason, force=force)

    def beam_mode(self, mode, retune=False, keep=False, force=False, reason=''):
        """'sase' or 'seeded'. Rewrites the AMI constants file."""
        return self._do('beam_mode', steps.beam_mode, mode, retune=retune, keep=keep, force=force, reason=reason)

    def set_sample(self, name):
        """Set the sample: 'ip_foil', 'none', 'ferricyanide', 'blank', 'kapton'."""
        return self._do('set_sample', steps.set_sample, name)

    # ---- 5.4 phase P --------------------------------------------------------
    def e1_pink_foil(self, k=None, state_s=E1_STATE_S, att=None, record=True):
        """E1, pink, DCCM OUT. Parks the XRT at 7122.5 eV if needed; one run (~3 min): XRT filter wheel
        out/in/out/in on the Fe foil, 30 s each, one Zyla frame per state. att=None leaves the MFX attenuator as set.
        Zyla maxima recorded, not judged. Nothing to accept."""
        return self._do('e1_pink_foil', steps.e1_pink_foil, k=k, state_s=state_s, att=att, record=record)

    def rowland_align(self, run_length=60, energy=7130.0, record=True, force=False, reason=''):
        """Record-only check run for the Rowland spectrometer. Does NOT align anything (align the C6 motors by hand
        watching epix100_0 in AMI). Needs sample 'ip_foil'; reads MFX:SPEC:C6 RBVs; one 60 s run. Proposes 'rowland'."""
        return self._do('rowland_align', steps.rowland_align, run_length=run_length, energy=energy, record=record,
                        force=force, reason=reason)

    # ---- 5.5 phase S --------------------------------------------------------
    def dccm_in(self, e_dccm=None, timeout=60.0):
        """Insert the DCCM (attenuator to 1 the moment it reads IN), then DCCM to 7122 eV real (300 s timeout).
        No run. Follow with x.s1_check()."""
        return self._do('dccm_in', steps.dccm_in, e_dccm=e_dccm, timeout=timeout)

    def dccm_out(self, att_t=1e-2, timeout=60.0, force=False, reason=''):
        """Between scans: asks 'YAGs out? ACR told?', lowers the MFX attenuator to <= att_t (1e-2), removes the DCCM."""
        return self._do('dccm_out', steps.dccm_out, att_t=att_t, timeout=timeout, force=force, reason=reason)

    def s7_k_offset(self, ks=None, half=S7_HALF_EV, step=S7_STEP_EV, read_s=S7_READ_S, vernier_gain=None,
                    centre=None, record=True, force=False, reason=''):
        """S7, SASE, DCCM in. One K request; one run: DCCM +-40 eV in 2 eV (41 points, 1 s each, ~2 min);
        Gaussian + constant on HXX:DG1/GDET = SASE centre. Pass: fit ok, FWHM 8-30 eV. Proposes 'k_offset'."""
        return self._do('s7_k_offset', steps.s7_k_offset, ks=ks, half=half, step=step, read_s=read_s,
                        vernier_gain=vernier_gain, centre=centre, record=record, force=force, reason=reason)

    def s4_dccm_foil(self, norm=None, segments=None, dwell=S4_DWELL_S, prior_offset_eV=None, when='start',
                     record=True, force=False, reason=''):
        """S4, DCCM in. Fe foil in the XRT branch; one run 7090-7140 eV (0.25 eV over 7105-7118, 90 points, 2 s,
        ~4-5 min), XRT line / HXX:DG1. Offset = 7111.2 - inflection. Pass |offset| <= 5 eV, sigma <= 0.1 eV.
        Proposes 'dccm_offset'. norm='inout' fallback; when='end' = S4e (+-5 eV, record only)."""
        return self._do('s4_dccm_foil', steps.s4_dccm_foil, norm=norm, segments=segments, dwell=dwell,
                        prior_offset_eV=prior_offset_eV, when=when, record=record, force=force, reason=reason)

    def d1_sase(self, energies=D1_ENERGIES_EV, dwell=D1_DWELL_S, record=True, force=False, reason=''):
        """D1-SASE. One run at 7090, 7122, 7155 eV, 12 s each (~1 min), SET1 follows. Proposes 'd1_sase';
        then tell ACR to start seeding."""
        return self._do('d1_sase', steps.d1_sase, energies=energies, dwell=dwell, record=record, force=force,
                        reason=reason)

    # ---- 5.6 phase W --------------------------------------------------------
    def s1_crosshairs(self, cams=('DG1', 'DG2', 'IP'), frames=50, record=True):
        """S1, DCCM in, lenses out. Prompts YAG in/out per camera (DG1, DG2, IP; 50 frames each), one 30 s run at
        7122 eV, wave8 mean. Proposes 'trajectory_s1' (the reference trajectory). cams=('DG1','DG2') skips the IP."""
        return self._do('s1_crosshairs', steps.s1_crosshairs, cams=cams, frames=frames, record=record)

    def s2_dccm_walk(self, energies=S2_ENERGIES_EV, cam='DG2', frames=50, record=True, force=False, reason=''):
        """S2. DG2 YAG in; one run at 7085, 7160, 7122 eV (ends at 7122): DG2 frames + wave8. Record only.
        Proposes 'trajectory_s2'."""
        return self._do('s2_dccm_walk', steps.s2_dccm_walk, energies=energies, cam=cam, frames=frames,
                        record=record, force=force, reason=reason)

    def s3_crl_align(self, lenses=(4, 5, 6), method='ring', write_in_set=None, test=False, force=False, reason='',
                     blade11_restore=False, external=False):
        """S3. blade11_restore=True (with reason='<PI ruling>'): with the DCCM IN, after each lens move the
        attenuator is set to T=1.0 only (never lower) if its readback is < 0.99 (D78 departure; for a TFS PLC
        that does not take blade 11 out itself; check with x.blade11_watch() in the pink test).
        external=True: Amine Lamouchi / slimbark ran the alignment themselves (their own session); nothing
        moves here: records the pink test, or (DCCM IN) the lenses-in references for x.s1_check()."""
        return self._do('s3_crl_align', steps.s3_crl_align, lenses=lenses, method=method,
                        write_in_set=write_in_set, test=test, force=force, reason=reason,
                        blade11_restore=blade11_restore, external=external)

    def blade11_watch(self, seconds=15):
        """Read only: blade 11 state and the transmission readback once per second (pink test, after a lens y
        move with MFX:LENS:BEAM:FAULTED back at 0)."""
        return self._do('blade11_watch', steps.blade11_watch, seconds=seconds)

    def s9_focus(self, lenses=(4, 5, 6), z=None, energy=XANES_K_CENTER_EV):
        """S9. Moves only the TFS stage: coarse +-40 mm / 4 mm, fine +-12 mm / 1.5 mm on the IP camera, parabola fit,
        park at the waist. No run. Proposes 'focus'."""
        return self._do('s9_focus', steps.s9_focus, lenses=lenses, z=z, energy=energy)

    def s10_seer_align(self, done=False, run_length=SEER_CHECK_S):
        """S10. Prints the manual SEER procedure (Kapton flag in, Parker stages by hand <= 0.5 mm) and runs one
        seer_check. done=True saves the positions and proposes 'seer_positions'."""
        return self._do('s10_seer_align', steps.s10_seer_align, done=done, run_length=run_length)

    def s5_xrt_position(self, energies=S5_ENERGIES_EV, frames=5, force=False, reason=''):
        """S5. XRT line position at 7085, 7104, 7122.5, 7141, 7160 eV with the arm at the E1 park (re-parks only
        if off the park, after asking). Checks the line stays on the camera, not saturated. Proposes 'xrt_position'."""
        return self._do('s5_xrt_position', steps.s5_xrt_position, energies=energies, frames=frames, force=force,
                        reason=reason)

    def s6_spec_maps(self, grid=S6_GRID_EV, dwell=S6_DWELL_S, record=True, force=False, reason=''):
        """S6. Asks 'Kapton flag in, epix100 in the partition?'. One run 7085-7160 eV in 5 eV (5 s each, ~2 min),
        SET1 follows. XRT pixel->energy linear map; proposes 'xrt_map' (SEER map from ARP)."""
        return self._do('s6_spec_maps', steps.s6_spec_maps, grid=grid, dwell=dwell, record=record, force=force,
                        reason=reason)

    def s8_lag_test(self, energy=S8_ENERGY_EV, run_s=S8_RUN_S, record=True, force=False, reason=''):
        """S8. Asks 'BYKIK drops on?'. One 360 s run at 7130 eV on the IP foil; lag verdict from ARP."""
        return self._do('s8_lag_test', steps.s8_lag_test, energy=energy, run_s=run_s, record=record, force=force,
                        reason=reason)

    def goto(self, energy, seed=True, backlash=1.0):
        """Move to a TRUE photon energy (eV): DCCM to E - accepted DCCM offset, approached from below; SET1 to
        DCCM + seed_offset_eV (seeded overlap), from below. seed=False leaves SET1. DCCM out: SET1 to E only."""
        try:
            from mfx.seeded_xas.basic import goto
            return goto(self, energy, seed=seed, backlash=backlash)
        except Exception as e:
            print(f"FAIL goto: {type(e).__name__}: {e}")

    def overlap(self, half=None, step=0.5, read_s=1.0, centre=None, set_peak=True, monitor=None, record=True,
                update_offset=True, backlash=1.0):
        """Overlap seeded beam and DCCM: DCCM fixed, SET1 scanned centre +-half (default the present SET1, 0.5 eV
        steps, 1 s CA mean of the throughput monitor / GD each), log-parabola peak; SET1 left at the peak
        (set_peak=False puts it back). Backlash first: DCCM down `backlash` eV and back up to its setpoint;
        SET1 always from below. Prints a bar plot and SET1 - DCCM. One free-running DAQ run (record=False:
        none), points/overlap_runNNNN.csv; the peak offset becomes seed_offset_eV (start of every subscan). ~25 s.
        half=None: +-5 eV, preceded by a +-10 eV / 1 eV scan when no seed offset was measured this shift. Prints
        peak / scan ends (seed line over the off-band level; 12/6 2.9-3.9, target >= 6). '*' marks where SET1 is
        set. Returns nothing (no array echo); the result dict is x.last_overlap."""
        try:
            from mfx.seeded_xas.basic import overlap
            self.last_overlap = overlap(self, half=half, step=step, read_s=read_s, centre=centre, set_peak=set_peak,
                                        monitor=monitor, record=record, update_offset=update_offset, backlash=backlash)
            return None          # no echo of the arrays in IPython; the result is in x.last_overlap
        except Exception as e:
            print(f"FAIL overlap: {type(e).__name__}: {e}")

    def rowland_scan(self, half=1.0, step=0.05, dwell=1.0, centre=None, record=True, set_peak=True, **kw):
        """Rowland C6 pitch scan around the present pitch (default +-1.0 deg in 0.05, 1 s per point, ~1.5 min),
        from below; reads the AMI exports of mfx_rowland_align.fc (ROI sum / DG1), fits the peak, leaves the
        pitch there. One DAQ run + points CSV (offline: offline/rowland_scan_offline.py) + eLog note with the table.
        signal='roi' (default): the alignment box of mfx_rowland_align.fc, open in Y (the line moves along Y with
        the pitch); signal='frame': the whole filtered frame. Prints the line centroid row/col at every point.
        Set the AMI export once: x.profile_set(ami_rowland_export='<prefix>:ana:rowland_align:data') (from the
        PvExport node labels)."""
        try:
            from mfx.seeded_xas.basic import rowland_scan
            return rowland_scan(self, half=half, step=step, dwell=dwell, centre=centre, record=record,
                                set_peak=set_peak, **kw)
        except Exception as e:
            print(f"FAIL rowland_scan: {type(e).__name__}: {e}")

    # ---- XRT spectrometer helpers (12-06) ------------------------------------
    def xrt_where(self):
        """Present XRT axes, the centre energy they correspond to (from the reference) and the map check."""
        return self._basic('xrt_where')

    def xrt_set_reference(self, energy, reason='centred by hand'):
        """After centring the XRT by hand on the beam at `energy` (true eV): store th/tth/camy as the reference."""
        return self._basic('xrt_set_reference', energy, reason=reason)

    def xrt_center(self, energy, move=True, camy=False):
        """Centre the XRT on `energy` (true eV), relative to the reference (crystal, then camera arm, from below).
        move=False prints the targets only. E.g. x.xrt_center(7122.5) for the XANES grid centre."""
        return self._basic('xrt_center', energy, move=move, camy=camy)

    def xrt_set_map(self, e0, px0, disp=0.05793, source=''):
        """Store the pixel map E = e0 + disp (px - px0) for the present XRT position (Fe edge px -> 7111.2)."""
        return self._basic('xrt_set_map', e0, px0, disp=disp, source=source)

    def xrt_energy(self, px):
        """True energy of XRT pixel(s) from the stored map (warns if the arm moved since)."""
        return self._basic('xrt_energy', px)

    def sample_change(self, name, emit_eV=None, rowland=True, half=0.5, step=0.025):
        """After a new sample goes in: set it, go to strong K-alpha emission (ferricyanide 7131, ip_foil 7135),
        fine Rowland pitch scan (peak set; recorded; eLog), then x.goto(7120) + x.overlap. Needs the AMI export
        of mfx_jet_min.fc: x.profile_set(ami_rowland_export='<prefix>:ana:jet_min:data')."""
        return self._basic('sample_change', name, emit_eV=emit_eV, rowland=rowland, half=half, step=step)

    def fine_xanes(self, cycles=6, dwell=4.0, overlap=True, tfs=None, combine=True, overlap_record=False):
        """Ferricyanide fine XANES loop. Default (combine=True): per cycle x.goto(7120) + x.overlap (no DAQ run of its
        own), then ONE run over grid A (7100-7125, 0.5 eV in 7108-7125) and grid B (7120-7138 at 0.5 eV + post-edge
        to 7160) together: ~70 points, ~5.5 min at 4 s. combine=False: one run per grid. Stops on Ctrl-C, an
        overlap with no peak, or an incomplete scan."""
        return self._basic('fine_xanes', cycles=cycles, dwell=dwell, overlap=overlap, tfs=tfs, combine=combine,
                           overlap_record=overlap_record)

    def tfs_anchor(self, e_eV, z_mm=None):
        """Record this shift's best focus on the sample (focus scan at e_eV; z_mm None = stage now). Needed for
        TFS tracking (basic_xanes/fine_xanes tfs=True). Prints the track over 7085-7160 eV."""
        return self._basic('tfs_anchor', e_eV, z_mm=z_mm)

    def tfs_where(self, e_eV=None):
        """TFS stage now, the tracked target at e_eV (default SET1) and the expected beam FWHM."""
        return self._basic('tfs_where', e_eV)

    def _s3(self, name, *a, **kw):
        try:
            from mfx.seeded_xas import shift3
            return getattr(shift3, name)(self, *a, **kw)
        except Exception as e:
            logger.error(traceback.format_exc())
            print(f"FAIL {name}: {type(e).__name__}: {e}")

    def ab_compare(self, sequence=('sase', 'seeded', 'crystal_out', 'seeded', 'crystal_out', 'seeded'), dwell_s=120.0,
                   peak=True, record=True):
        """Seeded vs SASE through the DCCM at the present DCCM energy. Per block the operator confirms the FEL mode
        set by ACR ('sase', 'seeded', 'crystal_out'); SASE is centred on the DCCM (SET1 +-10 eV), seeded re-peaked;
        one DAQ run of dwell_s per block; DG1 per pulse / per mJ, G_pulse and G_mJ vs SASE; CSV + eLog table."""
        return self._s3('ab_compare', sequence=sequence, dwell_s=dwell_s, peak=peak, record=record)

    def xrt_calibrate(self, e_eV=7120.0, offset_deg=None, rock=True, set1_foil=7115.0, slit_mm=0.0):
        """Whole XRT initial calibration at e_eV from a best guess (pink SASE, DCCM OUT): XRT to the GUI
        position with the crystal angle offset, FEE slits closed horizontally to slit_mm (0-1 mm; 0 = the PI's
        SL1L0 gap of 25 um, nominal reading '0'; the code moves sl1l0 when it may and puts the width back;
        slit_mm=None, no write access or slits already narrow: [op] by hand) -> rock -> [op] Enter with the slits
        open (asked again while they read < 1 mm; 'narrow' goes on) -> Fe foil out/in -> camera-centre energy, pixel
        map and reference (the map follows tth; no re-centre, the offset stays). Prompts at each step."""
        return self._s3('xrt_calibrate', e_eV=e_eV, offset_deg=offset_deg, rock=rock, set1_foil=set1_foil,
                        slit_mm=slit_mm)

    def xrt_goto_guess(self, e_eV=7120.0, offset_deg=None, move=True):
        """XRT to the GUI position for e_eV with the crystal angle offset (default: this shift's profile value)."""
        return self._s3('xrt_goto_guess', e_eV=e_eV, offset_deg=offset_deg, move=move)

    def xrt_rock(self, half=0.15, step=0.01, dwell=1.0, axis='th', set_peak=True, slit_mm=None):
        """XRT crystal rocking scan for the slitted pink beam (FEE slits closed horizontally, line centred on the
        camera): th from below over +-half deg, Zyla total / GD each point, fit on the th readbacks, peak set
        (stopped: back to the start). slit_mm=0: the code closes the FEE slits for the scan (from an open width
        only) and puts the width back. Explicit call: allowed with the XRT locked."""
        return self._s3('xrt_rock', half=half, step=step, dwell=dwell, axis=axis, set_peak=set_peak, slit_mm=slit_mm)

    def fee_slits(self, xwidth=None, force=False):
        """FEE power slits SL1L0 (sl1l0): no argument prints the x / y widths, the x centre and the blade DMOVs (read
        only), a request the PLC lost or refused, and whether this session may move the x width; xwidth=<mm> (0-12,
        else force=True) waits for the blades, moves the horizontal width and waits (vertical untouched; the PLC
        moves only on a changed request, the code handles that). The way back after a Ctrl-C: x.fee_slits(<mm>)."""
        return self._s3('fee_slits', xwidth=xwidth, force=force)

    def xrt_line(self, frames=20, offset_eV=None):
        """Read-only: XRT line centroid / FWHM / total and its energy (this shift's map, else the best guess from the
        camera arm tth: GUI energy of tth + offset_eV, -4.5 eV on 12-11), with SET1 / SET2. Use at shift start to see
        what ACR delivered."""
        return self._s3('xrt_line', frames=frames, offset_eV=offset_eV)

    def xrt_calibrate_foil(self, frames=100, disp=None, px_center=None, apply=True):
        """Pink XRT energy calibration after x.xrt_rock and the slits open again: Zyla with the XRT Fe foil out then
        in; edge px = 7111.2 eV -> energy at the camera centre and the tth convention offset (E_c - GUI energy of tth).
        apply=True stores the XRT reference and the pixel map for this shift (not the crystal angle offset)."""
        return self._s3('xrt_calibrate_foil', frames=frames, disp=disp, px_center=px_center, apply=apply)

    def seed_quality(self, frames=30, band_eV=1.0, label=None, ref='sase', elog=True):
        """Live seeding quality, DCCM OUT: fraction of the XRT pink spectrum in a 1 eV band at the peak, in-band
        energy per pulse, G_pulse / G_mJ vs the 'sase' reference (x.seed_quality(label='sase') with SASE; else
        12/6). ~3 s; repeat while ACR tunes. Posts the line to the eLog (elog=False: print only)."""
        return self._s3('seed_quality', frames=frames, band_eV=band_eV, label=label, ref=ref, elog=elog)

    def static(self, seconds=60.0, label='', n=1, record=True):
        """Static scan: NOTHING moves. n recorded DAQ runs of `seconds` (<= 8.5 min) at the present settings, e.g.
        x.static(120, 'SASE tuned by ACR') while parked. Per run: DG1/GD mean, setpoints/readbacks at the start,
        points/static_runNNNN.csv (one dwell row = the whole run) and an eLog line."""
        return self._s3('static', seconds=seconds, label=label, n=n, record=record)

    def seed_check(self, e_set1=None):
        """Read-only: seed crystal pitch/X/Y/yaw and chicane vs the 12-06 values and the pitch-vs-SET1 fit; whether
        the pitch followed SET1 in the last 30 min (archiver). Prints what to tell ACR."""
        return self._s3('seed_check', e_set1=e_set1)

    def exafs_plan(self, **grid_kw):
        """Print the EXAFS K segments (grid: e_start=7100, e_xanes_end=7170, xanes_step=1, k_max=8, k_step=0.05,
        dwell=3, kweight=1, dwell_max=10; seg_width=70, t_max_s=480)."""
        return self._s3('exafs_plan', **grid_kw)

    def exafs(self, tfs=True, overlap=True, start_segment=0, dry=False, **grid_kw):
        """EXAFS in K segments (stretch goal): the code writes each K request (SET2, from below, AO805 watched;
        needs x.first_use_k this shift), overlap, basic_xanes with per-point dwell and TFS tracking (held at the
        stage end beyond its range). One run per segment (< 8 min). start_segment= resumes; dry=True prints the plan."""
        return self._s3('exafs', tfs=tfs, overlap=overlap, start_segment=start_segment, dry=dry, **grid_kw)

    def xrt_foil_scan(self, grid=None, dwell=2.0):
        """XRT Fe-foil fine scan (DCCM IN; fine during a hutch access): foil OUT run then foil IN run on the same
        grid (default 7100-7125 eV, 0.5 eV, 2 s, ~5 min each), foil back out. Gives the DCCM offset and the XRT
        pixel map offline (offline/xrt_foil_fine.py)."""
        return self._basic('xrt_foil_scan', grid=grid, dwell=dwell)

    def _basic(self, name, *a, **kw):
        try:
            from mfx.seeded_xas import basic
            return getattr(basic, name)(self, *a, **kw)
        except Exception as e:
            print(f"FAIL {name}: {type(e).__name__}: {e}")

    def basic_xanes(self, grid=None, dwell=3.0, record=True, dccm=None, track=None, e_ref=None, seed_follow=True,
                    check_beam=True, tfs=None, tfs_clamp=False):
        """The 51-point XANES grid with NO guards: any sample, beam mode or DCCM state. DCCM OUT: SET1 = E at
        each point (seeded: the seed crystal follows). DCCM IN: DCCM to E - DCCM offset and SET1 = DCCM + seed_offset_eV
        (seed_follow=True; False: SET1 = E), no subscan.
        One free-running run, points CSV (points/basic_xanes_runNNNN.csv), eLog line. Ctrl-C ends the run and
        restores SET1. grid= any list of eV; dccm=True/False forces moving the DCCM or not.
        track=None: XRT parked; track='th': XRT crystal angle follows the energy; track='all': crystal, camera
        angle and camera Y follow. Relative to the present XRT position, set for e_ref (default first point);
        the XRT returns to its start at the end.
        tfs=True: the TFS stage keeps the focus on the sample (x.tfs_anchor first); None: profile tfs_track_scans."""
        try:
            from mfx.seeded_xas.basic import basic_xanes
            return basic_xanes(self, grid=grid, dwell=dwell, record=record, dccm=dccm, track=track, e_ref=e_ref,
                               seed_follow=seed_follow, check_beam=check_beam, tfs=tfs, tfs_clamp=tfs_clamp)
        except Exception as e:
            print(f"FAIL basic_xanes: {type(e).__name__}: {e}")

    def sase_xanes(self, n=1, record=True, force=False, reason=''):
        """SASE production: n runs of the 51-point scan, SET1 follows the DCCM, no subscan, ~5 min each."""
        return self._do('sase_xanes', steps.sase_xanes, n=n, record=record, force=force, reason=reason)

    # ---- 5.7 SEER -----------------------------------------------------------
    def seer_check(self, run_length=SEER_CHECK_S, energy=XANES_K_CENTER_EV, record=True):
        """One 60 s run at 7122 eV on the Kapton flag for the SEER elastic line (judge it on epix100_1 in AMI)."""
        return self._do('seer_check', steps.seer_check, run_length=run_length, energy=energy, record=record)

    def seer_save(self, tag=None):
        """Save the SEER Parker stage positions under a tag (default 'ge620_<shift_id>')."""
        return self._do('seer_save', steps.seer_save, tag)

    def seer_restore(self, tag):
        """Move the SEER Parker stages to a saved tag (pulse picker closed, typed yes, <= 0.5 mm steps)."""
        return self._do('seer_restore', steps.seer_restore, tag)

    # ---- 5.8 phase D --------------------------------------------------------
    def s1_check(self, cams=('DG1', 'DG2', 'IP'), frames=50):
        """S1' (seeded, lenses in). YAG prompts, no run; compares wave8/YAG positions with S1, S3, S9.
        Pass: every wave8 within 0.1 mm. Proposes 'trajectory_s1_seeded'."""
        return self._do('s1_check', steps.s1_check, cams=cams, frames=frames)

    def d1_seeded(self, energies=None, dwell=D1_DWELL_S, wide_half=3.0, record=True,
                  force=False, reason=''):
        """D1-seeded. Default: ONE point at the present DCCM energy (where the seeding is tuned), SET1 search +-3 eV
        (7 x 1 s) then a subscan and a 12 s dwell (~40 s). energies=(...) / wide_half=8 for the old 3-energy version.
        Pass: subscans ok, seeded/SASE >= 1.5. Proposes 'd1_seeded'."""
        return self._do('d1_seeded', steps.d1_seeded, energies=energies, dwell=dwell, wide_half=wide_half,
                        record=record, force=force, reason=reason)

    def d3_subscan_map(self, energies=D3_ENERGIES_EV, record=True, force=False, reason=''):
        """D3. One run of full subscans at 7085-7155 eV every 10 eV + 7160 (~2 min); smooth offset map.
        Proposes 'subscan_map' (record; map mode off on 12/4)."""
        return self._do('d3_subscan_map', steps.d3_subscan_map, energies=energies, record=record, force=force,
                        reason=reason)

    def acceptance(self, mode=None, when='start', record=True, force=False, reason=''):
        """Acceptance scan: the 51-point production scan on the IP foil, one run, subscan at every point (~11 min;
        mode='sase': SET1 follows, ~5 min). Prints the check table; then x.cal_accept('acceptance') or
        'acceptance_sase'. when='end' = end-of-shift scan (record only)."""
        return self._do('acceptance', steps.acceptance, mode=mode, when=when, record=record, force=force,
                        reason=reason)

    def repeatability(self, scan_a=None, scan_b=None):
        """No run. Compares subscan offsets of the last two seeded acceptance scans (rms <= 0.15 eV, max <= 0.3 eV,
        drift < 0.2 eV/h). Proposes 'repeatability'."""
        return self._do('repeatability', steps.repeatability, scan_a=scan_a, scan_b=scan_b)

    def xanes(self, n=1, k_request=None, record=True, force=False, reason=''):
        """Production: n runs of the 51-point scan, full subscan, ~11 min each. Refuses ferricyanide before a passed
        acceptance this shift. k_request= overrides the K request (ACR list)."""
        return self._do('xanes', steps.xanes, n=n, k_request=k_request, record=record, force=force, reason=reason)

    # ---- 5.9 end of shift ---------------------------------------------------
    def solvent_blank(self, grid='production', record=True, force=False, reason=''):
        """Sample 'blank', one xanes (seeded) or sase_xanes, then restores the sample."""
        return self._do('solvent_blank', steps.solvent_blank, grid=grid, record=record, force=force, reason=reason)

    def end_of_shift(self):
        """No run. Finalise the calibration record and print the shift summary."""
        r = self._do('end_of_shift', steps.end_of_shift)
        self.checklist_post()
        return r

    # ---- 5.10 ---------------------------------------------------------------
    def lens_ab(self, energy=LENS_AB_EV, measure_s=60):
        """Withdrawn (D79): no prefocus lens; always refuses."""
        return self._do('lens_ab', steps.lens_ab, energy=energy, measure_s=measure_s)


def _acr():
    import mfx.undulator_timing as ut
    return f"{ut.ACR_LIST_EV} / {ut.K_MAX_EV}"


def _pp(markers):
    bad = [k for k, v in markers.items() if not v]
    return ', '.join(f"{k}.PP_BLOCK={v}" for k, v in markers.items()) + \
        (f"  \033[31m(absent: no lens_minder / S3 with the DCCM IN, 9.3)\033[0m" if bad else '')
