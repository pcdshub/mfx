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
#   1. [op] pink SASE, FEE slits closed horizontally, signal centred on the XRT camera
#   2. x.xrt_rock(): maximise the XRT signal over the crystal angle (slitted beam)
#   3. [op] slits open again
#   4. x.xrt_calibrate_foil(): Fe foil out/in on the XRT -> edge pixel = 7111.2 eV -> energy at the camera centre
#      -> crystal angle offset against the XRT GUI formula (mfx/xrt_spec.py), XRT reference and pixel map

E_FE = 7111.2


def xrt_gui_th(e_eV, offset_deg=0.0):
    """Crystal angle the XRT GUI (mfx/xrt_spec.py get_feespec_positions) uses for e_eV: 140.08 - 21.2 E + 1.02 E^2."""
    E = float(e_eV) / 1000.0
    return 140.08 - 21.2 * E + 1.02 * E * E + float(offset_deg)


def xrt_gui_energy(th_deg, offset_deg=0.0):
    """Energy (eV) the XRT GUI associates with a crystal angle (inverse of xrt_gui_th, root near 7 keV)."""
    c = 140.08 + float(offset_deg) - float(th_deg)
    disc = 21.2 ** 2 - 4 * 1.02 * c
    return 1000.0 * (21.2 - math.sqrt(disc)) / (2 * 1.02)


