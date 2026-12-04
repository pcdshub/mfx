"""Subscan (02 6; 02 T2.1, T2.2, T2.3, T2.23 / 05 T2.2, T2.3, T2.4)."""
import math

import numpy as np
import pytest

from core_helpers import sim
from mfx.seeded_xas import subscan as ss
from mfx.seeded_xas.subscan import (AmiExport, Subscan, SubscanSettings, estimate,
                                    level_preconditions, log_parabola, window)

LN2_4 = 4 * math.log(2)


# ---------------------------------------------------------------- pure functions

def test_window_centred_on_previous_offset():
    assert window(7100.0, 3.0) == [7101.0, 7102.0, 7103.0, 7104.0, 7105.0]
    assert window(7100.0, -0.4) == pytest.approx([7097.6, 7098.6, 7099.6, 7100.6, 7101.6])


def test_log_parabola_formula_exact():
    # D12: centre = x_max + 0.5 (ln I- - ln I+) / (ln I- - 2 ln I0 + ln I+)
    c = 0.3
    f = lambda x: math.exp(-(x - c) ** 2)       # a Gaussian is an exact parabola in log
    d, ok, why = log_parabola(f(-1), f(0), f(1))
    assert ok and why == '' and d == pytest.approx(c, abs=1e-12)
    a, b, dd = math.log(2.0), math.log(5.0), math.log(3.0)
    d, ok, _ = log_parabola(2.0, 5.0, 3.0)
    assert d == pytest.approx(0.5 * (a - dd) / (a - 2 * b + dd))


@pytest.mark.parametrize('vals', [(0, 1, 1), (-1, 2, 1), (float('nan'), 2, 1), (1, 1, 1), (1, 0.5, 1)])
def test_log_parabola_invalid_never_raises(vals):
    d, ok, why = log_parabola(*vals)
    assert not ok and why == 'logparabola_invalid' and d == 0.0


def _synthetic(method, fwhm, ped, noise, n=20000, seed=1):
    rng = np.random.default_rng(seed)
    r = np.array(window(0.0, 0.0))
    errs, loss = [], []
    for _ in range(n):
        c = rng.uniform(-0.5, 0.5)
        f = lambda x: ped + (1 - ped) * np.exp(-LN2_4 * ((x - c) / fwhm) ** 2)
        t = f(r) * (1 + noise * rng.standard_normal(5))
        e = estimate(r, t, method)
        errs.append(e.centre - c)
        loss.append(1 - f(e.centre) / f(c))
    return float(np.sqrt(np.mean(np.square(errs)))), float(np.mean(loss))


def test_estimator_d12_numbers():
    """D12 / T2.1: 1.1 eV FWHM, 15% pedestal, 5% noise per 1 s mean: log-parabola ~0.08 eV rms
    (pass <= 0.10), argmax ~0.29 eV."""
    rms_lp, loss_lp = _synthetic('logparabola', 1.1, 0.15, 0.05)
    rms_am, loss_am = _synthetic('argmax', 1.1, 0.15, 0.05)
    print(f"log-parabola {rms_lp:.3f} eV rms, flux loss {loss_lp:.1%}; argmax {rms_am:.3f} eV, {loss_am:.1%}")
    assert rms_lp <= 0.10
    assert 0.05 <= rms_lp <= 0.10
    assert 0.25 <= rms_am <= 0.33
    assert loss_lp < 0.03 and loss_am > 0.10


@pytest.mark.parametrize('fwhm,ped,noise', [(0.9, 0.15, 0.05), (1.5, 0.30, 0.10), (1.1, 0.30, 0.10)])
def test_estimator_other_settings_reported(fwhm, ped, noise):
    rms, loss = _synthetic('logparabola', fwhm, ped, noise, n=4000)
    print(f"FWHM {fwhm} ped {ped} noise {noise}: {rms:.3f} eV rms, loss {loss:.1%}")
    assert rms < 0.2


def test_argmax_returns_grid_maximum():
    r = window(7000.0, 0.0)
    e = estimate(r, [1, 2, 5, 4, 1], 'argmax')
    assert e.centre == r[2] and e.ok and e.k == 2


