# seeded_xas AMI node `cam_thumb` (worker): the one decimated camera image a graph may ship (block mean
# PARAMS['bin'] x PARAMS['bin']; colour frames summed as float). Only in `trouble` and `cal` (C14).
# Decimated in time too: each worker makes at most one image per PARAMS['period_s'] (display only; the
# timer is the only state and changes no result); other events return None (nothing computed or shipped).
import time
import numpy as np

PARAMS = {'bin': 4, 'module': -1, 'period_s': 0.5, 'shape': None}


def thumb(img, p=PARAMS):
    if img is None:
        return None
    a = np.asarray(img)
    if a.ndim == 1 and p.get('shape'):          # PV camera (pv detector): flattened frame
        a = a.reshape(p['shape'])
    if a.ndim < 2:
        return None
    if a.ndim == 3:
        if p['module'] >= 0 and a.shape[0] > p['module'] and a.shape[-1] not in (3, 4):
            a = a[p['module']]
        else:
            a = a.astype(np.float32).sum(axis=-1 if a.shape[-1] in (3, 4) else 0)
    b = int(p['bin'])
    h, w = (a.shape[0] // b) * b, (a.shape[1] // b) * b
    return a[:h, :w].astype(np.float32).reshape(h // b, b, w // b, b).mean(axis=(1, 3))


class EventProcessor():

    def __init__(self):
        self.t_last = 0.0

    def begin_run(self):
        pass

    def end_run(self):
        pass

    def begin_step(self, step):
        pass

    def end_step(self, step):
        pass

    def on_event(self, img, *args, **kwargs):
        now = time.monotonic()
        if now - self.t_last < PARAMS['period_s']:
            return None
        self.t_last = now
        return thumb(img)
