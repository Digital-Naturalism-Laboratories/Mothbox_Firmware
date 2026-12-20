#!/usr/bin/python3
"""
The web app's Test photo runs TakePhoto.py as a separate process (Debug mode only). It must stay out of
the photo pipeline: TakePhoto is run with no flags, the files it and the Scheduler keep (last photo time,
last calibration, settings) are only READ, never written, and afterwards the lights are off and only one
job runs at a time. Real child processes are used, with small fake scripts standing in for TakePhoto.

    python3 webapp/tests/test_take_test_photo.py
"""
import os, sys, shutil, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # Mothbox_Unified/webapp
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(ROOT))                                   # Mothbox_Unified
import take_test_photo as ttp

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

tmp = tempfile.mkdtemp()
photos = os.path.join(tmp, "photos"); NIGHT = os.path.join(photos, "luna_2025-06-10"); os.makedirs(NIGHT)
state = os.path.join(tmp, "state"); os.makedirs(state)
log = os.path.join(tmp, "logs", "TestPhoto_log.txt")
cam_csv = os.path.join(tmp, "camera_settings.csv")
argv_seen = os.path.join(tmp, "argv_seen.txt")
def set_cam(autocal=1, period=600):
    open(cam_csv, "w").write(f"SETTING,VALUE,DETAILS\nAutoCalibration,{autocal},x\nAutoCalibrationPeriod,{period},x\n")
set_cam()
def put(name, text):
    open(os.path.join(state, name), "w").write(text)

def script(name, body):
    p = os.path.join(tmp, name); open(p, "w").write(body); return p

OK = script("ok.py", f'''
import sys, time
open({argv_seen!r}, "w").write(repr(sys.argv[1:]))
time.sleep(0.3)
p = {NIGHT!r} + "/luna_2025-06-10T21-30-00-05-00.jpg"
open(p, "wb").write(b"jpg")
print("Image saved to " + p, flush=True)''')
HDR = script("hdr.py", f'''
for i in range(3):
    p = {NIGHT!r} + f"/luna_2025-06-10T22-00-00-05-00_HDR{{i}}.jpg"; open(p, "wb").write(b"x"); print("Image saved to " + p)''')
SILENT = script("silent.py", f'open({NIGHT!r} + "/luna_2025-06-10T23-00-00-05-00.jpg", "wb").write(b"x")\nprint("done, said nothing about it")')
BUSY = script("busy.py", 'print("[TakePhoto] a previous photo is still in progress -- skipping this cycle")')
FULL = script("full.py", 'print("not enough space to take more photos")')
NOCAM = script("nocam.py", 'print("[TakePhoto] camera unavailable (Camera __init__ sequence did not complete) -- skipping")')
NOTDUE = script("notdue.py", 'print("Photo not due yet (interval=5 min). Skipping.")')
CRASH = script("crash.py", 'print("line before")\nraise RuntimeError("camera exploded")')
HANG = script("hang.py", 'import time, signal, sys\nsignal.signal(signal.SIGTERM, lambda *a: (print("got SIGTERM", flush=True), sys.exit(1)))\nprint("started", flush=True)\ntime.sleep(60)')

lights = []
NOW = [1_800_000_000.0]
def runner(**over):
    kw = dict(log_path=log, allowed=lambda: (True, ""), lights_off=lambda: lights.append(time.time()),
              photo_roots=(photos,), running=lambda: False, camera_csv=cam_csv, state_dir=state, clock=lambda: NOW[0])
    kw.update(over)
    return kw

def clear_photos():
    for f in os.listdir(NIGHT): os.remove(os.path.join(NIGHT, f))

def run(path, **over):
    clear_photos()
    t = ttp.TestPhoto(script=path, **runner(**over))
    ok, msg = t.start()
    end = time.time() + 10
    while t.status()["state"] == "running" and time.time() < end:
        time.sleep(0.05)
    return t, ok, t.status()

def snapshot():
    """Every state file's content and mtime: a test photo must not change any of them."""
    return {n: (open(os.path.join(state, n)).read(), os.stat(os.path.join(state, n)).st_mtime_ns) for n in sorted(os.listdir(state))}

t = ttp.TestPhoto(script=OK, **runner())
check("idle before anything happens", t.status()["state"], "idle")

# --- a photo, run exactly as cron runs it, and the state files left alone
put("last_photo_time.txt", "1700000000"); put("lastcalibration.txt", "lastcalibration=1700000000.0\n")
put("photo_interval.txt", "photo_interval=2\n")
before = snapshot(); lights.clear()
t, ok, st = run(OK)
check("started, then done, with the saved path", (ok, st["state"], st["paths"]), (True, "done", [os.path.join(NIGHT, "luna_2025-06-10T21-30-00-05-00.jpg")]))
check("TakePhoto is run with no flags (as cron runs it)", open(argv_seen).read(), "[]")
check("no state file was written: last photo time, calibration, interval all untouched", snapshot(), before)
check("nothing new appeared in the state folder", sorted(os.listdir(state)), sorted(before))
check("the lights were switched off afterwards, once", len(lights), 1)
check("the log of the test is kept where the Logs pages can show it", os.path.isfile(log), True)

