#!/usr/bin/python3
"""
test_camera.py (the Test photo types) with a fake camera and fake lights. It must calibrate and take each
type of photo the way TakePhoto does, and never write a file the photo pipeline uses: the box's calibration,
its pseudo-global state and camera_settings.csv must be byte-for-byte untouched, and photos must land in
photos_test/, never photos/.

    python3 webapp/tests/test_test_camera.py
"""
import contextlib, io, os, shutil, sys, tempfile, time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(ROOT))
import test_camera as tc
import pseudo_global as pg
import numpy as np
from PIL import Image

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1


# ------------------------------------------------------------------ fakes
class FakeRequest:
    def __init__(self, md, value=100):
        self.md, self.value, self.released = md, value, False
    def get_metadata(self): return dict(self.md)
    def make_image(self, name): return Image.new("RGB", (64, 48), (self.value,) * 3)
    def release(self): self.released = True


class FakeCam:
    def __init__(self, af_ok=True, lens_after_af=6.25):
        self.calls, self.controls, self.configs, self.started = [], {}, [], False
        self.af_ok, self.lens_after_af = af_ok, lens_after_af
        self.lens, self.af_state = 7.0, 0
        self.camera_controls = {"AnalogueGain": (1.0, 16.0, 1.0)}
        self.camera_properties = {"Model": "ov64a40"}
    def create_preview_configuration(self, main, buffer_count=4): return {"kind": "preview", "main": main}
    def create_still_configuration(self, **kw): return {"kind": "still", **kw}
    def configure(self, cfg): self.configs.append(cfg); self.calls.append(("configure", cfg["kind"]))
    def set_controls(self, c): self.controls.update(c); self.calls.append(("controls", dict(c)))
    def start(self, show_preview=False): self.started = True; self.calls.append(("start",))
    def stop(self): self.started = False; self.calls.append(("stop",))
    def close(self): self.calls.append(("close",))
    def _md(self):
        ae = self.controls.get("AeEnable")
        exp = self.controls.get("ExposureTime", 900)
        return {"ExposureTime": 33000 if ae else exp, "AnalogueGain": 2.5, "LensPosition": self.lens,
                "AfState": self.af_state, "ColourGains": (1.8, 1.4), "FrameDuration": 400000}
    def capture_metadata(self): return self._md()
    def autofocus_cycle(self):
        self.calls.append(("autofocus",))
        if self.af_ok:
            self.lens, self.af_state = self.lens_after_af, 2
        else:
            self.lens, self.af_state = 0.0, 3
        return self.af_ok
    def capture_request(self, flush=False, wait=None):
        self.calls.append(("capture",))
        return FakeRequest(self._md())
    def camera_configuration(self): return {"main": {"size": (64, 48), "stride": 64}}


class FakePicamModule:
    def __init__(self, cam): self.cam = cam
    def Picamera2(self): return self.cam
    @staticmethod
    @contextlib.contextmanager
    def MappedArray(request, name):
        class M: array = np.full((48, 64, 3), request.value, dtype=np.uint8)
        yield M


class FakeLibcamera:
    class ColorSpace:
        @staticmethod
        def Sycc(): return "sycc"
    @staticmethod
    def Transform(vflip=False, hflip=False): return ("flip", vflip, hflip)


class FakeHW:
    def __init__(self, pro=True):
        self.pro, self.events = pro, []
    def attract_on(self): self.events.append("attract_on")
    def attract_channels_off(self): self.events.append("attract_channels_off")
    def flash_on(self): self.events.append("flash_on")
    def flash_off(self): self.events.append("flash_off")
    def pseudo_global_flash_pin(self): return 19 if self.pro else None
    def vertical_flip_default(self): return 0
    def body_name(self): return "Mothbox Pro"


class FakeProc:
    pid = 2 ** 22 + 12345                              # no such process group: killpg fails quietly


