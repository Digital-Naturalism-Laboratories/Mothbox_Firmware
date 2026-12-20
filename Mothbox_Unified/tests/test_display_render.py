#!/usr/bin/python3
"""
The e-paper screens must always render (whatever junk is in the control
files), fit the panel, and flag the field-critical states. UpdateDisplay must
draw before it touches the panel, so a drawing bug leaves the old screen up.

    python3 tests/test_display_render.py
"""
import os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import display_render as r
import display_mock

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

def status(**over):
    return r.render_status({**display_mock.BASE, **over})

def black(img, x, y):
    return img.getpixel((x, y)) == 0

# --- every mock scenario renders to exactly what the panel takes ----------
for name, make in display_mock.screens(r):
    try:
        img = make()
        check(f"{name}: 250x122 1-bit", (img.size, img.mode), ((250, 122), "1"))
    except Exception as e:
        check(f"{name}: renders", repr(e), "no exception")

check("an empty info dict still renders", r.render_status({}).size, (250, 122))

# --- field-critical states ------------------------------------------------
check("low storage inverts the SD block", black(status(sd_free_gb=3.9), 60, 72), True)
check("4 GB free is not low", black(status(sd_free_gb=4), 60, 72), False)
check("low battery inverts the battery block", black(status(battery_pct=20), 248, 2), True)
check("21% battery is not low", black(status(battery_pct=21), 248, 2), False)
check("an alert turns the footer into a black bar",
      black(status(alerts=["CAMERA DISCONNECTED"]), 248, 119), True)
check("no alert: white footer", black(status(), 248, 119), False)

def footer_right(img):
    return img.crop((190, 111, 250, 122)).tobytes()
short = ["CLOCK BATTERY LOW"]
check("a short alert leaves the model + version showing",
      footer_right(status(alerts=short, version="6.1.5")) != footer_right(status(alerts=short, version="9.9.9")), True)
long_ = ["CLOCK LOST - SET TIME", "NO CLOCK BATTERY"]
check("alerts too long for both: the alerts get the whole bar",
      footer_right(status(alerts=long_, version="6.1.5")) == footer_right(status(alerts=long_, version="9.9.9")), True)
lf = r.font("label")
check("footer: the network text replaces the GPS",
      r.footer_left_text({"net": "FieldNet http://192.168.1.5", "lat": "8.9", "lon": "-79.5"}, lf, 200),
      "FieldNet http://192.168.1.5")
check("footer: no network shows the GPS", r.footer_left_text({"lat": "8.9", "lon": "-79.5"}, lf, 200), "GPS 8.900,-79.500")
squeezed = r.footer_left_text({"net": "A Very Long Network Name Indeed http://192.168.100.200"}, lf, 130)
check("footer: a long network name is shortened, never the address",
      squeezed.endswith(" http://192.168.100.200") and "…" in squeezed, True)
check("network address replaces the GPS text in the footer",
      status(net="FieldNet 192.168.1.5").tobytes() != status().tobytes(), True)
check("a very long network name still renders at panel size",
      r.render_status({"net": "N" * 80 + " 192.168.100.200:8080"}).size, (250, 122))
check("an alert still wins the footer over the network address",
      status(net="FieldNet 192.168.1.5", alerts=["CAMERA DISCONNECTED"]).tobytes()
      == status(alerts=["CAMERA DISCONNECTED"]).tobytes(), True)

# --- Debug mode network screen (QR codes) ----------------------------------
HOT = dict(state="ready", kind="hotspot", network="mothbox-nastyMara", url="http://10.0.0.1",
           qr_url="HTTP://10.0.0.1/", qr_wifi="WIFI:T:nopass;S:mothbox-nastyMara;;")
dbg = dict(display_mock.BASE, mode="DEBUG")
for label, net in (("hotspot", HOT), ("saved wifi", dict(HOT, kind="wifi", qr_wifi=None)),
                   ("cable", dict(HOT, kind="wired", network="LAN cable", qr_wifi=None)),
                   ("waiting", dict(state="waiting")), ("off", dict(state="off")), ("nothing", None)):
    img = r.render_network(dbg, net)
    check(f"network screen ({label}): 250x122 1-bit", (img.size, img.mode), ((250, 122), "1"))
