#!/usr/bin/python3
"""
take_test_photo.py -- the web app's "Test photo": runs TakePhoto.py as its own process, in Debug mode
only, and reports how it went. TakePhoto.py itself is NOT changed.

Why Debug mode only: there, cron is off (DebugMode.py), so nothing else starts TakePhoto, and the
session state is "debug", which TakePhoto already accepts. TakePhoto's own single-instance lock
(/run/mothbox_takephoto.lock) is the second safety net. Party mode writes the same session state but
loops the lights, so the mode itself (mode.txt) must be DEBUG.

What TakePhoto does NOT do for a hand-launched run, and this module does instead:
  * the lights come first. From fully dark (Debug mode), TakePhoto switches the 12 V rail, the UV and the
    flash on from cold while the camera starts, and on a real box that cut the power ~1 s later (Dec 2026,
    TalentCell 12 V battery). An Active session never does that: cron's Attract_On.py has the UV on before any
    photo. So Attract_On.py runs first and gets PRIME_WAIT_S seconds, as in an Active session. Tested by hand:
    Attract_On.py, 3 s, TakePhoto.py worked; TakePhoto.py alone, or after only a flash-and-rail-up, died.
  * "photo not due": with photo_interval above 1 it skips a photo taken too soon after the last one.
    The stamp (last_photo_time.txt) is set to 0 for the run and put back afterwards.
  * calibration: a test photo is for adjusting the set-up in the field, so it should always re-focus and
    re-measure the light. TakePhoto calibrates when AutoCalibration is on AND the last calibration is older
    than AutoCalibrationPeriod, so lastcalibration.txt is set to 0 for the run. If the user turned
    AutoCalibration off in camera_settings.csv nothing is touched and TakePhoto skips it as usual. When
    TakePhoto calibrates it stamps the new time itself and that stays; if it never got that far (the photo
    failed) the old value is put back, so a failed test does not change when the next scheduled calibration is due.
  * lights: it turns the Mothbeams (UV) on but only the flash off. Debug keeps everything dark, so
    Attract_Off.py and Flash_Off.py run when the photo is over, whatever the outcome.

A watcher thread owns each job from start to finish, so the clean-up happens even when nobody is
looking at the page. State lives in memory (a restart of the web app forgets it).

    TestPhoto().availability() -> (ok, message)       can a photo be taken right now?
    TestPhoto().start()        -> (started?, message)
    TestPhoto().will_recalibrate() -> bool           will this photo re-focus first? (False when AutoCalibration is off)
    TestPhoto().status()       -> {"state": "idle" | "running" | "done" | "failed", "phase": "lights" | "camera" (while running), ...}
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
LIGHTS_ON = MOTHBOX + "/Attract_On.py"
LIGHTS_OFF = (MOTHBOX + "/Attract_Off.py", MOTHBOX + "/Flash_Off.py")
LOG_PATH = MOTHBOX + "/logs/TestPhoto_log.txt"   # shows up in the Logs pages too
PHOTO_ROOTS = (MOTHBOX + "/photos", MOTHBOX + "/photos_backedup")
PRIME_WAIT_S = 3             # how long the Mothbeams burn before the camera script starts (as tested by hand)
TIMEOUT_S = 300            # TakePhoto's own watchdog gives up at 150 s, and a calibration restarts it once
TAIL_LINES = 12
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".bmp")
CALIBRATION_DUE = "lastcalibration=0\n"      # TakePhoto: "never calibrated", so a calibration is due
SAVED = re.compile(r"^Image saved to (.+?)\s*$", re.M)           # what TakePhoto prints per file
REASONS = (                                                      # (text in the log, what to tell the person)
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
    import box_status
    import session
    mode = box_status.read_control(state_dir or _state_dir(), "mode.txt", "mode", "").upper()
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


def _default_prime(script_dir=MOTHBOX, wait_s=PRIME_WAIT_S):
    """Mothbeams on, then a few seconds to settle, BEFORE TakePhoto starts (see the top). Raises if the lights will not come on."""
    r = subprocess.run([sys.executable, LIGHTS_ON], cwd=script_dir if os.path.isdir(script_dir) else None,
                       timeout=30, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"Attract_On.py ended with code {r.returncode}: {(r.stderr or r.stdout).strip()[-200:]}")
    time.sleep(wait_s)


def _default_camera_csv():
    try:
        import mothbox_paths
        return str(mothbox_paths.CAMERA_CSV)
    except Exception:
        return "/boot/firmware/mothbox_custom/camera_settings.csv"


def _auto_calibration_on(camera_csv):
    """Is AutoCalibration on in camera_settings.csv? Missing file or row = on (TakePhoto's own default)."""
    try:
        with open(camera_csv, newline="", encoding="utf-8-sig") as f:
            for row in csv.reader(f):
                if row and row[0].strip() == "AutoCalibration":
                    return (row[1].strip().lower() if len(row) > 1 else "") not in ("0", "false", "no", "off", "")
    except OSError:
        pass
    return True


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
                 timeout_s=TIMEOUT_S, stamp_path=None, lights_off=None, photo_roots=PHOTO_ROOTS, running=None, prime=None,
                 calibration_path=None, camera_csv=None):
        self.script, self.log_path = script, log_path
        self.allowed = allowed or _default_allowed
        self.popen, self.clock, self.timeout_s = popen, clock, timeout_s
        self.stamp_path = stamp_path or os.path.join(_state_dir(), "last_photo_time.txt")
        self.lights_off = lights_off or _default_lights_off
        self.photo_roots = photo_roots
        self.running = running or _default_running
        self.prime = prime or _default_prime
        self.calibration_path = calibration_path or os.path.join(_state_dir(), "lastcalibration.txt")
        self.camera_csv = camera_csv or _default_camera_csv()
        self._job = None
        self._lock = threading.Lock()

    # ---- can it run?
    def availability(self):
        ok, msg = self.allowed()
        return bool(ok), msg or ""

    def will_recalibrate(self):
        return _auto_calibration_on(self.camera_csv)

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
            job = dict(state="running", phase="lights", started=self.clock(), message="", output=[], paths=[])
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
            return {k: v for k, v in dict(job, elapsed=end - job["started"]).items() if k not in ("proc", "stamp", "before", "calibration")}

    # ---- the worker: owns the job from the first light to the last clean-up
    def _run(self, job):
        proc, timed_out, rc, error = None, False, None, None
        try:
            try:
                self.prime()                                   # Mothbeams on first, camera second
            except Exception as e:
                error = f"Could not switch the lights on, so no photo was taken: {e}"
            if error is None:
                job["phase"] = "camera"
                try:
                    job["stamp"] = self._backdate_stamp()
                    if self.will_recalibrate():
                        job["calibration"] = self._set_file(self.calibration_path, CALIBRATION_DUE)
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
            try:
                self._restore_stamp(job.get("stamp"))
            except Exception as e:
                print(f"[take_test_photo] could not restore last_photo_time: {e}", flush=True)
            try:
                self._restore_file(self.calibration_path, job.get("calibration"), only_if=CALIBRATION_DUE)
            except Exception as e:
                print(f"[take_test_photo] could not restore lastcalibration: {e}", flush=True)
            with self._lock:
                if error:
                    job.update(state="failed", finished=self.clock(), message=error, output=self._tail(self._read_log()) if proc else [])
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

    def _set_file(self, path, text):
        """Replace a small state file atomically. Returns what to put back: ("text", old) or ("absent", None)."""
        try:
            with open(path) as f:
                before = ("text", f.read())
        except OSError:
            before = ("absent", None)
        self._write(path, text)
        return before

    @staticmethod
    def _write(path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def _restore_file(self, path, before, only_if=None):
        """Put a file back as `before` says. With only_if, only when the file still holds exactly that
        (i.e. nobody has written a newer value since: TakePhoto's own fresh stamp is kept)."""
        if not before:
            return
        if only_if is not None:
            try:
                with open(path) as f:
                    if f.read() != only_if:
                        return
            except OSError:
                return
        kind, text = before
        if kind == "absent":
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
        else:
            self._write(path, text)

    def _backdate_stamp(self):
        """Make the photo 'due' for TakePhoto (see the top). Returns what to put back."""
        return self._set_file(self.stamp_path, "0")

    def _restore_stamp(self, before):
        self._restore_file(self.stamp_path, before)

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