tmp = tempfile.mkdtemp()
state = os.path.join(tmp, "state"); os.makedirs(state)
root = os.path.join(tmp, "photos_test")
csv_path = os.path.join(tmp, "camera_settings.csv")
CSV = ("SETTING,VALUE,DETAILS\nAutoCalibration,1,x\nAutoCalibrationPeriod,600,x\nImageFileType,0,x\nVerticalFlip,auto,x\n"
       "AfMode,0,x\nAwbEnable,0,x\nLensPosition,6.4,x\nExposureValue,0.6,x\nExposureTime,499,x\nAnalogueGain,1.1875,x\n"
       "HDR,0,x\nPseudoGlobalShutter,0,x\nPGS_FlashUs,400,x\nPGS_AmbientLimit,0.25,x\nLensPositionMin,0.4,x\nLensPositionMax,16.7,x\n"
       "CaptureFormat,rgb,x\n")
open(csv_path, "w").write(CSV)
NOW = time.time()
def put(name, text): open(os.path.join(state, name), "w").write(text)
put("name.txt", "name=testMoth\n"); put("softwareversion.txt", "softwareversion=6.2.1\n"); put("utc.txt", "utc=-5\n")
def box_cal(age_s):
    put("aflensposition.txt", "aflensposition=5.5\n"); put("exposuretime.txt", "exposuretime=868\n")
    put("autogain.txt", "autogain=3.2\n"); put("lastcalibration.txt", f"lastcalibration={NOW - age_s}\n")
    put("pgs_state.txt", "correction=1.1\ntarget_luma=0.4\nneeds_reference=0\n")
box_cal(60)

def snapshot():
    """Every file the photo pipeline uses, and the settings: none may change."""
    out = {n: open(os.path.join(state, n)).read() for n in sorted(os.listdir(state)) if n != tc.TEST_CAL_FILE}
    out["camera_settings.csv"] = open(csv_path).read()
    return out

def run(kind, cam=None, hw=None, extra=(), **over):
    cam = cam or FakeCam()
    hw = hw or FakeHW()
    restarts = []
    deps = dict(picamera2=FakePicamModule(cam), libcamera=FakeLibcamera, hw=hw, state_dir=state, camera_csv=csv_path,
                root=root, sleep=lambda s: None, session_ok=lambda: True, lock=lambda: object(),
                popen=lambda *a, **k: FakeProc(), exif=None, now=lambda: datetime(2026, 12, 20, 22, 15, 0))
    deps.update(over)
    def restart(argv):
        restarts.append(argv)
        return tc.main(argv, deps)                      # what exec would do: a fresh run with these arguments
    deps.setdefault("restart", restart)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            rc = tc.main(["--kind", kind, *extra], deps)
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue(), cam, hw, restarts

def saved(text):
    return [l.split("Image saved to ", 1)[1] for l in text.splitlines() if l.startswith("Image saved to ")]

def results(text, what):
    for l in text.splitlines():
        if l.startswith(f"[test_camera] RESULT {what} "):
            return dict(kv.split("=", 1) for kv in l.split(" ", 3)[3].split())
    return None


# --- calibration on its own
before = snapshot()
rc, out, cam, hw, restarts = run("calibrate")
check("calibrate: done, no photo", (rc, saved(out)), (0, []))
r = results(out, "calibration")
check("calibrate: reports focus, exposure and gain", (r["lens"], r["exposure_us"], r["gain"], r["af"]), ("6.25", "500", "2.5", "Focused"))
check("calibrate: TakePhoto's calibration -- 0.5 ms exposure, ExposureValue, lens start 7.0",
      (cam.controls.get("ExposureTime"), cam.controls.get("ExposureValue"), ("controls", {"LensPosition": 7.0}) in cam.calls), (500, 0.6, True))
check("calibrate: Mothbeams + flash on for the autofocus, flash off after", hw.events, ["attract_on", "flash_on", "flash_off"])
check("calibrate: the box's own calibration, pgs state and settings untouched", snapshot(), before)
check("calibrate: kept in the test's own file", open(os.path.join(state, tc.TEST_CAL_FILE)).read().startswith("lens=6.25\n"), True)