t, ok, st = run(HDR)
check("an HDR set lists every file", [os.path.basename(p) for p in st["paths"]], [f"luna_2025-06-10T22-00-00-05-00_HDR{i}.jpg" for i in range(3)])
t, ok, st = run(SILENT)
check("a photo the log does not name is still found by what appeared in photos/", (st["state"], [os.path.basename(p) for p in st["paths"]]),
      ("done", ["luna_2025-06-10T23-00-00-05-00.jpg"]))

# --- photo_interval: read, never changed. The page says how long to wait instead of a useless button.
put("photo_interval.txt", "photo_interval=5\n"); put("last_photo_time.txt", str(NOW[0] - 60))
check("1 min after a photo with a 5 min interval: wait until 33 s before the 5 min", ttp.photo_wait_s(state, NOW[0]), int((5 - 0.55 - 1) * 60 + 0.999))
t = ttp.TestPhoto(script=OK, **runner())
ok, msg = t.availability()
check("not available while the camera would skip it, with how long to wait", (ok, "Try again in" in msg), (False, True))
before = snapshot(); lights.clear()
ok, msg = t.start()
check("pressing anyway starts nothing, writes nothing, switches nothing", (ok, t.status()["state"], snapshot() == before, len(lights)), (False, "idle", True, 0))
put("last_photo_time.txt", str(NOW[0] - 10 * 60))
check("10 min later it is due", (ttp.photo_wait_s(state, NOW[0]), t.availability()), (0, (True, "")))
put("photo_interval.txt", "photo_interval=1\n"); put("last_photo_time.txt", str(NOW[0] - 5))
check("interval of 1 min: always due (TakePhoto's fast path)", ttp.photo_wait_s(state, NOW[0]), 0)
put("photo_interval.txt", "photo_interval=5\n"); put("last_photo_time.txt", str(NOW[0] + 3600))
check("a last photo stamped in the future (clock moved back) is ignored, as TakePhoto does", ttp.photo_wait_s(state, NOW[0]), 0)
os.remove(os.path.join(state, "last_photo_time.txt"))
check("no photo yet: due", ttp.photo_wait_s(state, NOW[0]), 0)
put("last_photo_time.txt", "junk")
check("junk stamp: treated as due (TakePhoto does the same)", ttp.photo_wait_s(state, NOW[0]), 0)
put("photo_interval.txt", "photo_interval=2\n"); put("last_photo_time.txt", "1700000000")
t, ok, st = run(NOTDUE)
check("if TakePhoto skips it anyway, the page says why", (st["state"], "too recently" in st["message"]), ("failed", True))

# --- calibration: TakePhoto's own rule, only predicted here
put("lastcalibration.txt", f"lastcalibration={NOW[0] - 3600}\n"); set_cam(1, 600)
check("calibration older than the period, AutoCalibration on: it will re-focus", ttp.TestPhoto(**runner()).will_recalibrate(), True)
put("lastcalibration.txt", f"lastcalibration={NOW[0] - 60}\n")
check("calibrated a minute ago: it will not", ttp.TestPhoto(**runner()).will_recalibrate(), False)
put("lastcalibration.txt", f"lastcalibration={NOW[0] - 3600}\n")
for v in ("0", "false", "False", "off", "no"):
    set_cam(v)
    check(f"AutoCalibration '{v}': it will not", ttp.TestPhoto(**runner()).will_recalibrate(), False)
os.remove(cam_csv)
check("no camera settings file: TakePhoto's default (on) applies", ttp.TestPhoto(**runner()).will_recalibrate(), True)
open(cam_csv, "w").write("SETTING,VALUE,DETAILS\nExposureTime,500,x\n")
put("lastcalibration.txt", f"lastcalibration={NOW[0] - 900}\n")
check("no period row: TakePhoto's default of 1000 s (900 s ago: not yet)", ttp.TestPhoto(**runner()).will_recalibrate(), False)
os.remove(os.path.join(state, "lastcalibration.txt"))
check("never calibrated: it will", ttp.TestPhoto(**runner()).will_recalibrate(), True)
set_cam()

# --- failures: a plain reason, lights off
for label, path, words in (("busy with another photo", BUSY, "busy with another photo"),
                           ("no space", FULL, "not enough free space"),
                           ("camera not answering", NOCAM, "did not respond")):
    lights.clear()
    t, ok, st = run(path)
    check(f"{label}: failed with a plain reason, lights off", (st["state"], words in st["message"], len(lights)), ("failed", True, 1))
lights.clear()
t, ok, st = run(CRASH)
check("a crash: failed, with the end of the log to show", (st["state"], "camera exploded" in "\n".join(st["output"]), "code 1" in st["message"]), ("failed", True, True))
check("a crash: lights off", len(lights), 1)
t, ok, st = run(os.path.join(tmp, "missing.py"))
check("a script that does not exist fails clearly, not with an exception", (st["state"], bool(st["message"])), ("failed", True))
def explode(*a, **k): raise OSError("no fork")
lights.clear()
t, ok, st = run(OK, popen=explode)
check("a failure to launch is reported, with the lights off", (ok, st["state"], "no fork" in st["message"], len(lights)), (True, "failed", True, 1))

