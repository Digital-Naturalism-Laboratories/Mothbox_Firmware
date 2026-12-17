#!/usr/bin/python3
"""
take_test_photo.py -- the web app's "Test photo": runs TakePhoto.py as its own process, in Debug mode
only, and reports how it went.

It stays OUT of the photo pipeline. TakePhoto.py is run exactly as cron runs it, with no flags, and this
module never writes to the files TakePhoto and the Scheduler keep (last_photo_time.txt,
lastcalibration.txt, the settings): it only READS them, to tell the person beforehand what will happen.
So a test photo is a normal photo:
  * "photo not due": with photo_interval above 1, TakePhoto skips a photo taken too soon after the last
    one. The page says how long to wait (photo_wait_s) instead of offering a button that would do nothing.
  * calibration: TakePhoto re-focuses and re-measures the light when AutoCalibration is on and the last
    calibration is older than AutoCalibrationPeriod. The page says whether this photo will (will_recalibrate).
  * lights: TakePhoto leaves the Mothbeams (UV) on after a photo and only switches the flash off. Debug mode
    keeps the box dark, so Attract_Off.py and Flash_Off.py run when the job ends, whatever the outcome
    (putting the box back in its Debug state, not changing anything TakePhoto keeps).

Why Debug mode only: there, cron is off (DebugMode.py), so nothing else starts TakePhoto, and the session
state is "debug", which TakePhoto already accepts. TakePhoto's own single-instance lock
(/run/mothbox_takephoto.lock) is the second safety net. Party mode writes the same session state but loops
the lights, so the mode itself (mode.txt) must be DEBUG.

A watcher thread owns each job from start to finish, so the clean-up happens even when nobody is looking at
the page. State lives in memory (a restart of the web app forgets it).

    TestPhoto().availability()     -> (ok, message)    can a photo be taken right now?
    TestPhoto().start()            -> (started?, message)
    TestPhoto().will_recalibrate() -> bool             will this photo re-focus first?
    TestPhoto().status()           -> {"state": "idle" | "running" | "done" | "failed", ...}
"""
import csv
import os
import re
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

MOTHBOX = "/home/pi/Desktop/Mothbox"
TAKEPHOTO = MOTHBOX + "/TakePhoto.py"            # by full path: the Scheduler's pgrep looks for "Mothbox/TakePhoto.py"
LIGHTS_OFF = (MOTHBOX + "/Attract_Off.py", MOTHBOX + "/Flash_Off.py")
LOG_PATH = MOTHBOX + "/logs/TestPhoto_log.txt"   # shows up in the Logs pages too
PHOTO_ROOTS = (MOTHBOX + "/photos", MOTHBOX + "/photos_backedup")
TIMEOUT_S = 300            # TakePhoto's own watchdog gives up at 150 s, and a calibration restarts it once
TAIL_LINES = 12
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".bmp")
EARLY_MIN = 0.55           # TakePhoto.is_photo_due() takes a photo up to 33 s before the interval is up
AUTOCAL_PERIOD_DEFAULT = 1000                                    # TakePhoto's default when the row is missing
SAVED = re.compile(r"^Image saved to (.+?)\s*$", re.M)           # what TakePhoto prints per file
REASONS = (                                                      # (text in the log, what to tell the person)
    ("photo not due yet", "The camera skipped it: a photo was taken too recently (photo_interval). Try again in a minute."),
    ("previous photo is still in progress", "The camera is busy with another photo. Wait a minute and try again."),
    ("not enough space", "There is not enough free space on the box to take a photo."),
    ("camera unavailable", "The camera did not respond. Check that it is plugged in, then try again."),
)
MODE_NAMES = {"HI_POW": "HI POWER", "ACTIVE": "Active", "PARTY": "Party", "STANDBY": "Standby"}


def _state_dir():
    try:
        import mothbox_paths
        return str(mothbox_paths.STATE_ROOT)
    except Exception:
        return "/var/lib/mothbox/state"