def test_estimate_edge_and_invalid():
    r = window(7000.0, 0.0)
    assert estimate(r, [5, 4, 3, 2, 1]).flag == 'edge'
    assert estimate(r, [1, 2, 3, 4, 5]).flag == 'edge'
    e = estimate(r, [1, 0, 5, -1, 1])
    assert not e.ok and e.flag == 'logparabola_invalid' and e.centre == r[2]
    e = estimate(r, [float('nan'), float('nan'), 5, float('nan'), 1])
    assert e.flag == 'too_few'
    with pytest.raises(ValueError):
        estimate(r, [1, 2, 3, 2, 1], 'gaussian')


# ---------------------------------------------------------------- runner on sim devices

def at(dev, e_sp):
    dev.move_dccm(e_sp)
    return e_sp


def _rows():
    rows = []
    return rows, (lambda kind, **c: rows.append((kind, c)))


def test_request_sequence_entered_from_below():
    """T2.2: approach 1 eV below the window, five sub-steps, centre from 1 eV below."""
    dev = sim()
    w = dev.world
    rows, row = _rows()
    sub = Subscan(dev, settings=SubscanSettings(), row=row)
    e_sp = 7110.0
    o_true = w.o_true(e_sp)
    n0 = len(w.set1.puts)
    res = sub.run(at(dev, e_sp), o_true + 0.3, point_index=3)
    puts = [v for _, v in w.set1.puts[n0:]]
    r = window(e_sp, o_true + 0.3)
    assert puts[:6] == pytest.approx([r[0] - 1.0] + r)
    assert puts[6:] == pytest.approx([res.centre - 1.0, res.centre])
    assert len(puts) == 8
    # every upward entry is preceded by a write 1 eV below
    assert puts[0] < puts[1] and all(b > a for a, b in zip(puts[1:6], puts[2:6]))
    assert res.ok and res.tries == 0 and res.flag == ''
    assert abs(res.offset - o_true) < 0.25
    kinds = [k for k, _ in rows]
    assert kinds == ['approach'] + ['subscan_step'] * 5 + ['set_center']
    assert [c['subscan_index'] for k, c in rows if k == 'subscan_step'] == [1, 2, 3, 4, 5]
    # never the combined DCCM axes
    assert w.forbidden == []


def test_retry_shifted_2eV_then_found():
    dev = sim()
    w = dev.world
    rows, row = _rows()
    sub = Subscan(dev, row=row)
    e_sp = 7110.0
    o = w.o_true(e_sp)
    res = sub.run(at(dev, e_sp), o - 2.6)          # true peak beyond the high end
    assert res.tries == 1 and res.ok and res.flag == ''
    assert abs(res.offset - o) < 0.25
    steps = [c for k, c in rows if k == 'subscan_step']
    assert [c['subscan_try'] for c in steps] == [0] * 5 + [1] * 5
    assert steps[5]['request_eV'] == pytest.approx(steps[0]['request_eV'] + 2.0)
    assert [k for k, _ in rows].count('approach') == 2   # +6 rows per retry


def test_edge_after_retry_flag():
    dev = sim()
    w = dev.world
    sub = Subscan(dev)
    e_sp = 7110.0
    o = w.o_true(e_sp)
    res = sub.run(at(dev, e_sp), o - 6.0)
    assert res.tries == 1 and not res.ok and res.flag == 'edge_after_retry'
    assert res.centre in (res.requests[0], res.requests[4])
    # o_prev chain gets the best value available
    assert res.offset == pytest.approx(res.centre - e_sp)


def test_peak_at_edge_scenario_end_to_end():
    """peak_at_edge: offset jumps 3 eV above 7120 eV; the retry follows it."""
    dev = sim('peak_at_edge')
    w = dev.world
    sub = Subscan(dev)
    o_prev = w.o_true(7119.0)
    res = sub.run(at(dev, 7121.0), o_prev)
    assert res.tries == 1 and res.ok
    assert abs(res.offset - w.o_true(7121.0)) < 0.25


