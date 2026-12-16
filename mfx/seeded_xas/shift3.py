"""Shift-3 tools (12-11): seeded/SASE A/B through the DCCM, seed-crystal check, EXAFS in K segments.

x.ab_compare()   timed blocks (SASE / seeded / crystal out) at one DCCM energy, one DAQ run per block, DG1 per
                 pulse and per mJ, ratios to SASE, eLog table. The FEL mode is changed by ACR between blocks.
x.seed_check()   seed crystal pitch / X / Y / yaw and chicane against the 12-06 values and the pitch-vs-SET1 fit;
                 whether the pitch follows SET1 (archiver, last 30 min).
x.exafs_plan()   EXAFS grid (XANES part + k-space part), split in K segments (+-40 eV K window, < 8 min per run).
x.exafs()        runs the segments (stretch goal): the code writes each K request (SET2 through request_k, from
                 below, AO805 watched; PI 12-10: we control K), overlap, basic_xanes with per-point dwell and TFS
                 tracking (held at the stage end beyond its range).
"""
import csv
import json
import math
import time
import urllib.parse
import urllib.request
import weakref

from . import basic
from .requests import KRequest, VernierRequest

HBAR2_2M = 3.80998            # eV A^2: E - E0 = HBAR2_2M * k^2


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return float('nan')


def _ask(x, q):
    return str(getattr(x, '_ask', input)(q)).strip().lower()


def _dccm_offset(x):
    try:
        acc = x.rec.accepted('dccm_offset')
        return float(acc['value']) if acc else 0.0
    except Exception:
        return 0.0


def _stamp():
    return time.strftime('%Y%m%dT%H%M%S')


# ---------------------------------------------------------------------------
# A/B

AB_PROMPTS = {
    'sase': "ACR: full SASE (chicane OFF, seed crystal OUT, SASE tuned for pulse energy). Enter when SASE "
            "('skip' / 'stop'): ",
    'seeded': "ACR: SEEDED (chicane ON, crystal IN, seed-follows-SET1 ON). Enter when seeded ('skip' / 'stop'): ",
    'crystal_out': "ACR: seed crystal OUT, chicane stays ON (about 20 s). Enter when out ('skip' / 'stop'): ",
}
AB_DEFAULT = ('sase', 'seeded', 'crystal_out', 'seeded', 'crystal_out', 'seeded')


def ab_compare(x, sequence=AB_DEFAULT, dwell_s=120.0, peak=True, record=True, read_dg2_s=5.0):
    """Seeded against SASE through the DCCM at the present DCCM energy (nothing else moves). For each block the
    operator confirms the FEL mode set by ACR; 'sase' first centres the SASE on the DCCM (SET1 +-10 eV in 1 eV,
    seed offset untouched); 'seeded' re-peaks the seed (x.overlap, seed offset updated); 'crystal_out' keeps SET1
    at the seeded peak (pedestal of the seeded mode). Then one DAQ run of dwell_s with a live CA mean of DG1 / GD
    (DG2 after it). Per block: DG1 - pedestal per pulse, per mJ, GD, SET1, SET2. Ratios to the mean SASE block
    (else the mean crystal_out block). Points CSV + eLog table; the runs give per-shot DG1 / XRT / PFY offline."""
    d, p = x.dev, x.profile
    if d.dccm_state() != 'IN':
        print("ab_compare: the DCCM is not IN; the comparison is through the DCCM. Insert it first.")
        return None
    ped = float(p.dg1_pedestal)
    dg1_pv, dg2_pv, gd_pv = p.throughput_monitors['DG1'], p.throughput_monitors['DG2'], p.gas_detector_pv
    vr, kr = VernierRequest(d, d.clock), KRequest(d)
    t_est = len(sequence) * (dwell_s + 60) / 60
    print(f"A/B through the DCCM at {d.dccm_rbv_eV()[0]:.2f} eV: blocks {list(sequence)}, {dwell_s:g} s each, "
          f"~{t_est:.0f} min with ACR changes; Ctrl-C ends the current block")
    rows = []
    try:
        for i, lab in enumerate(sequence):
            if lab not in AB_PROMPTS:
                raise ValueError(f"unknown block {lab!r} (use {list(AB_PROMPTS)})")
            ans = _ask(x, f"[{i + 1}/{len(sequence)}] " + AB_PROMPTS[lab])
            if ans == 'stop':
                break
            if ans == 'skip':
                continue
            poe = float('nan')
            if peak and lab == 'sase':
                ov = basic.overlap(x, half=10.0, step=1.0, read_s=1.0, update_offset=False, set_peak=True,
                                   min_contrast=1.05)
            elif peak and lab == 'seeded':
                so = float(getattr(p, 'seed_offset_eV', 0.0) or 0.0)
                ov = basic.overlap(x, half=5.0, step=0.5, read_s=1.0, centre=d.dccm_rbv_eV()[0] + so)
                poe = (ov or {}).get('peak_over_ends', float('nan'))
            if not basic.beam_check(x, f'ab_compare {lab}'):
                print(f"block {lab} skipped (beam check)")
                continue
            daq = basic.DaqRun(d, d.clock, printer=print)
            run, rd, rd2 = None, {}, {}
            t0 = time.time()
            try:
                run = daq.begin(record)
                rd = d.read_mean(dg1_pv, gd_pv, float(dwell_s)) or {}
                if read_dg2_s:
                    rd2 = d.read_mean(dg2_pv, gd_pv, float(read_dg2_s)) or {}
            except KeyboardInterrupt:
                print(f"block {lab} ended early (Ctrl-C)")
            finally:
                try:
                    daq.end()
                except Exception as ex:
                    print(f"WARNING DAQ end: {ex!r}; end the run from the DAQ GUI")
            t1 = time.time()
            sig, gd = _f(rd.get('signal')), _f(rd.get('norm'))
            dg1 = sig - ped
            row = dict(block=i, label=lab, run=run, t_start=t0, t_end=t1, dg1=dg1, gd_mJ=gd,
                       dg1_per_mJ=dg1 / gd if gd and gd > 0 else float('nan'), dg2=_f(rd2.get('signal')),
                       set1_eV=vr.get(), set2_eV=kr.get(), dccm_eV=d.dccm_rbv_eV()[0], peak_over_ends=poe,
                       n=rd.get('n_signal'))
            rows.append(row)
            print(f"  block {lab}: run {run}, DG1 {dg1:.0f} per pulse, GD {gd:.3f} mJ, DG1/mJ {row['dg1_per_mJ']:.0f}")
    except KeyboardInterrupt:
        print("ab_compare: stopped (Ctrl-C)")
    if not rows:
        return dict(rows=[])
    out = x.shift_dir / 'points' / f"ab_compare_{_stamp()}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    def mean(lab, k):
        v = [r[k] for r in rows if r['label'] == lab and r[k] == r[k]]
        return sum(v) / len(v) if v else float('nan')
    ref_lab = 'sase' if any(r['label'] == 'sase' for r in rows) else 'crystal_out'
    rp, rm = mean(ref_lab, 'dg1'), mean(ref_lab, 'dg1_per_mJ')
    lines = [f"A/B through the DCCM at {rows[0]['dccm_eV']:.2f} eV (reference: {ref_lab}); points {out}",
             f"{'blk':>3} {'mode':12s} {'run':>5} {'DG1/pulse':>9} {'GD mJ':>6} {'DG1/mJ':>7} {'G_pulse':>7} "
             f"{'G_mJ':>6} {'peak/ends':>9}"]
    for r in rows:
        gp = r['dg1'] / rp if rp and rp > 0 else float('nan')
        gm = r['dg1_per_mJ'] / rm if rm and rm > 0 else float('nan')
        r['G_pulse'], r['G_mJ'] = gp, gm
        lines.append(f"{r['block']:3d} {r['label']:12s} {str(r['run']):>5} {r['dg1']:9.0f} {r['gd_mJ']:6.3f} "
                     f"{r['dg1_per_mJ']:7.0f} {gp:7.2f} {gm:6.2f} {r['peak_over_ends']:9.2f}")
    gsp, gsm = mean('seeded', 'dg1') / rp if rp else float('nan'), mean('seeded', 'dg1_per_mJ') / rm if rm else float('nan')
    lines.append(f"SEEDED / {ref_lab.upper()}: G_pulse {gsp:.2f}, G_mJ {gsm:.2f}  (expected 4-8; shift 2 estimate "
                 f"~1 per pulse, ~2 per mJ). Offline per shot: offline/xc.py <run>")
    if ref_lab == 'sase' and any(r['label'] == 'crystal_out' for r in rows):
        lines.append(f"seeded / crystal-out (seeded-mode pedestal): {mean('seeded', 'dg1') / mean('crystal_out', 'dg1'):.2f} per pulse")
    txt = '\n'.join(lines)
    print(txt)
    x.log(txt)
    return dict(rows=rows, csv=str(out), G_pulse=gsp, G_mJ=gsm, reference=ref_lab)


# ---------------------------------------------------------------------------
# seed crystal

def _arch(p, pv, t0=None, t1=None, timeout=10.0):
    """Archiver samples [(t, value)] between t0 and t1 (UTC epoch; default: the last value only)."""
    now = time.time()
    t1 = now if t1 is None else t1
    t0 = (t1 - 1.0) if t0 is None else t0
    iso = lambda t: time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(t))
    q = urllib.parse.urlencode({'pv': pv, 'from': iso(t0), 'to': iso(t1)})
    data = json.load(urllib.request.urlopen(p.archiver_url + '?' + q, timeout=timeout))
    return [(r['secs'] + r['nanos'] * 1e-9, _f(r['val'])) for r in data[0]['data']]


def _read(x, pv):
    v = None
    try:
        v = x.dev.get(pv)
    except Exception:
        v = None
    if v is not None and _f(v) == _f(v):
        return _f(v), 'CA'
    try:
        a = _arch(x.profile, pv)
        return (a[-1][1], 'archiver') if a else (float('nan'), 'none')
    except Exception:
        return float('nan'), 'none'


