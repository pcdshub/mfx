# seeded_xas AMI node `cal_status` (A2; graph `core`; global collector, through Pick1 from `constants`).
# Lists every constant: missing (NaN / empty array / '' in shift_of, D68: shown "missing", never "stale"),
# stale (non-empty shift_of entry != shift_id, D5/D63), or ok. Outputs alarm_stale_cal, alarm_not_accepted
# (int 0/1, PvExport) and a summary dict for ObjectViewer.
import math
import numpy as np


def classify(k):
    c = k.get('c', {}) if isinstance(k, dict) else {}
    so = k.get('shift_of', {}) if isinstance(k, dict) else {}
    if not c:
        return 0, 0, {'STATUS': 'constants missing: paste ami_constants_<shift_id>.py into `constants`'}
    sid = c.get('shift_id', '')
    missing, stale = [], []
    for key, v in c.items():
        s = so.get(key)
        if s is not None and s != '' and s != sid:
            stale.append('%s (%s)' % (key, s))
        elif s == '':
            missing.append(key)
        elif isinstance(v, float) and math.isnan(v):
            missing.append(key)
        elif isinstance(v, np.ndarray) and v.size == 0:
            missing.append(key)
    seeded = c.get('beam_mode_code') == 1          # acceptance of the beam mode in use (D22, D39)
    not_acc = 0 if (c.get('accepted_shift_id') if seeded else c.get('accepted_sase_shift_id')) else 1
    summ = {'shift_id': sid, 'beam_mode': c.get('beam_mode'), 'seed_ctrl': c.get('seed_ctrl'),
            'i0_mon': c.get('i0_mon'), 'tput_mon': c.get('tput_mon'), 'subscan_mode': c.get('subscan_mode'),
            'estimator': c.get('estimator'), 'sample': c.get('sample'),
            'accepted (seeded / SASE)': (c.get('accepted_shift_id') or 'missing',
                                         c.get('accepted_sase_shift_id') or 'missing'),
            'STALE calibration': stale or 'none', 'missing (not accepted this shift)': missing or 'none'}
    return int(bool(stale)), not_acc, summ


class EventProcessor():

    def __init__(self):
        pass

    def begin_run(self):
        pass

    def end_run(self):
        pass

    def begin_step(self, step):
        pass

    def end_step(self, step):
        pass

    def on_event(self, k, *args, **kwargs):
        stale, not_acc, summ = classify(k)
        return int(stale), int(not_acc), summ