def _default_allowed(state_dir=None):
    """(ok, message): Debug mode, session state 'debug'."""
    import box_info
    import session
    mode = box_info.read_control(state_dir or _state_dir(), "mode.txt", "mode", "").upper()
    if mode != "DEBUG":
        shown = MODE_NAMES.get(mode, mode.title()) if mode else "unknown"
        return False, (f"Test photos only work in Debug mode. This box is in {shown} mode: "
                       f"switch it to Debug and restart it to take a test photo.")
    if session.read_state() != session.DEBUG:
        return False, "The box is still starting up. Try again in a minute."
    return True, ""


def _default_lights_off(script_dir=MOTHBOX):
    for name in LIGHTS_OFF:
        try:
            subprocess.run([sys.executable, name], cwd=script_dir if os.path.isdir(script_dir) else None,
                           timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            print(f"[take_test_photo] could not run {name}: {e}", flush=True)


def _default_camera_csv():
    try:
        import mothbox_paths
        return str(mothbox_paths.CAMERA_CSV)
    except Exception:
        return "/boot/firmware/mothbox_custom/camera_settings.csv"


def _camera_setting(camera_csv, key):
    """A row of camera_settings.csv as text, or None if missing."""
    try:
        with open(camera_csv, newline="", encoding="utf-8-sig") as f:
            for row in csv.reader(f):
                if row and row[0].strip() == key:
                    return row[1].strip() if len(row) > 1 else ""
    except OSError:
        pass
    return None


def _auto_calibration_on(camera_csv):
    """Is AutoCalibration on in camera_settings.csv? Missing file or row = on (TakePhoto's own default)."""
    v = _camera_setting(camera_csv, "AutoCalibration")
    if v is None:
        return True
    return v.lower() not in ("0", "false", "no", "off", "")


def _number(path, key=None):
    """A number from a state file -- bare ('1765432100.5') or key=value -- or None. Read only."""
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return None
    if key:
        for line in text.splitlines():
            if "=" in line and line.split("=", 1)[0].strip() == key:
                text = line.split("=", 1)[1]
                break
        else:
            return None
    try:
        return float(text.strip())
    except ValueError:
        return None


def photo_wait_s(state_dir, now):
    """
    Seconds until TakePhoto would take a photo, 0 if it would now. Mirrors TakePhoto.is_photo_due()
    (photo_interval minutes, minus EARLY_MIN, after last_photo_time; a stamp in the future is ignored),
    reading the same files and changing none.
    """
    interval = _number(os.path.join(state_dir, "photo_interval.txt"), "photo_interval")
    interval = 1 if interval is None else int(interval)
    if interval <= 1:
        return 0
    last = _number(os.path.join(state_dir, "last_photo_time.txt"))
    if last is None:
        return 0
    elapsed_min = (now - last) / 60.0
    if elapsed_min < -1:
        return 0
    return max(0, int((interval - EARLY_MIN - elapsed_min) * 60 + 0.999))


def _default_running():
    """Is any TakePhoto.py running (by anyone)?"""
    try:
        r = subprocess.run(["pgrep", "-f", "Mothbox/TakePhoto.py"], capture_output=True, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def _list_photos(roots):
    """The set of image file paths in <root>/<night>/ (names only: no stat per file, so it is quick even with many photos)."""
    found = set()
    for root in roots:
        try:
            with os.scandir(root) as nights:
                for night in nights:
                    if not night.is_dir(follow_symlinks=False):
                        continue
                    with os.scandir(night.path) as files:
                        found.update(f.path for f in files if f.name.lower().endswith(IMAGE_EXTENSIONS))
        except OSError:
            continue
    return found


class TestPhoto:
    __test__ = False                    # not a pytest class

    def __init__(self, script=TAKEPHOTO, log_path=LOG_PATH, allowed=None, popen=subprocess.Popen, clock=time.time,
                 timeout_s=TIMEOUT_S, lights_off=None, photo_roots=PHOTO_ROOTS, running=None, camera_csv=None,
                 state_dir=None):
        self.script, self.log_path = script, log_path
        self.allowed = allowed or _default_allowed
        self.popen, self.clock, self.timeout_s = popen, clock, timeout_s
        self.lights_off = lights_off or _default_lights_off
        self.photo_roots = photo_roots
        self.running = running or _default_running
        self.camera_csv = camera_csv or _default_camera_csv()
        self.state_dir = state_dir or _state_dir()
        self._job = None
        self._lock = threading.Lock()

    # ---- can it run?
    def wait_s(self):
        """Seconds before TakePhoto would take a photo (photo_interval), 0 if now."""
        return photo_wait_s(self.state_dir, self.clock())

    def availability(self):
        ok, msg = self.allowed()
        if not ok:
            return False, msg or ""
        wait = self.wait_s()
        if wait:
            return False, (f"The camera takes at most one photo every few minutes (photo_interval), and the last one "
                           f"was taken recently. Try again in {wait} s.")
        return True, ""

    def will_recalibrate(self):
        """Will TakePhoto re-focus and re-measure the light first? (AutoCalibration on and the period passed.)"""
        if not _auto_calibration_on(self.camera_csv):
            return False
        try:
            period = int(float(_camera_setting(self.camera_csv, "AutoCalibrationPeriod")))
        except (TypeError, ValueError):
            period = AUTOCAL_PERIOD_DEFAULT
        last = _number(os.path.join(self.state_dir, "lastcalibration.txt"), "lastcalibration") or 0
        return self.clock() - last > period

    # ---- start
    def start(self):
        with self._lock:
            if self._job and self._job["state"] == "running":
                return False, "A test photo is already being taken."
            ok, msg = self.availability()
            if not ok:
                return False, msg
            if self.running():
                return False, "The camera is busy with another photo. Wait a minute and try again."
            job = dict(state="running", started=self.clock(), message="", output=[], paths=[])
            job["before"] = _list_photos(self.photo_roots)       # what was there already (the fallback for finding the new photo)
            self._job = job
            threading.Thread(target=self._run, args=(job,), daemon=True).start()
            return True, "Started."

    # ---- progress
    def status(self):
        with self._lock:
            job = self._job
            if job is None:
                return dict(state="idle")
            end = job.get("finished") or self.clock()
            return {k: v for k, v in dict(job, elapsed=end - job["started"]).items() if k not in ("proc", "before")}

    # ---- the worker: owns the job from launch to the last clean-up
    def _run(self, job):
        proc, timed_out, rc, error = None, False, None, None
        try:
            try:
                os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
                with open(self.log_path, "w") as log:
                    proc = self.popen([sys.executable, self.script], stdout=log, stderr=subprocess.STDOUT,
                                      cwd=os.path.dirname(self.script) or None, start_new_session=True,
                                      env=dict(os.environ, PYTHONUNBUFFERED="1"))
                job["proc"] = proc
            except Exception as e:
                error = f"Could not start the camera script: {e}"
            if proc is not None:
                try:
                    rc = proc.wait(timeout=self.timeout_s)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    self._stop(proc)
                except Exception:
                    pass
        finally:
            try:
                self.lights_off()                      # Debug mode is dark; the photo leaves the Mothbeams on
            except Exception as e:
                print(f"[take_test_photo] lights-off failed: {e}", flush=True)
            with self._lock:
                if error:
                    job.update(state="failed", finished=self.clock(), message=error, output=[])
                else:
                    self._conclude(job, rc, timed_out)

    def _conclude(self, job, rc, timed_out):
        text = self._read_log()
        paths = SAVED.findall(text) or sorted(_list_photos(self.photo_roots) - job.get("before", set()))
        job["finished"] = self.clock()
        if timed_out:
            job.update(state="failed", output=self._tail(text),
                       message=f"No photo after {int(self.timeout_s)} seconds, so the camera script was stopped.")
        elif paths:
            job.update(state="done", paths=paths)
        else:
            reason = next((msg for key, msg in REASONS if key in text.lower()), None)
            job.update(state="failed", output=self._tail(text),
                       message=reason or f"No photo was saved (the camera script ended with code {rc}). The end of its log is below.")

    # ---- helpers
    def _read_log(self):
        try:
            with open(self.log_path, errors="replace") as f:
                return f.read()
        except OSError:
            return ""

    @staticmethod
    def _tail(text):
        return [l for l in text.splitlines() if l.strip()][-TAIL_LINES:]

    @staticmethod
    def _stop(proc):
        """Stop the whole process group: SIGTERM, then SIGKILL if it ignores that."""
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except OSError:
                return
            try:
                proc.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                continue


if __name__ == "__main__":
    t = TestPhoto()
    print("available:", t.availability())
    print("will re-focus first:", t.will_recalibrate())
