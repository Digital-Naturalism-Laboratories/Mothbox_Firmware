#!/usr/bin/python3
"""
The phone-config web server must serve only its allowlist, refuse any save that
would break the firmware, keep stored secrets out of GET responses, and never
leave a stray .tmp file on the boot partition.

Starts the real server on a free port against a temp copy of the shipped
mothbox_custom_Unified folder.

    python3 webapp/tests/test_web_config.py
"""
import os, sys, time, shutil, tempfile, threading, urllib.request, urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # Mothbox_Unified/webapp
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(ROOT))                                   # Mothbox_Unified (net_info ...)
import web_config as wc

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

SRC = os.path.join(ROOT, "..", "..", "mothbox_custom_Unified")
tmp = tempfile.mkdtemp()
cust, state = os.path.join(tmp, "custom"), os.path.join(tmp, "state")
os.makedirs(cust)
for n in ("camera_settings.csv", "mothbox_settings.csv", "camera_settings_editor.html",
          "mothbox_settings_editor.html", "timezone_list.txt"):
    shutil.copy(os.path.join(SRC, n), cust)

import photo_browser
from PIL import Image
pdir = os.path.join(tmp, "photos"); NIGHT = "luna_2025-06-10"; PH = "luna_2025-06-10T21-30-00-05-00.jpg"
os.makedirs(os.path.join(pdir, NIGHT))
Image.new("RGB", (3000, 2000), (10, 200, 10)).save(os.path.join(pdir, NIGHT, PH), "JPEG")
import log_browser
ldir = os.path.join(tmp, "logs"); os.makedirs(ldir)
open(os.path.join(ldir, "Scheduler_log.txt"), "w").write("boot <ok> & \"fine\"\nmode DEBUG\n")
open(os.path.join(ldir, "Big_log.txt"), "w").write("".join(f"line {i:06d}\n" for i in range(30000)))     # ~360 KB
import take_test_photo
# A stand-in for TakePhoto.py: waits a moment, writes a photo into the night folder, prints what the real one prints.
fake_cam = os.path.join(tmp, "fake_takephoto.py")
open(fake_cam, "w").write(f'''import sys, time, os
from PIL import Image
if os.path.exists("{os.path.join(tmp, 'cam_fails')}"):
    print("[TakePhoto] a previous photo is still in progress -- skipping this cycle"); sys.exit(0)
time.sleep(0.8)
p = "{pdir}/{NIGHT}/luna_2025-06-10T23-15-00-05-00.jpg"
Image.new("RGB", (1200, 800), (30, 60, 200)).save(p, "JPEG")
print("Image saved to " + p)
''')
debug_mode = [True]
clock_calls = []
lights_off_calls = []
cam = take_test_photo.TestPhoto(script=fake_cam, log_path=os.path.join(ldir, "TestPhoto_log.txt"),
                                allowed=lambda: (True, "") if debug_mode[0] else (False, "Test photos only work in Debug mode. This box is in Active mode."),
                                lights_off=lambda: lights_off_calls.append(1),
                                photo_roots=(pdir,), running=lambda: False, state_dir=state, pgs_ok=lambda: True,
                                camera_csv=os.path.join(cust, "camera_settings.csv"))
import light_test
class FakeBoard:
    def __init__(self): self.on = set()
    def test_lights(self): return [("A1", "Attract A1"), ("A2", "Attract A2"), ("A3", "Attract A3"), ("EXT", "External attractor"), ("FLASH", "Photo flash")]
    def light_is_on(self, k): return k in self.on
    def light_set(self, k, on): (self.on.add if on else self.on.discard)(k)
    def all_lights_off(self): self.on.clear()
    PARTY_STEP_S = 0.01
    def party(self, step_s, stop, sleep=time.sleep):           # mothbox_hw.party's loop, without the pins
        self.party_steps = 0
        try:
            while not stop():
                self.party_steps += 1; self.on = {"FLASH"} if self.party_steps % 2 else {"A1", "A2"}
                sleep(step_s() if callable(step_s) else step_s)
        finally:
            self.on.clear()
board = FakeBoard()
lights_test = light_test.LightTest(hw=board, allowed=lambda: (True, "") if debug_mode[0] else (False, "The light test only works in Debug mode."),
                                   busy=lambda: cam.status()["state"] == "running")
import power as power_mod
power_calls = []
pw = power_mod.Power(busy=lambda: "", expanding=lambda: False, eeprom_pending=lambda: False,
                     lights_off=lambda: power_calls.append("lights off"), set_state=lambda: power_calls.append("state"),
                     display=lambda t, l: power_calls.append(("display", t)), run=lambda cmd: power_calls.append(cmd),
                     sleep=lambda s: None, wake=lambda: None, before=lambda: power_calls.append("show stop"))
import box_status
box_status.read_sensors = lambda: dict(at=time.time(), lux=4.0, temps=[], v5=5.1, throttled=None, lights_on=[])   # no real sensors here
server = wc.make_server(wc.Store(cust, state), 0, host="127.0.0.1", photos=photo_browser.Photos([pdir], os.path.join(tmp, "thumbs")),
                        logs=log_browser.Logs(ldir), testphoto=cam, lighttest=lights_test, power=pw,
                        set_clock=lambda ms, state_dir=None: (clock_calls.append(ms) or (True, "The box's clock is set to this phone's time.")))
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{port}"