rc, out, cam, hw, _ = run("calibrate", cam=FakeCam(af_ok=False))
check("calibrate: a failed autofocus keeps the lens it had, and says so",
      (results(out, "calibration")["lens"], results(out, "calibration")["af"], "autofocus FAILED" in out), ("6.25", "Failed", True))
os.remove(os.path.join(state, tc.TEST_CAL_FILE))

# --- a regular photo, calibration fresh: no calibration, the box's values
before = snapshot()
rc, out, cam, hw, restarts = run("flash")
paths = saved(out)
check("flash: one photo saved", (rc, len(paths)), (0, 1))
check("flash: in photos_test/<name>_<night>_tests/, named TEST-FLASH",
      (os.path.dirname(paths[0]) == os.path.join(root, "testMoth_2026-12-20_tests"), "TEST-FLASH" in paths[0], os.path.exists(paths[0])), (True, True, True))
check("flash: never under photos/", "/photos/" in paths[0], False)
check("flash: no calibration (the box's is a minute old), no restart", (("autofocus",) in cam.calls, restarts), (False, []))
check("flash: the box's calibrated values are used",
      (cam.controls["ExposureTime"], cam.controls["AnalogueGain"], cam.controls["LensPosition"]), (868, 3.2, 5.5))
check("flash: TakePhoto's fixed white balance and the CSV's controls", (cam.controls["ColourGains"], cam.controls["AfMode"], cam.controls["AwbEnable"]),
      (tc.FIXED_COLOUR_GAINS, 0, False))
check("flash: no non-control rows reach the camera", any(k in cam.controls for k in ("HDR", "PseudoGlobalShutter", "CaptureFormat", "LensPositionMax")), False)
check("flash: Mothbeams + flash for the capture only", hw.events, ["attract_on", "flash_on", "flash_off", "flash_off"])
check("flash: the photo is the size and colour of the frame", Image.open(paths[0]).size, (64, 48))
check("flash: nothing the pipeline uses was written", snapshot(), before)

# --- a stale calibration: calibrate first (into the test's own file), then a fresh process takes the photo
box_cal(3600)
before = snapshot()
rc, out, cam, hw, restarts = run("noflash")
check("noflash, calibration stale: calibrates first, then restarts for the photo", (len(restarts), "--photo" in restarts[0]), (1, True))
check("noflash: the new calibration is used for the photo", (cam.controls["LensPosition"], cam.controls["ExposureTime"]), (6.25, 500))
check("noflash: one photo, TEST-NOFLASH", (len(saved(out)), "TEST-NOFLASH" in saved(out)[0]), (1, True))
check("noflash: the flash fires only for the calibration, never for the photo",
      hw.events, ["attract_on", "flash_on", "flash_off", "attract_on", "flash_off"])
check("noflash: the box's files untouched (the new calibration went to the test's file)", snapshot(), before)
check("noflash: and the next test photo uses it (it is the newest)", (tc.choose_calibration(tc.read_camera_settings(csv_path), state, time.time())[0]["source"],
      tc.choose_calibration(tc.read_camera_settings(csv_path), state, time.time())[1]), ("the last test calibration", False))
os.remove(os.path.join(state, tc.TEST_CAL_FILE)); box_cal(60)

# --- auto: its own no-flash calibration with auto-exposure and white balance
rc, out, cam, hw, restarts = run("auto")
check("auto: auto-exposure and white balance on for its calibration", (cam.calls.count(("controls", {"AeEnable": True, "AwbEnable": True})), "ExposureTime" in [list(c[1])[0] for c in cam.calls[:6] if c[0] == "controls"]), (1, False))
check("auto: no flash at all", "flash_on" in hw.events, False)
check("auto: the exposure auto-exposure found, and its white balance, for the photo",
      (cam.controls["ExposureTime"], cam.controls["ColourGains"]), (33000, (1.8, 1.4)))
check("auto: one photo, TEST-AUTO", (len(saved(out)), "TEST-AUTO" in saved(out)[0]), (1, True))
check("auto: its calibration is NOT kept as the test calibration", os.path.exists(os.path.join(state, tc.TEST_CAL_FILE)), False)

