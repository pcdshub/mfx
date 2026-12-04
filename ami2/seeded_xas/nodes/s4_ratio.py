# seeded_xas AMI node `s4_ratio` (graph `cal`, step S4; worker): XRT line integral / HxxDg1BmMon per shot,
# with the DCCM-setpoint bin key passed through (both come from the same event).
import math

PARAMS = {}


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

    def on_event(self, tot, hxx, key, *args, **kwargs):
        try:
            tot, hxx, key = float(tot), float(hxx), float(key)
        except (TypeError, ValueError):
            return None, None
        if not (math.isfinite(tot) and math.isfinite(hxx) and hxx > 0 and math.isfinite(key)):
            return None, None
        return key, tot / hxx
