#!/usr/bin/python3
"""
box_status.py -- what the Mothbox is doing, for the web app's Status page.

Shows the same facts as the e-ink screen, plus a few that the screen has no room for.
Both read the box through ../box_info.py (control files, battery, alerts, photo counts)
and format with the same helpers (display_render.format_*), so the two screens agree.

    gather(state_dir, settings_csv) -> {"alerts": [...], "sections": [{"title", "rows": [[label, value], ...]}], "updated": epoch}

Everything is best effort: a missing file or a failed sensor shows "?" and never raises.
Slow reads (counting photos, the voltage sensor) are cached for a short while, so a
phone refreshing the page does not hammer the SD card or the I2C bus.

    python3 box_status.py            # print the status of this box
"""
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))          # .../Mothbox/webapp
PARENT = os.path.dirname(HERE)                             # .../Mothbox: display_render, session, mothbox_paths ...
sys.path.insert(0, PARENT)
sys.path.insert(0, HERE)

import display_render as dr
import box_info
from box_info import read_control, read_settings, battery_percent, count_photos, read_power, _float

CACHE_PHOTOS_S = 120                    # os.walk over thousands of photos is slow on an SD card
CACHE_POWER_S = 10
UNKNOWN = "?"

_cache = {}


def cached(key, ttl_s, fn, now=None):
    """fn() at most once per ttl_s. Exceptions are not cached and not raised: None comes back."""
    now = time.monotonic() if now is None else now
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl_s:
        return hit[1]
    try:
        value = fn()
    except Exception as e:
        print(f"[box_status] {key}: {e}", flush=True)
        value = None
    _cache[key] = (now, value)
    return value


# ------------------------------------------------------------------- readers
# (read_control, read_settings, battery_percent, count_photos, read_power: box_info.py)

def usb_drives():
    """The USB drives' space (box_info.usb_drives without the slow photo count)."""
    return box_info.usb_drives(None)


def uptime_s():
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def cpu_temp_c():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return int(f.read().strip()) / 1000
    except (OSError, ValueError):
        return None


