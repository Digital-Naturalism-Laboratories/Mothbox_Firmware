#!/usr/bin/python3
"""
light_test.py -- the web app's "Light test": switch each light on and off by itself, or run the
Party mode light show, Debug mode only.

Pro: Attract A1, A2, A3, External attractor, Photo flash. DIY: Attract A, Attract B, Photo flash.
(The list and the pins are mothbox_hw.test_lights() / light_set(), so the board decides.)

Party Mode is the same light show the box runs in Party mode (mothbox_hw.party): flash, off, Mothbeams, everything, off, over and
over. Switching every light and the 12 V rail that often is also a stress test of the lights and the power
supply. It runs PARTY_RUN_S by default, or until stopped ("run until stopped"), at a speed from a quarter
to four times Party mode's (PARTY_SPEEDS).

Safety:
  * Debug mode only (as the Test photo): cron is off, so nothing else is switching the lights.
  * Refused while a photo is being taken (TakePhoto.py running, or the web app's Test photo).
  * Everything goes off by itself AUTO_OFF_S after the last press: a phone that wandered off,
    or a page left open, never leaves the UV burning (Party Mode has its own run time).
  * The flash on its own goes off after FLASH_MAX_ON_S: its LEDs overheat if left on for about a
    minute (TakePhoto.py arms a 45 s flash watchdog for the same reason). In Party Mode it is
    only ever on for one step at a time.
  * The state shown is read back from the pins (pinctrl), not remembered, so the page is right
    even if something else switched a light.

    LightTest().lights()   -> [(key, label, on?)]
    LightTest().toggle(k)  -> (ok, message)
    LightTest().all_off()
    LightTest().party_start() / party_stop() / party_speed(+1 | -1) / party_forever(True | False)
"""
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

AUTO_OFF_S = 120
FLASH_MAX_ON_S = 30
FLASH_KEY = "FLASH"
PARTY_SPEEDS = (0.25, 0.5, 1, 2, 4)        # x Party mode's speed (a step every 0.2 s at 1x)
PARTY_DEFAULT_SPEED = 1
PARTY_RUN_S = 60


def _default_hw():
    import mothbox_hw
    return mothbox_hw


def _default_allowed():
    """Debug mode (and finished starting up): the Test photo's rule, without its photo_interval wait."""
    import take_test_photo
    ok, msg = take_test_photo._default_allowed()
    return (True, "") if ok else (False, msg.replace("Test photos only work", "The light test only works")
                                              .replace("to take a test photo", "to test the lights"))


def speed_label(speed):
    """'1x', '0.25x', '4x'."""
    return f"{speed:g}x"


