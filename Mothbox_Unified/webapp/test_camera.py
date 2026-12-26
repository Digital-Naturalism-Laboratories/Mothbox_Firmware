#!/usr/bin/python3
"""
test_camera.py -- the web app's Test photo types other than the default, Debug mode only.

The default Test photo runs TakePhoto.py exactly as cron does (take_test_photo.py). These types need
the camera to do something TakePhoto would not do right now, and TakePhoto.py must stay untouched, so
this script has its own copy of TakePhoto's steps -- the same sensor setup, calibration, flash,
pseudo-global shutter (the shared pseudo_global.py) and EXIF (mothbox_exif.py):

  calibrate  the camera calibration on its own: Mothbeams + flash on, auto-exposure finds the gain for
             a 0.5 ms exposure, autofocus scans. No photo.
  flash      a regular photo: Mothbeams + flash on, the calibrated exposure. Never pseudo-global.
  pgs        a pseudo-global shutter photo (Pro only), even when PseudoGlobalShutter is 0 or there is
             too much ambient light (it is taken anyway, and the page says how much light there was).
  noflash    a calibrated photo without the flash: as a regular photo, but the flash stays off
             (Mothbeams on). At night it shows how much of the picture the flash makes.
  auto       a photo without the flash with the camera's own auto-exposure, white balance and autofocus
             (Mothbeams on): a properly exposed view of the scene, for aiming the box.

"Calibrated" means what TakePhoto means: the newest calibration -- this script's own (from 'calibrate',
or made by an earlier test) or the box's -- and a new one first if that is older than
AutoCalibrationPeriod. With AutoCalibration off, the values in camera_settings.csv.

STAYING OUT OF THE PHOTO PIPELINE. Nothing here writes a file TakePhoto, the Scheduler or the
settings use. The box's calibration and pseudo-global state are only READ. This script's own
calibration goes to test_calibration.txt, which nothing else reads. Photos go to
photos_test/<name>_<date>_tests/, never photos/, so test photos never end up in the data.
It takes TakePhoto's single-instance lock, so the two can never use the camera at once.

Output for the web app (take_test_photo.py reads it):
    Image saved to <path>
    [test_camera] RESULT <what> key=value ...

    python3 webapp/test_camera.py --kind calibrate|flash|pgs|noflash|auto
"""
import argparse
import csv
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(HERE)
sys.path.insert(0, PARENT)

KINDS = ("calibrate", "flash", "pgs", "noflash", "auto")
MOTHBOX = "/home/pi/Desktop/Mothbox"
TEST_PHOTO_ROOT = MOTHBOX + "/photos_test"
CAMERA_CSV = "/boot/firmware/mothbox_custom/camera_settings.csv"
LOCK_PATH = "/run/mothbox_takephoto.lock"           # TakePhoto.py's: one camera user at a time
TEST_CAL_FILE = "test_calibration.txt"             # this script's own calibration (in the state folder)
JPEG_QUALITY = 96
CAPTURE_TIMEOUT_S = 20
WATCHDOG_S = 150
FLASH_WATCHDOG_S = 45                              # the flash LEDs overheat if left on much longer
CAL_EXPOSURE_US = 500                              # TakePhoto's: a fast exposure, gain does the rest
CAL_LENS_START = 7.0
FIXED_COLOUR_GAINS = (2.25943877696990967, 1.500129925489425659)   # TakePhoto's white-LED balance
AF_STATE_NAMES = {0: "Idle", 1: "Scanning", 2: "Focused", 3: "Failed"}
# camera_settings.csv rows that are not picamera2 controls (TakePhoto pops the same ones)
NOT_CONTROLS = {"AutoCalibration", "AutoCalibrationPeriod", "LensPositionMin", "LensPositionMax", "Name",
                "ImageFileType", "VerticalFlip", "onlyflash", "HDR", "HDR_width", "CaptureFormat",
                "PseudoGlobalShutter", "PGS_FlashUs", "PGS_WindowMs", "PGS_AmbientLimit", "PGS_Sync",
                "PGS_UseLightSensor", "PGS_MaxLux"}


def log(msg):
    print(f"[test_camera] {msg}", flush=True)


