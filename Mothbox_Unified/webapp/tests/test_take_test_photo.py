#!/usr/bin/python3
"""
The web app's Test photo runs TakePhoto.py as a separate process (Debug mode only) and must
leave the box as it found it: the "last photo" stamp put back, the lights off, one job at a time.
Real child processes are used, with small fake scripts standing in for TakePhoto.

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
stamp = os.path.join(tmp, "state", "last_photo_time.txt")
seen = os.path.join(tmp, "stamp_seen.txt")                  # what the fake TakePhoto found in the stamp file
log = os.path.join(tmp, "logs", "TestPhoto_log.txt")
cal = os.path.join(tmp, "state", "lastcalibration.txt")               # what TakePhoto reads to decide whether a calibration is due
cal_seen = os.path.join(tmp, "cal_seen.txt")
cam_csv = os.path.join(tmp, "camera_settings.csv")
def set_autocal(v):
    open(cam_csv, "w").write(f"SETTING,VALUE,DETAILS\nAutoCalibration,{v},x\nAutoCalibrationPeriod,600,x\n")
set_autocal(1)

def script(name, body):
    p = os.path.join(tmp, name); open(p, "w").write(body); return p

LOOK = f'''
try: open({seen!r}, "w").write(open({stamp!r}).read())
except OSError: open({seen!r}, "w").write("absent")
try: open({cal_seen!r}, "w").write(open({cal!r}).read())
except OSError: open({cal_seen!r}, "w").write("absent")
'''
OK = script("ok.py", LOOK + f'''
import time
time.sleep(0.3)
p = {NIGHT!r} + "/luna_2025-06-10T21-30-00-05-00.jpg"
open(p, "wb").write(b"jpg")
open({stamp!r}, "w").write("1799999999")                  # TakePhoto stamps its own start on success
print("Image saved to " + p, flush=True)''')
HDR = script("hdr.py", f'''
for i in range(3):
    p = {NIGHT!r} + f"/luna_2025-06-10T22-00-00-05-00_HDR{{i}}.jpg"; open(p, "wb").write(b"x"); print("Image saved to " + p)''')
SILENT = script("silent.py", f'open({NIGHT!r} + "/luna_2025-06-10T23-00-00-05-00.jpg", "wb").write(b"x")\nprint("done, said nothing about it")')
BUSY = script("busy.py", 'print("[TakePhoto] a previous photo is still in progress -- skipping this cycle")')
FULL = script("full.py", 'print("not enough space to take more photos")')
NOCAM = script("nocam.py", 'print("[TakePhoto] camera unavailable (Camera __init__ sequence did not complete) -- skipping")')
CRASH = script("crash.py", 'print("line before")\nraise RuntimeError("camera exploded")')
HANG = script("hang.py", 'import time, signal, sys\nsignal.signal(signal.SIGTERM, lambda *a: (print("got SIGTERM", flush=True), sys.exit(1)))\nprint("started", flush=True)\ntime.sleep(60)')

lights = []
primed = []
def runner(**over):
    kw = dict(log_path=log, allowed=lambda: (True, ""), stamp_path=stamp, lights_off=lambda: lights.append(time.time()),
              photo_roots=(photos,), running=lambda: False, prime=lambda: primed.append(time.time()),
              calibration_path=cal, camera_csv=cam_csv)
    kw.update(over)
    return kw

def put_stamp(text):
    os.makedirs(os.path.dirname(stamp), exist_ok=True); open(stamp, "w").write(text)
def get_stamp():
    try: return open(stamp).read()
    except OSError: return None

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

t = ttp.TestPhoto(script=OK, **runner())
check("idle before anything happens", t.status()["state"], "idle")

# --- a photo, and the box left as it was found
put_stamp("1700000000"); lights.clear()
t, ok, st = run(OK)
check("started, then done, with the saved path", (ok, st["state"], st["paths"]), (True, "done", [os.path.join(NIGHT, "luna_2025-06-10T21-30-00-05-00.jpg")]))
check("TakePhoto saw the stamp backdated to 0 (so the photo counts as due)", open(seen).read(), "0")
check("the stamp is put back as it was found", get_stamp(), "1700000000")
check("the lights were switched off afterwards, once", len(lights), 1)
check("the log of the test is kept where the Logs pages can show it", os.path.isfile(log), True)
check("no stray .tmp next to the stamp", [f for f in os.listdir(os.path.dirname(stamp)) if f.endswith(".tmp")], [])

try: os.remove(stamp)
except OSError: pass
t, ok, st = run(OK)
check("with no stamp at all: TakePhoto saw 0, and afterwards there is none again", (open(seen).read(), get_stamp(), st["state"]), ("0", None, "done"))

put_stamp("1700000000"); lights.clear()
t, ok, st = run(HDR)
check("an HDR set lists every file", [os.path.basename(p) for p in st["paths"]], [f"luna_2025-06-10T22-00-00-05-00_HDR{i}.jpg" for i in range(3)])
t, ok, st = run(SILENT)
check("a photo the log does not name is still found by what appeared in photos/", (st["state"], [os.path.basename(p) for p in st["paths"]]),
      ("done", ["luna_2025-06-10T23-00-00-05-00.jpg"]))

# --- the lights come first (Debug is dark; TakePhoto must not have to switch the UV on from cold)
marker = os.path.join(tmp, "primed.marker"); order = os.path.join(tmp, "order.txt")
ORDER = script("order.py", f'''
import os
open({order!r}, "w").write("lights were on first" if os.path.exists({marker!r}) else "camera script started in the dark")
p = {NIGHT!r} + "/luna_2025-06-10T20-00-00-05-00.jpg"; open(p, "wb").write(b"x"); print("Image saved to " + p)''')
def prime_marker(): open(marker, "w").write("on")
t, ok, st = run(ORDER, prime=prime_marker)
check("the lights are switched on BEFORE the camera script starts", (open(order).read(), st["state"]), ("lights were on first", "done"))
primed.clear(); t, ok, st = run(OK)
check("every photo is primed exactly once", len(primed), 1)

# --- the phase: the lights first, then the camera (the page shows which step it is on)
import threading
gate = threading.Event()
t = ttp.TestPhoto(script=OK, **runner(prime=lambda: gate.wait(5)))
t.start()
check("while the lights come on the phase is 'lights'", (t.status()["state"], t.status()["phase"]), ("running", "lights"))
gate.set()
end = time.time() + 5
while t.status().get("phase") != "camera" and t.status()["state"] == "running" and time.time() < end: time.sleep(0.02)
check("once the lights are on the phase moves on to 'camera'", t.status()["phase"], "camera")
while t.status()["state"] == "running": time.sleep(0.05)
check("the job still ends as a normal photo", t.status()["state"], "done")

# --- calibration: every test photo re-focuses (unless AutoCalibration is off in the camera settings)
CAL = script("cal.py", LOOK + f'''
open({cal!r}, "w").write("lastcalibration=1799999999.5\\n")      # what TakePhoto writes when it has calibrated
p = {NIGHT!r} + "/luna_2025-06-10T20-30-00-05-00.jpg"; open(p, "wb").write(b"x"); print("Image saved to " + p)''')
def put_cal(text):
    os.makedirs(os.path.dirname(cal), exist_ok=True); open(cal, "w").write(text)
def get_cal():
    try: return open(cal).read()
    except OSError: return None
OLD_CAL = "lastcalibration=1797000000.0\n"
put_cal(OLD_CAL); set_autocal(1)
check("will_recalibrate is true when AutoCalibration is 1", ttp.TestPhoto(**runner()).will_recalibrate(), True)
t, ok, st = run(CAL)
check("TakePhoto sees 'no calibration yet' (so it calibrates), and its own fresh stamp is kept", (open(cal_seen).read(), get_cal(), st["state"]),
      ("lastcalibration=0\n", "lastcalibration=1799999999.5\n", "done"))
put_cal(OLD_CAL)
t, ok, st = run(BUSY)
check("a photo that never calibrated puts the old calibration time back", (st["state"], get_cal()), ("failed", OLD_CAL))
put_cal(OLD_CAL)
t, ok, st = run(OK)
check("a photo that did not calibrate (the fake OK) also leaves the old time", (get_cal(), open(cal_seen).read()), (OLD_CAL, "lastcalibration=0\n"))
try: os.remove(cal)
except OSError: pass
t, ok, st = run(BUSY)
check("with no calibration file at all there is none again afterwards", get_cal(), None)

set_autocal(0); put_cal(OLD_CAL)
check("will_recalibrate is false when AutoCalibration is 0", ttp.TestPhoto(**runner()).will_recalibrate(), False)
t, ok, st = run(CAL)
check("AutoCalibration off: TakePhoto is shown the real calibration time, untouched", open(cal_seen).read(), OLD_CAL)
for v in ("false", "False", "off", "no"):
    set_autocal(v)
    check(f"AutoCalibration '{v}' counts as off", ttp.TestPhoto(**runner()).will_recalibrate(), False)
set_autocal("1")
os.remove(cam_csv)
check("no camera settings file: TakePhoto's default (on) applies", ttp.TestPhoto(**runner()).will_recalibrate(), True)
open(cam_csv, "w").write("SETTING,VALUE,DETAILS\nExposureTime,500,x\n")
check("no AutoCalibration row: on (TakePhoto's default)", ttp.TestPhoto(**runner()).will_recalibrate(), True)
set_autocal(1)
put_cal(OLD_CAL)

# --- failures: a plain reason, lights off, stamp back
for label, path, words in (("busy with another photo", BUSY, "busy with another photo"),
                           ("no space", FULL, "not enough free space"),
                           ("camera not answering", NOCAM, "did not respond")):
    put_stamp("1700000000"); lights.clear()
    t, ok, st = run(path)
    check(f"{label}: failed with a plain reason", (st["state"], words in st["message"]), ("failed", True))
    check(f"{label}: stamp restored and lights off", (get_stamp(), len(lights)), ("1700000000", 1))
put_stamp("1700000000"); lights.clear()
t, ok, st = run(CRASH)
check("a crash: failed, with the end of the log to show", (st["state"], "camera exploded" in "\n".join(st["output"]), "code 1" in st["message"]), ("failed", True, True))
check("a crash: stamp restored and lights off", (get_stamp(), len(lights)), ("1700000000", 1))
t, ok, st = run(os.path.join(tmp, "missing.py"))
check("a script that does not exist fails clearly, not with an exception", (st["state"], bool(st["message"])), ("failed", True))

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
put_stamp("1700000000"); lights.clear()
t = ttp.TestPhoto(script=OK, **runner(allowed=lambda: (False, "Test photos only work in Debug mode.")))
ok, msg = t.start()
check("refused outside Debug mode, with the reason", (ok, msg), (False, "Test photos only work in Debug mode."))
check("..and nothing was touched: no job, stamp unchanged, lights not switched", (t.status()["state"], get_stamp(), len(lights)), ("idle", "1700000000", 0))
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

# --- a failure to launch, and lights that will not come on
def explode(*a, **k): raise OSError("no fork")
put_stamp("1700000000"); lights.clear()
t, ok, st = run(OK, popen=explode)
check("a failure to launch is reported, with the stamp back and the lights off", (ok, st["state"], "no fork" in st["message"], get_stamp(), len(lights)),
      (True, "failed", True, "1700000000", 1))
def no_lights(): raise RuntimeError("Attract_On.py ended with code 1")
put_stamp("1700000000"); lights.clear()
if os.path.exists(seen): os.remove(seen)                  # the fake TakePhoto writes this as soon as it starts
t, ok, st = run(OK, prime=no_lights)
check("lights that will not come on: no photo is attempted, and it says so", (st["state"], "switch the lights on" in st["message"], os.path.exists(seen)), ("failed", True, False))
check("..the stamp was never touched and the lights are made safe", (get_stamp(), len(lights)), ("1700000000", 1))

# the real priming step, with a fake Attract_On.py
GOOD_ON = script("attract_on_ok.py", "print('Attract Lights On')")
BAD_ON = script("attract_on_bad.py", "import sys; print('no gpio', file=sys.stderr); sys.exit(1)")
ttp.LIGHTS_ON = GOOD_ON
t0 = time.time(); ttp._default_prime(script_dir=tmp, wait_s=0.3)
check("the default priming runs Attract_On.py and waits for the lights to settle", time.time() - t0 >= 0.3, True)
ttp.LIGHTS_ON = BAD_ON
try:
    ttp._default_prime(script_dir=tmp, wait_s=0); raised = ""
except RuntimeError as e:
    raised = str(e)
check("a failing Attract_On.py is an error that says why", ("code 1" in raised, "no gpio" in raised), (True, True))

# --- a hung camera script is stopped, and the box is still cleaned up
put_stamp("1700000000"); lights.clear()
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
check("after a timeout the stamp is back and the lights are off", (get_stamp(), len(lights)), ("1700000000", 1))

shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