def seed_check(x, e_set1=None, follow_min=30.0):
    """Read-only: seed crystal pitch / X / Y / yaw and the chicane (CA, else the archiver) against the 12-06
    working values and the pitch-vs-SET1 fit at SET1 (or e_set1). With the archiver, checks over the last
    follow_min minutes that the pitch followed SET1 (seed-follows-SET1). Prints what to tell ACR."""
    p = x.profile
    vals = {k: _read(x, getattr(p, k)) for k in ('seed_pitch_pv', 'seed_x_pv', 'seed_y_pv', 'seed_yaw_pv',
                                                  'chicane_pv', 'vernier_pv')}
    pitch, x_ = vals['seed_pitch_pv'][0], vals['seed_x_pv'][0]
    set1 = float(e_set1) if e_set1 is not None else vals['vernier_pv'][0]
    a, b = p.seed_pitch_fit
    want = a * set1 + b if set1 == set1 else float('nan')
    out, warn = [], []
    out.append(f"seed check (SET1 {set1:.2f} eV):")
    for k, lab in (('seed_pitch_pv', 'pitch'), ('seed_x_pv', 'X'), ('seed_y_pv', 'Y'), ('seed_yaw_pv', 'yaw'),
                   ('chicane_pv', 'chicane BACT')):
        v, src = vals[k]
        out.append(f"  {lab:13s} {v:10.3f}   ({getattr(p, k)}, {src})")
    out.append(f"  pitch predicted for SET1 {set1:.1f}: {want:.3f} deg (12-06 fit {a}*SET1{b:+.2f})")
    if pitch == pitch and want == want and abs(pitch - want) > p.seed_pitch_tol_deg:
        warn.append(f"PITCH {pitch:.2f} deg is {pitch - want:+.2f} deg from the 12-06 prediction {want:.2f}: tell ACR "
                    f"'start the seed crystal at {want:.1f} deg (+-0.3) for SET1 {set1:.0f} eV'")
    if x_ == x_:
        state = 'IN' if abs(x_ - p.seed_x_in) < 0.5 else ('OUT' if abs(x_ - p.seed_x_out) < 0.5 else 'between')
        out.append(f"  crystal {state} (in {p.seed_x_in}, out {p.seed_x_out})")
        if state != 'IN':
            warn.append(f"seed crystal {state} (X {x_:.2f}; in = {p.seed_x_in})")
    ch = vals['chicane_pv'][0]
    if ch == ch and abs(ch) < p.chicane_on_min:
        warn.append(f"chicane OFF (BACT {ch:.2f}): no seeding")
    for k, ref, lab in (('seed_y_pv', p.seed_y_ref, 'Y'), ('seed_yaw_pv', p.seed_yaw_ref, 'yaw')):
        v = vals[k][0]
        if v == v and abs(v - ref) > 0.3:
            warn.append(f"{lab} {v:.2f} differs from the 12-06 seeding value {ref} (tell ACR if seeding is weak)")
    try:
        t1 = time.time()
        ps = _arch(p, p.seed_pitch_pv, t1 - 60 * follow_min, t1)
        ss = _arch(p, p.vernier_pv, t1 - 60 * follow_min, t1)
        if len(ss) >= 2 and len(ps) >= 1:
            ds = max(v for _, v in ss) - min(v for _, v in ss)
            dp = max(v for _, v in ps) - min(v for _, v in ps)
            out.append(f"  last {follow_min:g} min: SET1 range {ds:.1f} eV, pitch range {dp:.2f} deg "
                       f"(following: about {a * ds:.2f} deg expected)")
            if ds > 3 and dp < 0.3 * a * ds:
                warn.append(f"the pitch did NOT follow SET1 (SET1 moved {ds:.1f} eV, pitch {dp:.2f} deg): ask ACR to "
                            f"turn seed-follows-SET1 on")
    except Exception as e:
        out.append(f"  follow check skipped (archiver: {type(e).__name__})")
    out += [f"  !! {w}" for w in warn] or ["  OK: crystal in, chicane on, pitch within tolerance"]
    txt = '\n'.join(out)
    print(txt)
    x.log(txt)
    return dict(values={k: v[0] for k, v in vals.items()}, predicted_pitch=want, warnings=warn)


# ---------------------------------------------------------------------------
# EXAFS

def exafs_grid(e_start=7100.0, e_xanes_end=7170.0, xanes_step=1.0, k_max=8.0, k_step=0.05, e_k0=7112.0,
               dwell=3.0, kweight=1.0, dwell_max=10.0):
    """[(E, dwell)]: E from e_start to e_xanes_end in xanes_step (dwell), then constant steps in k from
    k(e_xanes_end) to k_max (E = E0 + 3.81 k^2, E0 = e_k0) with dwell * (k / k_first)^kweight, at most dwell_max."""
    pts = []
    e = float(e_start)
    while e < e_xanes_end - 1e-9:
        pts.append((round(e, 3), float(dwell)))
        e += xanes_step
    k0 = math.sqrt(max(e_xanes_end - e_k0, 0.0) / HBAR2_2M)
    n = int(math.floor((k_max - k0) / k_step + 1e-9))
    for i in range(n + 1):
        k = k0 + i * k_step
        pts.append((round(e_k0 + HBAR2_2M * k * k, 3), min(float(dwell) * (k / k0) ** kweight if k0 > 0 else dwell,
                                                            float(dwell_max))))
    return pts


def exafs_segments(x, pts, seg_width=70.0, t_max_s=480.0, overhead_s=2.5):
    """Split [(E, dwell)] into K segments: each spans <= seg_width eV of SET1 (inside the +-40 eV K window around
    its K request) and is estimated < t_max_s (Jungfrau file limit at ~10.6 min). K request = mid SET1 (0.5 eV)."""
    p = x.profile
    off = _dccm_offset(x)
    so = float(getattr(p, 'seed_offset_eV', 0.0) or 0.0)
    seg_width = min(float(seg_width), 2 * p.k_window_half_eV - 10.0)
    segs, cur = [], []
    for e, dw in pts:
        s1 = e - off + so
        t = sum(v + overhead_s for _, v in cur) + dw + overhead_s
        if cur and ((s1 - (cur[0][0] - off + so)) > seg_width or t > t_max_s):
            segs.append(cur)
            cur = []
        cur.append((e, dw))
    if cur:
        segs.append(cur)
    out = []
    for sg in segs:
        s1 = [e - off + so for e, _ in sg]
        k = round((min(s1) + max(s1)) / 2 * 2) / 2
        out.append(dict(E=[e for e, _ in sg], dwell=[v for _, v in sg], set1=(min(s1), max(s1)), k_request=k,
                        est_s=sum(v + overhead_s for _, v in sg)))
    return out


def exafs_plan(x, quiet=False, **grid_kw):
    """Print (and return) the EXAFS segments for the grid options of exafs_grid()."""
    seg_kw = {k: grid_kw.pop(k) for k in ('seg_width', 't_max_s', 'overhead_s') if k in grid_kw}
    pts = exafs_grid(**grid_kw)
    segs = exafs_segments(x, pts, **seg_kw)
    p = x.profile
    a = getattr(p, 'tfs_focus_anchor', None)
    if not quiet:
        tot = sum(s['est_s'] for s in segs)
        print(f"EXAFS plan: {len(pts)} points {pts[0][0]:.1f}-{pts[-1][0]:.1f} eV, {len(segs)} K segments, "
              f"~{tot / 60:.0f} min of scanning + ~5 min per K change (ACR) and overlap")
        print(f"  {'seg':>3} {'E range (eV)':>17} {'pts':>4} {'dwell s':>8} {'min':>5} {'K request':>9} "
              f"{'SET1 range':>17}  TFS")
        lo, hi = p.tfs_stage_range_mm
        for i, s in enumerate(segs):
            tz = ''
            if a:
                z = [basic.tfs_target(p, e, a) for e in (s['E'][0], s['E'][-1])]
                zc = [min(max(v, lo + p.tfs_track_backlash_mm), hi) for v in z]
                tz = f"{zc[0]:.0f}->{zc[1]:.0f} mm" + (
                    f" (held; {basic.defocus_um(z[1] - zc[1]):.0f} um at the end)" if abs(z[1] - zc[1]) > 1e-6 else '')
            print(f"  {i:3d} {s['E'][0]:8.1f}-{s['E'][-1]:8.1f} {len(s['E']):4d} {min(s['dwell']):3.1f}-"
                  f"{max(s['dwell']):<4.1f} {s['est_s'] / 60:5.1f} {s['k_request']:9.1f} "
                  f"{s['set1'][0]:8.1f}-{s['set1'][1]:8.1f}  {tz}")
        if not a:
            print("  TFS: no anchor this shift (x.tfs_anchor) -> the stage stays fixed")
    return segs