def req(method, path, body=None):
    r = urllib.request.Request(BASE + path, data=body, method=method)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")

def on_disk(name):
    with open(os.path.join(cust, name), encoding="utf-8") as f:
        return f.read()

# --- GET allowlist
check("home page", req("GET", "/")[0], 200)
check("home title has no name before the box has one (never 'customName')", "customName" in req("GET", "/")[1], False)
os.makedirs(state, exist_ok=True)
with open(os.path.join(state, "name.txt"), "w") as f: f.write("name=GreenMothLuna\n")
check("home title shows the box's real name from name.txt", "<h1>Mothbox GreenMothLuna</h1>" in req("GET", "/")[1], True)
check("home links to both editors", all(l in req("GET", "/")[1] for l in
      ("/mothbox_settings_editor.html", "/camera_settings_editor.html")), True)
os.makedirs(state, exist_ok=True)
with open(os.path.join(state, "name.txt"), "w") as f: f.write("name=TestMoth\n")
st_code, st_html = req("GET", "/status")
check("status page", st_code, 200)
check("status page shows the box name and the sections", all(w in st_html for w in ("TestMoth", "Schedule", "Storage", "Network")), True)
check("status page shows the sensors, the clock and the hardware (what Diagnostics records)",
      all(w in st_html for w in ("Sensors", "4 lux", "Pi 5 V input", "Clock chip", "Hardware and GPS")), True)
check("status page links home", 'href="/"' in st_html, True)
check("home links to the status page", "/status" in req("GET", "/")[1], True)
import json as _json
sj = _json.loads(req("GET", "/status.json")[1])
check("status JSON has the name, alerts and sections", (sj["name"], isinstance(sj["alerts"], list), len(sj["sections"]) >= 5), ("TestMoth", True, True))
# --- photos
check("home links to the photos", "/photos" in req("GET", "/")[1], True)
c, h = req("GET", "/photos")
check("nights page lists the night with its count", (c, NIGHT in h, "1 photo<" in h), (200, True, True))
c, h = req("GET", "/photos/" + NIGHT)
check("night page has a thumbnail linking to the viewer", (c, f"/img/thumb/{NIGHT}/{PH}" in h, f"/photos/{NIGHT}/{PH}" in h), (200, True, True))
c, h = req("GET", f"/photos/{NIGHT}/{PH}")
check("viewer shows the preview and offers the download", (c, f"/img/view/{NIGHT}/{PH}" in h, f"/img/download/{NIGHT}/{PH}" in h, "21:30:00" in h), (200, True, True, True))
import http.client as _hc
def rawget(path):
    c = _hc.HTTPConnection("127.0.0.1", port, timeout=5); c.request("GET", path); r = c.getresponse()
    body = r.read(); hd = {k.lower(): v for k, v in r.getheaders()}; c.close(); return r.status, body, hd
c, body, hd = rawget(f"/img/thumb/{NIGHT}/{PH}")
check("thumbnail is a small JPEG that may be cached", (c, hd["content-type"], body[:2], len(body) < 20000, "max-age" in hd["cache-control"]), (200, "image/jpeg", b"\xff\xd8", True, True))
c, body, hd = rawget(f"/img/view/{NIGHT}/{PH}")
check("preview", (c, hd["content-type"]), (200, "image/jpeg"))
c, body, hd = rawget(f"/img/full/{NIGHT}/{PH}")
check("full size is the original file, shown in the browser", (c, body == open(os.path.join(pdir, NIGHT, PH), "rb").read(), "content-disposition" in hd), (200, True, False))
c, body, hd = rawget(f"/img/download/{NIGHT}/{PH}")
check("download is the original file, marked as a download", (c, len(body) == int(hd["content-length"]), hd["content-disposition"]), (200, True, f'attachment; filename="{PH}"'))
for bad in ("/photos/nope", f"/photos/{NIGHT}/nope.jpg", f"/img/thumb/{NIGHT}/nope.jpg", f"/img/huge/{NIGHT}/{PH}", f"/img/full/{NIGHT}",
            "/img/full/..%2F..%2Fetc/passwd", f"/img/full/{NIGHT}/..%2F..%2F..%2Fetc%2Fpasswd", f"/img/full/%2e%2e/{NIGHT}/{PH}",
            f"/photos/{NIGHT}/{PH}/extra", "/photos/..", "/photos/../status"):
    check(f"GET {bad} is 404", rawget(bad)[0], 404)
check("photos are GET only", req("PUT", f"/img/full/{NIGHT}/{PH}", b"x")[0], 404)
# --- logs
check("home links to the logs", "/logs" in req("GET", "/")[1], True)
c, h = req("GET", "/logs")
check("log list names the files", (c, "Scheduler_log.txt" in h, "Big_log.txt" in h), (200, True, True))
c, h = req("GET", "/logs/Scheduler_log.txt")
check("a small log is shown whole, and escaped", (c, "boot &lt;ok&gt; &amp; &quot;fine&quot;" in h or "boot &lt;ok&gt; &amp; \"fine\"" in h, "<ok>" in h, "The whole file" in h), (200, True, False, True))
c, h = req("GET", "/logs/Big_log.txt")
check("a big log shows the end, with a way to see earlier lines", (c, "line 029999" in h, "line 000000" in h, "?kb=400" in h, "Showing the last" in h), (200, True, False, True, True))
c, h = req("GET", "/logs/Big_log.txt?kb=999999")
check("asking for too much is capped, not an error", (c, "line 029999" in h), (200, True))
check("a bad kb falls back", req("GET", "/logs/Big_log.txt?kb=abc")[0], 200)
c, body, hd = rawget("/logs/Big_log.txt/download")
check("download is the whole file, marked as a download", (c, len(body), hd["content-disposition"]), (200, 30000 * 12, 'attachment; filename="Big_log.txt"'))
for bad in ("/logs/nope", "/logs/..", "/logs/..%2F..%2Fetc%2Fpasswd", "/logs/%2e%2e/status", "/logs/Big_log.txt/other", "/logs/Big_log.txt/download/x", "/logsx"):
    check(f"GET {bad} is 404", rawget(bad)[0], 404)
