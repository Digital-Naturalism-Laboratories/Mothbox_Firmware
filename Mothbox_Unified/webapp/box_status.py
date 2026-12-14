#!/usr/bin/python3
"""
box_status.py -- what the Mothbox is doing, for the web app's Status page.

Shows the same facts as the e-ink screen (UpdateDisplay.py), plus a few that the
screen has no room for. UpdateDisplay.py runs its code on import, so it cannot be
imported; this module reads the same files and formats them with the same helpers
(display_render.format_*), so the two screens agree.

    gather(state_dir, settings_csv) -> {"alerts": [...], "sections": [{"title", "rows": [[label, value], ...]}], "updated": epoch}

Everything is best effort: a missing file or a failed sensor shows "?" and never raises.
Slow reads (counting photos, the voltage sensor) are cached for a short while, so a
phone refreshing the page does not hammer the SD card or the I2C bus.

    python3 box_status.py            # print the status of this box
"""
import csv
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

PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".heic"}
PHOTO_DIRS = ("/home/pi/Desktop/Mothbox/photos", "/home/pi/Desktop/Mothbox/photos_backedup")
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

def read_control(state_dir, name, key, default=""):
    """key=value control file; the ext4 copy first, the legacy boot copy second (as UpdateDisplay does)."""
    paths = [os.path.join(state_dir, name)]
    try:
        import mothbox_paths
        paths.append(str(mothbox_paths.resolve_read(os.path.join(state_dir, name))))
    except Exception:
        pass
    for p in paths:
        try:
            with open(p) as f:
                for line in f:
                    if "=" in line:
                        k, v = line.strip().split("=", 1)
                        if k.strip() == key:
                            return v.strip()
            return default
        except OSError:
            continue
    return default


def read_settings(settings_csv):
    out = {}
    try:
        with open(settings_csv, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                if row.get("SETTING"):
                    out[row["SETTING"].strip()] = (row.get("VALUE") or "").strip()
    except OSError:
        pass
    return out


def _float(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def battery_percent(voltage, v20, v80):
    """v20 -> 20 %, v80 -> 80 %, linear, clamped 0-100 (same formula as UpdateDisplay.py). None if unknown."""
    if voltage is None or voltage < 0 or v20 is None or v80 is None or v20 == v80:
        return None
    return max(0.0, min(100.0, 20 + (voltage - v20) * 60 / (v80 - v20)))


def count_photos(folders=PHOTO_DIRS):
    n = 0
    for folder in folders:
        for _root, _dirs, files in os.walk(folder):
            n += sum(1 for f in files if os.path.splitext(f)[1].lower() in PHOTO_EXTENSIONS)
    return n


def read_power():
    import mothbox_hw
    p = mothbox_hw.read_power()
    return dict(voltage=_float(p.get("voltage_v"), -1), current=_float(p.get("current_a")), sensor=p.get("sensor"),
                hw=mothbox_hw.get_hardware())


def usb_drives():
    import psutil
    out = []
    for part in psutil.disk_partitions():
        if (part.mountpoint.startswith("/media") or part.mountpoint.startswith("/mnt")) and "mmcblk" not in part.device:
            try:
                u = shutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            if u.total // 2**30:
                out.append(dict(free_gb=u.free / 2**30, total_gb=u.total / 2**30))
    return out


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
    """The alert bar's messages, most important first -- the same sources as UpdateDisplay.py."""
    alerts = []
    if read_control(state_dir, "camera.txt", "camera", "ok").lower() == "missing":
        alerts.append("CAMERA DISCONNECTED")
    try:
        import session
        health = session.read_health()
        if health:
            alerts.append(health)
    except Exception:
        pass
    try:
        import clock_battery
        alerts.extend(clock_battery.display_alerts(state_dir))
    except Exception:
        pass
    errs = read_control(state_dir, "schedule_errors.txt", "errors", "")
    if errs:
        alerts.append("SCHEDULE ERROR: " + errs.replace(",", ", "))
    return alerts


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
    pct = battery_percent(volts, _float(settings.get("bat_20perVolts"), 11.0), _float(settings.get("bat_80perVolts"), 12.0))
    try:
        import mothbox_exif
        has_battery = dr.shows_battery(mothbox_exif.load_device_from_settings(settings_csv))
    except Exception:
        has_battery = True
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
