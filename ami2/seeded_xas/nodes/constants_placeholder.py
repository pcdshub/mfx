# AMI-II 'constants' node: PLACEHOLDER. Replace this whole text with the latest
# results/shift_<shift_id>/ami/ami_constants_<shift_id>.py (between runs, never during a scan), then Apply.
# Until then every item shows "constant missing" (03 Q21) and A2 says "constants missing".
import numpy as np


class EventProcessor():

    def __init__(self):
        self.out = {'c': {}, 'shift_of': {}}

    def begin_run(self):
        pass

    def end_run(self):
        pass

    def begin_step(self, step):
        pass

    def end_step(self, step):
        pass

    def on_event(self, *args, **kwargs):
        return self.out