def exafs(x, tfs=True, overlap=True, start_segment=0, dry=False, **grid_kw):
    """EXAFS in K segments (one DAQ run each, < 8 min). For each segment: if its SET1 range leaves the present
    K window, the code writes the K request (KRequest.place: K - 5 eV then K, through request_k, AO805 watched);
    x.goto(first energy); overlap (+-6 eV, seed offset updated); basic_xanes on the segment with per-point dwell
    and TFS tracking (held at the stage end beyond its range). Needs the K lock open (x.first_use_k this shift)
    and K max (mfx.undulator_timing.K_MAX_EV) above the highest K request; offers to raise K max. Stops on an
    incomplete scan, an overlap with no peak, or Ctrl-C. start_segment= resumes. Grid: see exafs_grid."""
    import mfx.undulator_timing as ut
    d, p = x.dev, x.profile
    segs = exafs_plan(x, **dict(grid_kw))
    if dry:
        return segs
    try:
        k_open = d.interlock.is_open('k')
    except Exception:
        k_open = False
    if not k_open:
        print("EXAFS: the K lock is closed this session: run x.first_use_k() first (one K request and back, AO805 "
              "checked), then x.exafs() again")
        return None
    k_need = max(s['k_request'] for s in segs[int(start_segment):])
    if ut.K_MAX_EV < k_need:
        lo, hi, step = ut.ACR_LIST_EV
        hi_new = max(hi, lo + step * math.ceil((k_need - lo) / step))
        if _ask(x, f"K max is {ut.K_MAX_EV:.1f} eV, the EXAFS needs K up to {k_need:.1f} eV. Raise the K list to "
                   f"{lo:.1f}-{hi_new:.1f} eV / K max {hi_new:.1f} eV? yes/no: ") != 'yes':
            print("EXAFS: not started (K max)")
            return None
        print(f"K list / K max now {ut.set_acr_list(lo, hi_new, step, k_max=hi_new)}")
    if tfs and not getattr(p, 'tfs_focus_anchor', None):
        print("EXAFS: no TFS anchor this shift: running with the stage fixed")
        tfs = False
    if _ask(x, f"Start EXAFS segments {start_segment}-{len(segs) - 1} (the code moves K at each segment)? yes/no: ") != 'yes':
        print("EXAFS: not started")
        return None
    kr = KRequest(d)
    done = []
    stamp = _stamp()
    try:
        for i in range(int(start_segment), len(segs)):
            s = segs[i]
            k_now = kr.get()
            lo, hi = s['set1']
            margin = p.k_window_half_eV - 5.0
            if not (k_now == k_now and lo >= k_now - margin and hi <= k_now + margin):
                print(f"\n=== EXAFS segment {i}: K request {k_now:.1f} -> {s['k_request']:.1f} eV (SET1 {lo:.1f}-{hi:.1f}) ===")
                t0 = time.time()
                kr.place(s['k_request'])
                print(f"K request {kr.get():.1f} eV done in {time.time() - t0:.0f} s")
            else:
                print(f"\n=== EXAFS segment {i}: K request stays {k_now:.1f} eV (SET1 {lo:.1f}-{hi:.1f}) ===")
            basic.goto(x, s['E'][0])
            if overlap:
                so = float(getattr(x.profile, 'seed_offset_eV', 0.0) or 0.0)
                ov = basic.overlap(x, half=6.0, step=0.5, read_s=2.0, centre=d.dccm_rbv_eV()[0] + so)
                if not ov or ov.get('peak_set1_eV') is None:
                    if _ask(x, "overlap found no peak (seeding lost at this K?): 'go' scans with the old seed offset, "
                               "anything else stops: ") != 'go':
                        print(f"EXAFS: stopped at segment {i} (resume with start_segment={i})")
                        break
            r = basic.basic_xanes(x, grid=s['E'], dwell=s['dwell'], tfs=tfs, tfs_clamp=True) or {}
            done.append(dict(segment=i, run=r.get('run'), status=r.get('status'), k_request=kr.get(),
                             e0=s['E'][0], e1=s['E'][-1], n=len(s['E'])))
            x.log(f"EXAFS segment {i}: run {r.get('run')} {r.get('status')}, {s['E'][0]:.1f}-{s['E'][-1]:.1f} eV, "
                  f"K request {kr.get():.1f}")
            if r.get('status') != 'complete':
                print(f"STOP: segment {i}: {r.get('status')} (resume with start_segment={i})")
                break
    except KeyboardInterrupt:
        print("EXAFS: stopped (Ctrl-C)")
    except Exception as e:
        print(f"EXAFS: stopped: {type(e).__name__}: {e} (resume with start_segment={len(done) + int(start_segment)})")
    out = x.shift_dir / 'points' / f"exafs_{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dict(segments=done, grid_kw=grid_kw, dccm_offset_eV=_dccm_offset(x)), indent=1))
    x.log(f"EXAFS summary: {len(done)} segments " + ', '.join(f"{q['segment']}:run {q['run']} {q['status']}"
                                                            for q in done) + f"; {out}")
    return done


# ---------------------------------------------------------------------------
# XRT spectrometer initial calibration (PI procedure 12-10)
#   1. pink SASE; FEE slits closed horizontally (the code moves sl1l0 when it can, else [op]), line on the XRT camera
#   2. x.xrt_rock(): maximise the XRT signal over the crystal angle (slitted beam)
#   3. FEE slits back to their width before step 1 (code, or [op])
#   4. x.xrt_calibrate_foil(): Fe foil out/in on the XRT -> edge pixel = 7111.2 eV -> energy at the camera centre,
#      XRT reference and pixel map. The energy map follows the camera arm tth, not the crystal angle th (12/6 run 48
#      and 12/11 run 84: Fe edge px 963 / 944-950 at the same tth with th 0.11 deg apart); th sets only the intensity.
#
# FEE power slits SL1L0 (lcls-plc-lfe-motion FB_SLITS + lcls-twincat-motion FB_StatePTPMove): the x blades move only
# when XWID_REQ CHANGES (writing the value the PLC holds does nothing), a request written while they move is lost, GO
# is not used (pcdsdevices 11.2.0 never writes it), nothing stops them on Ctrl-C, and the IOC polls the blade DMOVs
# and ACTUAL_XWIDTH separately at ~1 Hz. So the code never writes while the blades move, never re-writes the held
# request and judges a move on fresh reads (not PVPositioner.move: it needs DMOV 1->0->1 and misses short moves).
# Right after a write the IOC can still show the state before it for over 1 s (archiver 12-11: DMOV 0 posted 1.09 and
# 1.17 s after a write, 2 of 9 writes): no idle / done judgement on reads earlier than FEE_SLIT_TAKEN_S after it.
# The pswww eLog post has no timeout: no x.log while the slits read narrowed (held, posted once they read open).

E_FE = 7111.2
XRT_TTH_CENTRE_OFFSET_EV = -4.5   # camera centre real energy - GUI energy of tth (12-11 run 84; 12-06 -5.3)

FEE_SLITS_NAME = 'sl1l0'      # FEE power slits SL1L0:POWER (pcdsdevices PowerSlits), loaded in every mfx3 session
XRT_ROCK_SLIT_MM = 0.0        # x width for the XRT rock: PI 12-11 SL1L0 gap 25 um = nominal reading '0'
FEE_SLIT_TOL_MM = 0.02        # 'already there': no write
FEE_SLIT_OPEN_MIN_MM = 1.0    # an x width below this is narrowed (12-11 nominal 10.0 x 10.0 mm)
FEE_SLIT_MAX_MM = 12.0        # x.fee_slits refuses other widths (0-12 mm) unless force=True
FEE_SLIT_XCEN_TOL_MM = 0.02   # XCEN_REQ vs the actual x centre (the PLC centres every width request on XCEN_REQ)
FEE_SLIT_SPEED_MM_S = 0.36    # x width speed (archiver 12-11: 10.0 -> 0.0 mm in ~27 s)
FEE_SLIT_BASE_S = 10.0        # move bound: FEE_SLIT_BASE_S + 1.5 x the travel time
FEE_SLIT_POLL_S = 0.5         # read period during a move
FEE_SLIT_IDLE_S = 1.1         # > one IOC poll: idle = DMOV 1 and the readback unchanged on 3 reads this far apart
FEE_SLIT_TAKEN_S = 2.5        # after this code's XWID_REQ write, reads are trusted from this long on (> 2 x 1.17 s)
FEE_SLIT_SAY_S = 5.0          # a progress line this often while waiting for the blades to stop
_SLIT_WRITES = weakref.WeakKeyDictionary()     # slits object -> (time, value) of this code's last XWID_REQ write


def _get(obj, path=''):
    """Fresh read (get(use_monitor=False), not the monitor cache) of obj or of its signal at path, e.g.
    'xwidth.readback'; NaN when it fails."""
    try:
        for a in filter(None, path.split('.')):
            obj = getattr(obj, a)
        return _f(obj.get(use_monitor=False))
    except Exception:
        return float('nan')


def _slit_read(s):
    """(x width readback, north DMOV, south DMOV, XWID_REQ_RBV), fresh reads."""
    return (_get(s, 'xwidth.readback'), _get(s, 'done_north'), _get(s, 'done_south'),
            _get(s, 'xwidth.setpoint'))


def _slit_width(x):
    """FEE slit x width readback (mm; read only, no write access needed), NaN when not readable."""
    try:
        return _get(x.dev.fee_slits, 'xwidth.readback')
    except Exception:
        return float('nan')


def _width_txt(xw):
    """'x width reads 0.15 mm', or 'x width not readable here'."""
    return f"x width reads {xw:.2f} mm" if xw == xw else "x width not readable here"


def _slit_tol(w):
    """Success tolerance of a slit move to w mm: max(0.05 mm, 10 % of w)."""
    return max(0.05, 0.1 * abs(float(w)))


def _slit_timeout(dw):
    """Bound (s) of a slit move over dw mm: FEE_SLIT_BASE_S + 1.5 x the travel time."""
    return FEE_SLIT_BASE_S + 1.5 * abs(float(dw)) / FEE_SLIT_SPEED_MM_S


def _check_slit_mm(slit_mm):
    """ValueError unless 0 <= slit_mm <= 1 mm (the x width for the rock)."""
    if not 0.0 <= float(slit_mm) <= 1.0:
        raise ValueError(f"slit_mm={slit_mm}: the x width for the rock is 0-1 mm (PI 12-11: 0, a 25 um gap)")


def _slits(x):
    """(FEE slits object, '') when this session may move the horizontal width, else (None, why): XWID_REQ connected
    and writable, the x width readable, XCEN_REQ = the actual x centre (the PLC centres every width request on
    XCEN_REQ, so a mismatch would also move the aperture)."""
    try:
        s = x.dev.fee_slits
    except Exception as e:
        return None, f"{FEE_SLITS_NAME} not available ({type(e).__name__}: {e})"
    if s is None:
        return None, f"{FEE_SLITS_NAME} is not in this session"
    try:
        sp = s.xwidth.setpoint
        sp.wait_for_connection(timeout=2.0)
        writable = sp.connected and sp.write_access         # write_access reads True before the PV connects
    except Exception as e:
        return None, f"{FEE_SLITS_NAME} x width request XWID_REQ not connected ({type(e).__name__}: {e})"
    if not writable:
        return None, f"{FEE_SLITS_NAME}: no CA write access to the x width from this host"
    w = _get(s, 'xwidth.readback')
    if w != w:
        return None, f"{FEE_SLITS_NAME} x width not readable"
    c_req, c = _get(s, 'xcenter.setpoint'), _get(s, 'xcenter.readback')
    if c_req != c_req or c != c:
        return None, f"{FEE_SLITS_NAME} x centre not readable (XCEN_REQ {c_req:.3f}, ACTUAL_XCENTER {c:.3f})"
    if not abs(c_req - c) <= FEE_SLIT_XCEN_TOL_MM:
        return None, (f"{FEE_SLITS_NAME}: XCEN_REQ {c_req:+.3f} mm but the x centre reads {c:+.3f} mm: a width "
                      f"request would also re-centre the aperture on XCEN_REQ")
    return s, ''


