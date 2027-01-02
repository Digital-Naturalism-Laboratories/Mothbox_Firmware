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
import low_battery
from box_info import read_control, read_settings, battery_percent, count_photos, read_power, _float

CACHE_PHOTOS_S = 120                    # os.walk over thousands of photos is slow on an SD card
CACHE_POWER_S = 10
CACHE_SENSORS_S = 60                    # the light sensor and 1-Wire probes take a few seconds (and raise the sensor rail)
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


def _photo_running():
    try:
        import subprocess
        return subprocess.run(["pgrep", "-f", "Mothbox/TakePhoto.py"], capture_output=True, timeout=5).returncode == 0
    except Exception:
        return False


def read_sensors(now=None, photo_running=_photo_running):
    """
    What Diagnostics.py records, read now (cached CACHE_SENSORS_S): light, temperatures, the Pi's 5 V
    input and its under-voltage flags. While a photo is being taken the slow sensors are left alone
    (they share the sensor rail with the camera's light check) and the last reading is shown, marked busy.
    """
    now = time.monotonic() if now is None else now
    hit = _cache.get("sensors")
    if hit and now - hit[0] < CACHE_SENSORS_S:
        return hit[1]
    if photo_running():
        old = dict(hit[1]) if hit else {}
        old["busy"] = True
        return old
    out = dict(at=time.time(), busy=False)
    for key, fn in (("lux", box_info.read_lux), ("temps", box_info.read_temperatures), ("v5", box_info.read_5v),
                    ("throttled", box_info.read_throttled), ("lights_on", box_info.lights_on)):
        try:
            out[key] = fn()
        except Exception as e:
            print(f"[box_status] {key}: {e}", flush=True)
            out[key] = None
    _cache["sensors"] = (now, out)
    return out


def sensor_rows(sensors, hw):
    rows = []
    lux = sensors.get("lux")
    if lux is not None:
        lit = sensors.get("lights_on") or []
        rows.append(["Light sensor", f"{lux:g} lux" + (f" (with the box's own lights on: {', '.join(lit)})" if lit else "")])
    else:
        rows.append(["Light sensor", "none on a DIY" if hw == "diy" else "no reading"])
    temps = sensors.get("temps") or []
    if not temps:
        rows.append(["Temperature probes", "none found"])
    for sensor_id, c in temps:
        label = "Board temperature" if len(temps) == 1 else f"Temperature {sensor_id}"
        rows.append([label, "no reading" if c is None else f"{c:.1f} °C"])
    temp = cpu_temp_c()
    if temp is not None:
        rows.append(["CPU temperature", f"{temp:.0f} °C"])
    if sensors.get("at"):
        rows.append(["Read at", time.strftime("%H:%M:%S", time.localtime(sensors["at"])) +
                     (" (a photo is being taken: these are from before it)" if sensors.get("busy") else "")])
    return rows


def clock_rows(state_dir, now, utc):
    import clock_battery
    st = clock_battery.read_status(state_dir)
    rows = [["Time", time.strftime("%d %b %Y %H:%M:%S", time.localtime(now)) + f" (UTC{utc})"]]
    rows.append(["Clock chip", "LOST POWER: set the time on the Clock page" if st.get("clock_lost") == "1" else "keeping time"])
    cell = st.get("cell_v")
    if cell:
        kind = {"unset": "type not set"}.get(st.get("setting"), st.get("setting") or "")
        charging = st.get("charging_uv") not in (None, "", "0")
        rows.append(["Coin cell", f"{cell} V, {kind}" + (", charging" if charging else "")])
    try:
        rows.append(["Network time", "yes (internet)" if clock_battery.ntp_synced() else "no (no internet)"])
    except Exception:
        pass
    return rows


def hardware_rows(state_dir, settings, hw):
    rows = []
    # What Scheduler.py found at this boot (mothbox_hw.detect_hardware caches it in hardware.txt): read the
    # file, never probe the I2C bus again from here.
    info = {k: read_control(state_dir, "hardware.txt", k, "")
            for k in ("hardware", "detected_by", "voltage_sensor", "light_sensor", "i2c_found")}
    rows.append(["Board", f"{(hw or info.get('hardware') or UNKNOWN).upper()}" +
                 (f" (found by {info['detected_by']})" if info.get("detected_by") else "")])
    for key, label in (("voltage_sensor", "Voltage sensor"), ("light_sensor", "Light sensor chip")):
        if info.get(key):
            rows.append([label, info[key]])
    if info.get("i2c_found"):
        rows.append(["I2C devices", str(info["i2c_found"]).strip("[]").replace("'", "")])
    gps_on = str(settings.get("gps", "")).strip().lower() in ("true", "1", "yes", "on")
    rows.append(["GPS module", "on" if gps_on else "off (gps setting)"])
    lat, lon = read_control(state_dir, "lat.txt", "lat"), read_control(state_dir, "lon.txt", "lon")
    rows.append(["Location", dr.format_gps(lat, lon) or "not set"])
    fix = read_control(state_dir, "gpstime.txt", "gpstime", "")
    if gps_on:
        rows.append(["Last GPS time", dr.format_when(_float(fix)) or "never"])
    return rows


def web_app_row(settings):
    """Where the web app runs (WEB_CONFIG): read at start-up, so this is what the box is doing now."""
    try:
        import net_info
        raw = next((v for k, v in settings.items() if k.upper() == "WEB_CONFIG"), "")
        value = net_info.web_config_value(raw)
    except Exception:
        return ["Web app", UNKNOWN]
    text = {"OFF": "off", "DEBUG": "on in Debug only", "DEBUG_HIPOWER": "on in Debug and HI POWER"}[value]
    return ["Web app", f"{text} (WEB_CONFIG {value})"]


READ = object()                         # 'read it for real' (None means 'not known')


def gather(state_dir, settings_csv, now=None, power=READ, photos=READ, drives=READ, sensors=READ):
    """
    The whole status. `power`, `photos`, `drives` and `sensors` can be passed in (tests); otherwise they are
    read, cached. `now` is epoch seconds.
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
    shutoff = low_battery.config(settings)
    power_rows.append(["Low battery shutoff", f"below {shutoff.off_v:g} V, back on at {shutoff.on_v:g} V"
                       if shutoff.enabled else "off"])
    if sensors is READ:
        sensors = read_sensors()
    sensors = sensors or {}
    if sensors.get("v5") is not None:
        power_rows.append(["Pi 5 V input", f"{sensors['v5']:.2f} V"])
    if sensors.get("throttled"):
        power_rows.append(["Power problems since boot", sensors["throttled"]])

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
    box_rows = [["Mode", dr.MODE_NAMES.get(mode, mode)],
                ["Hardware", (power.get("hw") or UNKNOWN).upper()],
                ["Firmware", version],
                ["Running for", format_duration(uptime_s())]]

    return dict(
        name=name, updated=now, alerts=alerts_for(state_dir),
        sections=[dict(title="Box", rows=box_rows),
                  dict(title="Schedule", rows=schedule_rows),
                  dict(title="Power", rows=power_rows),
                  dict(title="Camera", rows=camera_rows),
                  dict(title="Storage", rows=storage_rows),
                  dict(title="Sensors", rows=sensor_rows(sensors, power.get("hw"))),
                  dict(title="Clock", rows=clock_rows(state_dir, now, ctl("utc.txt", "utc", "?"))),
                  dict(title="Hardware and GPS", rows=hardware_rows(state_dir, settings, power.get("hw"))),
                  dict(title="Network", rows=network_rows() + [web_app_row(settings)])])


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