def result(what, **values):
    """One line the web app reads: [test_camera] RESULT what key=value ..."""
    print(f"[test_camera] RESULT {what} " + " ".join(f"{k}={v}" for k, v in values.items()), flush=True)


# ------------------------------------------------------------------ settings (read only)

def cast(setting, value):
    """camera_settings.csv text -> the type TakePhoto.auto_cast_value() gives it."""
    v = str(value).strip()
    if setting in ("AeEnable", "AwbEnable"):
        return v.lower() in ("1", "true", "yes", "on")
    if setting in ("LensPosition", "AnalogueGain", "ExposureValue", "LensPositionMin", "LensPositionMax"):
        return float(v)
    if setting == "VerticalFlip" and v.lower() in ("auto", ""):
        return "auto"
    if setting in ("ExposureTime", "AwbMode", "AfTrigger", "AfRange", "AfSpeed", "AfMode", "HDR", "HDR_width",
                   "AutoCalibration", "AutoCalibrationPeriod", "ImageFileType", "VerticalFlip", "onlyflash"):
        return int(float(v))
    try:
        return float(v) if "." in v else int(v)
    except ValueError:
        return v


def read_camera_settings(path=CAMERA_CSV):
    """camera_settings.csv as {SETTING: value}, read only. {} if unreadable (TakePhoto would repair it;
    a test never writes it)."""
    out = {}
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                k = (row.get("SETTING") or "").strip()
                if not k:
                    continue
                try:
                    out[k] = cast(k, row.get("VALUE") or "")
                except (TypeError, ValueError):
                    log(f"ignoring {k}={row.get('VALUE')!r} (not a number)")
    except OSError as e:
        log(f"could not read {path}: {e}")
    return out


def read_kv(path, key):
    try:
        with open(path) as f:
            for line in f:
                if "=" in line:
                    k, v = line.strip().split("=", 1)
                    if k.strip() == key:
                        return v.strip()
    except OSError:
        pass
    return None


def _num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def box_calibration(state_dir):
    """The box's own calibration (TakePhoto's files), read only: dict(lens, exposure, gain, time, source)."""
    f = lambda name, key, d: _num(read_kv(os.path.join(state_dir, name), key), d)
    return dict(lens=f("aflensposition.txt", "aflensposition", 6.0), exposure=f("exposuretime.txt", "exposuretime", 500),
                gain=f("autogain.txt", "autogain", 1.0), time=f("lastcalibration.txt", "lastcalibration", 0) or 0,
                source="the box's last calibration")


def test_calibration(state_dir):
    """This script's own last calibration, or None."""
    p = os.path.join(state_dir, TEST_CAL_FILE)
    vals = {k: _num(read_kv(p, k)) for k in ("lens", "exposure", "gain", "time")}
    if any(v is None for v in vals.values()):
        return None
    return dict(vals, source="the last test calibration")