def _slit_wrote(x, s, value):
    """Note this code's XWID_REQ write to s (now, value): the IOC can show the state before it for over 1 s."""
    try:
        _SLIT_WRITES[s] = (x.dev.clock.time(), float(value))
    except TypeError:                   # not usable as a weak key: no note, no wait
        pass


def _slit_recent(x, s):
    """(age s, value) of this code's last XWID_REQ write to s while under FEE_SLIT_TAKEN_S old, else (None, None)."""
    try:
        t, v = _SLIT_WRITES.get(s, (None, None))
    except TypeError:
        return None, None
    age = None if t is None else x.dev.clock.time() - t
    return (age, v) if age is not None and 0.0 <= age < FEE_SLIT_TAKEN_S else (None, None)


def _slit_wait_idle(x, s, timeout=None):
    """Wait (bounded) until the x blades are idle: not before FEE_SLIT_TAKEN_S after this code's last XWID_REQ write
    (until then the IOC can show the state before it), then N and S DMOV 1 and the x width readback unchanged on
    three fresh reads FEE_SLIT_IDLE_S apart (two IOC polls). A line every FEE_SLIT_SAY_S while they move. Returns the
    readback; RuntimeError when still moving after timeout."""
    clk = x.dev.clock
    age, _ = _slit_recent(x, s)
    if age is not None:
        clk.sleep(FEE_SLIT_TAKEN_S - age)
    tmo = _slit_timeout(FEE_SLIT_MAX_MM) if timeout is None else float(timeout)
    t0 = t_say = clk.time()
    reads = [_slit_read(s)]
    while True:
        clk.sleep(FEE_SLIT_IDLE_S)
        reads = (reads + [_slit_read(s)])[-3:]
        rb, dn, ds, req = reads[-1]
        rbs = [r[0] for r in reads]
        if (len(reads) == 3 and all(r[1] == r[2] == 1 for r in reads) and all(v == v for v in rbs)
                and max(rbs) - min(rbs) <= 0.005):
            return rb
        if clk.time() - t0 > tmo:
            raise RuntimeError(f"FEE slits not idle after {tmo:.0f} s (x width {rb:.3f} mm, DMOV N/S {dn:g}/{ds:g})")
        if clk.time() - t_say >= FEE_SLIT_SAY_S:
            t_say = clk.time()
            print(f"FEE slits: waiting for the blades to stop: x width {rb:.2f} mm (XWID_REQ {req:.2f}, DMOV N/S "
                  f"{dn:g}/{ds:g})")


def _slit_move(x, s, width_mm, timeout=None, log=None):
    """FEE slit x width to width_mm (vertical untouched) the way the PLC needs it: wait until the blades are idle,
    write XWID_REQ once (width + 0.001 when the PLC already holds width), then poll the readback and the N/S DMOV
    (fresh reads, from FEE_SLIT_TAKEN_S after the write) until within max(0.05 mm, 10 %) with both DMOV 1 on two
    reads running. Within 0.02 mm with the request there: no write. RuntimeError when not there within timeout
    (default 10 s + 1.5 x the travel time). log: x.log by default. Returns the readback."""
    clk, log = x.dev.clock, (x.log if log is None else log)
    w = float(width_mm)
    w0 = _slit_wait_idle(x, s)
    req = _get(s, 'xwidth.setpoint')
    if abs(w0 - w) <= FEE_SLIT_TOL_MM and abs(req - w) <= FEE_SLIT_TOL_MM:
        log(f"FEE slits {FEE_SLITS_NAME}: x width {w0:.3f} mm, already at {w:.3f}")
        return w0
    cmd = w + 0.001 if abs(req - w) <= 1e-4 else w           # an unchanged request does nothing
    tmo = _slit_timeout(w0 - w) if timeout is None else float(timeout)
    print(f"FEE slits: x width {w0:.2f} -> {w:.2f} mm, ~{abs(w0 - w) / FEE_SLIT_SPEED_MM_S + 2:.0f} s, do not Ctrl-C")
    _slit_wrote(x, s, cmd)                                    # before the put: a Ctrl-C right after it must see it
    s.xwidth.setpoint.put(cmd, wait=False)
    t0, tol, n = clk.time(), _slit_tol(w), 0
    while True:
        clk.sleep(FEE_SLIT_POLL_S)
        rb, dn, ds, _ = _slit_read(s)
        fresh = clk.time() - t0 >= FEE_SLIT_TAKEN_S             # the PLC has the request and the IOC has polled
        n = n + 1 if (fresh and abs(rb - w) <= tol and dn == 1 and ds == 1) else 0
        if n >= 2:
            break
        if clk.time() - t0 > tmo:
            raise RuntimeError(f"FEE slit x width reads {rb:.3f} mm {tmo:.0f} s after the request {cmd:.3f} mm "
                               f"(DMOV N/S {dn:g}/{ds:g})")
    log(f"FEE slits {FEE_SLITS_NAME}: x width {w0:.3f} -> {rb:.3f} mm (XWID_REQ {cmd:.3f})")
    return rb


def _slit_hint(s, w, req=None):
    """By-hand ways back to x width w that work on this PLC (it moves only on a CHANGED request and drops one written
    while the blades move): x.fee_slits(w) first, it waits for the blades and sends a changed value."""
    req = _get(s, 'xwidth.setpoint') if req is None else req
    v = w if abs(req - w) > 1e-4 else w + 0.001
    return (f"x.fee_slits({w:.2f}) (waits for the blades, then sends a changed request), or after DMOV is 1 the FEE "
            f"slits screen, X width {v:.3f} mm, or {FEE_SLITS_NAME}.xwidth.setpoint.put({v:.3f}) (XWID_REQ_RBV reads "
            f"{req:.3f}: the PLC moves only on a changed request); then x.fee_slits() to check")


def _slit_state(x, s, w, err=None):
    """Where the x blades are when width w was not reached (err: why), and the way back that works on this PLC."""
    rb, dn, ds, req = _slit_read(s)
    age, v = _slit_recent(x, s)
    if age is None and not (dn == 0 or ds == 0):
        return f"x width reads {rb:.3f} mm (DMOV N/S {dn:g}/{ds:g}). By hand: {_slit_hint(s, w, req)}"
    if age is None and isinstance(err, RuntimeError):         # a move / idle bound passed with a DMOV still 0
        return (f"DMOV N/S {dn:g}/{ds:g} after the bound (x width {rb:.3f} mm, XWID_REQ {req:.3f}): a blade may be in "
                f"fault, see the FEE slits screen; x.fee_slits({w:.2f}) once both DMOV read 1")
    req = req if age is None else v                           # the IOC may not show this code's write yet
    eta = abs(req - rb) / FEE_SLIT_SPEED_MM_S
    if abs(req - w) <= _slit_tol(w):
        return (f"the blades are still moving to XWID_REQ {req:.3f} (x width now {rb:.3f} mm, ~{eta:.0f} s more): "
                f"x.fee_slits({w:.2f}) waits for them and checks")
    return (f"blades still moving (x width now {rb:.3f} mm, XWID_REQ {req:.3f}, ~{eta:.0f} s more): the PLC ignores "
            f"requests until they stop. Run x.fee_slits({w:.2f}), which waits for them and re-sends a changed value")


def _slit_eta(x, s, w):
    """(s until the x blades stop, s from there to width w): from the readback and, while they move, the request
    they go to (XWID_REQ_RBV, or this code's write while the IOC may not show it); stopped: where they are."""
    rb, dn, ds, req = _slit_read(s)
    age, v = _slit_recent(x, s)
    if age is not None:
        req = v
    elif not (dn == 0 or ds == 0):
        req = rb                        # stopped, also short of a request the PLC did not carry out
    return abs(req - rb) / FEE_SLIT_SPEED_MM_S, abs(w - req) / FEE_SLIT_SPEED_MM_S


def _slit_restore(x, s, width_mm, log=None, after=None):
    """FEE slit x width back to width_mm, after the blades stop (the PLC finishes any move). after: the exception
    (Ctrl-C, error) that stopped the close or the rock; says so first, with the expected wait. Never raises: on
    failure prints (log=, else print) a line without CA reads, then where the blades are and a recovery that works
    on this PLC. Returns True when back."""
    w = float(width_mm)
    say = log or print
    try:
        if after is not None:
            why = 'Ctrl-C' if isinstance(after, KeyboardInterrupt) else type(after).__name__
            print(f"FEE slits ({why}): putting the x width back to {w:.2f} mm first, once the blades stop (nothing "
                  f"stops the PLC); do not Ctrl-C again")
            t1, t2 = _slit_eta(x, s, w)
            if t1 == t1 and t2 == t2:
                print(f"FEE slits: ~{t1:.0f} s for the blades to stop, ~{t2:.0f} s to reopen")
        _slit_move(x, s, w, log=log)
        return True
    except BaseException as e:          # a second Ctrl-C included: the warning must still be printed
        err = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
        say(f"WARNING FEE slits NOT put back to {w:.2f} mm ({err}): x.fee_slits({w:.2f}) puts them back")
        try:                            # CA reads: a further Ctrl-C loses only this detail
            say(f"FEE slits: {_slit_state(x, s, w, e)}")
        except BaseException:
            pass
        return False


def _slit_start(x, s):
    """(x width, width to put back) with the blades idle: the request XWID_REQ when it agrees with the readback
    (within the move tolerance), else the readback."""
    w0 = _slit_wait_idle(x, s)
    sp0 = _get(s, 'xwidth.setpoint')
    return w0, (sp0 if abs(sp0 - w0) <= _slit_tol(sp0) else w0)


