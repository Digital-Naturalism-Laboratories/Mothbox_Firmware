#!/usr/bin/python3
"""
light_test.py -- the web app's "Light test": switch each light on and off by itself, Debug mode only.

Pro: Attract A1, A2, A3, External attractor, Photo flash. DIY: Attract A, Attract B, Photo flash.
(The list and the pins are mothbox_hw.test_lights() / light_set(), so the board decides.)

Safety:
  * Debug mode only (as the Test photo): cron is off, so nothing else is switching the lights.
  * Refused while a photo is being taken (TakePhoto.py running, or the web app's Test photo).
  * Everything goes off by itself AUTO_OFF_S after the last press: a phone that wandered off,
    or a page left open, never leaves the UV burning.
  * The state shown is read back from the pins (pinctrl), not remembered, so the page is right
    even if something else switched a light.

    LightTest().lights()   -> [(key, label, on?)]
    LightTest().toggle(k)  -> (ok, message)
    LightTest().all_off()
"""
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

AUTO_OFF_S = 120


def _default_hw():
    import mothbox_hw
    return mothbox_hw


def _default_allowed():
    """Debug mode (and finished starting up): the Test photo's rule, without its photo_interval wait."""
    import take_test_photo
    ok, msg = take_test_photo._default_allowed()
    return (True, "") if ok else (False, msg.replace("Test photos only work", "The light test only works")
                                              .replace("to take a test photo", "to test the lights"))


class LightTest:
    __test__ = False

    def __init__(self, hw=None, allowed=None, busy=None, auto_off_s=AUTO_OFF_S, clock=time.monotonic):
        self._hw = hw
        self.allowed = allowed or _default_allowed
        self.busy = busy or (lambda: False)          # web_config passes "is a photo being taken?"
        self.auto_off_s = auto_off_s
        self.clock = clock
        self._lock = threading.Lock()
        self._timer = None
        self.off_at = None                           # clock() time of the automatic all-off, while lights are on

    @property
    def hw(self):
        if self._hw is None:
            self._hw = _default_hw()
        return self._hw

    def availability(self):
        ok, msg = self.allowed()
        if not ok:
            return False, msg or "Not available right now."
        if self.busy():
            return False, "A photo is being taken right now. Try again when it is done."
        return True, ""

    def lights(self):
        """[(key, label, on?)] for this board, read from the pins."""
        out = []
        for key, label in self.hw.test_lights():
            try:
                on = bool(self.hw.light_is_on(key))
            except Exception:
                on = False
            out.append((key, label, on))
        return out

    def toggle(self, key):
        """Switch one light the other way. (ok, message)."""
        ok, msg = self.availability()
        if not ok:
            return False, msg
        keys = {k: label for k, label in self.hw.test_lights()}
        if key not in keys:
            return False, "There is no such light on this Mothbox."
        with self._lock:
            on = not self.hw.light_is_on(key)
            self.hw.light_set(key, on)
            self._arm_auto_off()
        return True, f"{keys[key]} {'on' if on else 'off'}."

    def all_off(self):
        with self._lock:
            self._cancel()
            self.hw.all_lights_off()
        return True, "All lights off."

    def seconds_left(self):
        """Seconds until everything goes off by itself, or None when no timer is running."""
        if self.off_at is None:
            return None
        return max(0, int(self.off_at - self.clock() + 0.999))

    # ---- the automatic all-off
    def _arm_auto_off(self):
        self._cancel()
        if not any(on for _k, _l, on in self.lights()):
            return                                   # everything is already off
        self.off_at = self.clock() + self.auto_off_s
        self._timer = threading.Timer(self.auto_off_s, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def _cancel(self):
        if self._timer is not None:
            self._timer.cancel()
        self._timer, self.off_at = None, None

    def _expire(self):
        with self._lock:
            self._timer, self.off_at = None, None
            try:
                self.hw.all_lights_off()
                print(f"[light_test] no press for {self.auto_off_s} s: all lights switched off", flush=True)
            except Exception as e:
                print(f"[light_test] automatic all-off FAILED: {e}", flush=True)