check("logs are GET only", req("PUT", "/logs/Big_log.txt", b"x")[0], 404)
# --- test photo
def rawpost(path):
    c = _hc.HTTPConnection("127.0.0.1", port, timeout=5); c.request("POST", path, body=b"", headers={"Content-Length": "0"}); r = c.getresponse()
    body = r.read(); hd = {k.lower(): v for k, v in r.getheaders()}; c.close(); return r.status, body, hd
check("home links to the test photo", "/testphoto" in req("GET", "/")[1], True)
c, h = req("GET", "/testphoto")
check("idle page has the button and warns first that the lights switch on", (c, 'action="/testphoto"' in h, "lights switch on during the photo" in h, "refresh" in h), (200, True, True, False))
check("..and describes what happens, step by step", h.count("<li>"), 3)
check("..and, never calibrated yet, says this photo re-focuses first", ("re-focuses and re-measures the light" in h, "saved focus and exposure" in h), (True, False))
cam_csv_path = os.path.join(cust, "camera_settings.csv")
saved_csv = open(cam_csv_path).read() if os.path.exists(cam_csv_path) else None
open(cam_csv_path, "w").write("SETTING,VALUE,DETAILS\\nAutoCalibration,0,x\\n".replace("\\n", "\n"))
c, h_off = req("GET", "/testphoto")
check("with AutoCalibration off the page says the saved focus is kept, and does not promise a re-focus",
      ("saved focus and exposure" in h_off, "re-focuses and re-measures the light" in h_off), (True, False))
if saved_csv is None: os.remove(cam_csv_path)
else: open(cam_csv_path, "w").write(saved_csv)
c, body, hd = rawget("/testphoto")
check("GET alone never starts a photo", cam.status()["state"], "idle")
code, _, hd = rawpost("/testphoto")
check("the button starts it and returns to the page", (code, hd.get("location")), (303, "/testphoto"))
c, h = req("GET", "/testphoto")
check("while running the page refreshes itself and warns about the lights", (c, 'http-equiv="refresh"' in h, "The lights may be on" in h), (200, True, True))
check("a second press does not start another", rawpost("/testphoto")[0], 303)
end = time.time() + 10
while cam.status()["state"] == "running" and time.time() < end: time.sleep(0.1)
c, h = req("GET", "/testphoto")
night_ph = "luna_2025-06-10T23-15-00-05-00.jpg"
check("when done the page shows the photo, links the full size, and offers the types again", (c, f"/img/view/{NIGHT}/{night_ph}" in h, f"/photos/{NIGHT}/{night_ph}" in h, 'name="kind"' in h, "refresh" in h), (200, True, True, True, False))
check("..and the new photo is in the Photos list", night_ph in req("GET", "/photos/" + NIGHT)[1], True)
c, body, hd = rawget(f"/img/thumb/{NIGHT}/{night_ph}")
check("..with a working thumbnail", (c, body[:2]), (200, b"\xff\xd8"))
open(os.path.join(tmp, "cam_fails"), "w").write("x")
rawpost("/testphoto")
while cam.status()["state"] == "running" and time.time() < end + 10: time.sleep(0.1)
c, h = req("GET", "/testphoto")
check("a failure is explained, with a way to retry and the log", (c, "busy with another photo" in h, "Try again" in h, "/logs/TestPhoto_log.txt" in h), (200, True, True, True))
check("the test's log appears in the Logs pages", "TestPhoto_log.txt" in req("GET", "/logs")[1], True)
os.remove(os.path.join(tmp, "cam_fails"))
check("the lights were switched off after each of the two photos", len(lights_off_calls), 2)
debug_mode[0] = False
c, h = req("GET", "/testphoto")
check("outside Debug mode the page explains, with no button", (c, "only work in Debug mode" in h, 'action="/testphoto"' in h), (200, True, False))
before = len(lights_off_calls)
rawpost("/testphoto")
check("..and pressing anyway (a stale page) starts nothing", (cam.status()["state"], len(lights_off_calls)), ("failed", before))
debug_mode[0] = True