def _hold(held):
    """Log function while the FEE slits are narrowed: prints the line and keeps it in held for the eLog
    (_post_held once they are open again: the pswww post has no timeout)."""
    def log(msg):
        print(msg)
        held.append(msg)
    return log


def _post_held(x, held):
    """x.log the lines held back while the FEE slits were narrowed, oldest first."""
    while held:
        x.log(held.pop(0))


def _choice(x, q, choices, tries=10):
    """_ask until the answer is one of choices ('' = Enter); 'stop' after `tries` other answers."""
    for _ in range(int(tries)):
        a = _ask(x, q)
        if a in choices:
            return a
        print(f"  {a!r}: not an answer here (" + ', '.join(repr(c) if c else 'Enter' for c in choices) + ")")
    return 'stop'


def fee_slits(x, xwidth=None, force=False, timeout=None):
    """FEE power slits SL1L0 (hutch-python sl1l0). No argument: print the x / y widths, the x centre and the blade
    DMOVs (read only), whether the blades stopped away from XWID_REQ (a lost or refused request), then whether this
    session may move the x width. xwidth=<mm> (0-12 mm, else force=True): move the horizontal width the way the PLC
    needs it (idle blades, one changed request) and wait; no eLog line when that leaves the slits narrowed. Returns
    the x width readback (mm)."""
    if xwidth is None:
        try:
            s = x.dev.fee_slits
        except Exception:
            s = None
        if s is None:
            print(f"FEE slits: {FEE_SLITS_NAME} is not in this session")
            return None
        xw, dn, ds, req = _slit_read(s)
        print(f"FEE slits {FEE_SLITS_NAME}: x width {xw:.3f} mm (XWID_REQ {req:.3f}), y width "
              f"{_get(s, 'ywidth.readback'):.3f} mm, x centre {_get(s, 'xcenter.readback'):+.3f} mm (XCEN_REQ "
              f"{_get(s, 'xcenter.setpoint'):+.3f}), DMOV N/S {dn:g}/{ds:g}"
              + (' (moving, or a blade fault)' if dn == 0 or ds == 0 else ''))
        ok, why = _slits(x)
        if dn == 1 and ds == 1 and _slit_recent(x, s)[0] is None and abs(req - xw) > _slit_tol(req):
            print(f"  the blades stopped at {xw:.3f} mm, not at XWID_REQ {req:.3f}: that request was lost (written "
                  f"while they moved) or refused; " + (f"x.fee_slits({req:.2f}) re-sends it" if ok is not None else
                                                       "re-send it on the FEE slits screen with a value different "
                                                       "from XWID_REQ_RBV"))
        print("  this session may move the x width: x.fee_slits(<mm>)" if ok is not None else
              f"  this session may NOT move the x width: {why}. By hand: the FEE slits screen")
        return xw
    w = float(xwidth)
    if not (force or 0.0 <= w <= FEE_SLIT_MAX_MM):
        raise ValueError(f"x width {w:g} mm is outside 0-{FEE_SLIT_MAX_MM:g} mm (force=True sends it anyway)")
    s, why = _slits(x)
    if s is None:
        print(f"FEE slits: {why}. By hand: the FEE slits screen (X width {w:.2f} mm)")
        return None
    try:
        return _slit_move(x, s, w, timeout=timeout, log=x.log if w >= FEE_SLIT_OPEN_MIN_MM else print)
    except KeyboardInterrupt:
        print("FEE slits: Ctrl-C: the PLC finishes the move anyway (nothing stops it); x.fee_slits() reads the width")
        raise


def xrt_gui_th(e_eV, offset_deg=0.0):
    """Crystal angle the XRT GUI (mfx/xrt_spec.py get_feespec_positions) uses for e_eV: 140.08 - 21.2 E + 1.02 E^2."""
    E = float(e_eV) / 1000.0
    return 140.08 - 21.2 * E + 1.02 * E * E + float(offset_deg)


def xrt_gui_energy(th_deg, offset_deg=0.0):
    """Energy (eV) the XRT GUI associates with a crystal angle (inverse of xrt_gui_th, root near 7 keV)."""
    c = 140.08 + float(offset_deg) - float(th_deg)
    disc = 21.2 ** 2 - 4 * 1.02 * c
    return 1000.0 * (21.2 - math.sqrt(disc)) / (2 * 1.02)


def xrt_gui_energy_tth(tth_deg):
    """Energy (eV) the XRT GUI associates with a camera arm angle: -1.91 + 2 (140.08 - 21.2 E + 1.02 E^2) = tth."""
    return xrt_gui_energy((float(tth_deg) + 1.91) / 2.0)


def xrt_rock(x, half=0.15, step=0.01, dwell=1.0, axis='th', settle=0.3, backlash=0.02, set_peak=True, slit_mm=None,
             log=None):
    """Crystal rocking scan of the XRT spectrometer for the slitted-down pink beam: the axis (crystal 'th') is
    stepped from below over centre +-half (deg, explicit operator call: allowed with the XRT locked), a dwell s
    CA mean of the Zyla total / gas detector at each point, peak (quadratic around the maximum), axis left at the
    peak from below (set_peak) or put back. The fit uses the axis READBACK at each point (12-11: th stopped
    0.004-0.008 deg short of its target). A maximum at the scan edge leaves the axis at that point, so a rerun is
    centred there; a stopped rock (Ctrl-C, error) puts it back to the start. slit_mm (0-1 mm): the code closes the
    FEE slits horizontally to slit_mm for this scan (only from an open x width, >= 1 mm) and puts the original
    width back afterwards, also on Ctrl-C (after the blades stop); the eLog lines wait until then (default None:
    slits as they are). No DAQ run. CSV in points/, eLog line (log= instead of x.log)."""
    import numpy as np
    if slit_mm is not None:
        _check_slit_mm(slit_mm)
        s, why = _slits(x)
        if s is not None:
            try:
                w0, back = _slit_start(x, s)
            except Exception as e:
                s, why = None, f"{FEE_SLITS_NAME} not idle ({type(e).__name__}: {e})"
        if s is None:
            print(f"xrt_rock: not run, the FEE slits cannot be moved from this session ({why}). Close them by hand "
                  f"and run x.xrt_rock() without slit_mm")
            return None
        if not w0 >= FEE_SLIT_OPEN_MIN_MM:
            print(f"xrt_rock: not run: the FEE slit x width already reads {w0:.2f} mm (below "
                  f"{FEE_SLIT_OPEN_MIN_MM:g} mm), so the width to put back is not known. Open them first "
                  f"(x.fee_slits(<mm>) or the FEE slits screen), or rock as they are: x.xrt_rock() without slit_mm")
            return None
        held = []
        hold = _hold(held)
        try:
            _slit_move(x, s, slit_mm, log=hold)
            r = xrt_rock(x, half=half, step=step, dwell=dwell, axis=axis, settle=settle, backlash=backlash,
                         set_peak=set_peak, log=hold)
        except BaseException as e:
            if _slit_restore(x, s, back, log=hold, after=e):
                _post_held(x, held)
            raise
        ok = _slit_restore(x, s, back, log=hold)
        if ok:
            _post_held(x, held)
        else:
            print(f"[op] FEE slits were NOT put back to {back:.2f} mm: {_slit_hint(s, back)}. The eLog lines of this "
                  f"rock are not posted while they may be closed (CSV written)")
        if r is not None:
            r['slits_restored'] = ok
        return r
    log = x.log if log is None else log
    p = x.profile
    h = x.dev.xrt.hxrsss
    m = getattr(h, axis)
    c0 = float(m.position)
    pos = list(np.round(np.arange(c0 - half, c0 + half + 1e-9, step), 5))
    print(f"XRT rock {axis}: {pos[0]:.4f} -> {pos[-1]:.4f} deg in {step:g} ({len(pos)} points, {dwell:g} s), "
          f"signal {p.xrt_total_pv} / GD. Check: FEE slits closed horizontally, line on the camera, not saturated")
    rows = []
    stopped = ''
    try:
        m.move(pos[0] - backlash, wait=True, timeout=60)
        for q in pos:
            m.move(float(q), wait=True, timeout=60)
            x.dev.clock.sleep(settle)
            rb = _f(m.position)
            rd = x.dev.read_mean(p.xrt_total_pv, p.gas_detector_pv, dwell) or {}
            v = _f(rd.get('ratio')) if rd.get('ok', True) else float('nan')
            rows.append((rb, v, _f(rd.get('signal')), _f(rd.get('norm')), float(q)))
    except KeyboardInterrupt:
        stopped = 'Ctrl-C'
        print("xrt_rock: stopped (Ctrl-C)")
    except Exception as e:
        stopped = f"{type(e).__name__}: {e}"
        print(f"xrt_rock: stopped: {stopped}")
    vals = [r[1] for r in rows]
    top = np.nanmax(vals) if rows and np.isfinite(vals).any() else float('nan')
    for rb, v, s_, g, q in rows:
        bar = '#' * int(40 * v / top) if (v == v and top > 0 and v > 0) else ''
        print(f"  {axis} {rb:9.4f} (asked {q:9.4f})  {v:11.4g}  {bar}")
    miss = [abs(r[0] - r[4]) for r in rows if r[0] == r[0]]
    if miss and float(np.median(miss)) > 0.5 * step:
        print(f"NOTE {axis} stops {float(np.median(miss)):.4f} deg (median) from the asked positions, more than half "
              f"the {step:g} deg step: the fit uses the readbacks")
    peak, fw, edge, how = basic._peak_fit([r[0] for r in rows], vals) if len(rows) >= 3 else (None, None, False, '')
    if edge and not stopped:
        print("NOTE maximum at the scan edge: the axis is left at that point; rerun to centre there (or widen half=)")
    tgt = c0 if stopped else (peak if (peak is not None and set_peak) else c0)
    try:
        m.move(tgt - backlash, wait=True, timeout=60)
        m.move(tgt, wait=True, timeout=60)
    except Exception as e:
        print(f"WARNING xrt_rock: {axis} not set to {tgt:.4f} ({type(e).__name__}: {e}); it reads {_f(m.position):.4f}")
    out = x.shift_dir / 'points' / f"xrt_rock_{_stamp()}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow([axis + '_rbv', 'total_over_gd', 'total', 'gd_mJ', axis + '_asked'])
        w.writerows(rows)
    msg = (f"XRT rock {axis}: peak {peak if peak is None else round(peak, 4)} deg ({how}; FWHM "
           f"{fw if fw is None else round(fw, 4)} deg){' at the scan EDGE' if edge and not stopped else ''}; "
           f"{axis} now {_f(m.position):.4f} (asked {tgt:.4f}, start {c0:.4f})"
           f"{'; STOPPED ' + stopped if stopped else ''}; points {out}")
    log(msg)
    return dict(peak=peak, fwhm=fw, edge=edge, rows=rows, csv=str(out), stopped=stopped)