# --- one at a time
t = ttp.TestPhoto(script=OK, **runner()); t.start()
check("while it runs it says so, with the time so far", (t.status()["state"], t.status()["elapsed"] >= 0), ("running", True))
check("a second start while one runs is refused", t.start(), (False, "A test photo is already being taken."))
while t.status()["state"] == "running": time.sleep(0.05)
check("the state stays 'done' when asked again", t.status()["state"], "done")
check("and a new test can start after one finished", t.start()[0], True)
while t.status()["state"] == "running": time.sleep(0.05)
t = ttp.TestPhoto(script=OK, **runner(running=lambda: True))
ok, msg = t.start()
check("refused when some TakePhoto is already running, and nothing is launched", (ok, "busy" in msg, t.status()["state"]), (False, True, "idle"))

# --- not in Debug mode
lights.clear()
t = ttp.TestPhoto(script=OK, **runner(allowed=lambda: (False, "Test photos only work in Debug mode.")))
ok, msg = t.start()
check("refused outside Debug mode, with the reason", (ok, msg), (False, "Test photos only work in Debug mode."))
check("..and nothing was touched: no job, lights not switched", (t.status()["state"], len(lights)), ("idle", 0))
check("availability reports the same", t.availability(), (False, "Test photos only work in Debug mode."))

sd = os.path.join(tmp, "ctl"); os.makedirs(sd)
def mode(m): open(os.path.join(sd, "mode.txt"), "w").write(f"mode={m}\n")
for m, words in (("ACTIVE", "Active mode"), ("HI_POW", "HI POWER mode"), ("PARTY", "Party mode"), ("STANDBY", "Standby mode")):
    mode(m); ok, msg = ttp._default_allowed(sd)
    check(f"mode {m}: refused, naming the mode and what to do", (ok, words in msg, "Debug" in msg), (False, True, True))
mode("DEBUG"); ok, msg = ttp._default_allowed(sd)
check("Debug mode before the session state is 'debug': asked to wait, not told to switch mode", (ok, "starting up" in msg or ok), (False, True))
os.remove(os.path.join(sd, "mode.txt"))
check("no mode file at all is refused", ttp._default_allowed(sd)[0], False)

# --- a hung camera script is stopped, and the box is still cleaned up
lights.clear()
t = ttp.TestPhoto(script=HANG, **runner(timeout_s=0.6))
t.start()
end0 = time.time()
while "proc" not in (t._job or {}) and time.time() < end0 + 5: time.sleep(0.02)
proc = t._job["proc"]
end = time.time() + 10
while t.status()["state"] == "running" and time.time() < end: time.sleep(0.05)
st = t.status()
check("after the timeout it is failed and says why", (st["state"], "No photo after" in st["message"]), ("failed", True))
check("the process was stopped with SIGTERM", (proc.poll() is not None, "got SIGTERM" in open(log).read()), (True, True))
check("after a timeout the lights are off", len(lights), 1)

# --- the other types run test_camera.py, never TakePhoto
cmds = []
class P:
    def __init__(self, cmd, **kw): cmds.append(cmd); self.pid = 1
    def wait(self, timeout=None):
        open(log, "a").write("[test_camera] RESULT calibration kind=flash lens=6.25 focus=about_16_cm exposure_us=500 gain=2.5 af=Focused\n")
        return 0
put("photo_interval.txt", "photo_interval=5\n"); put("last_photo_time.txt", str(NOW[0] - 30))
t = ttp.TestPhoto(script=OK, **runner(popen=P, test_camera="/x/test_camera.py"))
check("photo_interval only holds back the default type", (t.availability()[0], t.availability("calibrate")[0]), (False, True))
ok, msg = t.start("calibrate")
end = time.time() + 5
while t.status()["state"] == "running" and time.time() < end: time.sleep(0.02)
st = t.status()
check("calibrate runs test_camera.py --kind calibrate", cmds[-1][1:], ["/x/test_camera.py", "--kind", "calibrate"])
check("a calibration is done without a photo, with what it found", (st["state"], st["paths"], st["results"]["calibration"]["focus"]),
      ("done", [], "about 16 cm"))
check("an unknown type is refused", t.start("selfie"), (False, "Unknown kind of test photo."))
check("every type has a label and a description", all(len(v) == 2 and v[0] and v[1] for v in ttp.KINDS.values()), True)
check("the photo roots include the test photos", any(r.endswith("photos_test") for r in ttp.PHOTO_ROOTS), True)

src = open(os.path.join(ROOT, "take_test_photo.py")).read()
code = src.split('"""', 2)[2]
check("the module never opens a state file for writing (no 'w' opens except its own log)",
      [l.strip() for l in code.splitlines() if 'open(' in l and '"w"' in l], ['with open(self.log_path, "w") as log:'])

shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
