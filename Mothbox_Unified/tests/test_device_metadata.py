#!/usr/bin/python3
"""
The device block in every photo's EXIF: what the settings editor stored in device_type, with the
hardware, clock battery and GPS settings from their own rows.

    python3 tests/test_device_metadata.py
"""
import json, os, sys, tempfile, types
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
try:
    import piexif
except ImportError:                     # a dev machine without it: only the tag names and the text are needed
    class _Tags:
        def __getattr__(self, name): return name
    helper = types.ModuleType("piexif.helper")
    helper.UserComment = types.SimpleNamespace(dump=lambda text, encoding="ascii": text)
    piexif = types.ModuleType("piexif")
    piexif.ImageIFD = piexif.ExifIFD = piexif.GPSIFD = _Tags()
    piexif.helper = helper
    sys.modules["piexif"], sys.modules["piexif.helper"] = piexif, helper
import mothbox_exif as me

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

def load(device, *rows):
    import csv
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "s.csv")
        with open(p, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["SETTING", "VALUE", "DETAILS"])
            w.writerow(["device_type", device if isinstance(device, str) else json.dumps(device), " x"])
            for k, v in rows: w.writerow([k, v, " x"])
        return me.load_device_from_settings(p)

def comment(device, body="Mothbox Pro"):
    ex = me.build_exif_dict(metadata={}, requested_exposure_us=500, image_size=(10, 10), capture_time=datetime(2027, 1, 2),
                            utc_offset_hours=-5, computer_name="testMoth", software_version="6.2.2",
                            sensor_name="ov64a40", device=device, body_model=body)
    c = ex["Exif"][piexif.ExifIFD.UserComment]
    return json.loads(c[8:] if isinstance(c, bytes) else c)

PRO = {"deviceTypeID": "mothbox-pro", "deviceType": "Standard Mothbox Pro", "customFields": {"mine": 1, "gpsModule": False},
       "sensors": [{"sensorType": "camera"}], "notAllowed": 1}
ROWS = (("hardware", "auto"), ("rtc_battery", "regular"), ("gps", "True"))
d = load(PRO, *ROWS)
check("the three settings come from their own rows; other custom fields stay", d["customFields"],
      {"mine": 1, "gpsModule": True, "mothboxHardware": "auto", "clockBattery": "regular"})
check("the rest of the device is unchanged", (d["deviceType"], d["sensors"], "notAllowed" in d), ("Standard Mothbox Pro", PRO["sensors"], False))
check("rows missing (an older file): what the device says stays", load(PRO)["customFields"], {"mine": 1, "gpsModule": False})
check("a device without customFields, or with junk there", [sorted(load(dict(PRO, customFields=v), *ROWS)["customFields"]) for v in (None, "x", [])],
      [["clockBattery", "gpsModule", "mothboxHardware"]] * 3)
check("no device chosen, or broken JSON: none, as before", [load("", *ROWS), load("{broken", *ROWS), load({"a": 1}, *ROWS)], [None] * 3)

c = comment(d)
check("in the photo, 'auto' is the board that was found", c["device"]["customFields"]["mothboxHardware"], "pro")
check("..also on a DIY", comment(d, "Mothbox DIY")["device"]["customFields"]["mothboxHardware"], "diy")
check("..an unknown body leaves it as set", comment(d, None)["device"]["customFields"]["mothboxHardware"], "auto")
check("clock battery and GPS are in the photo", [c["device"]["customFields"][k] for k in ("clockBattery", "gpsModule")], ["regular", True])
check("the loaded device itself isn't changed (it is used for every photo)", d["customFields"]["mothboxHardware"], "auto")
check("no device chosen: no device block, the type from the body, as before", ("device" in comment(None), comment(None)["deviceTypeID"]), (False, "mothbox-pro"))

if failures:
    print(f"\n{failures} check(s) FAILED"); sys.exit(1)
print("\nALL CHECKS PASSED")