def _edge_px(prof_out, prof_in, frac=0.2, smooth=9):
    """Fe edge pixel from foil OUT / IN projections: mu = -ln(in/out) where out > frac*max, smoothed; the edge is
    the maximum of dmu/dpx after Gaussian smoothing (energy rises with pixel), refined by a parabola. Returns (px, jump, mu, ok_mask)."""
    import numpy as np
    o, i = np.asarray(prof_out, float), np.asarray(prof_in, float)
    ok = (o > frac * np.nanmax(o)) & (i > 0)
    mu = np.full(len(o), np.nan)
    mu[ok] = -np.log(i[ok] / o[ok])
    sg = max(smooth / 3.0, 1.0)                       # Gaussian kernel: a box gives a flat-topped derivative
    kx = np.arange(-int(4 * sg), int(4 * sg) + 1)
    k = np.exp(-0.5 * (kx / sg) ** 2)
    k /= k.sum()
    ms = np.convolve(np.nan_to_num(mu, nan=np.nanmedian(mu[ok]) if ok.any() else 0.0), k, 'same')
    ms[~ok] = np.nan
    g = np.gradient(ms)
    g[~ok] = np.nan
    j = int(np.nanargmax(g))
    px = float(j)
    if 0 < j < len(g) - 1 and np.isfinite(g[j - 1:j + 2]).all():
        a, b, c = g[j - 1], g[j], g[j + 1]
        den = a - 2 * b + c
        if den < 0:
            px = j + 0.5 * (a - c) / den
    w = 3 * smooth
    lo = ms[max(0, j - 3 * w):max(1, j - w)]
    hi = ms[j + w:j + 3 * w]
    jump = float(np.nanmedian(hi) - np.nanmedian(lo)) if (np.isfinite(lo).any() and np.isfinite(hi).any()) else float('nan')
    return px, jump, mu, ok


def xrt_calibrate_foil(x, frames=100, disp=None, px_center=None, apply=True, min_jump=0.2):
    """Pink SASE through the XRT, slits open, XRT crystal as left by x.xrt_rock(). Zyla projection (mean of
    `frames` frames) with the XRT Fe foil OUT, then IN, foil back OUT. Edge pixel (max dmu/dpx) = 7111.2 eV.
    Energy at the camera centre E_c = 7111.2 + disp (px_center - px_edge) (disp: profile xrt_map_disp,
    0.05793 eV/px). The energy map follows the camera arm tth, not th: reports E_c, the camera range and the tth
    convention offset E_c - GUI energy of the present tth (12-11 -4.5 eV, 12-06 -5.3), and th against the GUI th of
    that energy. apply=True stores the XRT reference (E_c at the present axes) and the pixel map (7111.2 eV at the
    edge px) for this shift; xrt_crystal_offset_deg (the rocking optimum in the GUI convention, from the rock or by
    hand) is NOT changed. Check: SASE spectrum must straddle 7111.2 (x.goto(7112) with the DCCM out); Zyla not
    saturated."""
    import numpy as np
    p = x.profile
    if x.dev.dccm_state() == 'IN':
        print("xrt_calibrate_foil: the DCCM is IN; this is the pink-beam calibration (DCCM OUT). With the DCCM in "
              "use x.xrt_foil_scan().")
        return None
    disp = float(p.xrt_map_disp if disp is None else disp)
    z = x.dev.zyla
    prof = {}
    try:
        for state, pos in (('out', p.xrt_foil_out_position), ('in', p.xrt_fe_foil_position)):
            basic._xrt_filter(x, pos)
            x.dev.clock.sleep(1.0)
            prof[state] = np.asarray(z.profile(int(frames)), float)
            mx = _f(x.dev.get(p.xrt_max_pv)) if p.xrt_max_pv else float('nan')
            print(f"  foil {state.upper()}: {frames} frames, line sum {np.nansum(prof[state]):.3g}, Zyla max {mx:.0f}"
                  + ("  SATURATED: lower the Zyla exposure (or pink attenuation) and rerun" if mx == mx and mx >= 0.98 * p.xrt_full_scale_adu else ''))
    finally:
        try:
            basic._xrt_filter(x, p.xrt_foil_out_position)
        except Exception as ex:
            print(f"WARNING XRT foil not taken out ({ex!r}): move {p.xrt_filter_motor} to {p.xrt_foil_out_position}")
    px, jump, mu, ok = _edge_px(prof['out'], prof['in'])
    npx = len(prof['out'])
    pc = float(npx / 2.0 if px_center is None else px_center)
    e_c = E_FE + disp * (pc - px)
    cam = (e_c - disp * pc, e_c + disp * (npx - 1 - pc))
    h = x.dev.xrt.hxrsss
    th, tth, camy = float(h.th.position), float(h.tth.position), float(h.camy.position)
    e_gui = xrt_gui_energy_tth(tth)
    conv = e_c - e_gui
    th_off = th - xrt_gui_th(e_gui)
    probs = []
    if not (jump >= min_jump):
        probs.append(f"edge jump {jump:.2f} < {min_jump}: is the foil in the beam, does the SASE cover 7111 eV?")
    okx = np.where(ok)[0]
    if len(okx) and not (okx[0] + 20 < px < okx[-1] - 20):
        probs.append(f"edge px {px:.1f} at the edge of the illuminated region {okx[0]}-{okx[-1]}: move SET1 so the "
                     f"SASE straddles 7111 eV")
    out = x.shift_dir / 'points' / f"xrt_calibrate_foil_{_stamp()}.npz"
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez(out, out=prof['out'], inn=prof['in'], mu=mu, edge_px=px, disp=disp, th=th, tth=tth, camy=camy)
    txt = (f"XRT Fe-foil calibration (pink): edge px {px:.1f} = {E_FE} eV (jump {jump:.2f}); camera centre px "
           f"{pc:.0f} = {e_c:.2f} eV (disp {disp:.5f} eV/px; camera {cam[0]:.0f}-{cam[1]:.0f} eV); camera arm tth "
           f"{tth:.4f} = GUI {e_gui:.1f} eV -> tth convention offset {conv:+.1f} eV (12-11 "
           f"{XRT_TTH_CENTRE_OFFSET_EV:+.1f}, 12-06 -5.3); crystal th {th:.4f} = GUI th of {e_gui:.1f} eV "
           f"{th_off:+.3f} deg (the rocking optimum when just rocked; xrt_crystal_offset_deg "
           f"{float(p.xrt_crystal_offset_deg):+.3f} unchanged); profiles {out}")
    if probs:
        txt += '; NOT applied: ' + '; '.join(probs)
    print(txt)
    if apply and not probs:
        basic.xrt_set_reference(x, e_c, reason=f'Fe foil edge px {px:.1f} (xrt_calibrate_foil)')
        basic.xrt_set_map(x, E_FE, px, disp=disp, source='xrt_calibrate_foil (pink, Fe edge)')
    x.log(txt)
    return dict(edge_px=px, jump=jump, e_center=e_c, camera_eV=cam, tth=tth, gui_energy=e_gui, tth_offset_eV=conv,
                th_offset_deg=th_off, applied=bool(apply and not probs), problems=probs, file=str(out))


def xrt_gui_positions(e_eV, offset_deg):
    """XRT GUI positions (mfx/xrt_spec.py): crystal th with the offset; camera arm tth and camy without it."""
    E = float(e_eV) / 1000.0
    th0 = 140.08 - 21.2 * E + 1.02 * E * E
    return dict(th=th0 + float(offset_deg), tth=-1.91 + 2 * th0, camy=-4.72 - 0.111 * E)


def xrt_goto_guess(x, e_eV=7120.0, offset_deg=None, backlash=0.05, move=True):
    """Put the XRT where the GUI puts e_eV with the given crystal angle offset (default: this shift's profile
    value, else the last one). Each axis from below. Explicit call: allowed with the XRT locked. This is a best
    guess: the energy map follows the camera arm tth (camera centre ~e_eV - 4.5 eV real on 12-11), th sets the
    intensity; the camera centre is measured afterwards (x.xrt_calibrate)."""
    off = float(x.profile.xrt_crystal_offset_deg if offset_deg is None else offset_deg)
    t = xrt_gui_positions(e_eV, off)
    h = x.dev.xrt.hxrsss
    print(f"XRT best guess for {float(e_eV):.1f} eV (offset {off:+.3f} deg): th {h.th.position:.4f} -> {t['th']:.4f}, "
          f"tth {h.tth.position:.4f} -> {t['tth']:.4f}, camy {h.camy.position:.4f} -> {t['camy']:.4f}; camera "
          f"centre ~{float(e_eV) + XRT_TTH_CENTRE_OFFSET_EV:.1f} eV real (the map follows tth)")
    if not move:
        return t
    for ax, key, b in ((h.th, 'th', backlash), (h.tth, 'tth', backlash), (h.camy, 'camy', 0.01)):
        ax.move(t[key] - b, wait=True, timeout=120)
        ax.move(t[key], wait=True, timeout=120)
    return dict(th=float(h.th.position), tth=float(h.tth.position), camy=float(h.camy.position), offset=off)


