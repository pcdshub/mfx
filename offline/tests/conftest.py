import json
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
OFFLINE = HERE.parent
sys.path.insert(0, str(OFFLINE))
sys.path.insert(0, str(HERE))

MFX = Path('/sdf/home/l/lbgee/seeded_2026/build/mfx')
SAMPLES = Path('/sdf/home/l/lbgee/seeded_2026/build/samples/points')
P1_TESTS = MFX / 'tests' / 'seeded_xas'

from seeded_xas_analysis import io as IO  # noqa: E402

IO.p1()          # P1 importable (SEEDED_XAS_MFX_PATH or the build clone)


def copy_record(name, dst: Path, shift_id=None, run=101, **side_updates):
    """Copy a simulator points record into dst/shift_<id>/points/, optionally re-labelled."""
    src = SAMPLES / name
    sid = shift_id or 'DRYRUN20261204'
    pdir = dst / f'shift_{sid}' / 'points'
    pdir.mkdir(parents=True, exist_ok=True)
    c = pdir / f'run{run:04d}_points.csv'
    j = pdir / f'run{run:04d}_points.json'
    txt = (src / 'run0101_points.csv').read_text()
    side = json.loads((src / 'run0101_points.json').read_text())
    if shift_id:
        txt = txt.replace('DRYRUN20261204', shift_id)
        side['shift_id'] = shift_id
        side['scan_id'] = side['scan_id'].replace('DRYRUN20261204', shift_id)
    side.update(side_updates)
    c.write_text(txt)
    j.write_text(json.dumps(side))
    if (src / 'run0101_subscans.jsonl').exists():
        sd = dst / f'shift_{sid}' / 'subscan'
        sd.mkdir(parents=True, exist_ok=True)
        shutil.copy(src / 'run0101_subscans.jsonl', sd / f'run{run:04d}_subscans.jsonl')
    return c, j


@pytest.fixture
def calib_record(tmp_path):
    """P1's sample mid-shift record (shift 20261204N) with a LAG note for run 101."""
    sys.path.insert(0, str(P1_TESTS))
    import calib_fixtures as cf
    shift_dir = tmp_path / 'results' / f'shift_{cf.SID}'
    rec = cf.build_sample_record(shift_dir)
    rec.log_note('LAG MfxDg1BmMon 1 run 101')
    rec.save()
    return cf.SID, Path(rec.latest_path), tmp_path / 'results'
