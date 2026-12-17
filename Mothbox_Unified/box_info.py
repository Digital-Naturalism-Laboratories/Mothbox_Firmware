#!/usr/bin/python3
"""
box_info.py -- what the Mothbox is doing, read in ONE place for every screen that shows it.

    UpdateDisplay.py       the e-ink screen      display_info()
    webapp/box_status.py   the web Status page   the readers below, plus a few extra facts

Both used to read the control files, the battery settings and the alerts each in their own
way, so the phone and the e-ink could disagree. Everything here is best effort: a missing or
junk file gives the default, a missing sensor gives None, nothing raises.

    python3 box_info.py      # print what the e-ink screen would show
"""
import csv
import os
import shutil
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_CSV = "/boot/firmware/mothbox_custom/mothbox_settings.csv"
PHOTO_DIRS = ("/home/pi/Desktop/Mothbox/photos", "/home/pi/Desktop/Mothbox/photos_backedup")
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".heic"}
BATTERY_DEFAULTS = {"bat_20perVolts": 11.0, "bat_80perVolts": 12.0}

# Control files live on the JOURNALED ext4 root (mothbox_paths.py: Oct 2026, FAT corruption
# bricked deployed boxes). Reads fall back to the old boot location so a box upgrading in
# place keeps its values, and the shipped read-only files (softwareversion) are found.
try:
    import mothbox_paths
    STATE_DIR = str(mothbox_paths.STATE_ROOT)
    _resolve_read = mothbox_paths.resolve_read
except Exception:                       # module missing -> the old location, still runs
    mothbox_paths = None
    STATE_DIR = "/boot/firmware/mothbox_custom/system/controls"
    def _resolve_read(p):
        return p


# ------------------------------------------------------------------ readers

def read_control(state_dir, name, key, default=""):
    """One key of a key=value control file: the state folder first, the legacy boot copy second."""
    paths = [os.path.join(str(state_dir), name)]
    try:
        paths.append(str(_resolve_read(Path(paths[0]))))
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


