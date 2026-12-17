#!/usr/bin/python3
"""
clock_sync.py -- set the Mothbox's clock from the phone or laptop using the web app.

In the field there is often no internet, so no network time: after a dead coin cell the box shows
CLOCK LOST, and its schedule runs on a wrong clock. Every phone knows the time, so the web app's Clock
page offers one button, "Set the box's clock to this phone's time". It is a button, never automatic:
a phone with a wrong clock, or several phones at once, must not move the box's clock behind anyone's back.

Setting it does what the firmware already does when the time is set by hand (Scheduler.py, manualTime):
the system clock (`date`), then the RTC (`hwclock -w`, so the next boot and every wake alarm have it),
then CLOCK LOST is cleared (clock_battery.clear_clock_lost) and the e-ink is redrawn. The time is sent
as UTC milliseconds, so time zones play no part; the page only WARNS when the phone's zone differs from
the box's (the box's zone is a setting: Mothbox settings).

If the box has internet, network time (NTP) stays on and stays in charge: it is more exact than a phone.

    set_clock(epoch_ms) -> (ok, message)
"""
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import clock_battery

FLOOR_S = clock_battery.CLOCK_FLOOR.timestamp()     # before this firmware was built: the phone's clock is wrong
CEILING_S = FLOOR_S + 30 * 365 * 86400
CLOSE_S = 2                                         # within this the clocks "agree"


def format_offset(box_s, phone_s):
    """'matches this phone' or '3 h 12 min behind this phone' (box relative to the phone)."""
    d = box_s - phone_s
    if abs(d) <= CLOSE_S:
        return "matches this phone"
    a = int(abs(d))
    days, rem = divmod(a, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if days:
        text = f"{days} d {h} h"
    elif h:
        text = f"{h} h {m} min"
    elif m:
        text = f"{m} min {s} s"
    else:
        text = f"{s} s"
    return f"{text} {'behind' if d < 0 else 'ahead of'} this phone"


def _run(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return r.returncode, (r.stderr or r.stdout or "").strip()
    except Exception as e:
        return -1, str(e)


def _refresh_display():
    threading.Thread(target=clock_battery.refresh_display, daemon=True).start()


def set_clock(epoch_ms, state_dir=None, run=_run, clear_lost=None, refresh=_refresh_display, now=time.time):
    """
    Set the system clock and the RTC to epoch_ms (UTC milliseconds, from the phone). Returns (ok, message).
    """
    try:
        t = float(epoch_ms) / 1000.0
    except (TypeError, ValueError):
        return False, "No time came from the phone (is JavaScript turned off?). Nothing was changed."
    if not FLOOR_S <= t <= CEILING_S:
        return False, (f"This phone's clock says {time.strftime('%Y-%m-%d %H:%M', time.gmtime(t))} UTC, which can't be "
                       f"right. Nothing was changed.")
    before = now()
    rc, err = run(["date", "-u", "-s", f"@{t:.3f}"])
    if rc != 0:
        return False, f"The box would not take the new time ({err or 'date failed'}). Nothing was changed."
    rc_rtc, err_rtc = run([clock_battery.hwclock_cmd(), "-w"])
    state_dir = state_dir or clock_battery.DEFAULT_STATE_DIR
    try:
        cleared = (clear_lost or clock_battery.clear_clock_lost)(state_dir, t)
    except Exception:
        cleared = False
    if refresh:
        refresh()
    moved = format_offset(before, t).replace("this phone", "the phone")
    print(f"[clock_sync] clock set from a phone: was {moved}; RTC {'saved' if rc_rtc == 0 else 'NOT saved: ' + err_rtc}"
          f"{'; CLOCK LOST cleared' if cleared else ''}", flush=True)
    if rc_rtc != 0:
        # Not ok: the person has to know, the box will be wrong again after its next restart.
        return False, ("The clock is set for now, but it could not be saved to the clock chip, so it will be wrong "
                       f"again after a restart ({err_rtc or 'hwclock failed'}).")
    return True, "The box's clock is set to this phone's time" + (" and CLOCK LOST is cleared." if cleared else ".")


def zone_warning(phone_offset_min, phone_zone, box_offset_s=None):
    """
    A warning when the phone's time zone is not the box's ('' when they agree or the phone sent none).
    phone_offset_min: minutes EAST of UTC (minus JavaScript's getTimezoneOffset()).
    """
    try:
        phone = int(phone_offset_min) * 60
    except (TypeError, ValueError):
        return ""
    box = time.localtime().tm_gmtoff if box_offset_s is None else box_offset_s
    if phone == box:
        return ""
    fmt = lambda s: f"UTC{'+' if s >= 0 else '-'}{abs(s) // 3600}" + (f":{abs(s) % 3600 // 60:02d}" if s % 3600 else "")
    return (f"This phone is in {phone_zone or fmt(phone)} ({fmt(phone)}), but the box is set to {fmt(box)}. The clock is "
            f"right either way (it keeps UTC); the box shows times, and runs its schedule, in its own zone. If the box's "
            f"zone is wrong, change 'Time zone' in Mothbox settings.")
