"""Subscan node: estimator parity with P1, ladder/completion rules, seq, types (P3 section 9, 05 T3.5)."""
import math

import numpy as np
import pytest

import subscan_est as se
import synth

C0 = {'subscan_mode': 0, 'tput_mon_code': 1, 'estimator_code': 0, 'd3_fixed_fwhm_eV': 1.1, 'gd_min_mJ': 0.02}


def run_node(ev, c, f_arch=2.0, node=None):
    se.PARAMS['f_arch_hz'] = f_arch
    node = node or se.EventProcessor()
    return node, node.on_event(ev[-3600:], {'c': c, 'shift_of': {}})


def t_of(e):
    return se.eid_seconds(np.array([e[0]], dtype=np.uint64))[0] - 1_100_000_000


# -- parity with P1 -----------------------------------------------------------------------------------
def test_log_parabola_parity_with_p1():
    p1 = pytest.importorskip('mfx.seeded_xas.subscan')
    rng = np.random.default_rng(3)
    worst = 0.0
    for _ in range(5000):
        t = rng.uniform(0.01, 2.0, 3)
        if rng.random() < 0.05:
            t[rng.integers(3)] = rng.choice([0.0, -1.0, np.nan])
        d1, ok1, _ = p1.log_parabola(*t)
        d2, ok2 = se.log_parabola(*t)
        assert ok1 == ok2
        worst = max(worst, abs(d1 - d2))
    assert worst < 1e-12          # requirement: within 0.01 eV (05 T3.5); identical formula and clamp


def test_window_estimate_parity_with_p1_estimate():
    """Per-sub-step means -> record centre equals P1 estimate() on the same means."""
    p1 = pytest.importorskip('mfx.seeded_xas.subscan')
    ev, r, centre, tse, tend = synth.point_stream(level=0, f_arch=2.0, phase=0.4)
    node, out = run_node(ev, C0, 2.0)
    x = out[8]
    tvals = out[9]
    est = p1.estimate(list(x), list(tvals), 'logparabola')
    assert abs((out[3] - out[5]) - est.centre) < 0.01


# -- ladder and completion -----------------------------------------------------------------------------
@pytest.mark.parametrize('f_arch', [1.0, 2.0])
@pytest.mark.parametrize('approach_s', [0.05, 1.2])
def test_ladder_found_with_and_without_sampled_approach(f_arch, approach_s):
    ev, r, centre, tse, tend = synth.point_stream(level=0, f_arch=f_arch, phase=0.35, approach_s=approach_s)
    node, out = run_node(ev, C0, f_arch)
    assert out[4] == 1
    assert list(np.round(out[8], 3)) == [round(v - 7112.0, 3) for v in r]


def test_level0_estimate_close_to_truth_at_2hz():
    ev, r, centre, tse, tend = synth.point_stream(level=0, f_arch=2.0, phase=0.2, true_off=3.2, c=3.0)
    node, out = run_node(ev, C0, 2.0)
    assert abs(out[3] - (7112.0 + 3.2)) < 0.2


def test_level2_completes_before_centre_write():
    """Level 2: complete when 4 long rungs + current rung with >= 100 shots; no later label needed."""
    c = dict(C0, subscan_mode=2)
    ev, r, centre, tse, tend = synth.point_stream(level=2, f_arch=2.0, phase=0.5)
    ev2 = [e for e in ev if t_of(e) <= tse + 1.5]          # scan still holds the 5th request
    node, out = run_node(ev2, c, 2.0)
    assert out[4] == 1 and out[6] == 1
    assert abs(out[5] - 7112.0) < 1e-6
    assert abs(out[3] - (7112.0 + 3.2)) < 0.2


def test_level01_rule_needs_next_label():
    ev, r, centre, tse, tend = synth.point_stream(level=0, f_arch=2.0, phase=0.5)
    ev2 = [e for e in ev if t_of(e) <= tse - 0.6]           # inside the 5th sub-step
    node, out = run_node(ev2, C0, 2.0)
    assert out[4] == 0


def level2_ok_fraction(f_arch, n=12):
    c = dict(C0, subscan_mode=2)
    oks = 0
    for i in range(n):
        ev, r, centre, tse, tend = synth.point_stream(level=2, f_arch=f_arch, phase=(i + 0.5) / n, seed=i)
        ev2 = [e for e in ev if t_of(e) <= tse + 2.0]
        node, out = run_node(ev2, c, f_arch)
        oks += out[6]
    return oks / n


def test_level2_ok_fraction_report():
    f1, f2 = level2_ok_fraction(1.0), level2_ok_fraction(2.0)
    print('level-2 ok fraction: f_arch 1 Hz %.2f, 2 Hz %.2f' % (f1, f2))
    assert f2 >= 0.9
    assert f1 <= f2


