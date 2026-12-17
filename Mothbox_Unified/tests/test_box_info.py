#!/usr/bin/python3
"""
box_info is what the e-ink screen AND the web Status page read, so both show the same thing.
It must read the control files, work out the battery, collect the alerts and never raise
on a bare box.

    python3 tests/test_box_info.py
"""
import os, sys, tempfile, shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import box_info as bi

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

check("battery at 20% volts", bi.battery_percent(11.0, 11.0, 12.0), 20.0)
check("battery clamps", (bi.battery_percent(14, 11.0, 12.0), bi.battery_percent(5, 11.0, 12.0)), (100.0, 0.0))
check("no sensor -> unknown", bi.battery_percent(-1, 11.0, 12.0), None)
check("20% = 80% volts -> unknown", bi.battery_percent(12.0, 12.0, 12.0), None)
check("battery range defaults for junk", bi.battery_range({"bat_20perVolts": "x"}), (11.0, 12.0))
check("battery range from settings", bi.battery_range({"bat_20perVolts": "10.5", "bat_80perVolts": "12.2"}), (10.5, 12.2))

tmp = tempfile.mkdtemp()
state = os.path.join(tmp, "state"); os.makedirs(state)
def ctl(name, text): open(os.path.join(state, name), "w").write(text)
csv_path = os.path.join(tmp, "mothbox_settings.csv")
open(csv_path, "w").write("SETTING,VALUE,DETAILS\nbat_20perVolts,11.0,x\nbat_80perVolts,12.0,x\n")

check("missing control file -> default", bi.read_control(state, "nope.txt", "k", "dflt"), "dflt")
ctl("name.txt", "name=Luna\n"); ctl("mode.txt", "mode=DEBUG\n")
check("control value", bi.read_control(state, "name.txt", "name"), "Luna")
ctl("junk.txt", "\x00\x01garbage")
check("junk control file -> default", bi.read_control(state, "junk.txt", "k", "d"), "d")
check("settings read", bi.read_settings(csv_path)["bat_80perVolts"], "12.0")
check("unreadable settings -> {}", bi.read_settings(os.path.join(tmp, "missing.csv")), {})

ctl("camera.txt", "camera=missing\n"); ctl("schedule_errors.txt", "errors=hours,minutes\n")
al = bi.alerts(state)
check("camera alert first", al[0], "CAMERA DISCONNECTED")
check("schedule error alert", "SCHEDULE ERROR: hours, minutes" in al, True)

info = bi.display_info(state, csv_path, power=dict(voltage=11.5, hw="diy"), photos=42, drives=[], net="FieldNet http://1.2.3.4")
check("e-ink info: name, mode, hardware", (info["name"], info["mode"], info["hw"]), ("Luna", "DEBUG", "diy"))
check("e-ink info: battery", info["battery_pct"], 50.0)
check("e-ink info: photos and network", (info["sd_photos"], info["net"]), (42, "FieldNet http://1.2.3.4"))
check("e-ink info: alerts", info["alerts"][0], "CAMERA DISCONNECTED")
check("on battery (no power source chosen): no input voltage key", "input_voltage" in info, False)

bare = bi.display_info(os.path.join(tmp, "empty"), os.path.join(tmp, "missing.csv"),
                       power=dict(voltage=-1), photos=0, drives=[], net="")
check("bare box: unknown battery, default name", (bare["battery_pct"], bare["name"]), (None, "errorname"))

import display_render
check("a bare box still renders", display_render.render_status(bare).size, (250, 122))

# --- 1-Wire temperature probes (DS18B20), as Diagnostics reads them
GOOD = "72 01 4b 46 7f ff 0e 10 57 : crc=57 YES\n72 01 4b 46 7f ff 0e 10 57 t=23125\n"
check("a good reading", bi.parse_w1_slave(GOOD), 23.125)
check("a CRC failure is no reading", bi.parse_w1_slave(GOOD.replace("YES", "NO")), None)
check("junk is no reading", (bi.parse_w1_slave(""), bi.parse_w1_slave("x\nno t here")), (None, None))
w1 = os.path.join(tmp, "w1"); os.makedirs(os.path.join(w1, "28-000001")); os.makedirs(os.path.join(w1, "28-000002"))
os.makedirs(os.path.join(w1, "w1_bus_master1"))
open(os.path.join(w1, "28-000001", "w1_slave"), "w").write(GOOD)
open(os.path.join(w1, "28-000002", "w1_slave"), "w").write(GOOD.replace("YES", "NO"))
check("every probe is listed, a bad one as None; the bus master is not a probe",
      bi._w1_temperatures(w1), [("28-000001", 23.125), ("28-000002", None)])
check("no probes: []", bi._w1_temperatures(os.path.join(tmp, "nope")), [])

shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