# --- the look: header with the box name, breadcrumbs, a colour per section, home-screen icons
c, h = req("GET", "/photos/" + NIGHT)
check("every page has the header bar with the moth and the box name", ('class="bar"' in h, "/static/moth.png" in h, "TestMoth" in h), (True, True, True))
check("breadcrumbs: Home > Photos > the night", ('href="/">Home</a>' in h, 'href="/photos">Photos</a>' in h, f"<b>{NIGHT}</b>" in h), (True, True, True))
check("the photos pages have their own colour", wc.SECTIONS["photos"][2] in h and wc.SECTIONS["status"][2] not in h.split("<style>")[0], True)
check("the home page groups its cards", all(g in req("GET", "/")[1] for g in ("Basic Setup", "Advanced Setup", "Check", "See Activity")), True)
for icon in ("/static/moth.png", "/static/icon-192.png", "/static/icon-512.png", "/apple-touch-icon.png"):
    c, body, hd = rawget(icon)
    check(f"icon {icon} is a PNG", (c, hd["content-type"], body[:4]), (200, "image/png", b"\x89PNG"))
c, body, hd = rawget("/manifest.webmanifest")
man = _json.loads(body)
check("the manifest names the box and points at the icons", (c, man["name"], man["start_url"], len(man["icons"])), (200, "Mothbox TestMoth", "/", 2))
check("pages link the manifest and the touch icon", all(x in req("GET", "/")[1] for x in ('rel="manifest"', 'rel="apple-touch-icon"')), True)
check("only the listed icons are served", (rawget("/static/../web_config.py")[0], rawget("/static/nope.png")[0]), (404, 404))

# --- the light test
check("home links to the light test", "/lights" in req("GET", "/")[1], True)
c, h = req("GET", "/lights")
light_forms = [x.split('"')[0] for x in h.split('action="/lights/')[1:]]
check("light page has one button per light, all off", (c, len([f for f in light_forms if not f.startswith("party") and f != "off"]), "Attract A1" in h, "Photo flash" in h, 'class="uv on"' in h), (200, 5, True, True, False))
check("..and Party Mode's controls", sorted(f for f in light_forms if f.startswith("party")),
      ["party/faster", "party/forever-on", "party/slower", "party/start"])
check("GET never switches anything", board.on, set())
code, _, hd = rawpost("/lights/A2")
check("a press switches that light and returns to the page", (code, hd.get("location"), board.on), (303, "/lights", {"A2"}))
c, h = req("GET", "/lights")
check("..and the page shows it lit, with the auto-off countdown and a refresh", ('class="uv on"' in h, "switches off by itself" in h, 'http-equiv="refresh"' in h), (True, True, True))
rawpost("/lights/FLASH")
check("the flash is a light like the others", board.on, {"A2", "FLASH"})
rawpost("/lights/off")
check("All off", board.on, set())
check("an unknown light changes nothing", (rawpost("/lights/..%2Fetc")[0], board.on), (303, set()))
debug_mode[0] = False
c, h = req("GET", "/lights")
check("outside Debug mode the page explains, with no buttons", ("only works in Debug mode" in h, 'action="/lights/' in h), (True, False))
rawpost("/lights/A1")
check("..and a press from a stale page switches nothing", board.on, set())
debug_mode[0] = True

# --- the clock
check("home links to the clock page", "/clock" in req("GET", "/")[1], True)
check("home carries the box's time for the browser to compare (banner hidden until it differs)",
      ('id="clockwarn"' in req("GET", "/")[1], 'data-box="' in req("GET", "/")[1], 'id="clockwarn" class="card" hidden' in req("GET", "/")[1]), (True, True, True))
hp = req("GET", "/")[1]
check("hidden really hides (a.card's display:block would otherwise show the clock card on every visit)",
      "[hidden]{display:none!important}" in hp, True)
check("the clock check runs after the clock card exists (a script in <head> finds nothing)",
      0 <= hp.find('id="clockwarn"') < hp.find("getElementById(\"clockwarn\")") and hp.find("</head>") < hp.find('id="clockwarn"'), True)
c, h = req("GET", "/clock")
check("clock page shows the box's time and the button", (c, 'id="boxt"' in h, 'action="/clock"' in h, "this phone's time" in h), (200, True, True, True))
check("GET never sets the clock", clock_calls, [])
def postform(path, fields):
    body = "&".join(f"{k}={v}" for k, v in fields.items()).encode()
    c = _hc.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("POST", path, body=body, headers={"Content-Length": str(len(body)), "Content-Type": "application/x-www-form-urlencoded"})
    r = c.getresponse(); b = r.read().decode(); c.close(); return r.status, b