def read_settings(settings_csv=SETTINGS_CSV):
    """{SETTING: VALUE} of mothbox_settings.csv (last row wins), {} if unreadable."""
    out = {}
    try:
        with open(settings_csv, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                if row.get("SETTING"):
                    out[row["SETTING"].strip()] = (row.get("VALUE") or "").strip()
    except (OSError, UnicodeDecodeError, csv.Error):
        pass
    return out


def _float(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def battery_range(settings):
    """(volts at 20 %, volts at 80 %) from the settings, with the defaults for missing or junk values."""
    return tuple(_float(settings.get(k), BATTERY_DEFAULTS[k]) for k in ("bat_20perVolts", "bat_80perVolts"))


def battery_percent(voltage, v20, v80):
    """v20 -> 20 %, v80 -> 80 %, linear, clamped 0-100. None if unknown (no sensor, or v20 == v80)."""
    if voltage is None or voltage < 0 or v20 is None or v80 is None or v20 == v80:
        return None
    return max(0.0, min(100.0, 20 + (voltage - v20) * 60 / (v80 - v20)))


def count_photos(folders=PHOTO_DIRS):
    n = 0
    for folder in folders:
        for _root, _dirs, files in os.walk(folder):
            n += sum(1 for f in files if os.path.splitext(f)[1].lower() in PHOTO_EXTENSIONS)
    return n


def usb_drives(box_name=None):
    """
    [{free_gb, total_gb, photos}] for the external drives under /media or /mnt (never the SD
    card, never 0 GB ghosts). `photos` counts photos_backup_<box_name>/, and is None when no
    box name is given (counting is slow; the web page skips it).
    """
    import psutil
    out = []
    for part in psutil.disk_partitions():
        if not (part.mountpoint.startswith("/media") or part.mountpoint.startswith("/mnt")) or "mmcblk" in part.device:
            continue
        try:
            u = shutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        if u.total // 2**30 == 0:
            continue
        photos = None
        if box_name:
            folder = os.path.join(part.mountpoint, "photos_backup_" + box_name)
            photos = count_photos([folder]) if os.path.isdir(folder) else 0
        out.append(dict(free_gb=u.free / 2**30, total_gb=u.total / 2**30, photos=photos))
    return out


def read_power():
    """{voltage (-1 = no sensor), current, sensor, hw} from mothbox_hw. Raises if the hardware can't be read."""
    import mothbox_hw
    p = mothbox_hw.read_power()
    return dict(voltage=_float(p.get("voltage_v"), -1), current=_float(p.get("current_a")),
                sensor=p.get("sensor"), hw=mothbox_hw.get_hardware())


def alerts(state_dir=STATE_DIR):
    """The alert bar's messages, most important first."""
    out = []
    if read_control(state_dir, "camera.txt", "camera", "ok").lower() == "missing":
        out.append("CAMERA DISCONNECTED")
    try:
        import session                  # the Scheduler's health check (PHOTOS STOPPED, SD FULL)
        health = session.read_health()
        if health:
            out.append(health)
    except Exception:
        pass
    try:
        import clock_battery            # NO CLOCK BATTERY, CLOCK BATTERY LOW, CLOCK LOST ...
        out.extend(clock_battery.display_alerts(str(state_dir)))
    except Exception as e:
        print(f"[box_info] could not read the clock battery status: {e}")
    errs = read_control(state_dir, "schedule_errors.txt", "errors", "")
    if errs:
        out.append("SCHEDULE ERROR: " + errs.replace(",", ", "))
    return out


def shows_battery(settings_csv=SETTINGS_CSV):
    """False when the power source chosen in the settings editor leaves out a battery (grid, solar...)."""
    try:
        import display_render
        import mothbox_exif
        return display_render.shows_battery(mothbox_exif.load_device_from_settings(settings_csv))
    except Exception as e:
        print(f"[box_info] could not read the power source ({e!r}); showing the battery gauge")
        return True


# ------------------------------------------------------------- the e-ink info

_READ = object()           # 'read it for real' (tests pass values in)


def display_info(state_dir=STATE_DIR, settings_csv=SETTINGS_CSV, power=_READ, photos=_READ, drives=_READ, net=_READ):
    """
    Everything display_render.render_status() takes (see its docstring for the keys).
    `power`, `photos`, `drives` and `net` can be passed in; otherwise they are read here.
    """
    ctl = lambda name, key, default="": read_control(state_dir, name, key, default)
    name = ctl("name.txt", "name", "errorname")

    if power is _READ:
        try:
            power = read_power()
        except Exception as e:
            print(f"[box_info] could not read hardware / voltage: {e}")
            power = dict(voltage=-1, hw="pro")
    voltage = power.get("voltage", -1)
    pct = battery_percent(voltage, *battery_range(read_settings(settings_csv)))

    if photos is _READ:
        photos = count_photos()
    if drives is _READ:
        try:
            drives = usb_drives(name)
        except Exception as e:
            print(f"[box_info] could not list USB drives: {e}")
            drives = []
    if net is _READ:
        # Where to point a phone (footer), only while the web app runs and the box has an address.
        try:
            import net_info
            net = net_info.display_text()
        except Exception:
            net = ""

    try:
        free_gb = shutil.disk_usage("/").free / 2**30
    except OSError:
        free_gb = None

    info = dict(
        name=name, mode=ctl("mode.txt", "mode", "ERRORMODE"), hw=power.get("hw") or "pro",
        version=ctl("softwareversion.txt", "softwareversion", "5"),
        battery_pct=pct, next_wake=ctl("nextwake.txt", "nextwake", "-1"), updated=time.time(),
        utc_offset=ctl("utc.txt", "utc", "erroUTC"),
        phase=ctl("session.txt", "phase"), session_end=ctl("session.txt", "session_end", "0"),
        next_start=ctl("session.txt", "next_start", "0"),
        sd_free_gb=free_gb, sd_photos=photos, usb=drives,
        weekdays=ctl("weekdays.txt", "weekdays", "errorweekdays"), hours=ctl("hours.txt", "hours", "errorhours"),
        minutes=ctl("minutes.txt", "minutes", "errorminutes"), runtime=ctl("runtime.txt", "runtime", "erroruntime"),
        interval=ctl("photo_interval.txt", "photo_interval", "errInt"),
        lat=ctl("lat.txt", "lat", "errolat"), lon=ctl("lon.txt", "lon", "errolon"),
        alerts=alerts(state_dir), net=net or "",
    )
    # Not on battery (grid, solar...): the header shows the raw input voltage instead of a gauge.
    if not shows_battery(settings_csv):
        info["input_voltage"] = None if voltage == -1 else voltage
    return info


if __name__ == "__main__":
    import json
    print(json.dumps(display_info(), indent=1, default=str))
