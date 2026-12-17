#!/usr/bin/python3
"""
Setting the box's clock from a phone: only a sane time is taken, it goes to the system clock AND the RTC
(the next boot and the wake alarms need it), CLOCK LOST is cleared, and a phone in another time zone is
warned about, never silently "corrected".

    python3 webapp/tests/test_clock_sync.py
"""
import os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(ROOT))
import clock_sync as cs

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

T = 1_800_000_000                               # Jan 2027, after the firmware's floor
calls, cleared, refreshed = [], [], []
def run_ok(cmd): calls.append(cmd); return 0, ""
def clear(state, t): cleared.append((state, t)); return True
ok, msg = cs.set_clock(str(T * 1000 + 250), state_dir="/st", run=run_ok, clear_lost=clear,
                       refresh=lambda: refreshed.append(1), now=lambda: T - 3600)
check("a good time is set", ok, True)
check("system clock first, as UTC epoch, then the RTC", (calls[0], calls[1][1:]), (["date", "-u", "-s", f"@{T}.250"], ["-w"]))
check("hwclock is called by its full path (cron's PATH has no /usr/sbin)", (os.path.isabs(calls[1][0]), calls[1][0].endswith("hwclock")), (True, True))
check("CLOCK LOST cleared and the display redrawn", (cleared, refreshed), ([("/st", T + 0.25)], [1]))
check("the message says so", "CLOCK LOST is cleared" in msg, True)

for label, value in (("nothing sent (no JavaScript)", None), ("junk", "abc"),
                     ("a phone clock before this firmware existed", "1000"), ("far future", str((T + 40 * 365 * 86400) * 1000))):
    calls.clear()
    ok, msg = cs.set_clock(value, run=run_ok, clear_lost=clear, refresh=None)
    check(f"{label}: refused, nothing run", (ok, calls, "Nothing was changed" in msg), (False, [], True))

calls.clear()
ok, msg = cs.set_clock(str(T * 1000), run=lambda c: (calls.append(c) or (1, "Operation not permitted")), clear_lost=clear, refresh=None)
check("date refused: not ok, the RTC is not touched", (ok, len(calls), "Operation not permitted" in msg), (False, 1, True))
def rtc_fails(cmd): return (0, "") if cmd[0] == "date" else (1, "no rtc")
ok, msg = cs.set_clock(str(T * 1000), run=rtc_fails, clear_lost=clear, refresh=None)
check("RTC not saved: reported as a problem (red), saying it won't survive a restart", (ok, "after a restart" in msg), (False, True))
import clock_battery
old_path = os.environ.get("PATH", "")
os.environ["PATH"] = "/nonexistent"
try:
    check("hwclock is found even with cron's bare PATH", clock_battery.hwclock_cmd().endswith("hwclock"), True)
finally:
    os.environ["PATH"] = old_path

check("offset: same", cs.format_offset(T, T + 1), "matches this phone")
check("offset: behind", cs.format_offset(T - 3 * 3600 - 12 * 60, T), "3 h 12 min behind this phone")
check("offset: ahead", cs.format_offset(T + 90, T), "1 min 30 s ahead of this phone")
check("offset: days", cs.format_offset(T - 400 * 86400, T), "400 d 0 h behind this phone")

check("same zone: no warning", cs.zone_warning("-300", "America/Panama", box_offset_s=-18000), "")
w = cs.zone_warning("-300", "America/Panama", box_offset_s=0)
check("other zone: a warning naming both, pointing at the setting", ("America/Panama" in w, "UTC-5" in w, "UTC+0" in w, "Mothbox settings" in w), (True, True, True, True))
check("half-hour zones are written out", "UTC+5:30" in cs.zone_warning("330", "Asia/Kolkata", box_offset_s=0), True)
check("no zone from the phone: no warning", cs.zone_warning(None, "", box_offset_s=0), "")

if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
