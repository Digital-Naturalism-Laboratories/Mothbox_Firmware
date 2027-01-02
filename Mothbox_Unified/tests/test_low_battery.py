#!/usr/bin/python3
"""
The optional low battery shutoff: settings, the two voltages, the state that survives a power-off,
and never acting on a reading that can't be a battery. (The real Scheduler.py runs it in
test_scheduler_dry_run.py, scenarios bat_*.)

    python3 tests/test_low_battery.py
"""
import os, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import box_info
import low_battery as lb

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

QUIET = lambda *a: None
cfg = lambda **kw: lb.config({k: v for k, v in kw.items()})
on = lambda **kw: cfg(bat_shutoff="True", **kw)

# --- settings
check("no rows (an older settings file): off, 9.0 / 10.5", cfg()[:3], (False, 9.0, 10.5))
shipped = lb.config(box_info.read_settings(os.path.join(os.path.dirname(ROOT), "mothbox_custom_Unified", "mothbox_settings.csv")))
check("the shipped settings file: off, 9.0 / 10.5, nothing to complain about", tuple(shipped), (False, 9.0, 10.5, []))
check("Scheduler's defaults (False, None, None) work too", lb.config(dict(bat_shutoff=False, bat_shutoffVolts=None, bat_restartVolts=None))[:4], (False, 9.0, 10.5, []))
check("car battery", on(bat_shutoffVolts="11.8", bat_restartVolts="12.4")[:3], (True, 11.8, 12.4))
check("restart left at 10.5 under a higher shutoff: 0.5 V above it, and said", (on(bat_shutoffVolts="11.8", bat_restartVolts="10.5")[1:3], len(on(bat_shutoffVolts="11.8", bat_restartVolts="10.5").notes)), ((11.8, 12.3), 1))
check("junk, 0, nan and a comma fall back to the default", [on(bat_shutoffVolts=v).off_v for v in ("x", "", "0", "nan", "9,5", "900")], [9.0] * 6)

# --- what a reading means
c = on()
check("limits", [lb.judge(v, c, False) for v in (8.99, 9.0, 12.0)], ["low", "ok", "ok"])
check("after a shutoff the restart voltage counts", [lb.judge(v, c, True) for v in (9.5, 10.49, 10.5)], ["low", "low", "ok"])
check("no sensor, no reading, USB-C power", [lb.judge(v, c, True) for v in (None, -1.0, 0.0, 4.6)], ["no_reading"] * 2 + ["not_battery"] * 2)
def readings(*vs):
    it = iter(vs)
    def read():
        v = next(it)
        if isinstance(v, Exception): raise v
        return {"voltage_v": v}
    return read
check("the middle of three readings", lb.read_volts(read_power=readings(12.1, 3.0, 12.0), sleep=QUIET), 12.0)
check("failed readings are left out", lb.read_volts(read_power=readings(-1, OSError("i2c"), 12.0), sleep=QUIET), 12.0)
check("none at all", lb.read_volts(read_power=readings(-1, -1, -1), sleep=QUIET), None)

# --- across boots
with tempfile.TemporaryDirectory() as d:
    boot = lambda v, c=c, **kw: lb.boot_check(d, c, read=lambda: v, log=QUIET, **kw)
    check("fine, low (off), recovering (off), back (on), 9.5 again (on: not latched any more)",
          [boot(v) for v in (12.0, 8.9, 9.8, 10.6, 9.5)], [False, True, True, False, False])
    boot(8.9)
    check("alert", lb.display_alerts(d), ["LOW BATTERY: OFF UNTIL 10.5V"])
    check("..and it is the first one on the display", box_info.alerts(d)[0], "LOW BATTERY: OFF UNTIL 10.5V")
    check("Debug: stays on, still remembered", (boot(9.8, may_shut_off=False), lb.is_latched(d)), (False, True))
    check("USB-C power: runs, still remembered", (boot(0.5), lb.is_latched(d)), (False, True))
    check("sensor gone: runs, forgotten, and the display says so", (boot(None), lb.is_latched(d), lb.display_alerts(d)), (False, False, ["NO VOLTAGE SENSOR"]))
    boot(8.9)
    check("setting switched off: runs and forgets", (boot(8.0, c=cfg()), os.listdir(d)), (False, []))

# --- in a session
with tempfile.TemporaryDirectory() as d:
    t, reads, busy = [0.0], [], [False]
    def read():
        reads.append(t[0]); return volts[0]
    volts = [8.5]
    w = lb.Watch(d, c, read=read, photo_running=lambda: busy[0], now=lambda: t[0], log=QUIET)
    def go(minutes):
        out = False
        for _ in range(int(minutes * 2)):
            t[0] += 30; out = w()
            if out: break
        return out
    check("two low readings are not enough, the third is", (go(2), go(1), len(reads)), (False, True, 3))
    check("remembered for the next boot", lb.is_latched(d), True)
    w.low = 0; go(2); volts[0] = 12.0; go(1); volts[0] = 8.5
    check("a good reading in between starts the count again", (go(2), go(1)), (False, True))
    w.low = 0; reads.clear(); busy[0] = True
    check("no reading while a photo is being taken", (go(3), reads), (False, []))
    check("..but not postponed for ever", go(30), True)
    volts[0] = None; w.low = 0; busy[0] = False
    check("a sensor that stops answering never ends a session", go(30), False)
    volts[0] = 8.5; go(1); t[0] -= 7200
    check("a clock set back two hours doesn't stop the checks", go(4), True)

if failures:
    print(f"\n{failures} check(s) FAILED"); sys.exit(1)
print("\nALL CHECKS PASSED")