def xrt_line(x, frames=20, offset_eV=None, log=True):
    """Read-only: where the beam is on the XRT now (e.g. the energy ACR delivered at the start of a shift: 7090 eV on
    12-11). Zyla line centroid, FWHM and total, and its energy: from this shift's pixel map when the camera arm tth
    has not moved since it was measured, else a best guess from tth (the map follows tth, not th): GUI energy of the
    present tth + offset_eV (default: the convention of this shift's map, else XRT_TTH_CENTRE_OFFSET_EV, -4.5 eV
    on 12-11, -5.3 on 12-06) at the camera centre, plus the dispersion. Use the guess to find the beam and to check
    that SET1 moves it; the energy calibration is the Fe foil (x.xrt_calibrate)."""
    p = x.profile
    z = x.dev.zyla.read(int(frames)) or {}
    px, fw, tot = _f(z.get('px')), _f(z.get('fwhm_px')), _f(z.get('total'))
    tth = float(x.dev.xrt.hxrsss.tth.position)
    disp = float(p.xrt_map_disp)
    have_map = p.xrt_map_px0 is not None and p.xrt_map_tth is not None
    if have_map and abs(tth - p.xrt_map_tth) < 0.002:
        e = p.xrt_map_e0 + disp * (px - p.xrt_map_px0)
        src = "this shift's pixel map"
    else:
        if offset_eV is not None:
            off, why = float(offset_eV), 'offset_eV'
        elif have_map:
            off = p.xrt_map_e0 + disp * (p.xrt_npx / 2.0 - p.xrt_map_px0) - xrt_gui_energy_tth(p.xrt_map_tth)
            why = f"this shift's map, measured at tth {p.xrt_map_tth:.4f}"
        else:
            off, why = XRT_TTH_CENTRE_OFFSET_EV, '12-11 run 84'
        e_gui = xrt_gui_energy_tth(tth)
        e = e_gui + off + disp * (px - p.xrt_npx / 2.0)
        src = (f"best guess: camera centre {e_gui + off:.1f} eV = GUI {e_gui:.1f} eV of tth {tth:.4f} {off:+.1f} eV "
               f"({why})")
    try:
        set1 = _f(VernierRequest(x.dev, x.dev.clock).get())
    except Exception:
        set1 = float('nan')
    try:
        set2 = _f(KRequest(x.dev).get())
    except Exception:
        set2 = float('nan')
    ok = bool(z.get('ok', True)) and tot == tot
    txt = (f"XRT line: px {px:.0f} (FWHM {fw:.0f} px = {fw * disp:.1f} eV), total {tot:.3g} -> {e:.1f} eV ({src}); "
           f"SET1 {set1:.1f} eV, SET2 {set2:.1f} eV" + ('' if ok else f"; NO LINE: {z.get('reason') or 'no signal'}"))
    print(txt)
    if log:
        x.log(txt)
    return dict(px=px, fwhm_px=fw, total=tot, energy_eV=e, source=src, set1_eV=set1, set2_eV=set2, ok=ok)


def _rocks(x, log=None):
    """Coarse rock (once more if the maximum was at the scan edge: the rerun is centred there), then the fine rock."""
    r = xrt_rock(x, log=log)
    if r and r.get('edge') and not r.get('stopped'):
        r = xrt_rock(x, log=log)
    if r and not r.get('stopped'):
        r = xrt_rock(x, half=0.03, step=0.002, log=log)
    return r


def _rock_slitted(x, slit_mm, held):
    """The rock of xrt_calibrate on the slitted pink beam. The code closes the FEE slits horizontally to slit_mm when
    sl1l0 may be moved from this session and its x width reads open (>= 1 mm), and always puts the original width
    back (also on Ctrl-C and errors, after the blades stop); otherwise, or with slit_mm=None, the operator does the
    slits at prompts (gap slit_mm, or 25 um for 0 / None). eLog lines go to held: posted here once the code has put
    the slits back, else by the caller once they read open. Returns (status, slits_left_closed, back_mm): status
    'done' | 'skip' | 'stop'; slits_left_closed: closed by hand, or the code could not put them back (back_mm: the
    width it wanted, None on the hand path)."""
    hold = _hold(held)
    s, why = _slits(x) if slit_mm is not None else (None, 'slit_mm=None')
    if s is not None:
        try:
            w0, back = _slit_start(x, s)
            if not w0 >= FEE_SLIT_OPEN_MIN_MM:
                s, why = None, (f"the x width already reads {w0:.2f} mm, below {FEE_SLIT_OPEN_MIN_MM:g} mm: the code "
                                f"does not know the width to put back")
        except Exception as e:
            s, why = None, f"{FEE_SLITS_NAME} not idle ({type(e).__name__}: {e})"
    if s is not None:
        w = float(slit_mm)
        ans = _choice(x, f"FEE slits {FEE_SLITS_NAME}: the code closes the x width {w0:.2f} -> {w:.2f} mm"
                         f"{' (nominal 0: a 25 um gap, PI 12-11)' if w == 0 else ''} for the XRT rock "
                         f"(~{abs(w0 - w) / FEE_SLIT_SPEED_MM_S:.0f} s each way) and puts {back:.2f} mm back "
                         f"afterwards. Enter to go, 'hand' to do the slits by hand, 'skip' to skip the rock, 'stop' "
                         f"to end: ", ('', 'hand', 'skip', 'stop'))
        if ans in ('stop', 'skip'):
            return ans, False, None
        if ans == '':
            st = 'done'
            try:
                _slit_move(x, s, w, log=hold)
                a = _choice(x, "[op] Slitted line on the XRT camera? Centre it if needed. Enter to rock the crystal, "
                               "'skip' to skip, 'stop' to end: ", ('', 'skip', 'stop'))
                if a:
                    st = a
                else:
                    _rocks(x, log=hold)
            except BaseException as e:
                if _slit_restore(x, s, back, log=hold, after=e):
                    _post_held(x, held)
                raise
            ok = _slit_restore(x, s, back, log=hold)
            if ok:
                _post_held(x, held)
            return st, not ok, back
        why = 'the operator does the slits'
    print(f"FEE slits by hand ({why})")
    gap = ("25 um (nominal gap reading '0')" if not slit_mm else
           f"{float(slit_mm):.2f} mm (XWID_REQ {float(slit_mm):.2f})")
    a = _choice(x, f"[op] SL1L0 (FEE slits) horizontal gap to {gap}; centre the line on the XRT camera. Enter to rock "
                   f"the crystal, 'skip' to skip, 'stop' to end: ", ('', 'skip', 'stop'))
    if not a:
        try:
            _rocks(x, log=hold)
        except BaseException:           # Ctrl-C in the last th move, a CSV error: the slits are still closed
            print(f"[op] Open the FEE slits again ({_width_txt(_slit_width(x))})")
            raise
    return a or 'done', True, None


def xrt_calibrate(x, e_eV=7120.0, offset_deg=None, rock=True, frames=100, set1_foil=7115.0, slit_mm=XRT_ROCK_SLIT_MM):
    """Whole XRT initial calibration (pink SASE, DCCM OUT) from a best guess of where e_eV is:
      1. SET1 to e_eV; XRT to the GUI position for e_eV with the crystal angle offset (x.xrt_goto_guess): the camera
         arm tth sets the energy map (camera centre ~e_eV - 4.5 eV real on 12-11), th only the intensity
      2. FEE slits closed horizontally to slit_mm (0-1 mm; the code moves sl1l0 when it may, else [op]: SL1L0
         horizontal gap 25 um, nominal reading '0', PI 12-11), line on the camera -> x.xrt_rock() coarse and fine
         (crystal maximised on the slit-down beam) -> FEE slits back to their width before
      3. [op] Enter with SL1L0 open (full SASE spectrum; asked again while the x width reads < 1 mm, 'narrow' goes
         on narrowed) -> SET1 to set1_foil so the SASE covers the Fe edge -> x.xrt_calibrate_foil()
         (edge px = 7111.2 eV -> energy at the camera centre, XRT reference and pixel map; the crystal angle offset
         stays). No re-centre: prints where the camera centre is and whether 7085-7160 eV fits on the camera.
    SET1 back to e_eV at the end; the last line says when the slits still read narrowed. The slit / rock eLog lines
    wait until the slits read open. Each operator step is a prompt ('stop' ends). slit_mm=None: the operator does the
    slits. Returns the calibration."""
    if rock and slit_mm is not None:
        _check_slit_mm(slit_mm)
    if x.dev.dccm_state() == 'IN':
        print("xrt_calibrate: the DCCM is IN; this is the pink-beam calibration. Remove the DCCM first.")
        return None
    vr = VernierRequest(x.dev, x.dev.clock)
    basic.goto(x, e_eV)
    xrt_goto_guess(x, e_eV, offset_deg)
    held, left, back = [], False, None
    if rock:
        st, left, back = _rock_slitted(x, slit_mm, held)
        if left and back is not None:
            print(f"[op] FEE slits were NOT put back to {back:.2f} mm: {_slit_hint(x.dev.fee_slits, back)}")
        if st == 'stop':
            if left:
                print(f"[op] Open the FEE slits again{' if you closed them' if back is None else ''} "
                      f"({_width_txt(_slit_width(x))})"
                      + (f"; {len(held)} eLog lines above not posted while they may be closed" if held else ''))
            return None
    xw = _slit_width(x)
    pre = ''
    if left or not rock or not xw >= FEE_SLIT_OPEN_MIN_MM:
        pre = f"[op] Open the FEE slits again ({_width_txt(xw)}): SL1L0 open for the foil, full SASE spectrum. "
    q, opts = f"{pre}Enter to go to SET1 {set1_foil:.1f} and take the Fe foil out/in, 'stop' to end: ", ('', 'stop')
    for _ in range(10):
        a = _choice(x, q, opts)
        xw = _slit_width(x)
        if a or not xw < FEE_SLIT_OPEN_MIN_MM:     # 'stop' / 'narrow', or Enter with the width open (or not readable)
            break
        q, opts = (f"[op] The FEE slit x width still reads {xw:.2f} mm: open SL1L0 for the foil (full SASE spectrum), "
                   f"then Enter; 'narrow' takes the foil on the narrowed beam, 'stop' to end: ", ('', 'narrow', 'stop'))
    else:
        a = 'stop'
        print(f"xrt_calibrate: stopped, the FEE slit x width still reads {xw:.2f} mm")
    if a == 'stop' and not xw >= FEE_SLIT_OPEN_MIN_MM:
        if held:
            print(f"{len(held)} eLog lines above not posted while the FEE slits may be closed ({_width_txt(xw)})")
        return None
    _post_held(x, held)                         # open, or 'narrow' (the operator goes on with them narrowed)
    if a == 'stop':
        return None
    basic.goto(x, set1_foil)
    cal = xrt_calibrate_foil(x, frames=frames)
    vr.write(float(e_eV) - 1.0)
    vr.write(float(e_eV), settle_s=0.3)
    txt = ''
    if cal and cal.get('applied'):
        lo, hi = cal['camera_eV']
        w0, w1 = x.profile.xrt_window_eV
        txt = (f"XRT calibrated: camera centre {cal['e_center']:.2f} eV real at tth {cal['tth']:.4f} (GUI "
               f"{cal['gui_energy']:.1f} eV, tth convention {cal['tth_offset_eV']:+.1f} eV), Fe edge px "
               f"{cal['edge_px']:.1f}; the camera covers {lo:.0f}-{hi:.0f} eV: " + (
                   f"{w0:.0f}-{w1:.0f} eV fits. The XRT stays here for the shift." if lo <= w0 and hi >= w1 else
                   f"{w0:.0f}-{w1:.0f} eV does NOT fit: move the camera arm (the map follows tth), e.g. "
                   f"x.xrt_goto_guess({(w0 + w1) / 2.0 - cal['tth_offset_eV']:.0f}), then x.xrt_calibrate again"))
    xw = _slit_width(x)
    if xw < FEE_SLIT_OPEN_MIN_MM:
        txt += (' ' if txt else '') + f"[op] FEE slits still narrowed ({_width_txt(xw)})"
    if txt:
        print(txt)
        x.log(txt)
    return cal