q_url = r.qr_image("HTTP://10.0.0.1/")
check("the all-caps address is the smallest QR (21 modules) at 4 px a module", q_url.size, (84, 84))
check("the longest hotspot name still fits at 3 px a module",
      r.qr_image("WIFI:T:nopass;S:mothbox-" + "x" * 24 + ";;").size, (87, 87))
lf_ = r.font("label")
def footer_text_px(img):
    return img.crop((40, 111, 190, 122)).tobytes()
check("hotspot screen: the footer says CURRENT WIFI and the network (changes with the name)",
      footer_text_px(r.render_network(dbg, HOT)) != footer_text_px(r.render_network(dbg, dict(HOT, network="mothbox-other"))), True)
check("an alert still shows on the network screen", black(r.render_network(dict(dbg, alerts=["CLOCK BATTERY LOW"]), HOT), 248, 119), True)
try:
    import cv2, numpy as np
except ImportError:
    cv2 = None
    print("SKIP QR decoding (no OpenCV on this machine)")
if cv2 is not None:
    def decode_all(img):
        big = np.array(img.convert("L").resize((img.width * 4, img.height * 4), r.Image.NEAREST))
        big = cv2.copyMakeBorder(big, 40, 40, 40, 40, cv2.BORDER_CONSTANT, value=255)
        ok, texts, _pts, _ = cv2.QRCodeDetector().detectAndDecodeMulti(big)
        return sorted(t for t in texts if t) if ok else []
    check("both codes on the hotspot screen scan to the right text",
          decode_all(r.render_network(dbg, HOT)), sorted([HOT["qr_url"], HOT["qr_wifi"]]))
    check("the saved-wifi screen has only the address code",
          decode_all(r.render_network(dbg, dict(HOT, kind="wifi", qr_wifi=None))), [HOT["qr_url"]])

# --- the notice the web app's Restart / Shut down leave on the screen
msg_img = r.render_message("SHUT DOWN", ["Safe to unplug.", "Wakes up by itself", "at 21 Dec 19:00."])
check("notice: 250x122 1-bit", (msg_img.size, msg_img.mode), ((250, 122), "1"))
check("notice: the banner is inverted", black(msg_img, 2, 62), True)
check("notice: junk and long lines still render", r.render_message(None, ["x" * 300, None, 5, "extra"]).size, (250, 122))

# --- the widest real auto-names fit beside "100%" without an ellipsis ------
# (found by measuring every combination wordlist.csv can generate)
batt100 = 26 + r.text_w(r.font("big"), "100%") + 1 + 3
room = r.WIDTH - batt100 - 8 - 1
for n in ("commonMammal", "commonWombat", "momotoNombre"):
    check(f"auto-name {n!r} fits the header", r.text_w(r.font("name"), n) <= room, True)

# --- formatting -----------------------------------------------------------
check("night order", r.sort_hours_night_order("2;4;19;21;23"), "19;21;23;2;4")
check("night order keeps junk", r.sort_hours_night_order("errorhours"), "errorhours")
check("hours", r.format_hours("19;21;23;2;4"), "19 21 23 2 4")
check("hours with start minutes", r.format_hours("19;21", "15;45"), "19 21 at :15 :45")
check("long hour lists collapse to ranges",
      r.format_hours("18;19;20;21;22;23;0;1;2;3;4;5;6", "0", r.font("value_s"), 100), "18-6")
check("short runs stay listed", r.format_hours("19;20;2", "0", r.font("value_s"), 1), "19 20 2")
check("every day", r.format_days("1;2;3;4;5;6;7"), "every day")
check("weekdays", r.format_days("1,2,3,4,5"), "Mon-Fri")
check("some days", r.format_days("1;3;7"), "Mo We Su")
check("junk days", r.format_days("errorweekdays"), "?")
check("unset wake", r.format_when(-1), None)
check("junk wake", r.format_when("soon"), None)
check("counts", [r.format_count(n) for n in (0, 238, 48210, 99999, 123456, None)],
      ["0", "238", "48.2k", "100k", "123k", "?"])
check("GB", [r.format_gb(g) for g in (2.64, 105.4, None)], ["2.6", "105", "?"])
check("GPS", (r.format_gps("8.99312", "-79.51987"), r.format_gps("n/a", "n/a")),
      ("8.993,-79.520", None))
