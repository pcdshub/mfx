# seeded_xas AMI node `jf_roi` (graphs `prod`, `core`; worker, per event, directly after jungfrau:raw:calib).
# Sums the Rowland-line ROI and a background ROI on the few Jungfrau modules the line falls on; returns two
# floats, so no image leaves the worker. ROI boxes: PARAMS below (module, row0, row1, col0, col1; end
# exclusive), set at shift start from step C14 (OPEN 4). To move the ROI between runs, edit PARAMS here and
# apply; or regenerate with make_graphs.py --jf-roi/--jf-bkg.
import numpy as np

PARAMS = {'roi': (0, 0, 512, 0, 1024), 'bkg': (0, 0, 0, 0, 0)}


def box_sum(calib, box):
    m, r0, r1, c0, c1 = (int(v) for v in box)
    if r1 <= r0 or c1 <= c0 or calib is None or m >= calib.shape[0]:
        return float('nan')
    return float(calib[m, r0:r1, c0:c1].sum(dtype=np.float64))


def roi_pair(calib, p=PARAMS):
    if calib is None:
        return float('nan'), float('nan')
    s = box_sum(calib, p['roi'])
    b = box_sum(calib, p['bkg'])
    if np.isfinite(b):          # background scaled to the signal-ROI area
        a_s = (p['roi'][2] - p['roi'][1]) * (p['roi'][4] - p['roi'][3])
        a_b = (p['bkg'][2] - p['bkg'][1]) * (p['bkg'][4] - p['bkg'][3])
        s = s - b * a_s / a_b
    return s, b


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

    def on_event(self, calib, *args, **kwargs):
        return roi_pair(calib)
