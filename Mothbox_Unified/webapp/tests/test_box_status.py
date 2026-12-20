#!/usr/bin/python3
"""
The Status page reads the same files as the e-ink screen. It must show them, say
"?" for anything missing, and never raise -- a box with no sensors, no control
files or a half-written file still gets a page.

    python3 webapp/tests/test_box_status.py
"""
import os, sys, tempfile, shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # Mothbox_Unified/webapp
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(ROOT))                                   # Mothbox_Unified
import box_status as bs

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

def rows(st, title):
    return dict(next(s for s in st["sections"] if s["title"] == title)["rows"])

# --- pure helpers
check("battery at 20% volts", bs.battery_percent(11.0, 11.0, 12.0), 20.0)
check("battery at 80% volts", bs.battery_percent(12.0, 11.0, 12.0), 80.0)
check("battery clamps high", bs.battery_percent(14.0, 11.0, 12.0), 100.0)
check("battery clamps low", bs.battery_percent(5.0, 11.0, 12.0), 0.0)
check("battery unknown without a sensor", bs.battery_percent(-1, 11.0, 12.0), None)
check("battery unknown when 20% = 80% volts", bs.battery_percent(12.0, 12.0, 12.0), None)
check("duration minutes", bs.format_duration(125 * 60), "2 h 5 min")
check("duration days drops minutes", bs.format_duration((2 * 1440 + 3 * 60 + 7) * 60), "2 d 3 h")
check("duration junk", bs.format_duration(None), "?")
check("ago", bs.format_ago(1000, 1000 + 7200), "2 h ago")
check("ago in the future", "clock" in bs.format_ago(5000, 1000), True)
check("ago unset", bs.format_ago(0, 1000), None)

# --- cache: runs once, swallows errors
n = []
def f(): n.append(1); return 7
check("cached value", (bs.cached("t1", 60, f, now=100), bs.cached("t1", 60, f, now=110)), (7, 7))
check("cached ran once", len(n), 1)
check("cache expires", (bs.cached("t1", 60, f, now=200), len(n)), (7, 2))
check("a failing reader gives None, not an exception", bs.cached("t2", 60, lambda: 1 / 0, now=0), None)