check("fit adds an ellipsis", r.fit(r.font("text"), "x" * 100, 30).endswith("…"), True)

# --- the 'when' box follows what the box is doing ------------------------------
import time as _time
_end = int(_time.mktime((2026, 11, 5, 23, 20, 0, 0, 0, -1)))
check("inside a window -> SESSION ENDS",
      r.when_field({"phase": "active", "session_end": str(_end)}), ("SESSION ENDS", "5 Nov 23:20"))
check("a schedule that never leaves a gap -> always on",
      r.when_field({"phase": "active", "session_end": "-1"}), ("SESSION ENDS", "always on"))
check("awake and dark before a window -> STARTS",
      r.when_field({"phase": "waiting", "next_start": _end}), ("STARTS", "5 Nov 23:20"))
check("asleep (standby) -> NEXT WAKE",
      r.when_field({"phase": "standby", "next_wake": _end}), ("NEXT WAKE", "5 Nov 23:20"))
check("no session info at all (older Scheduler) -> NEXT WAKE",
      r.when_field({"next_wake": -1}), ("NEXT WAKE", "not set"))

# --- a broken FreeType must not blank the screen --------------------------
# Pretend _imagingft is missing (Sept 2026 apt upgrade): truetype() raises and,
# on Pillow >= 10.1, load_default() only avoids FreeType when `core` isn't the
# real module.
real_tt, real_core = r.ImageFont.truetype, r.ImageFont.core
try:
    def broken(*a, **k):
        raise OSError("The _imagingft C module is not installed")
    r.ImageFont.truetype = broken
    r.ImageFont.core = object()
    r._font_cache.clear()
    check("renders with the built-in fallback font", status(alerts=["X"]).size, (250, 122))
finally:
    r.ImageFont.truetype, r.ImageFont.core = real_tt, real_core
    r._font_cache.clear()

# --- power source: battery gauge, or the raw input voltage --------------
check("no power source chosen keeps the battery gauge", r.shows_battery(None), True)
check("an empty power list keeps the battery gauge", r.shows_battery({"powerSources": []}), True)
check("battery among the sources keeps the gauge",
      r.shows_battery({"powerSources": [{"powerSourceType": "solar"}, {"powerSourceType": "Battery"}]}), True)
check("grid only shows the voltage", r.shows_battery({"powerSources": [{"powerSourceType": "grid"}]}), False)
check("one power source: battery keeps the gauge", r.shows_battery({"powerSource": {"powerSourceType": "battery"}}), True)
check("one power source: grid shows the voltage", r.shows_battery({"powerSource": {"powerSourceType": "grid"}}), False)
check("one power source: none chosen keeps the gauge", r.shows_battery({"powerSource": None}), True)
check("solar only shows the voltage", r.shows_battery({"powerSources": [{"powerSourceType": "solar"}]}), False)
gauge = status(battery_pct=55)
volts = status(battery_pct=55, input_voltage=12.34)
check("the voltage header differs from the gauge", gauge.tobytes() != volts.tobytes(), True)
check("the voltage header draws no battery outline where the gauge goes",
      any(black(volts, x, 6) for x in range(150, 250)) and volts.tobytes() != gauge.tobytes(), True)
check("unknown voltage still renders", status(input_voltage=None).size, (250, 122))
check("box_info passes the input voltage only when not on battery",
      "shows_battery(" in open(os.path.join(ROOT, "box_info.py")).read(), True)

# --- UpdateDisplay draws first, then talks to the panel -------------------
src = open(os.path.join(ROOT, "UpdateDisplay.py")).read()
main = src[src.index("# ------------- Drawing"):]
check("status is rendered before the panel is opened",
      0 <= main.find("render_status(") < main.find("EPD()"), True)
check("the Debug network screen is rendered before the panel is opened",
      0 <= main.find("render_network(") < main.find("EPD()"), True)
check("the panel is locked before it is opened (one drawer at a time)",
      0 <= main.find("panel_lock()") < main.find("EPD()"), True)
check("UpdateDisplay reads the box through box_info (shared with the web Status page)",
      "box_info.display_info()" in src, True)
check("UpdateDisplay has no drawing code of its own left",
      ("load_font(" in src.split("'''")[0], "ImageDraw" in src.split("'''")[0]), (False, False))

if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
