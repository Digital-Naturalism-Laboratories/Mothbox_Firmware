#!/usr/bin/python3
"""
The web app's Restart and Shut down: refused while the disk is still unpacking or a photo is being taken,
a staged bootloader update turns a shut down into a restart, and otherwise: session state, lights off,
the e-ink notice, sync, then the real command -- in that order.

    python3 webapp/tests/test_power.py
"""
import os, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(ROOT))
import power as pm

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1


class R:
    def __init__(self, rc=0): self.returncode, self.stderr = rc, b""


def make(**over):
    calls = []
    kw = dict(busy=lambda: "", expanding=lambda: False, eeprom_pending=lambda: False,
              lights_off=lambda: calls.append("lights off"), set_state=lambda: calls.append("state"),
              display=lambda t, l: calls.append(("display", t, tuple(l))), run=lambda cmd: (calls.append(cmd), R())[1],
              sleep=lambda s: None, wake=lambda: None)
    kw.update(over)
    return pm.Power(**kw), calls


def wait(p):
    end = time.time() + 3
    while time.time() < end and not any(isinstance(c, list) and c[0].endswith("shutdown") for c in p._calls):
        time.sleep(0.01)


def run_action(action, **over):
    p, calls = make(**over)
    p._calls = calls
    ok, msg = p.start(action)
    if ok:
        wait(p)
    return p, calls, ok, msg


p, calls, ok, msg = run_action("shutdown")
check("shut down: started", (ok, msg), (True, "Shutting down."))
check("in order: session state, lights off, the notice, sync, shutdown -h",
      (calls[:2], calls[2][:2], calls[3], calls[4][1:]), (["state", "lights off"], ("display", "SHUT DOWN"), ["sync"], ["-h", "now"]))
check("with no wake alarm the notice says how to start it again", "Switch the power off and on" in calls[2][2], True)
check("shutdown is called by its full path (cron's PATH has no /usr/sbin)", os.path.isabs(calls[4][0]), True)

T = 1_900_000_000
p, calls, ok, msg = run_action("shutdown", wake=lambda: T)
check("with a wake alarm the notice says when it wakes", any("Wakes up by itself" in l for l in calls[2][2]), True)

p, calls, ok, msg = run_action("restart")
check("restart: RESTARTING, then shutdown -r", (calls[2][:2], calls[-1][1:]), (("display", "RESTARTING"), ["-r", "now"]))

p, calls, ok, msg = run_action("shutdown", eeprom_pending=lambda: True)
check("a staged bootloader update: restarts instead, and says why", (ok, "bootloader update" in msg, calls[-1][1:]), (True, True, ["-r", "now"]))

p, calls, ok, msg = run_action("shutdown", expanding=lambda: True)
check("still unpacking the disk: refused, nothing done", (ok, "unpacking its disk" in msg, calls), (False, True, []))
p, calls, ok, msg = run_action("restart", busy=lambda: "A photo is being taken right now.")
check("a photo being taken: refused with the reason", (ok, msg, calls), (False, "A photo is being taken right now.", []))
p, calls, ok, msg = run_action("explode")
check("an unknown action is refused", (ok, calls), (False, []))

p, calls = make()
p._calls = calls
p.start("restart"); wait(p)
check("a second press while it is going down is refused", p.start("shutdown")[0], False)

p, calls = make(run=lambda cmd: (calls.append(cmd), R(1 if cmd[0].endswith("shutdown") else 0))[1])
p._calls = calls
p.start("shutdown"); wait(p); time.sleep(0.05)
check("the command failed: it can be tried again", (p.started, p.plan("shutdown")["ok"]), (None, True))

def boom(): raise RuntimeError("no gpio")
p, calls, ok, msg = run_action("shutdown", lights_off=boom)
check("a step that fails does not stop the shutdown", calls[-1][1:], ["-h", "now"])

plan = make(wake=lambda: T)[0].plan("shutdown")
check("the confirm page gets the wake-up time", (plan["ok"], plan["wake"], plan["eeprom"]), (True, T, False))

d = tempfile.mkdtemp(); f = os.path.join(d, "wakealarm")
check("no alarm file: no wake-up", pm.wake_alarm(f), None)
open(f, "w").write("")
check("an empty alarm: no wake-up", pm.wake_alarm(f), None)
open(f, "w").write(str(T))
check("an alarm ahead", pm.wake_alarm(f, now=T - 60), T)
check("an alarm already past: no wake-up", pm.wake_alarm(f, now=T + 60), None)

if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