# --- gather from a state folder
tmp = tempfile.mkdtemp()
state = os.path.join(tmp, "state"); os.makedirs(state)
csv_path = os.path.join(tmp, "mothbox_settings.csv")
open(csv_path, "w").write("SETTING,VALUE,DETAILS\nbat_20perVolts,11.0,x\nbat_80perVolts,12.0,x\n")
def ctl(name, text): open(os.path.join(state, name), "w").write(text)
NOW = 1_800_000_000
ctl("name.txt", "name=Luna\n"); ctl("mode.txt", "mode=HI_POW\n"); ctl("softwareversion.txt", "softwareversion=6.2.0\n")
ctl("weekdays.txt", "weekdays=1;2;3;4;5\n"); ctl("hours.txt", "hours=19;20;21\n"); ctl("minutes.txt", "minutes=0\n")
ctl("runtime.txt", "runtime=59\n"); ctl("photo_interval.txt", "photo_interval=5\n")
ctl("session.txt", "phase=active\nsession_end=%d\n" % (NOW + 3600))
ctl("last_photo_time.txt", str(NOW - 600))
ctl("lat.txt", "lat=9.123456\n"); ctl("lon.txt", "lon=-79.5\n"); ctl("utc.txt", "utc=-5\n")
power = dict(voltage=11.5, current=0.4, sensor="ina219", hw="pro")
SENS = dict(at=NOW, busy=False, lux=12.5, temps=[("28-0000aa", 21.25)], v5=5.11, throttled="0x0  (nothing since boot)", lights_on=[])
ctl("hardware.txt", "hardware=pro\ndetected_by=i2c:expanders\nvoltage_sensor=ina219\nlight_sensor=ltr-f216a\ni2c_found=['0x20', '0x40']\n")
ctl("clock_battery.txt", "setting=rechargeable\ncell_v=2.950\ncharging_uv=3000000\nclock_lost=0\n")
st = bs.gather(state, csv_path, now=NOW, power=power, photos=1234, drives=[dict(free_gb=50.0, total_gb=128.0)], sensors=SENS)
check("name", st["name"], "Luna")
box, sched, pw, cam, stor = (rows(st, t) for t in ("Box", "Schedule", "Power", "Camera", "Storage"))
sens, clk, hwg = (rows(st, t) for t in ("Sensors", "Clock", "Hardware and GPS"))
check("mode uses the display's wording", box["Mode"], "HI POWER")
check("firmware", box["Firmware"], "6.2.0")
check("hardware", box["Hardware"], "PRO")
check("location", hwg["Location"], "9.123,-79.500")
check("light sensor", sens["Light sensor"], "12.5 lux")
check("one 1-Wire probe is the board's", sens["Board temperature"], "21.2 °C")
check("Pi 5 V input and power problems (Diagnostics)", (pw["Pi 5 V input"], pw["Power problems since boot"]), ("5.11 V", "0x0  (nothing since boot)"))
check("clock chip and coin cell", (clk["Clock chip"], clk["Coin cell"]), ("keeping time", "2.950 V, rechargeable, charging"))
check("board, from this boot's detection", hwg["Board"], "PRO (found by i2c:expanders)")
check("I2C devices listed", hwg["I2C devices"], "0x20, 0x40")
check("GPS off by default", hwg["GPS module"], "off (gps setting)")
two = bs.sensor_rows(dict(SENS, temps=[("28-a", 20.0), ("28-b", None)], lux=3.0, lights_on=["Attract A1"]), "pro")
two = dict(two)
check("several probes are listed by id; a failed one says so", (two["Temperature 28-a"], two["Temperature 28-b"]), ("20.0 °C", "no reading"))
check("the light reading says when the box's own lights are on", "own lights on: Attract A1" in two["Light sensor"], True)
check("a DIY has no light sensor", dict(bs.sensor_rows({}, "diy"))["Light sensor"], "none on a DIY")
calls = []
bs._cache.pop("sensors", None)
busy = bs.read_sensors(now=0, photo_running=lambda: True)
check("while a photo is being taken no sensor is touched", busy.get("busy"), True)
check("schedule 'when' box matches the e-ink wording", "Session ends" in sched, True)
check("days", sched["Days"], "Mon-Fri")
check("hours", sched["Hours"], "19 20 21")
check("session length", sched["Session length"], "59 min")
check("photo interval", sched["Photo every"], "5 min")
check("voltage", pw["Input voltage"], "11.50 V")
check("battery %", pw["Battery"], "50 %")
check("last photo ago", cam["Last photo"].endswith("(10 min ago)"), True)
check("camera ok", cam["Camera"], "ok")
check("photo count", stor["Photos on the box"], "1234")
check("usb drive", stor["USB drive"], "50 GB free of 128 GB")
check("no alerts", st["alerts"], [])
check("network section never empty", len(rows(st, "Network")) >= 1, True)

# --- alerts
ctl("camera.txt", "camera=missing\n"); ctl("schedule_errors.txt", "errors=hours,minutes\n")
alerts = bs.gather(state, csv_path, now=NOW, power=power, photos=1, drives=[], sensors={})["alerts"]
check("camera alert", "CAMERA DISCONNECTED" in alerts, True)
check("schedule error alert", "SCHEDULE ERROR: hours, minutes" in alerts, True)
check("camera row says so", rows(bs.gather(state, csv_path, now=NOW, power=power, photos=1, drives=[], sensors={}), "Camera")["Camera"], "DISCONNECTED")

# --- a bare box: nothing on disk, no sensor, nothing counted
empty = os.path.join(tmp, "empty"); os.makedirs(empty)
bare = bs.gather(empty, os.path.join(tmp, "missing.csv"), now=NOW,
                 power=dict(voltage=-1, current=None, sensor=None, hw=None), photos=None, drives=[], sensors={})
check("bare box still gives a page", len(bare["sections"]) >= 5, True)
check("no sensor says no reading", rows(bare, "Power")["Input voltage"], "no reading")
check("no photo yet", rows(bare, "Camera")["Last photo"], "none yet this session")
check("unknown photo count shows ?", rows(bare, "Storage")["Photos on the box"], "?")
check("unknown location", rows(bare, "Hardware and GPS")["Location"], "not set")
check("the web app's setting is shown (Debug only by default)", rows(bare, "Network")["Web app"], "on in Debug only (WEB_CONFIG DEBUG)")
check("..and DEBUG_HIPOWER", bs.web_app_row({"WEB_CONFIG": "debug_hipower"}), ["Web app", "on in Debug and HI POWER (WEB_CONFIG DEBUG_HIPOWER)"])
check("..and OFF, whatever the row's case", bs.web_app_row({"web_config": "OFF"}), ["Web app", "off (WEB_CONFIG OFF)"])

shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