def test_set1_ignored_raises_request_error():
    from mfx.seeded_xas.requests import RequestError
    dev = sim('set1_ignored')
    with pytest.raises(RequestError):
        Subscan(dev).run(at(dev, 7110.0), 3.0)


def test_beam_loss_hold_then_no_beam():
    dev = sim()
    dev.world.params['gd_mJ'] = 0.001          # beam off for good
    rows, row = _rows()
    res = Subscan(dev, row=row).run(at(dev, 7110.0), 3.0)
    assert res.flag == 'no_beam' and not res.ok and res.holds == 3
    assert res.centre == pytest.approx(window(7110.0, 3.0)[2])
    assert [k for k, _ in rows].count('hold') == 3
    assert any('no beam' in a for a in dev.alerts)


def test_gd_dropout_hold_recovers():
    dev = sim('gd_dropout')
    w = dev.world
    w.on_run_start()                            # dropout 30 s from now, 20 s long
    sub = Subscan(dev)
    results = [sub.run(at(dev, 7110.0 + i), w.o_true(7110.0 + i)) for i in range(6)]
    assert all(r.flag in ('', 'logparabola_invalid') for r in results)
    assert sum(r.holds for r in results) >= 1
    assert sum(r.ok for r in results) >= 5


def test_very_low_rate_flags_few_updates():
    dev = sim('very_low_rate')
    res = Subscan(dev).run(at(dev, 7110.0), 3.0)
    assert res.few_updates > 0
    assert res.flag in ('few_updates', 'no_beam', 'logparabola_invalid', 'edge_after_retry')


def test_wide_search_finds_peak_and_wide_edge():
    dev = sim()
    w = dev.world
    rows, row = _rows()
    sub = Subscan(dev, row=row)
    res = sub.wide_search(at(dev, 7110.0), 0.0)
    assert res.kind == 'wide' and res.ok
    assert abs(res.offset - w.o_true(7110.0)) < 0.25
    notes = [c.get('note', '') for k, c in rows if k == 'subscan_step']
    assert sum('wide_search' in n for n in notes) == 17
    dev2 = sim('peak_far')                      # offset ~ +9.5 eV above 7120 eV
    res2 = Subscan(dev2).wide_search(at(dev2, 7130.0), 0.0)
    assert res2.flag == 'wide_edge' and not res2.ok


def test_independent_seed_control_steps_set3():
    dev = sim()
    w = dev.world
    w.seed_ctrl = 'independent'
    n1 = len(w.set1.puts)
    sub = Subscan(dev, settings=SubscanSettings(seed_ctrl='independent'))
    res = sub.run(at(dev, 7110.0), w.o_true(7110.0))
    assert len(w.set1.puts) == n1              # SET1 untouched by the subscan
    assert len(w.set3.puts) == 8 and res.ok


def test_independent_refused_without_set3():
    from mfx.seeded_xas.requests import RequestError
    dev = sim('no_set3')
    sub = Subscan(dev, settings=SubscanSettings(seed_ctrl='independent'))
    with pytest.raises(Exception):
        sub.run(at(dev, 7110.0), 3.0)


# ---------------------------------------------------------------- level 2 (AMI) and ladder

def test_level2_ami_fresh_centre_used():
    dev = sim()
    w = dev.world
    sub = Subscan(dev, settings=SubscanSettings(subscan_level=2))
    res = sub.run(at(dev, 7110.0), w.o_true(7110.0))
    assert res.flag == '' and res.ami_seq == 1
    assert res.centre == pytest.approx(res.ami_centre)
    assert res.hp_centre is not None
    # sub-steps >= 2 s at level 2
    assert res.t_end - res.t_start > 5 * 2.0


@pytest.mark.parametrize('scenario', ['ami_stale', 'ami_wrong_dccm', 'ami_not_ok'])
def test_level2_not_fresh_falls_back_and_alerts(scenario):
    dev = sim(scenario)
    w = dev.world
    sub = Subscan(dev, settings=SubscanSettings(subscan_level=2))
    out = [sub.run(at(dev, 7110.0 + i), w.o_true(7110.0 + i)) for i in range(7)]
    assert all(r.flag == 'ami_stale' for r in out)
    assert all(r.centre == pytest.approx(r.hp_centre) for r in out)
    assert any('AMI export not updating' in a for a in dev.alerts)