class LightTest:
    __test__ = False

    def __init__(self, hw=None, allowed=None, busy=None, auto_off_s=AUTO_OFF_S, flash_max_on_s=FLASH_MAX_ON_S,
                 party_run_s=PARTY_RUN_S, clock=time.monotonic):
        self._hw = hw
        self.allowed = allowed or _default_allowed
        self.busy = busy or (lambda: False)          # web_config passes "is a photo being taken?"
        self.auto_off_s, self.flash_max_on_s, self.party_run_s = auto_off_s, flash_max_on_s, party_run_s
        self.clock = clock
        self._lock = threading.RLock()
        self._timer = None
        self.off_at = None                           # clock() time of the automatic all-off, while lights are on
        self._flash_timer = None
        self.flash_off_at = None                     # clock() time the flash goes off by itself
        self._party = None                           # the show's thread
        self._party_stop = threading.Event()
        self.party_until = None                      # clock() time the show stops by itself (None: until stopped)
        self.speed = PARTY_DEFAULT_SPEED
        self.forever = False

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

    # ---- one light at a time
    def toggle(self, key):
        """Switch one light the other way (stopping Party Mode first). (ok, message)."""
        ok, msg = self.availability()
        if not ok:
            return False, msg
        keys = {k: label for k, label in self.hw.test_lights()}
        if key not in keys:
            return False, "There is no such light on this Mothbox."
        with self._lock:
            self._stop_party()
            on = not self.hw.light_is_on(key)
            self.hw.light_set(key, on)
            if key == FLASH_KEY:
                self._arm_flash_limit() if on else self._cancel_flash_limit()
            self._arm_auto_off()
        return True, f"{keys[key]} {'on' if on else 'off'}."

    def all_off(self):
        with self._lock:
            self._stop_party()
            self._cancel()
            self._cancel_flash_limit()
            self.hw.all_lights_off()
        return True, "All lights off."

    def seconds_left(self):
        """Seconds until everything goes off by itself, or None when no timer is running."""
        return None if self.off_at is None else max(0, int(self.off_at - self.clock() + 0.999))

    def flash_seconds_left(self):
        return None if self.flash_off_at is None else max(0, int(self.flash_off_at - self.clock() + 0.999))

    # ---- Party Mode
    def party_running(self):
        return self._party is not None and self._party.is_alive()

    def party_start(self):
        ok, msg = self.availability()
        if not ok:
            return False, msg
        with self._lock:
            self._stop_party()
            self._cancel()
            self._cancel_flash_limit()
            self._party_stop = threading.Event()
            self.party_until = None if self.forever else self.clock() + self.party_run_s
            self._party = threading.Thread(target=self._run_party, args=(self._party_stop,), daemon=True)
            self._party.start()
        return True, f"Party Mode on at {speed_label(self.speed)}."

    def party_stop(self):
        with self._lock:
            was = self.party_running()
            self._stop_party()
        return True, "Party Mode stopped." if was else "Party Mode was not running."

    def party_speed(self, direction):
        """One step faster (+1) or slower (-1). Takes effect at once, also while the show runs."""
        i = PARTY_SPEEDS.index(self.speed) if self.speed in PARTY_SPEEDS else PARTY_SPEEDS.index(PARTY_DEFAULT_SPEED)
        self.speed = PARTY_SPEEDS[max(0, min(len(PARTY_SPEEDS) - 1, i + (1 if direction > 0 else -1)))]
        return True, f"Speed {speed_label(self.speed)}."

    def party_forever(self, on):
        """Run until stopped (True), or stop by itself PARTY_RUN_S from now (False)."""
        self.forever = bool(on)
        if self.party_running():
            self.party_until = None if self.forever else self.clock() + self.party_run_s
        return True, "Runs until you stop it." if self.forever else f"Stops by itself after {self.party_run_s} s."

    def party_seconds_left(self):
        if not self.party_running() or self.party_until is None:
            return None
        return max(0, int(self.party_until - self.clock() + 0.999))

    def step_s(self):
        base = getattr(self.hw, "PARTY_STEP_S", 0.2)
        return base / self.speed

    def _run_party(self, stop_ev):
        def should_stop():
            if stop_ev.is_set():
                return True
            until = self.party_until
            return until is not None and self.clock() >= until
        try:
            self.hw.party(step_s=self.step_s, stop=should_stop)
        except Exception as e:
            print(f"[light_test] Party Mode stopped by an error: {e}", flush=True)
            try:
                self.hw.all_lights_off()
            except Exception:
                pass

    def _stop_party(self):
        t = self._party
        if t is not None and t.is_alive():
            self._party_stop.set()
            t.join(timeout=10)                       # party() leaves every light off when it returns
        self._party, self.party_until = None, None

    # ---- the automatic all-off, and the flash's own limit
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
            self._cancel_flash_limit()
            try:
                self.hw.all_lights_off()
                print(f"[light_test] no press for {self.auto_off_s} s: all lights switched off", flush=True)
            except Exception as e:
                print(f"[light_test] automatic all-off FAILED: {e}", flush=True)

    def _arm_flash_limit(self):
        self._cancel_flash_limit()
        self.flash_off_at = self.clock() + self.flash_max_on_s
        self._flash_timer = threading.Timer(self.flash_max_on_s, self._flash_expire)
        self._flash_timer.daemon = True
        self._flash_timer.start()

    def _cancel_flash_limit(self):
        if self._flash_timer is not None:
            self._flash_timer.cancel()
        self._flash_timer, self.flash_off_at = None, None

    def _flash_expire(self):
        with self._lock:
            self._flash_timer, self.flash_off_at = None, None
            try:
                self.hw.light_set(FLASH_KEY, False)
                print(f"[light_test] the flash was on {self.flash_max_on_s} s: switched off (its LEDs overheat)", flush=True)
            except Exception as e:
                print(f"[light_test] flash off FAILED: {e}", flush=True)