# --- AutoCalibration off: the CSV's values, no calibration (TakePhoto's rule)
open(csv_path, "w").write(CSV.replace("AutoCalibration,1", "AutoCalibration,0"))
rc, out, cam, hw, restarts = run("flash")
check("AutoCalibration off: the CSV's lens, exposure and gain", (cam.controls["LensPosition"], cam.controls["ExposureTime"], cam.controls["AnalogueGain"], restarts), (6.4, 499, 1.1875, []))
open(csv_path, "w").write(CSV)

# --- pseudo-global, forced
calls = {}
real_capture_one = pg.capture_one
def fake_capture_one(cam_, fire, pulse_us, timing, luma, **kw):
    calls.update(kw, pulse=pulse_us, fired=fire(pulse_us))
    kw["lights_off"](); kw["lights_on"]()
    return FakeRequest({"ExposureTime": timing["exposure_us"], "AnalogueGain": 2.0}, value=110), \
        {"pulse_us": pulse_us, "ambient": 0.2, "thirds": [0.43, 0.43, 0.43], "lights_off_s": 1.4}
class FakePulser:
    def __init__(self, pin): self.pin, self.opened, self.pulses = pin, False, []
    def open(self): self.opened = True; return self
    def pulse(self, us): self.pulses.append(us); return float(us)
    def close(self): self.opened = False
pg.capture_one = fake_capture_one
try:
    before = snapshot()
    rc, out, cam, hw, restarts = run("pgs", pulser=FakePulser)
finally:
    pg.capture_one = real_capture_one
check("pgs: one photo, TEST-PGS, even with PseudoGlobalShutter 0 in the settings", (rc, len(saved(out)), "TEST-PGS" in saved(out)[0]), (0, 1, True))
check("pgs: forced past the ambient-light check (it is reported instead)", calls["ambient_limit"], float("inf"))
r = results(out, "pgs")
check("pgs: how much ambient light there was, against the box's limit", (r["ok"], r["ambient"], r["too_bright"]), ("yes", "0.2", "yes"))
check("pgs: the Mothbeams go off only around the photo, then on again",
      hw.events.index("attract_channels_off") < len(hw.events) - 1 and "attract_on" in hw.events[hw.events.index("attract_channels_off"):], True)
check("pgs: a reference frame with the flash first (measured, not saved)", hw.events[:3], ["attract_on", "attract_on", "flash_on"])
check("pgs: the box's learned correction is used, its pgs_state untouched", (snapshot(), calls["pulse"]),
      (before, pg.pulse_and_gain(868, 3.2, 400, 16.0, 1.1)[0]))
rc, out, cam, hw, _ = run("pgs", hw=FakeHW(pro=False), pulser=FakePulser)
check("pgs on a DIY: refused, says why, the camera never opened", (rc, results(out, "pgs")["ok"], cam.calls), (3, "no", []))

# --- guards
rc, out, cam, hw, _ = run("flash", session_ok=lambda: False)
check("outside Debug mode: nothing done", (rc, cam.calls, hw.events), (2, [], []))
rc, out, cam, hw, _ = run("flash", lock=lambda: None)
check("camera busy (TakePhoto's lock held): says so in TakePhoto's words, nothing done",
      (rc, "previous photo is still in progress" in out, cam.calls), (0, True, []))

src = open(os.path.join(ROOT, "test_camera.py")).read()
writes = sorted(l.strip() for l in src.splitlines() if "open(" in l and ('"w"' in l or "'w'" in l))
check("the only files it opens for writing: its own calibration (via .tmp) and TakePhoto's lock",
      writes, sorted(['f = open(LOCK_PATH, "w")', 'with open(tmp, "w") as f:']))
check("it never saves the box's pseudo-global state, or photos into photos/",
      ("save_state(" in src, 'Mothbox/photos"' in src, "Mothbox/photos/" in src), (False, False, False))

shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
