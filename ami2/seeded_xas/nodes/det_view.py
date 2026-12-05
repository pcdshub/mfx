# seeded_xas AMI node `det_view` (graph `all`; worker, directly after a detector source: epix100_0, epix100_1,
# jungfrau, XRT Zyla). Detector-protection view: the unfiltered calibrated image, block-mean binned
# PARAMS['bin'] x PARAMS['bin'], and the frame maximum (ADU of the calibrated frame; saturation check).
# Decimated in time: each worker ships at most one image + one max per PARAMS['period_s']; all other events
# return (None, None), so nothing is shipped. The max shipped is the max over EVERY event since the last
# shipped one when PARAMS['max_every_event'] (cheap for an ePix100), else the max of the shipped frame only
# (Jungfrau 16M: 16 Mpx per event is too dear).
# 3D frames (Jungfrau (32, 512, 1024)): each module is binned and the modules are tiled PARAMS['tile_cols']
# per row in module order (a module mosaic, NOT the detector geometry; cheap, no assembly).
import time
import numpy as np

PARAMS = {'bin': 2, 'period_s': 1.0, 'max_every_event': True, 'tile_cols': 4}


def binned(a, b):
    b = max(int(b), 1)
    h, w = (a.shape[-2] // b) * b, (a.shape[-1] // b) * b
    a = a[..., :h, :w].astype(np.float32)
    return a.reshape(a.shape[:-2] + (h // b, b, w // b, b)).mean(axis=(-3, -1))


def view(img, p=PARAMS):
    """Binned 2D view of a calibrated frame (2D, (1,H,W) or (n_modules,H,W) mosaic)."""
    if img is None:
        return None
    a = np.asarray(img)
    if a.ndim == 3 and a.shape[0] == 1:
        a = a[0]
    if a.ndim == 2:
        return binned(a, p['bin'])
    if a.ndim != 3:
        return None
    m = binned(a, p['bin'])                       # (n, h, w)
    n, h, w = m.shape
    nc = max(1, min(int(p['tile_cols']), n))
    nr = -(-n // nc)
    out = np.zeros((nr * h, nc * w), np.float32)
    for i in range(n):
        r, c = divmod(i, nc)
        out[r * h:(r + 1) * h, c * w:(c + 1) * w] = m[i]
    return out


def fmax(img):
    if img is None:
        return float('nan')
    a = np.asarray(img)
    return float(np.max(a)) if a.size else float('nan')


class EventProcessor():

    def __init__(self):
        self.t_last = 0.0
        self.mx = float('-inf')

    def begin_run(self):
        pass

    def end_run(self):
        pass

    def begin_step(self, step):
        pass

    def end_step(self, step):
        pass

    def on_event(self, img, *args, **kwargs):
        if img is None:
            return None, None
        if PARAMS['max_every_event']:
            m = fmax(img)
            if m > self.mx:
                self.mx = m
        now = time.monotonic()
        if now - self.t_last < PARAMS['period_s']:
            return None, None
        self.t_last = now
        mx = self.mx if PARAMS['max_every_event'] else fmax(img)
        self.mx = float('-inf')
        return view(img), (mx if np.isfinite(mx) else None)