# ---------------------------------------------------------------------------
# Live seeding quality from the XRT pink spectrum (DCCM OUT): photons in the DCCM band

SEEDQ_12_06 = dict(sase=dict(frac=0.068, gd=0.965), seeded=dict(frac=0.11, gd=0.54))   # specfrac.py, runs 51 / 54-55


def seed_quality(x, frames=30, band_eV=1.0, label=None, ref='sase', elog=True):
    """XRT pink spectrum (DCCM OUT), `frames` Zyla frames: fraction of the spectrum inside a band_eV band at the
    mean peak (fixed band, what a fixed DCCM passes), the same with the band on each frame's own peak, spike
    FWHM, and the in-band energy per pulse = fraction x GD. Compared with this shift's reference measured with
    label='sase' (else the 12/6 numbers): G_pulse = in-band per pulse / SASE in-band per pulse; G_mJ the same
    per mJ. label= stores this measurement under that name ('sase', 'seeded', ...). ~frames/10 s.
    elog=True (default) also posts the line to the eLog; elog=False prints only."""
    import numpy as np
    p, d = x.profile, x.dev
    if d.dccm_state() == 'IN':
        print("seed_quality: the DCCM is IN; this is the pink-spectrum check (DCCM OUT). With the DCCM in use "
              "x.overlap() (peak/ends) or x.ab_compare().")
        return None
    disp = float(p.xrt_map_disp)
    hw = max(1, int(round(0.5 * band_eV / disp)))
    z = d.zyla
    profs, gds = [], []
    for _ in range(int(frames)):
        profs.append(np.asarray(z.profile(1), float))
        try:
            gds.append(_f(d.get(p.gas_detector_pv)))
        except Exception:
            gds.append(float('nan'))
    P = np.clip(np.array(profs), 0, None)
    gd = float(np.nanmean(gds))
    M = P.mean(0)
    k = np.ones(5) / 5
    ip = int(np.argmax(np.convolve(M, k, 'same')))
    tot = P.sum(1)
    fixed = P[:, max(0, ip - hw):ip + hw + 1].sum(1) / np.where(tot > 0, tot, np.nan)
    own = []
    for q in P:
        j = int(np.argmax(np.convolve(q, k, 'same')))
        own.append(q[max(0, j - hw):j + hw + 1].sum() / q.sum() if q.sum() > 0 else np.nan)
    fr_fixed, fr_own = float(np.nanmean(fixed)), float(np.nanmean(own))
    half = M >= 0.5 * M[ip]
    lo = hi = ip
    while lo > 0 and half[lo - 1]:
        lo -= 1
    while hi < len(M) - 1 and half[hi + 1]:
        hi += 1
    fwhm_eV = (hi - lo + 1) * disp
    mx = _f(d.get(p.xrt_max_pv)) if p.xrt_max_pv else float('nan')
    store = getattr(x, '_seedq', None)
    if store is None:
        store = x._seedq = {}
    r = store.get(ref) or SEEDQ_12_06.get(ref) or SEEDQ_12_06['sase']
    src = 'this shift' if ref in store else '12/6 run 51'
    inb = fr_fixed * gd
    g_pulse = inb / (r['frac'] * r['gd']) if r['frac'] and r['gd'] else float('nan')
    g_mj = fr_fixed / r['frac'] if r['frac'] else float('nan')
    e_pk = (p.xrt_map_e0 + disp * (ip - p.xrt_map_px0)) if p.xrt_map_px0 is not None else float('nan')
    txt = (f"seed quality (XRT pink, {frames} frames, GD {gd:.3f} mJ): in a {band_eV:g} eV band at the peak px {ip}"
           + (f" ({e_pk:.1f} eV)" if e_pk == e_pk else '') + f": {100 * fr_fixed:.1f} % of the pulse (fixed band; "
           f"{100 * fr_own:.1f} % on each frame's own peak); spike FWHM {fwhm_eV:.1f} eV; in band {inb * 1000:.0f} uJ "
           f"per pulse. vs {ref} ({src}: {100 * r['frac']:.1f} % x {r['gd']:.2f} mJ): G_pulse {g_pulse:.2f}, "
           f"G_mJ {g_mj:.2f}  (12/6 seeded: 11 %, G_pulse 0.9; need >= 4: 30-50 % in band)"
           + (f"  ZYLA SATURATED ({mx:.0f}): lower the exposure" if mx == mx and mx >= 0.98 * p.xrt_full_scale_adu else ''))
    if label:
        store[label] = dict(frac=fr_fixed, gd=gd)
        txt += f"  [stored as '{label}']"
    print(txt)
    if elog:
        x.log(txt)
    return dict(frac=fr_fixed, frac_own=fr_own, gd=gd, in_band_mJ=inb, G_pulse=g_pulse, G_mJ=g_mj, peak_px=ip,
                fwhm_eV=fwhm_eV)


def static(x, seconds=60.0, label='', n=1, record=True, read_s=None):
    """Static (stationary) scan: NOTHING moves. n recorded DAQ runs of `seconds` each at the present DCCM / SET1 /
    SET2 / TFS / Rowland (e.g. while ACR tunes, or a SASE / seeded reference point). Per run: a live CA mean of
    DG1 / GD over the run, the setpoints and readbacks at the start, a points CSV (points/static_runNNNN.csv,
    one dwell row = the whole run, so offline shots are assigned by host time like any scan) and one eLog line.
    Ctrl-C ends the current run (still documented). Every run < 9 min (Jungfrau file limit)."""
    import csv as _csv
    d, p = x.dev, x.profile
    seconds = float(seconds)
    if seconds > 8.5 * 60:
        raise ValueError(f"{seconds:g} s is over the 8.5 min run limit (Jungfrau 500 GiB at ~10.6 min); use n=")
    vr, kr = VernierRequest(d, d.clock), KRequest(d)
    ped = float(p.dg1_pedestal)
    out_rows = []
    for k in range(int(n)):
        st = dict(label=label, set1_eV=vr.get(), set2_eV=kr.get(), dccm_rbv_eV=d.dccm_rbv_eV()[0],
                  dccm_state=d.dccm_state(), seed_offset_eV=getattr(p, 'seed_offset_eV', None))
        try:
            st['tfs_z_mm'] = float(d.tfs.translation.position)
        except Exception:
            st['tfs_z_mm'] = float('nan')
        try:
            st['att_T'] = float(d.att_T())
        except Exception:
            st['att_T'] = float('nan')
        daq = basic.DaqRun(d, d.clock, printer=print)
        run, rd = None, {}
        t0 = time.time()
        try:
            run = daq.begin(record)
            print(f"static {k + 1}/{int(n)}: run {run}, {seconds:g} s, nothing moves (Ctrl-C ends this run)")
            rd = d.read_mean(p.throughput_monitors['DG1'], p.gas_detector_pv, seconds) or {}
        except KeyboardInterrupt:
            print("static: run ended early (Ctrl-C)")
        finally:
            try:
                daq.end()
            except Exception as ex:
                print(f"WARNING DAQ end: {ex!r}; end the run from the DAQ GUI")
        t1 = time.time()
        sig, gd = _f(rd.get('signal')), _f(rd.get('norm'))
        row = dict(st, run=run, t_dwell_start=t0, t_dwell_end=t1, seconds=t1 - t0, dg1=sig - ped, gd_mJ=gd,
                   dg1_per_mJ=(sig - ped) / gd if gd and gd > 0 else float('nan'), n_dg1=rd.get('n_signal'))
        name = f"run{run:04d}" if isinstance(run, int) else time.strftime('norec_%Y%m%dT%H%M%S')
        f = x.shift_dir / 'points' / f"static_{name}.csv"
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, 'w', newline='') as fh:
            w = _csv.DictWriter(fh, fieldnames=['point'] + list(row))
            w.writeheader()
            w.writerow(dict(point=0, **row))
        msg = (f"static {name}{(' [' + label + ']') if label else ''}: {t1 - t0:.0f} s, nothing moved; "
               f"DCCM {st['dccm_state']} {st['dccm_rbv_eV']:.2f} eV, SET1 {st['set1_eV']:.2f}, SET2 {st['set2_eV']:.2f}, "
               f"TFS {st['tfs_z_mm']:.1f} mm, T {st['att_T']:.2g}; DG1 {row['dg1']:.0f} per shot (CA, minus "
               f"{ped:.0f}), GD {gd:.3f} mJ, DG1/mJ {row['dg1_per_mJ']:.0f}; points {f}")
        print(msg)
        x.log(msg)
        out_rows.append(row)
    return out_rows
