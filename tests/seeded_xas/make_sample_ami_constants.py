"""
Write sample AMI constants files from a simulated 12/4 shift record, for the
AMI agent (P3):

    python tests/seeded_xas/make_sample_ami_constants.py [outdir]

Default outdir /sdf/home/l/lbgee/seeded_2026/build/samples/ami/. Writes
three states, each as .py (paste text), .json (file-load twin) and CSV side
files:

    empty/     User() on a new shift: every calibration key missing
    midshift/  every 12/4 constant accepted, no reference jump yet
    refjump/   as midshift plus the reference acceptance fragment (D67)
"""
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import calib_fixtures as fx  # noqa: E402
from mfx.seeded_xas import amiconst, calib  # noqa: E402

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('/sdf/home/l/lbgee/seeded_2026/build/samples/ami')


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix='amisample_'))
    t = fx.t_local('2026-12-04 21:30')
    # empty
    d0 = tmp / 'empty' / ('shift_%s' % fx.SID)
    rec0 = calib.CalibrationRecord.open(d0, fx.SID, printer=lambda *a: None)
    amiconst.write(rec0, calib.Settings(), d0, 'User()', t=t)
    # mid shift
    d1 = tmp / 'midshift' / ('shift_%s' % fx.SID)
    rec1 = fx.build_sample_record(d1)
    amiconst.write(rec1, fx.sample_settings(), d1, 'cal_accept seer_map', t=t)
    # reference jump fragment arrived
    d2 = tmp / 'refjump' / ('shift_%s' % fx.SID)
    rec2 = fx.build_sample_record(d2)
    fx.write_fragment(d2, 25, 'acceptance_sase', value='pass', unit='-', sigma_reason='verdict',
                      scan_id='%s_acceptance_001' % fx.SID, when='start', run=25,
                      edge_jump=0.84, edge_jump_sigma=0.021, edge_jump_ref_scan_id='%s_acceptance_001' % fx.SID,
                      inflection_real_eV=7111.9, checks={})
    amiconst.write(rec2, fx.sample_settings(), d2, 'ref_jump %s_acceptance_001' % fx.SID, t=t)
    for state in ('empty', 'midshift', 'refjump'):
        src = tmp / state / ('shift_%s' % fx.SID) / 'ami'
        dst = OUT / state
        if dst.exists():
            shutil.rmtree(str(dst))
        dst.mkdir(parents=True)
        for p in src.iterdir():
            if p.name.startswith('ami_constants_%s_2' % fx.SID):
                continue                     # skip timestamped snapshots
            shutil.copy2(str(p), str(dst / p.name))
        # the calibration JSON it came from, for reference
        shutil.copy2(str(tmp / state / ('shift_%s' % fx.SID) / 'calib' / ('calib_%s_latest.json' % fx.SID)),
                     str(dst / ('calib_%s_latest.json' % fx.SID)))
    out = amiconst.exec_node((OUT / 'refjump' / ('ami_constants_%s.py' % fx.SID)).read_text())
    print('checked: on_event -> %d keys, acceptance_ref_jump = %s' % (len(out['c']), out['c']['acceptance_ref_jump']))
    shutil.rmtree(str(tmp), ignore_errors=True)
    print('samples in', OUT)


if __name__ == '__main__':
    main()