def test_level2_fresh_but_far_is_ami_invalid(monkeypatch):
    dev = sim()
    w = dev.world
    sub = Subscan(dev, settings=SubscanSettings(subscan_level=2))
    real = sub.ami.read

    def far():
        a = real()
        if a.get('center') is not None:
            a['center'] += 5.0
        return a
    monkeypatch.setattr(sub.ami, 'read', far)
    res = sub.run(at(dev, 7110.0), w.o_true(7110.0))
    assert res.flag == 'ami_invalid' and res.centre == pytest.approx(res.hp_centre)


def test_level0_crosscheck_logged_never_used():
    dev = sim()
    w = dev.world
    sub = Subscan(dev, settings=SubscanSettings(subscan_level=0))
    r1 = sub.run(at(dev, 7110.0), w.o_true(7110.0))
    dev.clock.sleep(5)
    r2 = sub.run(at(dev, 7111.0), w.o_true(7111.0))
    assert r2.ami_seq is not None and r2.ami_seq >= 1
    assert r2.centre == pytest.approx(r2.hp_centre)


def test_ladder_preconditions():
    dev = sim()
    assert level_preconditions(0, dev) == []
    assert level_preconditions(2, dev) == []
    assert level_preconditions(3, dev, has_map=False)
    assert level_preconditions(3, dev, has_map=True) == []
    assert level_preconditions(4, dev, beam_mode='seeded')
    assert level_preconditions(4, dev, beam_mode='sase') == []
    low = sim('low_rate')
    unmet = level_preconditions(0, low)
    assert unmet and 'CA updates/s' in unmet[0]
    from mfx.seeded_xas.devices import Devices
    from mfx.seeded_xas.profile import MFX_PROFILE
    # MFX profile: AMI PVs not named yet -> level 2 refused
    live_like = Devices.simulated('nominal', profile=MFX_PROFILE.with_changes(
        ami_subscan_center_pv='X:c', ami_subscan_seq_pv=None, ami_subscan_dccm_pv='X:d',
        ami_subscan_ok_pv='X:o'))
    assert level_preconditions(2, live_like)


def test_subscan_log_jsonl(tmp_path):
    import json
    dev = sim()
    log = ss.SubscanLog(tmp_path / 'subscan' / 'run0101_subscans.jsonl')
    res = Subscan(dev).run(at(dev, 7110.0), 3.0)
    log.append(res, run=101, scan_id='x', point=0, e_real_eV=7111.3, e_sp_eV=7110.0, e_rbv_eV=7110.01)
    d = json.loads(log.path.read_text().splitlines()[0])
    for k in ('requests', 'values', 'n_signal', 'n_norm', 'tries', 'k', 'delta', 'centre', 'offset',
              'ok', 'flag', 'level', 'monitor', 'estimator', 'ami_centre', 'ami_seq', 'ami_age_s',
              't_start', 't_end', 'run', 'scan_id', 'point', 'e_real_eV', 'e_sp_eV', 'e_rbv_eV'):
        assert k in d


def test_no_fit_peak_in_subscan_module():
    import inspect
    src = inspect.getsource(ss)
    assert 'fit_peak' not in src


def test_first_offset_priority():
    from mfx.seeded_xas import fits
    table = [dict(e_real_eV=7085.0, offset_eV=2.5), dict(e_real_eV=7160.0, offset_eV=3.5)]
    model = fits.smooth_map([7085, 7120, 7160], [2.0, 2.2, 2.4], max_deg=1)
    d1 = [(7090.0, 2.9), (7122.0, 3.1), (7155.0, 3.3)]
    assert ss.first_offset(7085.0, table, model, d1) == (2.5, 'frozen_map')
    o, src = ss.first_offset(7085.0, None, model, d1)
    assert src == 'd3' and o == pytest.approx(2.0, abs=0.05)
    assert ss.first_offset(7085.0, None, None, d1) == (2.9, 'd1')
    assert ss.first_offset(7085.0) == (None, '')