def xrt_rock(x, half=0.15, step=0.01, dwell=1.0, axis='th', settle=0.3, backlash=0.02, set_peak=True):
    """Crystal rocking scan of the XRT spectrometer for the slitted-down pink beam: the axis (crystal 'th') is
    stepped from below over centre +-half (deg, explicit operator call: allowed with the XRT locked), a dwell s
    CA mean of the Zyla total / gas detector at each point, peak (quadratic around the maximum), axis left at the
    peak from below (set_peak) or put back. No DAQ run. CSV in points/, eLog line."""
    import numpy as np
    p = x.profile
    h = x.dev.xrt.hxrsss
    m = getattr(h, axis)
    c0 = float(m.position)
    pos = list(np.round(np.arange(c0 - half, c0 + half + 1e-9, step), 5))
    print(f"XRT rock {axis}: {pos[0]:.4f} -> {pos[-1]:.4f} deg in {step:g} ({len(pos)} points, {dwell:g} s), "
          f"signal {p.xrt_total_pv} / GD. Check: FEE slits closed horizontally, line on the camera, not saturated")
    rows = []
    try:
        m.move(pos[0] - backlash, wait=True, timeout=60)
        for q in pos:
            m.move(float(q), wait=True, timeout=60)
            time.sleep(settle)
            rd = x.dev.read_mean(p.xrt_total_pv, p.gas_detector_pv, dwell) or {}
            v = _f(rd.get('ratio')) if rd.get('ok', True) else float('nan')
            rows.append((float(q), v, _f(rd.get('signal')), _f(rd.get('norm'))))
    except KeyboardInterrupt:
        print("xrt_rock: stopped (Ctrl-C)")
    vals = [r[1] for r in rows]
    top = np.nanmax(vals) if rows and np.isfinite(vals).any() else float('nan')
    for q, v, s, g in rows:
        bar = '#' * int(40 * v / top) if (v == v and top > 0 and v > 0) else ''
        print(f"  {axis} {q:9.4f}  {v:11.4g}  {bar}")
    peak, fw, edge, how = basic._peak_fit([r[0] for r in rows], vals) if len(rows) >= 3 else (None, None, False, '')
    if edge:
        print("NOTE maximum at the scan edge: rerun (centre moves to it) or widen half=")
    tgt = peak if (peak is not None and set_peak and not edge) else c0
    m.move(tgt - backlash, wait=True, timeout=60)
    m.move(tgt, wait=True, timeout=60)
    out = x.shift_dir / 'points' / f"xrt_rock_{_stamp()}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow([axis, 'total_over_gd', 'total', 'gd_mJ'])
        w.writerows(rows)
    msg = (f"XRT rock {axis}: peak {peak if peak is None else round(peak, 4)} deg ({how}; FWHM "
           f"{fw if fw is None else round(fw, 4)} deg){' at the scan EDGE' if edge else ''}; {axis} now "
           f"{float(m.position):.4f} (start {c0:.4f}); points {out}")
    x.log(msg)
    return dict(peak=peak, fwhm=fw, edge=edge, rows=rows, csv=str(out))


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
    0.05793 eV/px). Crystal angle offset = th now - GUI th(E_c) (GUI formula of mfx/xrt_spec.py); also the GUI
    energy error. apply=True stores xrt_crystal_offset_deg, the XRT reference (E_c at the present axes) and the
    pixel map (7111.2 eV at the edge px), all for this shift only. Check: SASE spectrum must straddle 7111.2
    (x.goto(7112) with the DCCM out); Zyla not saturated."""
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
            time.sleep(1.0)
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
    h = x.dev.xrt.hxrsss
    th, tth, camy = float(h.th.position), float(h.tth.position), float(h.camy.position)
    off = th - xrt_gui_th(e_c)
    e_gui = xrt_gui_energy(th)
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
           f"{pc:.0f} = {e_c:.2f} eV (disp {disp:.5f} eV/px); crystal th {th:.4f} deg; GUI th for {e_c:.2f} eV "
           f"{xrt_gui_th(e_c):.4f} -> crystal angle offset {off:+.3f} deg (12/4 -1.88, 12/6 -1.84); the GUI with no "
           f"offset would call this angle {e_gui:.1f} eV (the offset is worth {e_gui - e_c:+.1f} eV); profiles {out}")
    if probs:
        txt += '; NOT applied: ' + '; '.join(probs)
    print(txt)
    if apply and not probs:
        x.profile_set(xrt_crystal_offset_deg=round(off, 4))
        basic.xrt_set_reference(x, e_c, reason=f'Fe foil edge px {px:.1f} (xrt_calibrate_foil)')
        basic.xrt_set_map(x, E_FE, px, disp=disp, source='xrt_calibrate_foil (pink, Fe edge)')
    x.log(txt)
    return dict(edge_px=px, jump=jump, e_center=e_c, offset_deg=off, gui_energy=e_gui, applied=bool(apply and not probs),
                problems=probs, file=str(out))


def xrt_gui_positions(e_eV, offset_deg):
    """XRT GUI positions (mfx/xrt_spec.py): crystal th with the offset; camera arm tth and camy without it."""
    E = float(e_eV) / 1000.0
    th0 = 140.08 - 21.2 * E + 1.02 * E * E
    return dict(th=th0 + float(offset_deg), tth=-1.91 + 2 * th0, camy=-4.72 - 0.111 * E)


def xrt_goto_guess(x, e_eV=7120.0, offset_deg=None, backlash=0.05, move=True):
    """Put the XRT where the GUI puts e_eV with the given crystal angle offset (default: this shift's profile
    value, else the last one, -1.84 deg on 12/6). Each axis from below. Explicit call: allowed with the XRT
    locked. This is a best guess: the energy at the camera centre is measured afterwards (x.xrt_calibrate)."""
    off = float(x.profile.xrt_crystal_offset_deg if offset_deg is None else offset_deg)
    t = xrt_gui_positions(e_eV, off)
    h = x.dev.xrt.hxrsss
    print(f"XRT best guess for {float(e_eV):.1f} eV (offset {off:+.3f} deg): th {h.th.position:.4f} -> {t['th']:.4f}, "
          f"tth {h.tth.position:.4f} -> {t['tth']:.4f}, camy {h.camy.position:.4f} -> {t['camy']:.4f}")
    if not move:
        return t
    for ax, key, b in ((h.th, 'th', backlash), (h.tth, 'tth', backlash), (h.camy, 'camy', 0.01)):
        ax.move(t[key] - b, wait=True, timeout=120)
        ax.move(t[key], wait=True, timeout=120)
    return dict(th=float(h.th.position), tth=float(h.tth.position), camy=float(h.camy.position), offset=off)


def xrt_calibrate(x, e_eV=7120.0, offset_deg=None, rock=True, recentre_tol_eV=1.0, frames=100, set1_foil=7115.0):
    """Whole XRT initial calibration at e_eV (pink SASE, DCCM OUT), from a best guess of where e_eV is:
      1. XRT to the GUI position for e_eV with the last offset (x.xrt_goto_guess)
      2. [op] SL1L0 horizontal gap 25 um (nominal '0'), line centred on the camera -> x.xrt_rock() (crystal
         maximised on the slit-down beam)
      3. [op] SL1L0 open; SET1 to set1_foil so the SASE covers the Fe edge -> x.xrt_calibrate_foil()
         (edge px = 7111.2 eV -> energy at the camera centre -> crystal angle offset)
      4. if the camera centre is more than recentre_tol_eV from e_eV: XRT to the GUI position for e_eV with the
         MEASURED offset, and the foil again at that position (map and reference re-anchored), so the camera
         centre is e_eV in real energy. SET1 back to e_eV at the end.
    Each operator step is a prompt ('stop' ends). Returns the last calibration."""
    from .requests import VernierRequest
    if x.dev.dccm_state() == 'IN':
        print("xrt_calibrate: the DCCM is IN; this is the pink-beam calibration. Remove the DCCM first.")
        return None
    vr = VernierRequest(x.dev, x.dev.clock)
    basic.goto(x, e_eV)
    xrt_goto_guess(x, e_eV, offset_deg)
    if rock:
        if _ask(x, "[op] SL1L0 (FEE slits) horizontal gap to 25 um (nominal gap reading '0'); centre the line on the "
                   "XRT camera. Enter to rock the crystal, 'skip' to skip, 'stop' to end: ") == 'stop':
            return None
        else:
            r = xrt_rock(x)
            if r and r.get('edge'):
                r = xrt_rock(x)
            xrt_rock(x, half=0.03, step=0.002)
    if _ask(x, f"[op] Open SL1L0 again for the foil (full SASE spectrum). Enter to go to SET1 {set1_foil:.1f} and "
               f"take the Fe foil out/in, 'stop' to end: ") == 'stop':
        return None
    basic.goto(x, set1_foil)
    cal = xrt_calibrate_foil(x, frames=frames)
    if cal and cal.get('applied') and abs(cal['e_center'] - float(e_eV)) > recentre_tol_eV:
        print(f"camera centre is {cal['e_center']:.2f} eV, not {float(e_eV):.1f}: re-centring with the measured "
              f"offset {cal['offset_deg']:+.3f} deg and checking with the foil again")
        xrt_goto_guess(x, e_eV, cal['offset_deg'])
        cal = xrt_calibrate_foil(x, frames=frames)
    vr.write(float(e_eV) - 1.0)
    vr.write(float(e_eV), settle_s=0.3)
    if cal and cal.get('applied'):
        x.log(f"XRT calibrated at {float(e_eV):.1f} eV: camera centre {cal['e_center']:.2f} eV, crystal angle offset "
              f"{cal['offset_deg']:+.3f} deg, Fe edge px {cal['edge_px']:.1f}. The XRT stays here for the shift.")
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
