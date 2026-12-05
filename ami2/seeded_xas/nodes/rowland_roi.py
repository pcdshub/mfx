# seeded_xas AMI node `rowland_roi` (graphs `prod`, `core`; worker, per event, directly after
# epix100_0:raw:calib). The Rowland spectrometer (HERFD signal) is on ePix100 epix100_0 (704 x 768 calibrated
# frame; PI 12-04). Sums the HERFD-line ROI and an optional background ROI; returns two floats, so no image
# leaves the worker. Boxes are (row0, row1, col0, col1), end exclusive. The ROI is c['rowland_roi'] from the
# pasted constants when present, else PARAMS['roi'] (default full frame until the crystal is aligned).
# To move the ROI between runs: edit PARAMS here and apply, or regenerate with make_graphs.py --rowland-roi.
import numpy as np

PARAMS = {'roi': (0, 704, 0, 768), 'bkg': (0, 0, 0, 0)}


def box_sum(img, box):
    r0, r1, c0, c1 = (int(v) for v in box)
    if img is None or r1 <= r0 or c1 <= c0:
        return float('nan')
    a = np.asarray(img)
    if a.ndim == 3 and a.shape[0] == 1:          # (1, 704, 768) single-panel form
        a = a[0]
    if a.ndim != 2 or r0 >= a.shape[0] or c0 >= a.shape[1]:
        return float('nan')
    return float(a[r0:r1, c0:c1].sum(dtype=np.float64))


def area(box):
    r0, r1, c0, c1 = (int(v) for v in box)
    return max(r1 - r0, 0) * max(c1 - c0, 0)


def pick_roi(k, p=PARAMS):
    """c['rowland_roi'] from the constants dict when it is a valid 4-box, else PARAMS['roi']."""
    c = k.get('c', {}) if isinstance(k, dict) else {}
    v = c.get('rowland_roi') if isinstance(c, dict) else None
    try:
        v = tuple(int(x) for x in v)
        if len(v) == 4 and area(v) > 0:
            return v
    except (TypeError, ValueError):
        pass
    return tuple(p['roi'])


def roi_pair(img, roi, bkg):
    if img is None:
        return float('nan'), float('nan')
    s = box_sum(img, roi)
    b = box_sum(img, bkg)
    if np.isfinite(b) and area(bkg) > 0:          # background scaled to the signal-ROI area
        s = s - b * area(roi) / area(bkg)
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

    def on_event(self, calib, k=None, *args, **kwargs):
        return roi_pair(calib, pick_roi(k), PARAMS['bkg'])