def save_test_calibration(state_dir, cal):
    p = os.path.join(state_dir, TEST_CAL_FILE)
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        for k in ("lens", "exposure", "gain", "time", "af"):
            f.write(f"{k}={cal.get(k, '')}\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def choose_calibration(settings, state_dir, now):
    """
    (calibration dict, due?) the way TakePhoto decides: AutoCalibration off -> the CSV's own values.
    Otherwise the newest of this script's and the box's calibrations, and due when that is older than
    AutoCalibrationPeriod.
    """
    if not settings.get("AutoCalibration", 1):
        return dict(lens=_num(settings.get("LensPosition"), 6.0), exposure=_num(settings.get("ExposureTime"), 500),
                    gain=_num(settings.get("AnalogueGain"), 1.0), time=now,
                    source="camera_settings.csv (AutoCalibration is off)"), False
    cands = [c for c in (test_calibration(state_dir), box_calibration(state_dir)) if c]
    newest = max(cands, key=lambda c: c["time"])
    period = int(settings.get("AutoCalibrationPeriod", 1000))
    return newest, now - newest["time"] > period


# ------------------------------------------------------------------ the camera

class Lights:
    """The lights as TakePhoto drives them, with its independent 45 s flash watchdog."""

    def __init__(self, hw, popen=subprocess.Popen):
        self.hw, self.popen, self._dog = hw, popen, None

    def flash_on(self):                 # TakePhoto.flashOn(): Mothbeams + flash
        self.hw.attract_on()
        self.hw.flash_on()
        self.arm()

    def arm(self):
        """A detached timer that switches the flash off if this process hangs or dies with it on."""
        self._disarm()
        try:
            self._dog = self.popen(["/bin/sh", "-c", f"sleep {FLASH_WATCHDOG_S}; "
                                    f"python3 {MOTHBOX}/Flash_Off.py"], start_new_session=True)
        except Exception as e:
            log(f"could not arm the flash watchdog: {e}")

    def flash_off(self):
        self.hw.flash_off()
        self._disarm()

    def _disarm(self):
        if self._dog is not None:
            try:
                os.killpg(self._dog.pid, 15)
            except Exception:
                pass
            self._dog = None


def calibrate(picam2, lights, settings, previous_lens, flash=True, af_limits=(0.4, 16.7), sleep=time.sleep):
    """
    TakePhoto.run_calibration(), returning the values instead of saving them into the box's files.
    flash=True: Mothbeams + flash, exposure fixed at 0.5 ms (auto-exposure moves the gain) -- the box's
    calibration. flash=False: Mothbeams only, auto-exposure and white balance free -- for 'auto'.
    """
    picam2.configure(picam2.create_preview_configuration(main={"size": (1920 * 2, 1080 * 2)}, buffer_count=2))
    sleep(2)
    picam2.set_controls({"LensPosition": CAL_LENS_START})
    if flash:
        picam2.set_controls({"ExposureValue": float(settings.get("ExposureValue", 0))})
        picam2.set_controls({"ExposureTime": CAL_EXPOSURE_US})
    else:
        picam2.set_controls({"AeEnable": True, "AwbEnable": True})
    sleep(1)
    log("autofocusing" + (" (Mothbeams and flash on)" if flash else " (Mothbeams on, no flash)"))
    if flash:
        lights.flash_on()
    else:
        lights.hw.attract_on()
    try:
        picam2.start(show_preview=False)
        for i in range(5 if flash else 12):           # auto-exposure settles; longer exposures need more frames
            md = picam2.capture_metadata()
            log(f"{i} brightness: exposure {md.get('ExposureTime')} gain {md.get('AnalogueGain')} lens {md.get('LensPosition')}")
        md = picam2.capture_metadata()
        exposure, gain, colour = md.get("ExposureTime"), md.get("AnalogueGain"), md.get("ColourGains")
        sleep(0.1)
        ok = picam2.autofocus_cycle()
    finally:
        if flash:
            lights.flash_off()
    md = picam2.capture_metadata()
    picam2.stop()
    lens, state = md.get("LensPosition"), md.get("AfState")
    focused = bool(ok) and state == 2
    lo, hi = af_limits
    if not focused:
        note = (f"autofocus FAILED ({AF_STATE_NAMES.get(state, state)}): nothing sharp to focus on, or something "
                f"covering the lens -- keeping {previous_lens}")
        use = previous_lens
    elif not lo <= lens <= hi:
        note = f"autofocus REJECTED: {lens} is outside LensPositionMin/Max {lo}-{hi} -- keeping {previous_lens}"
        use = previous_lens
    else:
        note, use = "", lens
    if note:
        log(note)
    return dict(lens=use, exposure=exposure, gain=gain, colour=colour, af=AF_STATE_NAMES.get(state, state),
                af_lens=lens, focused=focused and not note, note=note)


def describe_focus(lens):
    try:
        lens = float(lens)
    except (TypeError, ValueError):
        return "?"
    return "infinity" if lens <= 0 else f"about {100.0 / lens:.0f} cm"


def capture(picam2, flush=True):
    """picam2.capture_request with a bounded wait (TakePhoto's fallback for picamera2 without one)."""
    try:
        return picam2.capture_request(flush=flush, wait=CAPTURE_TIMEOUT_S)
    except TypeError:
        return picam2.capture_request(flush=flush)


def keep_frame(picam2, request, fmt, yuv_module, mapped_array):
    """TakePhoto.keep_frame(): JPEG bytes (YUV) or a PIL image (RGB), plus the metadata. Releases it."""
    if fmt == yuv_module.YUV:
        main = picam2.camera_configuration()["main"]
        with mapped_array(request, "main") as m:
            img = ("jpeg", yuv_module.encode_yuv420_jpeg(m.array, main["size"][0], main["size"][1], main["stride"],
                                                        quality=JPEG_QUALITY), tuple(main["size"]))
    else:
        img = request.make_image("main")
    md = request.get_metadata()
    request.release()
    return img, md


def luma_of(picam2, request, mapped_array, pg):
    main = picam2.camera_configuration()["main"]
    with mapped_array(request, "main") as m:
        return pg.luma_thirds(m.array, width=main["size"][0], height=main["size"][1])


def night_folder(root, name, now):
    """photos_test/<name>_<date>_tests/ -- the night's date like TakePhoto (noon to noon)."""
    day = now if now.hour >= 12 else now - timedelta(days=1)
    folder = os.path.join(root, f"{name}_{day:%Y-%m-%d}_tests")
    os.makedirs(folder, exist_ok=True)
    return folder


def save_photo(img, md, kind, ctx, pgs_info=None):
    """JPEG with TakePhoto's EXIF into photos_test/. Returns the path."""
    now = ctx["now"]()
    off = int(round(ctx["utc"] * 60))
    stamp = now.strftime("%Y-%m-%dT%H-%M-%S") + f"{'+' if off >= 0 else '-'}{abs(off) // 60:02d}-{abs(off) % 60:02d}"
    image_id = f"{ctx['name']}_{stamp}_TEST-{kind.upper()}"
    path = os.path.join(night_folder(ctx["root"], ctx["name"], now), image_id + ".jpg")
    is_bytes = isinstance(img, tuple)
    exif = None
    exif_mod = ctx.get("exif")
    if exif_mod is not None:
        exif = exif_mod.build_exif_bytes(
            metadata=md, requested_exposure_us=md.get("ExposureTime"), image_size=img[2] if is_bytes else img.size,
            capture_time=now, utc_offset_hours=ctx["utc"], computer_name=ctx["name"],
            software_version=ctx["version"], sensor_name=ctx.get("sensor", ""), lat=ctx.get("lat"), lon=ctx.get("lon"),
            diagnostics=ctx.get("diagnostics") or {}, hdr_index=0, hdr_count=1, image_id=image_id,
            flash_fired=kind in ("flash", "pgs"), body_model=ctx.get("body"), device=ctx.get("device"),
            pseudo_global=pgs_info)
    if is_bytes:
        data, err = ctx["yuv"].add_exif(img[1], exif)
        if err:
            log(f"could not add EXIF ({err}) -- saving without it")
        ctx["yuv"].write_atomically(path, data)
    else:
        kw = {"quality": JPEG_QUALITY}
        if exif:
            kw["exif"] = exif
        img.convert("RGB").save(path, "JPEG", **kw)
    print(f"Image saved to {path}", flush=True)
    return path


def take_photo(picam2, ctx, kind, cal, settings, sleep=time.sleep):
    """The photo itself, on a camera that has not been started yet. Returns the saved path."""
    yuv, pg, hw, lights = ctx["yuv"], ctx["pg"], ctx["hw"], ctx["lights"]
    size = ctx["size"]
    flip = ctx["vflip"]
    main = {"size": size, "format": ctx["format"]}
    kwargs = dict(main=main, raw=None, lores=None, colour_space=ctx["ColorSpace"].Sycc())
    if flip:
        kwargs["transform"] = ctx["Transform"](vflip=True, hflip=True)
    picam2.configure(picam2.create_still_configuration(**kwargs))
    controls = {k: v for k, v in settings.items() if k not in NOT_CONTROLS}
    controls.update(LensPosition=float(cal["lens"]), ExposureTime=int(cal["exposure"]), AnalogueGain=float(cal["gain"]))
    if kind == "auto":
        controls["AwbEnable"] = False                  # the balance auto-white-balance found, fixed for the photo
        colour = cal.get("colour") or FIXED_COLOUR_GAINS
    else:
        colour = FIXED_COLOUR_GAINS                    # TakePhoto's white-LED balance
    picam2.set_controls(controls)
    picam2.set_controls({"ColourGains": tuple(colour)})
    result("settings", lens=round(float(cal["lens"]), 3), focus=describe_focus(cal["lens"]).replace(" ", "_"),
           exposure_us=int(cal["exposure"]), gain=round(float(cal["gain"]), 3), source=cal["source"].replace(" ", "_"))

    if kind == "pgs":
        return _take_pgs(picam2, ctx, cal, settings, sleep)

    if kind in ("noflash", "auto"):
        hw.attract_on()                                # the Mothbeams, as in a session; the flash stays off
    sleep(1)
    picam2.start()
    sleep(3)                                           # TakePhoto: exposure and lens settle
    if kind == "flash":
        lights.flash_on()
    try:
        request = capture(picam2)
    finally:
        if kind == "flash":
            lights.flash_off()
    img, md = keep_frame(picam2, request, ctx["format"], yuv, ctx["MappedArray"])
    picam2.stop()
    result("photo", exposure_us=md.get("ExposureTime"), gain=round(float(md.get("AnalogueGain", 0) or 0), 3),
           flash="yes" if kind == "flash" else "no")
    return save_photo(img, md, kind, ctx)


def _take_pgs(picam2, ctx, cal, settings, sleep):
    """A pseudo-global photo, forced: TakePhoto's steps, the box's state only read, ambient light allowed."""
    pg, hw, lights, yuv = ctx["pg"], ctx["hw"], ctx["lights"], ctx["yuv"]
    cfg = pg.read_config(dict(settings))
    state = pg.load_state(ctx["pgs_state"])            # read only: the correction the box has learned
    hw.attract_on()                                    # the Mothbeams on, as in a session
    sleep(1)
    picam2.start()
    sleep(3)
    # The reference: one normal frame (Mothbeams + flash, the calibrated exposure), measured, never saved.
    lights.flash_on()
    try:
        ref = capture(picam2)
    finally:
        lights.flash_off()
    thirds = luma_of(picam2, ref, ctx["MappedArray"], pg)
    ref.release()
    target = round(sum(thirds) / 3, 4)
    md = picam2.capture_metadata()
    readout = float(md.get("FrameDuration") or 400000)
    timing = pg.plan_timing(readout, cfg["flash_us"], cfg["window_ms"])
    max_gain = float(picam2.camera_controls["AnalogueGain"][1])
    pulse, gain = pg.pulse_and_gain(cal["exposure"], cal["gain"], cfg["flash_us"], max_gain, state["correction"])
    log(f"pseudo-global: target brightness {target}, readout {readout / 1000:.0f} ms, exposure "
        f"{timing['exposure_us'] / 1000:.0f} ms, flash {pulse} us, gain {gain}")
    picam2.set_controls({"ExposureTime": timing["exposure_us"], "FrameDurationLimits": (timing["frame_us"], timing["frame_us"]),
                         "AnalogueGain": gain})
    pulser = ctx["pulser"](hw.pseudo_global_flash_pin())
    pulser.open()

    class _Cam:                                        # TakePhoto's _CameraWithWait
        def capture_request(self, wait=None):
            try:
                return picam2.capture_request(wait=wait)
            except TypeError:
                return picam2.capture_request()

    def fire(micros):
        rt = pg.realtime_priority(True)
        try:
            return pulser.pulse(micros)
        finally:
            if rt:
                pg.realtime_priority(False)

    lights.arm()                                       # TakePhoto arms its flash watchdog here too
    try:
        req, info = pg.capture_one(_Cam(), fire, pulse, timing, lambda r: luma_of(picam2, r, ctx["MappedArray"], pg),
                                   sync=cfg["sync"], target=target, ambient_limit=float("inf"),
                                   timeout_s=CAPTURE_TIMEOUT_S, lights_off=hw.attract_channels_off,
                                   lights_on=hw.attract_on)
    finally:
        pulser.close()
        lights.flash_off()                             # the pin low through mothbox_hw too; disarms the watchdog
    if req is None:
        picam2.stop()
        why = info.get("reason", "?") + (f": {info['detail']}" if info.get("detail") else "")
        result("pgs", ok="no", reason=why.replace(" ", "_"), target=target)
        log(f"the pseudo-global photo failed ({why})")
        raise SystemExit(3)
    info["gain"] = gain
    img, md = keep_frame(picam2, req, ctx["format"], yuv, ctx["MappedArray"])
    picam2.stop()
    amb = info.get("ambient")
    too_bright = pg.ambient_too_bright(amb, target, cfg["ambient_limit"]) if amb is not None else False
    result("pgs", ok="yes", ambient=amb, target=target, limit=cfg["ambient_limit"], too_bright="yes" if too_bright else "no",
           pulse_us=pulse, gain=gain, lights_off_s=info.get("lights_off_s"))
    return save_photo(img, md, "pgs", ctx, pgs_info=info)


# ------------------------------------------------------------------ main

def _restart(argv):
    """Like TakePhoto after a calibration: a fresh process (and camera) for the photo."""
    try:
        import signal
        signal.alarm(0)                                # a pending alarm survives exec; its handler does not
    except Exception:
        pass
    os.execv(sys.executable, [sys.executable, os.path.abspath(__file__), *argv])


def main(argv=None, deps=None):
    """deps (tests): picamera2, libcamera, hw, state_dir, camera_csv, root, now, sleep, restart, session_ok, lock."""
    ap = argparse.ArgumentParser(description="the web app's Test photo types")
    ap.add_argument("--kind", choices=KINDS, required=True)
    ap.add_argument("--photo", action="store_true", help="(internal) the photo after a calibration")
    ap.add_argument("--lens", type=float)
    ap.add_argument("--exposure", type=float)
    ap.add_argument("--gain", type=float)
    ap.add_argument("--colour", default="")
    ap.add_argument("--source", default="")
    a = ap.parse_args(argv)
    d = deps or {}
    sleep = d.get("sleep", time.sleep)

    import session
    if not d.get("session_ok", lambda: session.read_state() == session.DEBUG)():
        log("only in Debug mode -- nothing done")
        return 2
    camera_lock = d.get("lock", _take_lock)()          # held (by this variable) until main() returns
    if camera_lock is None:
        print("[test_camera] a previous photo is still in progress -- try again in a minute", flush=True)
        return 0

    import box_info
    state_dir = d.get("state_dir", box_info.STATE_DIR)
    import capture_yuv as yuv
    if "picamera2" not in d:
        log(yuv.setup_libcamera_env())                 # before picamera2 loads, as TakePhoto does
    import pseudo_global as pg
    picam_mod = d.get("picamera2") or __import__("picamera2")
    libcam = d.get("libcamera") or __import__("libcamera")
    hw = d.get("hw") or __import__("mothbox_hw")
    lights = Lights(hw, popen=d.get("popen", subprocess.Popen))
    settings = read_camera_settings(d.get("camera_csv", CAMERA_CSV))
    now_s = time.time()

    if a.kind == "pgs" and hw.pseudo_global_flash_pin() is None:
        result("pgs", ok="no", reason="this_board's_flash_is_a_relay_(DIY):_too_slow_for_a_pseudo-global_flash")
        log("a pseudo-global photo needs the Pro's flash -- this is a DIY")
        return 3

    if "picamera2" not in d:
        import signal

        def _watchdog(signum, frame):
            hw.flash_off()
            log(f"no result within {WATCHDOG_S} s -- stopped")
            sys.exit(4)
        signal.signal(signal.SIGALRM, _watchdog)
        signal.alarm(WATCHDOG_S)

    try:
        picam2 = picam_mod.Picamera2()
    except Exception as e:
        log(f"camera unavailable ({e.__class__.__name__}: {e})")
        return 4

    lo, hi = float(settings.get("LensPositionMin", 0.4)), float(settings.get("LensPositionMax", 16.7))
    restart = d.get("restart", _restart)

    # ---- calibration first? (TakePhoto's rule; 'calibrate' always, 'auto' its own no-flash one)
    if not a.photo:
        if a.kind == "auto":
            cal = calibrate(picam2, lights, settings, box_calibration(state_dir)["lens"], flash=False,
                            af_limits=(lo, hi), sleep=sleep)
            result("calibration", kind="auto", lens=round(float(cal["lens"]), 3), focus=describe_focus(cal["lens"]).replace(" ", "_"),
                   exposure_us=cal["exposure"], gain=round(float(cal["gain"] or 0), 3), af=cal["af"])
            picam2.close()
            colour = ",".join(f"{c:.4f}" for c in cal["colour"]) if cal.get("colour") else ""
            return restart(["--kind", "auto", "--photo", "--lens", str(cal["lens"]), "--exposure", str(cal["exposure"]),
                            "--gain", str(cal["gain"]), "--colour", colour, "--source", "auto-exposure and autofocus"])
        current, due = choose_calibration(settings, state_dir, now_s)
        if a.kind == "calibrate" or due:
            if due and a.kind != "calibrate":
                log(f"{current['source']} is older than AutoCalibrationPeriod -- calibrating first, as TakePhoto would")
            cal = calibrate(picam2, lights, settings, current["lens"], flash=True, af_limits=(lo, hi), sleep=sleep)
            cal["time"] = now_s
            save_test_calibration(state_dir, cal)      # this script's own file: TakePhoto never reads it
            result("calibration", kind="flash", lens=round(float(cal["lens"]), 3), focus=describe_focus(cal["lens"]).replace(" ", "_"),
                   exposure_us=cal["exposure"], gain=round(float(cal["gain"] or 0), 3), af=cal["af"],
                   saved="test_calibration_only")
            picam2.close()
            if a.kind == "calibrate":
                return 0
            return restart(["--kind", a.kind, "--photo", "--lens", str(cal["lens"]), "--exposure", str(cal["exposure"]),
                            "--gain", str(cal["gain"]), "--source", "a new test calibration"])
        cal = current
    else:
        colour = tuple(float(c) for c in a.colour.split(",")) if a.colour else None
        cal = dict(lens=a.lens, exposure=a.exposure, gain=a.gain, colour=colour, source=a.source or "a new test calibration")

    # ---- the photo
    bi = box_info
    ram = yuv.ram_mb()
    fmt, why = yuv.choose_format(settings.get("CaptureFormat", "auto"), ram, 0)
    log(f"capture format {fmt} ({why}; {ram} MB RAM)")
    vf = settings.get("VerticalFlip", "auto")
    exif_mod = d.get("exif", "load")
    if exif_mod == "load":
        try:
            import mothbox_exif as exif_mod
        except Exception:
            exif_mod = None
    ctx = dict(
        yuv=yuv, pg=pg, hw=hw, lights=lights, format=fmt, root=d.get("root", TEST_PHOTO_ROOT),
        size=(9248, 6944) if "Pi 5" in _model() or "picamera2" in d else (9000, 6000),
        vflip=hw.vertical_flip_default() if str(vf).lower() == "auto" else int(vf),
        ColorSpace=libcam.ColorSpace, Transform=libcam.Transform, MappedArray=picam_mod.MappedArray,
        now=d.get("now", datetime.now), name=bi.read_control(state_dir, "name.txt", "name", "errorname"),
        version=bi.read_control(state_dir, "softwareversion.txt", "softwareversion", "?"),
        utc=_num(bi.read_control(state_dir, "utc.txt", "utc", "0"), 0.0),
        lat=bi.read_control(state_dir, "lat.txt", "lat", None), lon=bi.read_control(state_dir, "lon.txt", "lon", None),
        exif=exif_mod, body=getattr(hw, "body_name", lambda: "Mothbox")(),
        pgs_state=os.path.join(state_dir, "pgs_state.txt"), pulser=d.get("pulser", pg.FlashPulser),
    )
    if exif_mod is not None:
        try:
            ctx["device"] = exif_mod.load_device_from_settings()
            ctx["diagnostics"] = exif_mod.read_latest_diagnostics()
        except Exception:
            pass
    try:
        ctx["sensor"] = picam2.camera_properties.get("Model", "")
    except Exception:
        ctx["sensor"] = ""
    try:
        take_photo(picam2, ctx, a.kind, cal, settings, sleep=sleep)
    finally:
        try:
            hw.flash_off()
        except Exception:
            pass
        lights._disarm()
    return 0


def _model():
    try:
        with open("/proc/device-tree/model") as f:
            return f.read()
    except OSError:
        return ""


def _take_lock():
    """TakePhoto's lock (non-blocking). The open file, or None when the camera is in use."""
    import fcntl
    try:
        f = open(LOCK_PATH, "w")
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        return None


if __name__ == "__main__":
    sys.exit(main() or 0)
