# seeded_xas AMI node `epix_filter` (graph `all`; worker, per event, directly after epix100_0:raw:calib
# (Rowland) or epix100_1:raw:calib (SEER)). Removes electronic noise before any ROI sum / projection.
# Modes (PARAMS['mode']):
#   'thr'     (default) pixels below thr_kev * adu_per_kev are set to 0 (default 2 keV).
#   'var'     per-pixel variance over the first n_var events (bounded memory: n_var frames float32 when
#             sklearn is importable, then sklearn.feature_selection.VarianceThreshold gives the variances;
#             else streaming numpy sums, 2 float64 frames); pixels with variance > k_var * median(variance)
#             (noisy pixels) are masked (set to 0). The mask is computed once per run; per event it is one
#             np.where. Until the mask exists, frames pass unmasked.
#   'var+thr' both.  'none' pass-through.
# adu_per_kev: units of the calibrated frame per keV. mfx102095027 run 231: the epix100 calib frame is
# already in keV (single-photon peak at 6.9-7.0 calib units on epix100_0 and epix100_1, raw gain
# ~16.9 ADU/keV), so 1.0. Output is a new float32 frame; the input is never modified.
import numpy as np

PARAMS = {'mode': 'thr', 'thr_kev': 2.0, 'adu_per_kev': 1.0, 'n_var': 30, 'k_var': 5.0}

try:
    from sklearn.feature_selection import VarianceThreshold
except Exception:                                   # no sklearn in this env: numpy path
    VarianceThreshold = None


def threshold(img, thr_kev=2.0, adu_per_kev=1.0):
    """Copy of img (float32) with every pixel below thr_kev * adu_per_kev set to 0."""
    a = np.asarray(img, dtype=np.float32)
    return np.where(a < thr_kev * adu_per_kev, np.float32(0), a)


def noisy_mask(var, k=5.0):
    """True where the per-pixel variance exceeds k * median(variance) (finite values only)."""
    v = np.asarray(var, dtype=np.float64)
    good = np.isfinite(v)
    med = np.median(v[good]) if good.any() else 0.0
    return ~good | (v > k * med)


class VarAccumulator:
    """Per-pixel variance over the first n frames, bounded memory, then a fixed noisy-pixel mask."""

    def __init__(self, n=30, k=5.0, use_sklearn=None):
        self.n, self.k = int(n), float(k)
        self.sk = (VarianceThreshold is not None) if use_sklearn is None else bool(use_sklearn and VarianceThreshold)
        self.reset()

    def reset(self):
        self.buf, self.s, self.s2, self.cnt, self.mask, self.shape = [], None, None, 0, None, None

    def add(self, img):
        if self.mask is not None:
            return self.mask
        a = np.asarray(img, dtype=np.float32)
        if self.shape is None:
            self.shape = a.shape
        elif a.shape != self.shape:
            return None
        self.cnt += 1
        if self.sk:
            self.buf.append(a.ravel())
        else:
            if self.s is None:
                self.s, self.s2 = np.zeros(a.shape), np.zeros(a.shape)
            self.s += a
            self.s2 += a.astype(np.float64) ** 2
        if self.cnt >= self.n:
            if self.sk:
                var = VarianceThreshold(0.0).fit(np.stack(self.buf)).variances_.reshape(self.shape)
                self.buf = []
            else:
                m = self.s / self.cnt
                var = self.s2 / self.cnt - m * m
                self.s = self.s2 = None
            self.mask = noisy_mask(var, self.k)
        return self.mask


def apply(img, p, acc=None):
    if img is None:
        return None
    a = np.asarray(img, dtype=np.float32)
    if a.ndim == 3 and a.shape[0] == 1:
        a = a[0]
    mode = p['mode']
    if 'var' in mode and acc is not None:
        m = acc.add(a)
        if m is not None:
            a = np.where(m, np.float32(0), a)
    if 'thr' in mode:
        a = threshold(a, p['thr_kev'], p['adu_per_kev'])
    return a


class EventProcessor():

    def __init__(self):
        self.acc = VarAccumulator(PARAMS['n_var'], PARAMS['k_var'])

    def begin_run(self):
        self.acc.reset()

    def end_run(self):
        pass

    def begin_step(self, step):
        pass

    def end_step(self, step):
        pass

    def on_event(self, calib, *args, **kwargs):
        return apply(calib, PARAMS, self.acc)
