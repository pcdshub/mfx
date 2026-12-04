# Copied from mfx/seeded_xas/ami_json_loader_snippet.py (P1, branch 1020947-seeded-xas).
# AMI-II PythonEditor node: load the seeded_xas AMI constants JSON mirror (lead override 4).
# Returns the same dict as the pasted ami_constants_<id>.py node: {'c': ..., 'shift_of': ...}.
# Reads at begin_run; afterwards re-reads only when the file's mtime changes, checked at most
# every 2 s (one os.stat per 2 s per worker, nothing else per event). A failed read keeps the
# last good values (self.load_error says why); before the first good read 'c' is empty, so every
# item shows "constant missing". Set PATH to the mirror readable from the AMI workers.
import json, os, time
import numpy as np

PATH = None   # set by make_graphs.py --constants json:<path> (profile ami_constants_mirror)
CHECK_S = 2.0

class EventProcessor():

    def __init__(self):
        self.mtime, self.t_check = None, 0.0
        self.out, self.load_error = {'c': {}, 'shift_of': {}}, 'not loaded'

    def _load(self, force=False):
        if PATH is None:
            self.load_error = 'no path'
            return
        try:
            m = os.stat(PATH).st_mtime
            if not force and m == self.mtime:
                return
            with open(PATH) as f:
                d = json.load(f)              # NaN tokens are read as float('nan')
            ty = d.get('types', {})
            c = {k: (np.array(v, dtype=float) if ty.get(k) == 'array' else v) for k, v in d['c'].items()}
            self.out, self.mtime, self.load_error = {'c': c, 'shift_of': d.get('shift_of', {})}, m, ''
        except Exception as e:
            self.load_error = '%s: %s' % (type(e).__name__, e)

    def begin_run(self):
        self._load(force=True)

    def end_run(self):
        pass

    def begin_step(self, step):
        pass

    def end_step(self, step):
        pass

    def on_event(self, *args, **kwargs):
        t = time.monotonic()
        if t - self.t_check >= CHECK_S:
            self.t_check = t
            self._load()
        return self.out