c, h = postform("/clock", {"ms": "1800000000000", "off": str(time.localtime().tm_gmtoff // 60), "tz": "Test/Zone"})
check("the button sets the clock from the phone's time and says so", (c, clock_calls, "clock is set" in h), (200, ["1800000000000"], True))
check("same zone as the box: no zone warning", "but the box is set to" in h, False)
c, h = postform("/clock", {"ms": "1800000000000", "off": str(time.localtime().tm_gmtoff // 60 + 60), "tz": "Other/Zone"})
check("a phone in another zone gets a warning (the clock is still set)", ("Other/Zone" in h, "but the box is set to" in h, len(clock_calls)), (True, True, 2))
os.makedirs(state, exist_ok=True)
open(os.path.join(state, "clock_battery.txt"), "w").write("clock_lost=1\nsetting=rechargeable\n")
check("CLOCK LOST: the clock page says so", "CLOCK LOST" in req("GET", "/clock")[1], True)
check("..and the home banner is marked to show", 'data-lost="1"' in req("GET", "/")[1], True)
os.remove(os.path.join(state, "clock_battery.txt"))

# --- the test photo types
c, h = req("GET", "/testphoto")
check("the test photo page lists the six types, the default chosen",
      (h.count('name="kind"'), 'value="normal" required checked' in h, all(f'value="{k}"' in h for k in take_test_photo.KINDS)), (6, True, True))
started = []
real_start = cam.start
cam.start = lambda kind="normal": (started.append(kind) or (True, "Started."))
def postform2(path, fields):
    body = "&".join(f"{k}={v}" for k, v in fields.items()).encode()
    c2 = _hc.HTTPConnection("127.0.0.1", port, timeout=5)
    c2.request("POST", path, body=body, headers={"Content-Length": str(len(body)), "Content-Type": "application/x-www-form-urlencoded"})
    r = c2.getresponse(); b = r.read().decode(); c2.close(); return r.status, b
check("the chosen type is started", (postform2("/testphoto", {"kind": "calibrate"})[0], started), (303, ["calibrate"]))
cam.start = real_start
cam._job = dict(state="done", kind="calibrate", started=time.time(), finished=time.time(), paths=[], message="", output=[],
                results={"calibration": {"kind": "flash", "lens": "6.25", "focus": "about 16 cm", "exposure_us": "500", "gain": "2.5", "af": "Focused"}})
c, h = req("GET", "/testphoto")
check("a calibration shows what it found, and that the box's own photos keep theirs",
      ("Calibration done" in h, "about 16 cm (lens 6.25)" in h, "500 µs" in h, "keep their own calibration" in h), (True, True, True, True))
cam._job = dict(state="failed", kind="pgs", started=time.time(), finished=time.time(), paths=[], output=[],
                message="No pseudo-global photo: missed.", results={"pgs": {"ok": "no", "reason": "missed"}})
check("a failed type says which one", "Pseudo-global shutter photo</b>: No pseudo-global photo" in req("GET", "/testphoto")[1], True)
cam._job = None

# --- Party Mode
c, body, hd = rawpost("/lights/party/start")
time.sleep(0.15)
c, h = req("GET", "/lights")
check("Party Mode starts, the page says so and refreshes", (lights_test.party_running(), "Party Mode running" in h, 'content="5"' in h), (True, True, True))
check("..its lights really cycle", board.party_steps > 2, True)
check("..and stops by itself after a while (it is not set to run until stopped)", "stops by itself in" in h, True)
c, h = req("GET", "/testphoto")
check("no test photo while Party Mode runs", ("Party Mode is running" in h, 'name="kind"' in h), (True, False))
rawpost("/lights/party/faster"); rawpost("/lights/party/faster")
check("faster, twice", lights_test.speed, 4)
rawpost("/lights/party/faster")
check("..and no faster than 4x", lights_test.speed, 4)
for _ in range(6): rawpost("/lights/party/slower")
check("slower: down to a quarter speed", lights_test.speed, 0.25)
rawpost("/lights/party/forever-on")
check("run until stopped", (lights_test.forever, lights_test.party_seconds_left(), "runs until you stop it" in req("GET", "/lights")[1]), (True, None, True))
rawpost("/lights/party/stop")
check("stop: the show ends and every light is off", (lights_test.party_running(), board.on), (False, set()))
rawpost("/lights/party/forever-off")
lights_test.speed = 1

# --- restart and shut down
check("home links to restart / shut down", "/power" in req("GET", "/")[1], True)
c, h = req("GET", "/power")
check("the power page offers both", (c, 'href="/power/restart"' in h, 'href="/power/shutdown"' in h), (200, True, True))
c, h = req("GET", "/power/shutdown")
check("shut down asks first, and says it stays off without a wake-up", (c, 'action="/power/shutdown"' in h, "stays off until" in h, power_calls), (200, True, True, []))
c, h = postform2("/power/shutdown", {})
time.sleep(0.2)
check("yes: the lights go off, the screen says SHUT DOWN, then the box powers off",
      (c, power_calls[:4], power_calls[4], power_calls[-1][1:]),
      (200, ["state", "show stop", "lights off", ("display", "SHUT DOWN")], ["sync"], ["-h", "now"]))
check("..and the page says when it is safe to unplug", "safe to unplug" in h, True)
c, h = postform2("/power/restart", {})
check("a second action while it is going down is refused", (c, "already shutting down" in h), (409, True))
pw.started = None
power_calls.clear()
c, h = postform2("/power/restart", {})
time.sleep(0.2)
check("restart: RESTARTING on the screen, then shutdown -r", (power_calls[3], power_calls[-1][1:], 'url=/' in h), (("display", "RESTARTING"), ["-r", "now"], True))
pw.started = None
check("an unknown power action is 404", (req("GET", "/power/explode")[0], postform2("/power/explode", {})[0]), (404, 404))

def put_settings(text):
    return req("PUT", "/mothbox_settings.csv", text.encode())
base_csv = on_disk("mothbox_settings.csv")
code, msg = put_settings(base_csv.replace("bat_shutoffVolts,9.0,", "bat_shutoffVolts,nine,"))
check("a shutoff voltage that isn't one is refused", (code, "bat_shutoffVolts must be a voltage" in msg), (400, True))
code, msg = put_settings(base_csv.replace("bat_shutoffVolts,9.0,", "bat_shutoffVolts,11.8,"))
check("a good one is saved", (code, "bat_shutoffVolts,11.8," in on_disk("mothbox_settings.csv")), (200, True))
code, msg = put_settings(base_csv.replace("WEB_CONFIG,DEBUG,", "WEB_CONFIG,SOMETIMES,"))
check("a WEB_CONFIG the firmware doesn't know is refused, with the choices", (code, "OFF, DEBUG or DEBUG_HIPOWER" in msg), (400, True))
code, msg = put_settings(base_csv.replace("WEB_CONFIG,DEBUG,", "WEB_CONFIG,DEBUG_HIPOWER,"))
check("DEBUG_HIPOWER is saved", (code, "WEB_CONFIG,DEBUG_HIPOWER," in on_disk("mothbox_settings.csv")), (200, True))
put_settings(base_csv)
check("status page never shows a secret", "hunter2" in st_html + req("GET", "/status.json")[1], False)
check("camera editor served", req("GET", "/camera_settings_editor.html")[0], 200)
check("settings editor served", req("GET", "/mothbox_settings_editor.html")[0], 200)
check("camera csv served", req("GET", "/camera_settings.csv")[1], on_disk("camera_settings.csv"))
for bad in ("/timezone_list.txt", "/../etc/passwd", "/%2e%2e/etc/passwd", "/system/controls/softwareversion.txt", "/nope"):
    check(f"GET {bad} is 404", req("GET", bad)[0], 404)
check("PUT to a non-config path is 404", req("PUT", "/timezone_list.txt", b"x")[0], 404)

# --- secrets never leave the box
settings = on_disk("mothbox_settings.csv")
secret_rows = settings.replace("cloud_password,,", "cloud_password,hunter2,").replace("cloud_api_secret,,", "cloud_api_secret,topsecret,")
with open(os.path.join(cust, "mothbox_settings.csv"), "w", encoding="utf-8", newline="") as f:
    f.write(secret_rows)
got = req("GET", "/mothbox_settings.csv")[1]
check("GET hides cloud_password", "hunter2" in got, False)
check("GET hides cloud_api_secret", "topsecret" in got, False)
check("GET shows a placeholder", wc.PLACEHOLDER in got, True)
check("GET leaves non-secrets alone", "cloud_service," in got and "runtime," in got, True)

# --- saving: the editor sends back what it was given, placeholders and all
check("PUT unchanged (masked) file", req("PUT", "/mothbox_settings.csv", got.encode())[0], 200)
after = on_disk("mothbox_settings.csv")
check("stored secret survives a masked save", "hunter2" in after and "topsecret" in after, True)
check("placeholder is never written to disk", wc.PLACEHOLDER in after, False)
changed = got.replace("cloud_password,********", "cloud_password,newpass")
check("PUT with a new secret", req("PUT", "/mothbox_settings.csv", changed.encode())[0], 200)
check("new secret is stored", "newpass" in on_disk("mothbox_settings.csv"), True)
check("backup of the previous file kept",
      os.path.exists(os.path.join(state, "web_backup", "mothbox_settings.csv.prev")), True)

# --- saving: refusals leave the file untouched
before = on_disk("camera_settings.csv")
good_cam = before
code, msg = req("PUT", "/camera_settings.csv", b"A,B,C\nx,1,y\n")
check("bad header refused", code, 400)
code, msg = req("PUT", "/camera_settings.csv", good_cam.replace("AfMode, 0,", "AfMode,banana,").encode())
check("non-numeric camera value refused", (code, "AfMode" in msg), (400, True))
code, msg = req("PUT", "/camera_settings.csv", b"SETTING,VALUE,DETAILS\n")
check("empty file refused", code, 400)
code, msg = req("PUT", "/camera_settings.csv", b"x" * (wc.MAX_BODY + 1))
check("oversized body refused", code, 413)
bad_tz = on_disk("mothbox_settings.csv").replace("timezone,", "timezone,Mars/Olympus,", 1)
code, msg = req("PUT", "/mothbox_settings.csv", bad_tz.encode())
check("unknown timezone refused", (code, "timezone" in msg.lower()), (400, True))
check("refused saves changed nothing", on_disk("camera_settings.csv"), before)

# --- a good camera save, CRLF + BOM like Excel writes
excel = ("﻿" + good_cam.replace("\n", "\r\n")).encode("utf-8")
check("Excel-style file accepted", req("PUT", "/camera_settings.csv", excel)[0], 200)
check("saved with plain newlines, no BOM", ("\r" in on_disk("camera_settings.csv"), on_disk("camera_settings.csv").startswith("﻿")), (False, False))
check("VerticalFlip auto accepted", "VerticalFlip,auto" in on_disk("camera_settings.csv"), True)

# =====================================================================
# PIN: optional, off by default, set and changed from the web app
# =====================================================================
import http.client, urllib.parse, re

def raw(method, path, body=None, cookie=None, form=None, host=None):
    """Like req(), but no redirects followed, cookies by hand, headers returned."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {}
    if cookie: h["Cookie"] = cookie
    if host: h["Host"] = host
    if form is not None:
        body = urllib.parse.urlencode(form).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read().decode("utf-8")
    hdrs = {k.lower(): v for k, v in r.getheaders()}
    c.close()
    return r.status, data, hdrs

def cookie_of(hdrs):
    m = re.match(r"(mb_session=[^;]*)", hdrs.get("set-cookie", ""))
    return m.group(1) if m else None

check("PIN is off by default: pages open", raw("GET", "/mothbox_settings_editor.html")[0], 200)
check("PIN off: /login just goes home", raw("GET", "/login")[0:1] + (raw("GET", "/login")[2].get("location"),), (303, "/"))
check("PIN off: PIN page offers to set one", "Set a PIN" in raw("GET", "/pin")[1] or "No PIN is set" in raw("GET", "/pin")[1], True)

# --- setting a PIN (nobody is signed in, none is needed yet)
code, body, h = raw("POST", "/pin", form={"new": "12", "again": "12"})
check("a 2-digit PIN is refused", code, 400)
code, body, h = raw("POST", "/pin", form={"new": "1234", "again": "9999"})
check("mismatched PINs refused", code, 400)
code, body, h = raw("POST", "/pin", form={"new": "12ab", "again": "12ab"})
check("non-digit PIN refused", code, 400)
code, body, h = raw("POST", "/pin", form={"new": "", "again": ""})
check("blank new PIN refused when none is set", code, 400)
check("nothing was written by the refusals", "web_pin,1" in on_disk("mothbox_settings.csv"), False)
code, body, h = raw("POST", "/pin", form={"new": "4821", "again": "4821"})
check("setting a PIN works", code, 200)
mine = cookie_of(h)
check("and signs the setter in", mine is not None, True)
check("PIN stored in the settings file", "web_pin,4821," in on_disk("mothbox_settings.csv"), True)
check("the stored row keeps its explanation", "Blank = no PIN" in on_disk("mothbox_settings.csv"), True)
check("still no .tmp litter", [n for n in os.listdir(cust) if n.endswith(".tmp")], [])

# --- with a PIN, everything asks first
code, body, h = raw("GET", "/")
check("home redirects to sign in", (code, h.get("location")), (303, "/login?next=/"))
code, body, h = raw("GET", "/camera_settings_editor.html")
check("editor page redirects to sign in, remembering where", (code, h.get("location")), (303, "/login?next=/camera_settings_editor.html"))
check("status page redirects to sign in", (raw("GET", "/status")[0], raw("GET", "/status")[2].get("location")), (303, "/login?next=/status"))
check("photo pages redirect to sign in, remembering where", (raw("GET", "/photos/" + NIGHT)[0], raw("GET", "/photos/" + NIGHT)[2].get("location")), (303, "/login?next=/photos/" + NIGHT))
check("photo images are refused without sign-in", [raw("GET", p)[0] for p in (f"/img/thumb/{NIGHT}/{PH}", f"/img/full/{NIGHT}/{PH}", f"/img/download/{NIGHT}/{PH}")], [401, 401, 401])
check("log pages redirect to sign in", (raw("GET", "/logs")[0], raw("GET", "/logs/Big_log.txt")[2].get("location")), (303, "/login?next=/logs/Big_log.txt"))
check("log download is not given without sign-in", raw("GET", "/logs/Big_log.txt/download")[0] in (303, 401), True)
check("test photo page redirects to sign in", (raw("GET", "/testphoto")[0], raw("GET", "/testphoto")[2].get("location")), (303, "/login?next=/testphoto"))
check("the button does nothing without sign-in", (raw("POST", "/testphoto")[0], cam.status()["state"] == "running"), (401, False))
check("status JSON is refused without sign-in", raw("GET", "/status.json")[0], 401)
check("CSV GET is 401", raw("GET", "/mothbox_settings.csv")[0], 401)
check("CSV PUT is 401", raw("PUT", "/camera_settings.csv", body=good_cam.encode())[0], 401)
check("PIN POST needs sign in", raw("POST", "/pin", form={"current": "4821", "new": "", "again": ""})[0], 303)
check("login page shows", raw("GET", "/login?next=/pin")[0], 200)
check("a forged cookie does nothing", raw("GET", "/mothbox_settings.csv", cookie="mb_session=abc")[0], 401)

# --- signing in
code, body, h = raw("POST", "/login", form={"pin": "0000", "next": "/"})
check("wrong PIN", (code, cookie_of(h)), (401, None))
code, body, h = raw("POST", "/login", form={"pin": "4821", "next": "/camera_settings_editor.html"})
phone = cookie_of(h)
check("right PIN signs in and goes to the page asked for", (code, h.get("location"), phone is not None), (303, "/camera_settings_editor.html", True))
check("cookie is HttpOnly + SameSite", ("HttpOnly" in h["set-cookie"], "SameSite=Strict" in h["set-cookie"]), (True, True))
code, body, h = raw("POST", "/login", form={"pin": "4821", "next": "http://evil.example/"})
check("login never redirects off the box", h.get("location"), "/")
check("signed in: editor page", raw("GET", "/camera_settings_editor.html", cookie=phone)[0], 200)
check("signed in: CSV read", raw("GET", "/camera_settings.csv", cookie=phone)[0], 200)
check("signed in: CSV save", raw("PUT", "/camera_settings.csv", body=good_cam.encode(), cookie=phone)[0], 200)
check("PIN is masked in the settings GET", "4821" in raw("GET", "/mothbox_settings.csv", cookie=phone)[1], False)

# --- the settings editor can never change the PIN
cur = raw("GET", "/mothbox_settings.csv", cookie=phone)[1]
check("saving the masked file keeps the PIN", raw("PUT", "/mothbox_settings.csv", body=cur.encode(), cookie=phone)[0], 200)
check("  ...still 4821", "web_pin,4821," in on_disk("mothbox_settings.csv"), True)
tampered = cur.replace("web_pin,********", "web_pin,1111")
raw("PUT", "/mothbox_settings.csv", body=tampered.encode(), cookie=phone)
check("an editor-sent PIN value is ignored", "web_pin,4821," in on_disk("mothbox_settings.csv"), True)
without = "\n".join(l for l in cur.split("\n") if not l.startswith("web_pin,"))
raw("PUT", "/mothbox_settings.csv", body=without.encode(), cookie=phone)
check("a file without the web_pin row (Stock settings) keeps the PIN", "web_pin,4821," in on_disk("mothbox_settings.csv"), True)
check("exactly one web_pin row", on_disk("mothbox_settings.csv").count("\nweb_pin,"), 1)

# --- changing the PIN
code, body, h = raw("POST", "/pin", cookie=phone, form={"current": "0000", "new": "5555", "again": "5555"})
check("changing needs the CURRENT PIN", (code, "web_pin,4821," in on_disk("mothbox_settings.csv")), (400, True))
other = cookie_of(raw("POST", "/login", form={"pin": "4821", "next": "/"})[2])
code, body, h = raw("POST", "/pin", cookie=phone, form={"current": "4821", "new": "5555", "again": "5555"})
fresh = cookie_of(h)
check("change succeeds", (code, "web_pin,5555," in on_disk("mothbox_settings.csv")), (200, True))
check("the changer stays signed in", raw("GET", "/camera_settings.csv", cookie=fresh)[0], 200)
check("other signed-in phones are signed out", raw("GET", "/camera_settings.csv", cookie=other)[0], 401)
check("the old session is dead", raw("GET", "/camera_settings.csv", cookie=phone)[0], 401)

# --- brute force: wrong tries lock everyone out for a minute
t = [1000.0]
srv_auth = wc.Auth(wc.Store(cust, state), clock=lambda: t[0])
res = [srv_auth.check_pin("0000") for _ in range(wc.MAX_FAILS)]
check("wrong tries are counted", res, ["wrong"] * wc.MAX_FAILS)
check("then locked, even for the right PIN", srv_auth.check_pin("5555"), "locked")
t[0] += wc.FAIL_WINDOW_S + 1
check("lock lifts after the window", srv_auth.check_pin("5555"), "ok")
for _ in range(wc.MAX_FAILS):
    raw("POST", "/login", form={"pin": "0000", "next": "/"})
check("over HTTP: locked login says 429", raw("POST", "/login", form={"pin": "5555", "next": "/"})[0], 429)

# --- sign out, and turning the PIN off
# The lockout above is still counting on this server, so carry on with a fresh server (and a fresh Auth).
server.shutdown()
server = wc.make_server(wc.Store(cust, state), 0, host="127.0.0.1")
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
code, body, h = raw("POST", "/login", form={"pin": "5555", "next": "/"})
mine = cookie_of(h)
code, body, h = raw("POST", "/logout", cookie=mine, form={})
check("sign out kills the session", (code, raw("GET", "/camera_settings.csv", cookie=mine)[0]), (303, 401))
mine = cookie_of(raw("POST", "/login", form={"pin": "5555", "next": "/"})[2])
code, body, h = raw("POST", "/pin", cookie=mine, form={"current": "5555", "new": "", "again": ""})
check("blank new PIN turns it off", (code, "web_pin,," in on_disk("mothbox_settings.csv")), (200, True))
check("off again: pages open without sign-in", raw("GET", "/mothbox_settings_editor.html")[0], 200)

# --- forgotten PIN: editing the file on the SD card is the reset
raw("POST", "/pin", form={"new": "7777", "again": "7777"})
check("PIN on again", raw("GET", "/mothbox_settings.csv")[0], 401)
with open(os.path.join(cust, "mothbox_settings.csv"), encoding="utf-8") as f:
    txt = f.read()
with open(os.path.join(cust, "mothbox_settings.csv"), "w", encoding="utf-8", newline="") as f:
    f.write(txt.replace("web_pin,7777,", "web_pin,,"))
check("clearing web_pin on the card removes the PIN, no restart needed", raw("GET", "/mothbox_settings.csv")[0], 200)

# The phone's "is there internet?" checks get no special handling: plain 404, and a stray host name is not redirected
check("a phone's internet check is a plain 404", (raw("GET", "/generate_204")[0], raw("GET", "/hotspot-detect.html")[0]), (404, 404))
check("a request for another host name is not redirected", raw("GET", "/", host="www.example.com")[0] in (200, 401), True)
raw("POST", "/pin", form={"new": "1357", "again": "1357"})
check("...and the app still asks for the PIN", raw("GET", "/mothbox_settings.csv")[0], 401)
with open(os.path.join(cust, "mothbox_settings.csv"), encoding="utf-8") as f:
    txt = f.read()
with open(os.path.join(cust, "mothbox_settings.csv"), "w", encoding="utf-8", newline="") as f:
    f.write(txt.replace("web_pin,1357,", "web_pin,,"))

# --- no litter on the boot partition
check("no stray .tmp files", [n for n in os.listdir(cust) if n.endswith(".tmp")], [])

server.shutdown()
shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