def test_retry_window_is_used_and_numbered():
    t0 = 1000.0
    e_sp = 7112.0
    pre = [(t0 - 5.0, e_sp + 2.0, 7111.0)]
    w1, t1, r1, _, _ = synth.subscan_writes(t0, e_sp, 0.0, true_off=3.2)
    w1 = w1[:6]                                   # approach + 5 sub-steps, edge maximum -> retry
    w2, t2, r2, centre, tse = synth.subscan_writes(t1, e_sp, 0.0, retry_shift=2.0, true_off=3.2)
    ev = synth.stream(pre + w1 + w2, t2, 3.2, f_arch=2.0, t_start=t0 - 4.0)
    node, out = run_node(ev, C0, 2.0)
    assert list(np.round(out[8], 3)) == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert out[0][5] == 2.0                       # win_index 2 (retry window)
    assert out[4] == 2                            # both windows counted once


def test_wide_search_ladder_not_a_window():
    t0 = 1000.0
    e_sp = 7112.0
    w = [(t0 - 5.0, e_sp, 7111.0)]
    t = t0
    for i in range(18):                           # approach + 17 rungs
        w.append((t, e_sp - 9 + i, e_sp))
        t += 1.55
    w.append((t, e_sp + 20.3, e_sp))
    ev = synth.stream(w, t + 4, 3.2, f_arch=2.0, t_start=t0 - 4.0)
    node, out = run_node(ev, C0, 2.0)
    assert out[4] == 0


def test_seq_monotonic_and_sentinel_revisit():
    """Three points, the third revisits the first setpoint (sentinel); sliding buffers every 1 s."""
    t0 = 1000.0
    writes, t = [(t0 - 5.0, 7100.0, 7099.0)], t0
    for e_sp in (7112.0, 7113.0, 7112.0):
        w, t, r, centre, tse = synth.subscan_writes(t, e_sp, 3.0, true_off=3.2)
        writes += w
    ev = synth.stream(writes, t, 3.2, f_arch=2.0, t_start=t0 - 4.0)
    ts = np.array([t_of(e) for e in ev])
    node = se.EventProcessor()
    seqs = []
    for tc in np.arange(t0, t, 1.0):
        sel = [e for e, tt in zip(ev, ts) if tt <= tc]
        _, out = run_node(sel, C0, 2.0, node)
        seqs.append(out[4])
    assert all(b >= a for a, b in zip(seqs, seqs[1:]))
    assert seqs[-1] == 3


def test_output_types():
    ev, r, centre, tse, tend = synth.point_stream(level=0, f_arch=2.0, phase=0.3)
    node, out = run_node(ev, C0, 2.0)
    rec_h, rec_1, rec_3, center, seq, dccm, ok, diff, x, tt, summ = out
    for rec in (rec_h, rec_1, rec_3):
        assert isinstance(rec, np.ndarray) and rec.dtype == np.float64 and rec.shape == (18,)
        assert rec[0] == 1.0
    assert [rec_h[3], rec_1[3], rec_3[3]] == [1.0, 2.0, 3.0]
    assert type(center) is float and type(dccm) is float
    assert type(seq) is int and type(ok) is int
    assert diff.dtype == np.float64 and diff.shape == (4,)
    # empty buffer keeps the same types
    _, out0 = run_node([], C0, 2.0)
    assert type(out0[3]) is float and type(out0[4]) is int and type(out0[6]) is int


def test_hutch_diff_recorded():
    ev, r, centre, tse, tend = synth.point_stream(level=0, f_arch=2.0, phase=0.3)
    node, out = run_node(ev, C0, 2.0)
    assert out[7][3] == 1.0
    assert abs(out[7][0] - (out[3] - centre)) < 1e-9


def test_monitor_and_estimator_selection():
    ev, r, centre, tse, tend = synth.point_stream(level=0, f_arch=2.0, phase=0.3)
    _, out = run_node(ev, dict(C0, estimator_code=1), 2.0)
    assert out[3] == pytest.approx(7112.0 + out[0][8])
    _, out = run_node(ev, dict(C0, tput_mon_code=3), 2.0)
    assert out[3] == pytest.approx(7112.0 + out[2][7])


def test_missing_constants_defaults():
    ev, r, centre, tse, tend = synth.point_stream(level=0, f_arch=2.0, phase=0.3)
    node = se.EventProcessor()
    out = node.on_event(ev, {'c': {}, 'shift_of': {}})
    assert out[4] == 1 and math.isfinite(out[3])