def format_duration(seconds):
    if seconds is None or seconds < 0:
        return UNKNOWN
    m = int(seconds // 60)
    if m < 1:
        return "under a minute"
    d, rem = divmod(m, 1440)
    h, mi = divmod(rem, 60)
    return " ".join(p for p in (f"{d} d" if d else "", f"{h} h" if h else "", f"{mi} min" if mi and not d else "") if p)


def format_ago(then, now):
    if then is None or then <= 0:
        return None
    return format_duration(now - then) + " ago" if now >= then else "in the future (clock changed?)"


# ------------------------------------------------------------------- gather

def alerts_for(state_dir):
    """The alert bar's messages, most important first -- exactly the e-ink screen's (box_info.alerts)."""
    return box_info.alerts(state_dir)


def network_rows():
    try:
        import net_info
        links = net_info.get_links()
    except Exception:
        links = []
    rows = []
    for l in links:
        what = "hotspot" if l.get("kind") == "hotspot" else l.get("kind", "")
        rows.append([f"{l.get('iface', '')} ({what})".strip(), f"{l.get('name') or ''} {l.get('ip', '')}".strip()])
    return rows or [["Network", "not connected"]]


READ = object()                         # 'read it for real' (None means 'not known')


def gather(state_dir, settings_csv, now=None, power=READ, photos=READ, drives=READ):
    """
    The whole status. `power`, `photos` and `drives` can be passed in (tests); otherwise they are read,
    cached. `now` is epoch seconds.
    """
    now = time.time() if now is None else now
    ctl = lambda name, key, default="": read_control(state_dir, name, key, default)
    settings = read_settings(settings_csv)

    name = ctl("name.txt", "name", UNKNOWN)
    mode = ctl("mode.txt", "mode", UNKNOWN)
    version = ctl("softwareversion.txt", "softwareversion", UNKNOWN)

    # --- power
    if power is READ:
        power = cached("power", CACHE_POWER_S, read_power) or dict(voltage=-1, current=None, sensor=None, hw=None)
    volts = power.get("voltage", -1)
    pct = battery_percent(volts, *box_info.battery_range(settings))
    has_battery = box_info.shows_battery(settings_csv)
    power_rows = []
    if volts is not None and volts >= 0:
        power_rows.append(["Input voltage", f"{volts:.2f} V"])
        if power.get("current") is not None:
            power_rows.append(["Current", f"{power['current']:.2f} A"])
        if has_battery and pct is not None:
            power_rows.append(["Battery", f"{pct:.0f} %"])
    else:
        power_rows.append(["Input voltage", "no reading"])

    # --- schedule (the e-ink 'when' box, then the schedule itself)
    info = dict(phase=ctl("session.txt", "phase"), session_end=ctl("session.txt", "session_end", "0"),
                next_start=ctl("session.txt", "next_start", "0"), next_wake=ctl("nextwake.txt", "nextwake", "-1"))
    when_label, when_value = dr.when_field(info)
    hours, mins = ctl("hours.txt", "hours", ""), ctl("minutes.txt", "minutes", "0")
    schedule_rows = [
        [when_label.capitalize(), when_value],
        ["Days", dr.format_days(ctl("weekdays.txt", "weekdays", ""))],
        ["Hours", dr.format_hours(hours, mins) if hours else UNKNOWN],
        ["Session length", dr._minutes(ctl("runtime.txt", "runtime", ""))],
        ["Photo every", dr._minutes(ctl("photo_interval.txt", "photo_interval", ""))],
    ]

    # --- camera
    last = _float(_bare_number(state_dir, "last_photo_time.txt"))
    camera_rows = [["Camera", "DISCONNECTED" if ctl("camera.txt", "camera", "ok").lower() == "missing" else "ok"]]
    if last:
        camera_rows.append(["Last photo", f"{dr.format_when(last) or UNKNOWN} ({format_ago(last, now)})"])
    else:
        camera_rows.append(["Last photo", "none yet this session"])

    # --- storage
    total, used, free = shutil.disk_usage("/")
    if photos is READ:
        photos = cached("photos", CACHE_PHOTOS_S, count_photos)
    if drives is READ:
        drives = cached("usb", CACHE_PHOTOS_S, usb_drives) or []
    storage_rows = [["Free on SD card", f"{dr.format_gb(free / 2**30)} GB of {dr.format_gb(total / 2**30)} GB"],
                    ["Photos on the box", dr.format_count(photos) if photos is not None else UNKNOWN]]
    for i, d in enumerate(drives, 1):
        storage_rows.append([f"USB drive {i}" if len(drives) > 1 else "USB drive",
                             f"{dr.format_gb(d['free_gb'])} GB free of {dr.format_gb(d['total_gb'])} GB"])

    # --- the box itself
    lat, lon = ctl("lat.txt", "lat"), ctl("lon.txt", "lon")
    temp = cpu_temp_c()
    box_rows = [["Mode", dr.MODE_NAMES.get(mode, mode)],
                ["Hardware", (power.get("hw") or UNKNOWN).upper()],
                ["Firmware", version],
                ["Time", time.strftime("%d %b %Y %H:%M:%S", time.localtime(now)) + f" (UTC{ctl('utc.txt', 'utc', '?')})"],
                ["Running for", format_duration(uptime_s())]]
    if temp is not None:
        box_rows.append(["CPU temperature", f"{temp:.0f} °C"])
    box_rows.append(["Location", dr.format_gps(lat, lon) or "not set"])

    return dict(
        name=name, updated=now, alerts=alerts_for(state_dir),
        sections=[dict(title="Box", rows=box_rows),
                  dict(title="Schedule", rows=schedule_rows),
                  dict(title="Power", rows=power_rows),
                  dict(title="Camera", rows=camera_rows),
                  dict(title="Storage", rows=storage_rows),
                  dict(title="Network", rows=network_rows())])


def _bare_number(state_dir, name):
    """last_photo_time.txt holds just the number (TakePhoto.record_photo_taken), no key="""
    for p in (os.path.join(state_dir, name),):
        try:
            with open(p) as f:
                return f.read().strip()
        except OSError:
            pass
    try:
        import mothbox_paths
        with open(str(mothbox_paths.resolve_read(os.path.join(state_dir, name)))) as f:
            return f.read().strip()
    except Exception:
        return ""


if __name__ == "__main__":
    try:
        import mothbox_paths
        sd, sc = str(mothbox_paths.STATE_ROOT), str(mothbox_paths.SETTINGS_CSV)
    except Exception:
        sd, sc = "/tmp/mothbox_state", os.path.join(PARENT, "..", "mothbox_custom_Unified", "mothbox_settings.csv")
    print(json.dumps(gather(sd, sc), indent=2))
