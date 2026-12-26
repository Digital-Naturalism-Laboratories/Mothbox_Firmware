#!/usr/bin/python3
"""
The Light test switches one light at a time, only in Debug mode, never while a photo is being taken,
and everything goes off by itself after the last press. A fake board stands in for mothbox_hw.

    python3 webapp/tests/test_light_test.py
"""
import os, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # Mothbox_Unified/webapp
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(ROOT))
import light_test as lt

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1


class FakeBoard:
    def __init__(self, keys=(("A1", "Attract A1"), ("A2", "Attract A2"), ("A3", "Attract A3"),
                             ("EXT", "External attractor"), ("FLASH", "Photo flash"))):
        self.keys = list(keys); self.on = set(); self.calls = []
    def test_lights(self): return list(self.keys)
    def light_is_on(self, k): return k in self.on
    def light_set(self, k, on):
        self.calls.append((k, on)); (self.on.add if on else self.on.discard)(k)
    def all_lights_off(self):
        self.calls.append(("ALL", False)); self.on.clear()


board = FakeBoard()
busy = [False]
debug = [True]
T = lt.LightTest(hw=board, allowed=lambda: (True, "") if debug[0] else (False, "The light test only works in Debug mode."),
                 busy=lambda: busy[0], auto_off_s=0.4)
check("the board's lights, all off", T.lights(), [(k, l, False) for k, l in board.keys])
check("toggle switches one light on", (T.toggle("A2"), board.on), ((True, "Attract A2 on."), {"A2"}))
check("..and the page shows it, read back from the board", [k for k, _l, on in T.lights() if on], ["A2"])
check("..with the automatic all-off counting down", 0 < T.seconds_left() <= 1, True)
check("a second light on as well", (T.toggle("FLASH")[0], board.on), (True, {"A2", "FLASH"}))
check("toggle again switches it off", (T.toggle("A2"), board.on), ((True, "Attract A2 off."), {"FLASH"}))
check("an unknown light is refused and nothing switched", (T.toggle("A9")[0], board.on), (False, {"FLASH"}))
time.sleep(0.7)
check("no press for the auto-off time: everything is off", (board.on, board.calls[-1]), (set(), ("ALL", False)))
check("..and the countdown is gone", T.seconds_left(), None)

T.toggle("A1")
check("all off button", (T.all_off(), board.on, T.seconds_left()), ((True, "All lights off."), set(), None))
time.sleep(0.6)
check("after 'All off' the old timer does not fire again", board.calls.count(("ALL", False)), 2)

T.toggle("A3"); T.toggle("A3")
check("switching the last light off stops the countdown", T.seconds_left(), None)

busy[0] = True
n = len(board.calls)
ok, msg = T.toggle("A1")
check("refused while a photo is being taken, nothing switched", (ok, "photo is being taken" in msg, len(board.calls) == n), (False, True, True))
busy[0] = False
debug[0] = False
ok, msg = T.toggle("A1")
check("refused outside Debug mode, with the reason", (ok, msg, board.on), (False, "The light test only works in Debug mode.", set()))
debug[0] = True

diy = FakeBoard(keys=(("A", "Attract A"), ("B", "Attract B"), ("FLASH", "Photo flash")))
check("a DIY shows its own three lights", [k for k, _l, _on in lt.LightTest(hw=diy, allowed=lambda: (True, "")).lights()], ["A", "B", "FLASH"])

# --- Party Mode (the box's Party mode light show, at a chosen speed, for a while or until stopped)
class PartyBoard(FakeBoard):
    PARTY_STEP_S = 0.2
    def party(self, step_s, stop, sleep=time.sleep):
        self.steps, self.step_values = 0, []
        try:
            while not stop():
                self.steps += 1
                self.step_values.append(step_s() if callable(step_s) else step_s)
                self.on = {"FLASH"} if self.steps % 2 else {"A1"}
                time.sleep(0.01)
        finally:
            self.on.clear(); self.events.append("party over")
    def __init__(self):
        super().__init__(); self.events = []
pb = PartyBoard()
P = lt.LightTest(hw=pb, allowed=lambda: (True, ""), busy=lambda: False, party_run_s=0.3)
check("party: starts", (P.party_start()[0], P.party_running()), (True, True))
time.sleep(0.1)
check("party: the lights cycle at Party mode's speed (a step every 0.2 s at 1x)", (pb.steps > 2, pb.step_values[0]), (True, 0.2))
P.party_speed(+1); time.sleep(0.05)
check("party: faster takes effect while it runs (2x: a step every 0.1 s)", pb.step_values[-1], 0.1)
time.sleep(0.4)
check("party: stops by itself after its run time, every light off", (P.party_running(), pb.on, pb.events[-1]), (False, set(), "party over"))
P.party_forever(True)
P.party_start(); time.sleep(0.45)
check("party, run until stopped: still going after the run time", (P.party_running(), P.party_seconds_left()), (True, None))
P.party_forever(False)
check("party: turning 'until stopped' off gives it its run time again", 0 < P.party_seconds_left() <= 1, True)
check("party: stop", (P.party_stop()[0], P.party_running(), pb.on), (True, False, set()))
P.party_start(); time.sleep(0.05)
P.toggle("A2")
check("party: switching one light stops the show first", (P.party_running(), pb.on), (False, {"A2"}))
P.all_off()
P.party_start(); time.sleep(0.05)
check("party: All off stops it too", (P.all_off()[0], P.party_running(), pb.on), (True, False, set()))
for _ in range(9): P.party_speed(+1)
check("party: no faster than 4x", P.speed, 4)
for _ in range(9): P.party_speed(-1)
check("party: no slower than a quarter", P.speed, 0.25)
check("speed labels", [lt.speed_label(x) for x in lt.PARTY_SPEEDS], ["0.25x", "0.5x", "1x", "2x", "4x"])
P2 = lt.LightTest(hw=PartyBoard(), allowed=lambda: (False, "The light test only works in Debug mode."))
check("party: refused outside Debug mode", (P2.party_start()[0], P2.party_running()), (False, False))

# --- the flash on its own goes off long before it overheats
fb = FakeBoard()
F = lt.LightTest(hw=fb, allowed=lambda: (True, ""), flash_max_on_s=0.2, auto_off_s=5)
F.toggle("A1"); F.toggle("FLASH")
check("flash on: with its own, short countdown", (fb.on, 0 < F.flash_seconds_left() <= 1), ({"A1", "FLASH"}, True))
time.sleep(0.35)
check("flash: off by itself after its limit; the other lights stay on", (fb.on, F.flash_seconds_left()), ({"A1"}, None))
F.toggle("FLASH"); F.toggle("FLASH")
check("flash switched off by hand: its countdown is gone", F.flash_seconds_left(), None)
F.all_off()
check("the flash limit is well under a minute (the LEDs overheat)", lt.FLASH_MAX_ON_S <= 30, True)

if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
