# seeded_xas AMI node `cam_proj` (worker, per event, directly after a camera source): SEER epix100, XRT
# Zyla, YAG/IP camera. Crops the ROI, projects it onto the dispersion axis, and returns the projection
# (small 1D array), its centroid (px, in full-image coordinates, background = ROI median of the projection),
# the ROI total and the frame maximum (ADU, saturation check T1/A19). Colour frames (3D) are summed over
# channels as float (compat 2.2). PARAMS: roi = (row0, row1, col0, col1), axis = 0 -> profile along columns.
import numpy as np

PARAMS = {'roi': (0, 100000, 0, 100000), 'axis': 0, 'shape': None}
NAN = float('nan')


def project(img, p=PARAMS):
    if img is None:
        return np.zeros(1), NAN, NAN, NAN
    a = np.asarray(img)
    if a.ndim == 1 and p.get('shape'):          # PV camera (pv detector): flattened frame
        a = a.reshape(p['shape'])
    if a.ndim < 2:
        return np.zeros(1), NAN, NAN, float(np.max(a)) if a.size else NAN
    if a.ndim == 3:
        a = a.astype(np.float32).sum(axis=-1) if a.shape[-1] in (3, 4) else a.astype(np.float32).sum(axis=0)
    r0, r1, c0, c1 = (int(v) for v in p['roi'])
    sub = a[r0:r1, c0:c1].astype(np.float64)
    if sub.size == 0:
        return np.zeros(1), NAN, NAN, float(np.max(a))
    prof = sub.sum(axis=p['axis'])
    off = c0 if p['axis'] == 0 else r0
    q = prof - np.median(prof)
    q[q < 0] = 0
    s = q.sum()
    cen = float((q * np.arange(len(q))).sum() / s + off) if s > 0 else NAN
    return prof, cen, float(sub.sum()), float(np.max(sub))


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

    def on_event(self, img, *args, **kwargs):
        prof, cen, tot, mx = project(img)
        fin = lambda v: v if np.isfinite(v) else None     # NaN -> no value, so averages downstream stay clean
        return prof, fin(cen), fin(tot), fin(mx)
