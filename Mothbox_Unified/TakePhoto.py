#!/usr/bin/python

"""
TakePhoto - Andy Quitmeyer - Public Domain

Takes one full-resolution (64 MP) photo -- or an HDR set -- on a Mothbox Pro or DIY.
cron starts it every minute; it only runs inside a capture window (session.py) and
when photo_interval minutes have passed since the last photo.

Order of operations
-------------------
1. Guards: inside a capture window? no other TakePhoto running? photo due? enough
   free space?
2. Setup: Pi 5 camera pipeline config (pisp_mothbox.yaml: Pi multi-frame HDR off,
   saves ~129 MB), read camera_settings.csv, capture format (YUV420 on a low-RAM Pi,
   else RGB888 -- capture_yuv.py), open the camera.
3. Calibration, if AutoCalibrationPeriod has passed (about every 10 min): Mothbeams
   + flash on, auto-exposure finds the gain for a ~0.5 ms exposure, autofocus scans,
   flash off; results saved; the camera is closed and this script restarts itself.
   (With PGS_UseLightSensor on, the light sensor is read first, Mothbeams briefly off.)
4. The photo, one of two ways:

   Pseudo-global shutter (Pro, PseudoGlobalShutter=1 -- see PSEUDO_GLOBAL_SHUTTER.md):
     - right after a calibration: one normal frame, measured and thrown away -- the
       brightness the flash photos aim for
     - the camera switches to a long exposure (readout + 60 ms, ~0.44 s) with the
       Mothbeams still on
     - Mothbeams OFF just before a dark frame (measures ambient light), then the
       next frame is exposed in the dark while the flash fires for PGS_FlashUs
       (400 us) when every row is open; Mothbeams back ON (~1.4 s off in all)
     - too much ambient light, a missed flash or a setup problem -> it takes a
       normal photo instead and records why in the EXIF
   Normal photo (DIY, PGS off, or the fallback):
     - Mothbeams + flash on, the calibrated ~0.5 ms exposure, flash off

5. Save: JPEG (or PNG/BMP) with EXIF -- camera settings, device type, GPS, diagnostics,
   and how the photo was taken -- into photos/<name>_<date>/.

Logs: run by hand with `sudo python3 -u TakePhoto.py` to see every step.
"""
import os
import sys
#######---- Only inside a session window ------
# The Scheduler says what the box is doing in /run/mothbox_session (see
# session.py): photos only while it is "active" (or "debug", so running this
# by hand to test still works). Cron runs this by path, so this folder is
# already first on sys.path.
import session
if not session.allows(session.LIGHTS_AND_PHOTOS):
    sys.exit(0)

#######---- One TakePhoto at a time ------
# cron fires every minute, but a full-resolution capture can take longer than
# that on a throttled Pi. Overlapping runs fight over the camera (the loser
# dies with "Camera __init__ sequence did not complete") and burn CPU on a
# photo that will never happen -- which is heat the box cannot afford.
import fcntl
_PHOTO_LOCK_PATH = "/run/mothbox_takephoto.lock"
try:
    _photo_lock = open(_PHOTO_LOCK_PATH, "w")
    fcntl.flock(_photo_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    print("[TakePhoto] a previous photo is still in progress -- skipping this cycle")
    sys.exit(0)
except Exception as e:
    print(f"[TakePhoto] could not take the single-instance lock ({e}); continuing anyway")

#-----------------------------##

import time

import os, platform
from pathlib import Path

# Control files live on the JOURNALED ext4 root now, not the FAT boot
# partition -- see mothbox_paths.py for why (Oct 2026: FAT corruption bricked
# deployed boxes). Writes go to STATE_ROOT; reads fall back to the old boot
# location so a box upgrading in place keeps its existing values.
try:
    from mothbox_paths import STATE_ROOT as _STATE_ROOT, resolve_read as _resolve_read, ensure_state_dir as _ensure_state_dir
    _ensure_state_dir()
    CONTROL_ROOT = _STATE_ROOT
except Exception:                       # module missing -> old behaviour, still runs
    CONTROL_ROOT = Path("/boot/firmware/mothbox_custom/system/controls")
    def _resolve_read(p):
        return p
LAST_PHOTO_FILE = CONTROL_ROOT / "last_photo_time.txt"


def get_photo_interval():
    path = CONTROL_ROOT / "photo_interval.txt"  # consistent with rest of file
    if not path.exists():
        return 1
    with open(path) as f:
        for line in f:
            if line.startswith("photo_interval="):
                try:
                    return int(line.split("=", 1)[1].strip())
                except ValueError:
                    return 1
    return 1


def is_photo_due():
    interval_mins = get_photo_interval()
    if interval_mins <= 1:
        return True  # Fast path — every minute, no need to check

    if not os.path.exists(LAST_PHOTO_FILE):
        return True  # First photo ever, go ahead

    try:
        with open(LAST_PHOTO_FILE) as f:
            last = float(f.read().strip())
        elapsed_mins = (time.time() - last) / 60.0
        threshold = interval_mins - 0.55  # Allow up to 33s early
        print(f"Photo interval check: {elapsed_mins:.2f} min elapsed, threshold is {threshold:.1f} min (interval={interval_mins})")
        if elapsed_mins < -1:
            # The last photo is stamped in the FUTURE: the clock has been set
            # back since (wrong RTC corrected by NTP, manualTime, ...). Waiting
            # for "interval minutes after it" would mean no photos until the
            # clock catches up -- hours or years. Take one; that re-stamps it.
            print("Last photo time is in the future (the clock moved back) -- ignoring it")
            return True
        return elapsed_mins >= threshold
    except (ValueError, IOError):
        return True  # If anything goes wrong reading the file, take the photo

def record_photo_taken(started_at):
    """
    Stamp the time this photo STARTED, not when it finished saving. Stamping
    the finish made every capture slower than ~33 s push the next photo a whole
    cron minute later: photo_interval=2 silently became one photo every 3 min.
    """
    try:
        with open(LAST_PHOTO_FILE, "w") as f:
            f.write(str(started_at))
            f.flush()
            os.fsync(f.fileno())
    except IOError as e:
        print(f"Warning: could not write last_photo_time: {e}")



def read_control(path: Path, key: str, default=None):
    """
    Reads a single key=value control file.
    Safe against missing, empty, or corrupted files.
    """
    # Prefer the ext4 copy; fall back to the legacy boot-partition one so a
    # box upgrading in place keeps its existing value, and so the shipped
    # read-only files (softwareversion / safetygb) are found.
    path = _resolve_read(path)
    if not path.exists():
        return default

    try:
        with open(path, "r") as f:
            for line in f:
                line = line.strip()
                if not line or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == key:
                    return v.strip()
    except Exception as e:
        print(f"Warning: Failed reading {path}: {e}")

    return default



# (Whether the box should be photographing at all -- OFF, STANDBY, between
# windows -- is the session state check at the top of this file.)

# Check and see if we should be taking a photo right now
if not is_photo_due():
    print(f"Photo not due yet (interval={get_photo_interval()} min). Skipping.")
    sys.exit(0)
PHOTO_STARTED = time.time()   # what record_photo_taken() stamps




import time
# Must happen before picamera2 / libcamera load: turns off the Pi's multi-frame
# HDR buffers (we never use them) so a 64 MP still fits in less memory.
import capture_yuv
print(f"[TakePhoto] {capture_yuv.setup_libcamera_env()}")
from picamera2 import Picamera2, Preview, MappedArray
from libcamera import controls
from libcamera import Transform
from libcamera import ColorSpace

import time
import datetime
from datetime import datetime, timedelta
computerName = "mothboxNOTSET"
# (cv2 / OpenCV used to be imported here but nothing used it: ~a second and
# tens of MB per photo, which on a 1 GB Pi 5 was enough to get TakePhoto killed.)

import csv
import sys
import shutil
import io
from PIL import Image
import piexif
try:
    import mothbox_exif  # sits next to this script; builds the full EXIF block
except Exception as _e:
    print(f"[TakePhoto] mothbox_exif unavailable ({_e}); photos will be saved without EXIF")
    mothbox_exif = None
try:
    import mothbox_hw    # which board this is (Pro PCB / DIY relay build)
    MOTHBOX_BODY = mothbox_hw.body_name()
except Exception as _e:
    print(f"[TakePhoto] mothbox_hw unavailable ({_e}); assuming Mothbox Pro")
    mothbox_hw = None
    MOTHBOX_BODY = "Mothbox Pro"
# The device chosen in the settings editor (type, attractors, targets, sensors), baked into
# every photo's EXIF; None when the settings file doesn't name one.
MOTHBOX_DEVICE = mothbox_exif.load_device_from_settings() if mothbox_exif is not None else None
try:
    import pseudo_global  # pseudo-global shutter photos (6.1.4); see pseudo_global.py
except Exception as _e:
    print(f"[TakePhoto] pseudo_global unavailable ({_e}); taking normal photos")
    pseudo_global = None
import subprocess



       
CAMERA_SETTINGS_PATH = "/boot/firmware/mothbox_custom/camera_settings.csv"
DEFAULT_CAMERA_SETTINGS_PATH = "/boot/firmware/mothbox_custom/system/controls/defaults/default_camera.txt"
AF_LENS_PATH = CONTROL_ROOT / "aflensposition.txt"
AF_GAIN_PATH=CONTROL_ROOT / "autogain.txt"
AF_EXPOSURE_PATH =CONTROL_ROOT / "exposuretime.txt"
# Pseudo-global shutter: which way SensorTimestamp is read, the brightness correction,
# and the brightness the photos aim for (from the first normal photo after a calibration).
PGS_STATE_PATH = CONTROL_ROOT / "pgs_state.txt"
_attract_dimmed = False   # set while a pseudo-global photo has the Mothbeams off




internal_storage_minimum = int(
    read_control(CONTROL_ROOT / "safetygb.txt", "safetygb", 9)
)

internal_storage_minimum=internal_storage_minimum-1 # Important, this must be lower than the backup files minimum, or else the whole thing will just stall potential
extra_photo_storage_minimum=internal_storage_minimum
# Define paths
desktop_path = Path(
    "/home/pi/Desktop/Mothbox"
)  # Assuming user is "pi" on your Raspberry Pi

def restart_script():
    """
    Terminates the current script and restarts it.
    """
    print("Restarting script...")
    # A pending SIGALRM survives exec() but its handler does not: cancel the
    # photo watchdog so it cannot kill the fresh process before it re-arms.
    try:
        import signal as _sig
        _sig.alarm(0)
    except Exception:
        pass
    # Close the camera first. exec() keeps open file descriptors, so without
    # this the calibration's preview buffers (~80 MB of camera memory) live on
    # in the restarted script, which cannot free them -- on a 1 GB Pi 5 that
    # left ~100 MB free at the moment of capture.
    try:
        picam2.close()
    except Exception as e:
        print(f"[TakePhoto] closing the camera before the restart failed: {e}")
    capture_yuv.mem_report("camera closed for the restart")
    time.sleep(1)  # Optional: Add a small delay for clarity
    python_executable = sys.executable
    script_path = sys.argv[0]
    os.execv(python_executable, [python_executable, script_path])



def atomic_write(path: Path, content: str):
    tmp = path.with_suffix(path.suffix + ".tmp")

    with open(tmp, "w") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())

    os.replace(tmp, path)

def atomic_update_kv(path: Path, key: str, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    lines = []
    if path.exists():
        with open(path, "r") as f:
            for line in f:
                if "=" in line:
                    lines.append(line)

    found = False
    for i, line in enumerate(lines):
        if line.startswith(key + "="):
            lines[i] = f"{key}={value}\n"
            found = True

    if not found:
        lines.append(f"{key}={value}\n")

    atomic_write(path, "".join(lines))

def run_cmd(cmd):
    """Run a shell command safely"""
    subprocess.run(cmd, shell=True, check=False)

# The flash LEDs overheat if left on for more than about a minute. A dead
# camera can make capture_request() block forever with the flash lit, so every
# flashOn() also arms an INDEPENDENT watchdog: a detached shell timer that
# runs Flash_Off.py after FLASH_WATCHDOG_S seconds unless flashOff() cancels
# it first. It lives in its own session, so it survives this process hanging
# in a C call, being killed, or crashing.
FLASH_WATCHDOG_S = 45
_flash_watchdog = None

def _arm_flash_watchdog():
    global _flash_watchdog
    _disarm_flash_watchdog()
    try:
        _flash_watchdog = subprocess.Popen(
            ["/bin/sh", "-c",
             f"sleep {FLASH_WATCHDOG_S}; echo '[TakePhoto] FLASH WATCHDOG fired -- forcing flash off'; "
             f"python /home/pi/Desktop/Mothbox/Flash_Off.py"],
            start_new_session=True)
    except Exception as e:
        print(f"[TakePhoto] could not arm flash watchdog: {e}")

def _disarm_flash_watchdog():
    global _flash_watchdog
    if _flash_watchdog is not None:
        try:
            os.killpg(_flash_watchdog.pid, 15)     # the whole sh+sleep session
        except Exception:
            pass
        _flash_watchdog = None

# Drive the lights IN-PROCESS via mothbox_hw instead of shelling out to
# Attract_On.py / Flash_On.py / Flash_Off.py. Those were four Python
# interpreter startups per photo -- on a thermally throttled Pi that is
# seconds of pure overhead, and the flash stayed lit for all of it. The
# subprocess scripts remain for manual/cron use; this is the hot path.
def flashOff():
    if mothbox_hw is not None:
        mothbox_hw.flash_off()
    else:
        run_cmd("python /home/pi/Desktop/Mothbox/Flash_Off.py")
    _disarm_flash_watchdog()
    print("Flash Off\n")

def flashOn():
    if mothbox_hw is not None:
        mothbox_hw.attract_on()      # also raises the shared 12V rail
        mothbox_hw.flash_on()
    else:
        run_cmd("python /home/pi/Desktop/Mothbox/Attract_On.py")
        run_cmd("python /home/pi/Desktop/Mothbox/Flash_On.py")
    _arm_flash_watchdog()
    print("Flash On\n")

def is_csv_valid(filepath):
    if not os.path.exists(filepath):
        return False
    if os.path.getsize(filepath) < 10:
        return False

    try:
        with open(filepath, newline="") as f:
            reader = csv.DictReader(f)
            required = {"SETTING", "VALUE", "DETAILS"}
            return required.issubset(reader.fieldnames or [])
    except Exception:
        return False


def restore_default_camera_csv():
    print("Camera settings corrupted — restoring defaults")
    if not os.path.exists(DEFAULT_CAMERA_SETTINGS_PATH):
        print("ERROR: Default camera settings file also missing:", DEFAULT_CAMERA_SETTINGS_PATH)
        return False
    os.makedirs(os.path.dirname(CAMERA_SETTINGS_PATH), exist_ok=True)
    shutil.copy2(DEFAULT_CAMERA_SETTINGS_PATH, CAMERA_SETTINGS_PATH)
    return True

def auto_cast_value(setting, value):
    """
    Convert known camera settings to proper types.
    Everything else: best-effort numeric cast, else string.
    """

    # Explicit rules
    if setting in ("AeEnable", "AwbEnable"):
        return value.lower() in ("1", "true", "yes", "on")

    if setting in ("LensPosition", "AnalogueGain", "ExposureValue",
                   "LensPositionMin", "LensPositionMax"):
        return float(value)

    if setting == "VerticalFlip" and str(value).strip().lower() == "auto":
        return "auto"          # resolved per hardware below (Pro 0, DIY 1)

    if setting in (
        "ExposureTime", "AwbMode", "AfTrigger",
        "AfRange", "AfSpeed", "AfMode",
        "HDR", "HDR_width",
        "AutoCalibration", "AutoCalibrationPeriod",
        "ImageFileType", "VerticalFlip",
        "onlyflash"
    ):
        return int(float(value))

    # Best-effort fallback casting:
    try:
        if "." in value:
            return float(value)
        return int(value)
    except ValueError:
        return value


# Plausible autofocus range, in diopters (1/metres), from camera_settings.csv.
# Default is deliberately broad -- 6 cm (16.7) to 2.5 m (0.4) -- so every
# normal Mothbox setup passes; tighten it per box for the guard to bite
# harder. This is a SEPARATE safeguard from the AF-failed check below:
# that one catches a covered lens (scan fails); this one catches a scan that
# SUCCEEDS on the wrong thing -- e.g. something small right in front of the
# lens -- by rejecting a focus outside the range this box is known to use.
AF_LENS_MIN = 0.4    # 2.5 m
AF_LENS_MAX = 16.7   # 6 cm

def extract_af_limits(settings):
    """Pop LensPositionMin/Max out of the settings dict (picamera2 would reject them as controls)."""
    global AF_LENS_MIN, AF_LENS_MAX
    AF_LENS_MIN = float(settings.pop("LensPositionMin", AF_LENS_MIN))
    AF_LENS_MAX = float(settings.pop("LensPositionMax", AF_LENS_MAX))
    if AF_LENS_MIN > AF_LENS_MAX:
        print(f"[TakePhoto] LensPositionMin {AF_LENS_MIN} > LensPositionMax {AF_LENS_MAX} -- ignoring both")
        AF_LENS_MIN, AF_LENS_MAX = 0.4, 16.7


def load_camera_settings(retrying=False):
    global middleexposure, calib_lens_position, calib_exposure

    if not is_csv_valid(CAMERA_SETTINGS_PATH):
        restore_default_camera_csv()

    try:
        with open(CAMERA_SETTINGS_PATH, newline="") as csv_file:
            reader = csv.DictReader(csv_file)
            the_camera_settings = {}

            for row in reader:
                setting = row.get("SETTING", "").strip()
                value   = row.get("VALUE", "").strip()

                if not setting:
                    continue

                value = auto_cast_value(setting, value)

                if setting == "ExposureTime":
                    middleexposure = value
                    print("middleexposurevalue", middleexposure)

                the_camera_settings[setting] = value

            return the_camera_settings

    except Exception as e:
        print(f"Camera settings load failure: {e}")
        if retrying:
            print("Default camera settings also failed, using empty settings")
            return {}
        print("Reverting to default camera settings")
        restore_default_camera_csv()
        return load_camera_settings(retrying=True)


def atomic_write_csv(path, rows, fieldnames):
    """
    Atomically writes CSV file contents.
    Power-loss safe.
    """
    tmp_path = path + ".tmp"

    with open(tmp_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
        f.flush()
        os.fsync(f.fileno())

    os.replace(tmp_path, path)


def update_camera_settings(filename, new_settings):
    """
    Safely updates the values in a CSV file using atomic replacement.
    Power-loss safe.

    Args:
        filename (str): Path to CSV file.
        new_settings (dict): Dictionary of key → new value
    """

    # Ensure file exists — if missing, restore defaults first
    if not is_csv_valid(filename):
        restore_default_camera_csv()

    try:
        with open(filename, newline="") as csvfile:
            reader = csv.DictReader(csvfile)
            fieldnames = reader.fieldnames
            rows = []

            for row in reader:
                setting = row.get("SETTING", "").strip()
                if setting in new_settings:
                    row["VALUE"] = str(new_settings[setting])
                rows.append(row)

        atomic_write_csv(filename, rows, fieldnames)

    except Exception as e:
        print(f" Failed updating camera CSV safely: {e}")
        
        
def get_serial_number():
  """
  This function retrieves the Raspberry Pi's serial number from the CPU info file.
  """
  try:
    with open('/proc/cpuinfo', 'r') as cpuinfo:
      for line in cpuinfo:
        if line.startswith('Serial'):
          return line.split(':')[1].strip()
  except (IOError, IndexError):
    return None

def stop_cron():
    """Runs the command 'service cron stop' to stop the cron service."""
    try:
        subprocess.run(["sudo", "service", "cron", "stop"], check=True)
        print("Cron service stopped successfully.")
    except subprocess.CalledProcessError as error:
        print("Error stopping cron service:", error)

def start_cron():
    """Runs the command 'service cron stop' to stop the cron service."""
    try:
        subprocess.run(["sudo", "service", "cron", "start"], check=True)
        print("Cron service started successfully.")
    except subprocess.CalledProcessError as error:
        print("Error starting cron service:", error)
        
def print_af_state(request):
    md = request.get_metadata()
    #print(("Idle", "Scanning", "Success", "Fail")[md['AfState']], md.get('LensPosition'))
def run_calibration():
    global calib_lens_position, calib_exposure, camera_settings, width, height, picam2
    #preview_config = picam2.create_preview_configuration(main={'format': 'RGB888', 'size': (4624, 3472)})
    # 2 buffers, not picamera2's default 4: calibration only reads a few frames'
    # metadata, and each XBGR 4K buffer is 33 MB (266 -> 183 MB measured on a
    # Pi 5). Same sensor mode and exposure either way.
    preview_config = picam2.create_preview_configuration(main={'size': (1920*2, 1080*2)}, buffer_count=2)
    #still_config = picam2.create_still_configuration(main={"size": (width, height), "format": "RGB888"}, buffer_count=1)
    picam2.configure(preview_config)

    
    #picam2.set_controls({"AfMode":0,"AfSpeed":0,"AfRange":0, "LensPosition":7.0})

    
    #time.sleep(1)
    picam2.pre_callback = print_af_state
    
    
    time.sleep(2)
    picam2.set_controls({"LensPosition":7.0})
    #picam2.set_controls({"AfSpeed":controls.AfSpeedEnum.Fast})

    
    exposurevalue=camera_settings["ExposureValue"]
    picam2.set_controls({"ExposureValue":exposurevalue})# Floating point number between -8.0 and 8.0
    picam2.set_controls({"ExposureTime":500}) #we want a fast photo so we don't get blurry insects. We lock the exposure time and adjust gain. Values below the sensor's floor are clamped by libcamera (OwlSight full-res: 1119us at link-frequency 360MHz, 868us at 456MHz); the real value lands in the EXIF


    time.sleep(1)

    # Pseudo-global shutter with PGS_UseLightSensor: read the ambient light once per
    # calibration (it changes little in between), with the attract lights briefly off so
    # the sensor does not measure the Mothbox's own light. flashOn() turns them back on.
    if pseudo_global is not None and mothbox_hw is not None and mothbox_hw.pseudo_global_flash_pin() is not None:
        _cal_pgs = pseudo_global.read_config(dict(camera_settings))
        if _cal_pgs["enabled"] and _cal_pgs["use_light_sensor"]:
            store_ambient_lux(pseudo_global.load_state(PGS_STATE_PATH))

    print("!!! Autofocusing !!!")
    afstart = time.time()
    flashOn()
    start_camera_or_warn(show_preview=False)
    #picam2.start()
    
    for i in range(5):
        if i == 15:
            pass
            #picam2.set_controls({'AnalogueGain': 4.0})
            #picam2.set_controls({"ExposureValue":-4.0})# Floating point number between -8.0 and 8.0

        elif i == 50:
            pass
            #picam2.set_controls({'AnalogueGain': 1.2})
            #picam2.set_controls({"ExposureValue":8.0})# Floating point number between -8.0 and 8.0

        md = picam2.capture_metadata()
        print(i, "Calibrating for BRIGHTNESS--  exposure: ", md['ExposureTime'],"  gain: ", md['AnalogueGain'], "  Lensposition:", md['LensPosition'])
    
    md = picam2.capture_metadata()
    calib_exposure = md['ExposureTime']
    autogain= md['AnalogueGain']

    print("Exposure: "+str(calib_exposure))
    print("Autogain: "+str(autogain))
    
    time.sleep(.1) #give a tiny bit of time to let the flash start up

    #picam2.set_controls({"AfMode": 2})
    #time.sleep(7)
    print("Running autofocus...")
    #picam2.start(show_preview=True, ) #preview has to be on for some reason to work
    success = picam2.autofocus_cycle()

    #picam2.pre_callback = None
    flashOff()
    print("Autofocus completed! "+str(time.time()-afstart))
    md = picam2.capture_metadata()
    
    

    new_lens_position = md['LensPosition']
    focusstate = md['AfState']           # libcamera: 0 Idle, 1 Scanning, 2 Focused, 3 Failed
    AF_STATE_NAMES = {0: "Idle", 1: "Scanning", 2: "Focused", 3: "Failed"}

    # Safeguard 1: only trust the scan if libcamera says it focused. Anything
    # covering the lens -- the cap, or a moth sitting on it -- makes the scan
    # fail and leaves the lens wherever it stopped, often 0.0 (infinity).
    # Saving that used to make every photo blurry until the next calibration.
    # Safeguard 2 (optional, LensPositionMin/Max in camera_settings.csv): a scan
    # that succeeded but outside the range this box is known to use. Defaults
    # are wide open, so with no settings any successful focus is accepted,
    # whether the subject is 10 cm or 2 m away.
    if not (success and focusstate == 2):
        print(f"[TakePhoto] AUTOFOCUS FAILED (AfState={AF_STATE_NAMES.get(focusstate, focusstate)}, "
              f"scan stopped at {new_lens_position}) -- it found nothing sharp: a plain or "
              f"washed-out target, or something covering the lens; "
              f"keeping the previous lens position {calib_lens_position}")
    elif not (AF_LENS_MIN <= new_lens_position <= AF_LENS_MAX):
        where = f"~{100.0/new_lens_position:.0f} cm" if new_lens_position > 0 else "infinity"
        print(f"[TakePhoto] AUTOFOCUS REJECTED: focused at {new_lens_position} diopters ({where}) "
              f"but this box allows {AF_LENS_MIN}-{AF_LENS_MAX} (LensPositionMin/Max in "
              f"camera_settings.csv) -- keeping the previous lens position {calib_lens_position}")
    else:
        calib_lens_position = new_lens_position
        atomic_update_kv(AF_LENS_PATH, "aflensposition", calib_lens_position)
        print(f"LensPosition: {calib_lens_position}  (AfState {AF_STATE_NAMES.get(focusstate, focusstate)})")


    #camera_settings["LensPosition"]=calib_lens_position
    
    #camera_settings["ExposureTime"]=calib_exposure
    atomic_update_kv(AF_EXPOSURE_PATH, "exposuretime", calib_exposure)

    #camera_settings["AnalogueGain"]=autogain
    atomic_update_kv(AF_GAIN_PATH, "autogain", autogain)

    picam2.stop()
    picam2.stop_preview()
    
    #save last time
    #set_last_calibration(control_values_fpath)
    atomic_update_kv(CONTROL_ROOT / "lastcalibration.txt", "lastcalibration", str(time.time()))

    # Pseudo-global shutter, calibration pass 2: the next photo is a normal one (lights
    # on, as calibrated) whose brightness the flash-only photos then aim for.
    if pseudo_global is not None:
        _pgs = pseudo_global.load_state(PGS_STATE_PATH)
        _pgs["needs_reference"] = "1"
        pseudo_global.save_state(PGS_STATE_PATH, _pgs)

    #save the calibrated settings back to the CSV
    #new_settings = {"LensPosition": calib_lens_position, "ExposureTime": calib_exposure, "AnalogueGain": autogain} 
    #update_camera_settings(chosen_settings_path, new_settings)
    
    #restart the whole script now because for some reason if we just run the phot taking it is always slightly brighter
    time.sleep(1)
    restart_script()
    

def list_exposuretimes(middle_exposuretime, num_photos, exposure_width):
  """
  This function calculates exposure times for HDR photos.

  Args:
      middle_exposuretime: The middle exposure time in microseconds.
      num_photos: The number of photos to take.
      exposure_width: The exposure width in steps (added/subtracted to middle time).

  Returns:
      A list of exposure times in microseconds for each HDR photo.
  """
  
  exposure_times = []
  half_num_photos =  int((num_photos -1) / 2)  # Ensure at least one photo on each side
  #print(half_num_photos)
  # Start with middle exposure for the first photo
  current_exposure = middle_exposuretime
  exposure_times.append(current_exposure)

  # Loop for positive adjustments (excluding middle)
  for i in range(1, half_num_photos+1):
    direction = 1
    current_exposure = middle_exposuretime+ direction * exposure_width * i
    exposure_times.append(current_exposure)

  # Loop for negative adjustments (excluding middle, if applicable)
  for i in range(half_num_photos):
    direction = -1
    current_exposure = middle_exposuretime+direction * exposure_width * (i + 1)  # Adjust index for missing middle photo
    exposure_times.append(current_exposure)
  return exposure_times

def create_dated_folder(base_path):
  """
  Creates a folder with the current date in the format YYYY-MM-DD if it doesn't exist.

  Args:
      base_path: The base path where the folder will be created.

  Returns:
      The full path to the created folder.
  """
  now = datetime.now()
  # Adjust for time between 12:00 pm and 11:59 am next day
  if 12 <= now.hour < 24:
    date_str = now.strftime("%Y-%m-%d")
  else:
    # Add a day if time is between 12:00 pm and next day's 11:59 am
    date_str = (now - timedelta(days=1)).strftime("%Y-%m-%d")
  folder_path = os.path.join(base_path, computerName+"_"+date_str)
  if not os.path.exists(folder_path):
    os.makedirs(folder_path)
  os.chmod(folder_path, 0o777)  # mode=0o777 for read write for all users
  return folder_path+"/"

class _CameraWithWait:
    """picam2.capture_request with a bounded wait, also on picamera2 versions without one."""
    def capture_request(self, wait=None):
        try:
            return picam2.capture_request(wait=wait)
        except TypeError:
            return picam2.capture_request()


def _luma_of(request):
    """Brightness (0..1) of the top, middle and bottom of a captured frame."""
    main = picam2.camera_configuration()["main"]
    with MappedArray(request, "main") as m:
        return pseudo_global.luma_thirds(m.array, width=main["size"][0], height=main["size"][1])


def keep_frame(request, PILs, metadatas, measure=False):
    """Encode (YUV) or copy (RGB) one captured frame, keep its metadata, release the
    camera buffer. Returns its brightness thirds when `measure` is set."""
    thirds = _luma_of(request) if (measure and pseudo_global is not None) else None
    if CAPTURE_FORMAT == capture_yuv.YUV:
        # Encode while the camera buffer is still mapped; only the JPEG
        # bytes (~12 MB) are kept, not a 193 MB RGB image.
        _main = picam2.camera_configuration()["main"]
        with MappedArray(request, "main") as _m:
            _jpeg = capture_yuv.encode_yuv420_jpeg(_m.array, _main["size"][0], _main["size"][1],
                                                   _main["stride"], quality=JPEG_QUALITY)
        PILs.append(("jpeg", _jpeg, tuple(_main["size"])))
        del _m, _jpeg
    else:
        PILs.append(request.make_image("main"))
    metadatas.append(request.get_metadata())
    capture_yuv.mem_report("frame captured")
    request.release()
    return thirds


def pseudo_global_plan():
    """(use it?, why, state) for this photo."""
    if pseudo_global is None or not PGS_CONFIG.get("enabled"):
        return False, "turned off (PseudoGlobalShutter in camera_settings.csv)", None
    if mothbox_hw is None or mothbox_hw.pseudo_global_flash_pin() is None:
        return False, "this board's flash is a relay (DIY) -- too slow for a sub-millisecond flash", None
    state = pseudo_global.load_state(PGS_STATE_PATH)
    return True, (f"flash {PGS_CONFIG['flash_us']} us, SensorTimestamp read as {PGS_CONFIG['sync']}, "
                  f"correction {state['correction']}"), state


def needs_reference(state):
    return state is not None and (str(state.get("needs_reference")) == "1" or not state.get("target_luma"))


def measure_reference_frame(state):
    """
    Calibration pass 2: one NORMAL frame (lights on, calibrated exposure and gain), measured
    and thrown away -- never saved -- so every saved photo is taken the same way. Its
    brightness is what the pseudo-global photos aim for.
    """
    flashOn()
    try:
        try:
            request = picam2.capture_request(flush=True, wait=CAPTURE_TIMEOUT_S)
        except TypeError:
            request = picam2.capture_request(flush=True)
        thirds = _luma_of(request)
        request.release()
    except SystemExit:
        raise
    except Exception as e:
        flashOff()
        warn_no_camera(f"no reference frame from camera: {e.__class__.__name__}: {e}")
    finally:
        flashOff()
    state["target_luma"] = round(sum(thirds) / 3, 4)
    state["needs_reference"] = "0"
    pseudo_global.save_state(PGS_STATE_PATH, state)
    print(f"[TakePhoto] pseudo-global reference (calibration pass 2, not saved): brightness "
          f"{state['target_luma']} (top/mid/bottom {[round(t, 3) for t in thirds]})")


def store_ambient_lux(state):
    """
    Read the light sensor with the attract lights off and keep the reading in
    pgs_state.txt. Called once per calibration (the lights are switched back on by the
    caller), or by a photo when there is no recent reading. Returns the lux, or None.
    """
    mothbox_hw.attract_channels_off()
    lux = mothbox_hw.read_lux()             # ~1 s, the same reader Diagnostics logs with
    state["lux"] = lux
    state["lux_time"] = round(time.time(), 1) if lux is not None else None
    pseudo_global.save_state(PGS_STATE_PATH, state)
    print(f"[TakePhoto] light sensor, attract lights off: {lux} lux (kept for the pseudo-global shutter)")
    return lux


def pseudo_global_light_check(state):
    """
    With PGS_UseLightSensor on, the light reading kept from the last calibration decides
    (taken now only if there is none within the hour): too bright -> normal photo.
    The Mothbeams are NOT switched off here -- capture_one() switches them off only for
    the two dark frames, about 1.4 s.
    Returns (still pseudo-global?, note).
    """
    if not PGS_CONFIG.get("use_light_sensor"):
        return True, ""
    lux = pseudo_global.stored_lux(state, time.time())
    when = "at calibration"
    if lux is None:
        lux, when = store_ambient_lux(state), "now"
        mothbox_hw.attract_on()             # the reading needed them off for a moment
    if lux is None:
        return True, "light sensor unreadable -- going ahead (the dark-frame check still applies)"
    if lux > PGS_CONFIG["max_lux"]:
        return False, f"light sensor read {lux} lux {when}, above PGS_MaxLux {PGS_CONFIG['max_lux']}"
    return True, f"light sensor read {lux} lux {when}"


def _pgs_lights_off():
    global _attract_dimmed
    _attract_dimmed = True                  # warn_no_camera() turns them back on
    mothbox_hw.attract_channels_off()


def _pgs_lights_on():
    global _attract_dimmed
    mothbox_hw.attract_on()
    _attract_dimmed = False


def restore_normal_controls():
    """Undo the long exposure after a pseudo-global attempt, for a normal photo."""
    try:
        fmin, fmax, _ = picam2.camera_controls["FrameDurationLimits"]
        picam2.set_controls({"FrameDurationLimits": (fmin, fmax), "ExposureTime": int(calib_exposure),
                             "AnalogueGain": float(calib_gain)})
    except Exception as e:
        print(f"[TakePhoto] could not restore normal controls: {e}")


def take_pseudo_global_frames(PILs, metadatas, infos, state):
    """
    Pseudo-global shutter: an exposure longer than the readout, the attract lights off
    for just the dark frame and the flashed frame (~1.4 s), and the flash fired for
    PGS_FlashUs while every row is open. Returns (True, "") with the frames kept, or (False, reason) for a normal photo.
    """
    cfg = PGS_CONFIG
    # The readout: the frame time while the camera still runs at its fastest.
    md = picam2.capture_metadata()
    readout_us = float(md.get("FrameDuration") or 400000)
    timing = pseudo_global.plan_timing(readout_us, cfg["flash_us"], cfg["window_ms"])
    max_gain = float(picam2.camera_controls["AnalogueGain"][1])
    pulse, gain = pseudo_global.pulse_and_gain(calib_exposure, calib_gain, cfg["flash_us"], max_gain,
                                               state["correction"])
    pulses = pseudo_global.hdr_pulses(pulse, num_photos)
    print(f"[TakePhoto] pseudo-global: readout {readout_us/1000:.0f} ms, exposure "
          f"{timing['exposure_us']/1000:.0f} ms, flash {pulses} us, gain {gain}")
    picam2.set_controls({"ExposureTime": timing["exposure_us"],
                         "FrameDurationLimits": (timing["frame_us"], timing["frame_us"]),
                         "AnalogueGain": gain})

    pulser = pseudo_global.FlashPulser(mothbox_hw.pseudo_global_flash_pin())
    try:
        pulser.open()
    except Exception as e:
        return False, f"flash GPIO unavailable: {e}"

    def fire(micros):
        # Real-time priority only for the pulse itself, so nothing stretches it.
        rt = pseudo_global.realtime_priority(True)
        try:
            return pulser.pulse(micros)
        finally:
            if rt:
                pseudo_global.realtime_priority(False)

    _arm_flash_watchdog()
    try:
        for i, p in enumerate(pulses):
            # Mothbeams off just before the first dark frame, back on once the last
            # flashed frame is read out (HDR frames in between stay dark).
            req, info = pseudo_global.capture_one(
                _CameraWithWait(), fire, p, timing, _luma_of, sync=cfg["sync"],
                target=state["target_luma"], ambient_limit=cfg["ambient_limit"],
                timeout_s=CAPTURE_TIMEOUT_S,
                lights_off=_pgs_lights_off if i == 0 else None,
                lights_on=_pgs_lights_on if i == len(pulses) - 1 else None)
            if req is None:
                why = info.get("reason", "?")
                if info.get("detail"):
                    why = f"{why}: {info['detail']}"
                if why == "ambient":
                    why = (f"too much ambient light (dark frame {info.get('ambient')} vs target "
                           f"{state['target_luma']}, limit {cfg['ambient_limit']})")
                if i == 0:
                    return False, why
                print(f"[TakePhoto] pseudo-global HDR frame {i} failed ({why}); keeping {i} frame(s)")
                break
            info["gain"] = gain
            keep_frame(req, PILs, metadatas)
            infos.append(info)
            print(f"[TakePhoto] pseudo-global frame {i}: {info}")
            if i == 0 and info.get("thirds"):
                state["correction"] = pseudo_global.update_correction(
                    state["correction"], state["target_luma"], sum(info["thirds"]) / 3, info.get("ambient", 0))
        return True, ""
    finally:
        pulser.close()
        flashOff()                      # pin low through mothbox_hw too; disarms the watchdog
        if _attract_dimmed and mothbox_hw is not None:
            _pgs_lights_on()            # an HDR frame failed with the Mothbeams still off
        pseudo_global.save_state(PGS_STATE_PATH, state)


def takePhoto_Manual():
    global middleexposure, calib_lens_position, calib_exposure, calib_gain
    # LensPosition: Manual focus, Set the lens position.

    # Create ISO 8601 like standard timestamp on photos
    now = datetime.now()
    tz_offset = datetime.utcnow()
    offset_total_minutes = int(utc_offset_hours * 60)
    sign = "+" if offset_total_minutes >= 0 else "-"
    abs_minutes = abs(offset_total_minutes)
    offset_str = f"{sign}{abs_minutes // 60:02d}-{abs_minutes % 60:02d}"
    timestamp = now.strftime("%Y-%m-%dT%H-%M-%S") + offset_str

    '''
    this should make timestamps like

    verdeMoth_2025-06-09T21-30-00+02-00.jpg
    verdetMoth_2025-06-09T21-30-00-05-00_HDR1.jpg
    
    '''

    ''''''
    if camera_settings:
        picam2.set_controls(camera_settings)
    else:
        print("can't set controls")
    ''''''
    min_exp, max_exp, default_exp = picam2.camera_controls["ExposureTime"]
    #print(min_exp,"   ", max_exp,"   ", default_exp)


    #important note, to actually 100% lock down an AWB you need to set ColourGains! (0,0) works well for plain white LEDS
    cgains = 2.25943877696990967, 1.500129925489425659
    picam2.set_controls({"ColourGains": cgains})
   
    middleexposure = camera_settings["ExposureTime"]
    #middleexposure = calib_exposure  # this is more correct i think, but it's messing it up if it is here!
    exposure_times = list_exposuretimes(middleexposure, num_photos,exposuretime_width)
    print(exposure_times)

    pgs_on, pgs_why, pgs_state = pseudo_global_plan()
    pgs_ref = pgs_on and needs_reference(pgs_state)
    if pgs_on and not pgs_ref:
        pgs_on, note = pseudo_global_light_check(pgs_state)
        pgs_why = note if not pgs_on else (pgs_why + (f"; {note}" if note else ""))

    time.sleep(1)
    start_camera_or_warn()
        
    time.sleep(3)

    if pgs_ref:
        # Calibration pass 2 (lights on, not saved), then dark for the photo itself.
        measure_reference_frame(pgs_state)
        pgs_on, note = pseudo_global_light_check(pgs_state)
        pgs_why = note if not pgs_on else (pgs_why + (f"; {note}" if note else ""))
    print(f"[TakePhoto] pseudo-global shutter {'ON' if pgs_on else 'off'}: {pgs_why}")
    # Saved photos say how they were taken: pseudo-global, or why not while it is enabled.
    pgs_note = None if pgs_on or not PGS_CONFIG.get("enabled") else {"skipped": pgs_why}

    start = time.time()

    if(num_photos>2):
        print("About to take HDR photo:  ",timestamp)
    else:
        print("About to take single photo:  ",timestamp)



    exposureset_delay=.3 #values less than 5 don't seem to work! (unless you restart the cam!)
    requests = []  # Create an empty list to store requests
    PILs = []
    metadatas = []
    pgs_infos = []
    if pgs_on:
        ok, why = take_pseudo_global_frames(PILs, metadatas, pgs_infos, pgs_state)
        if not ok:
            print(f"[TakePhoto] pseudo-global photo not possible ({why}) -- taking a normal photo")
            pgs_note = {"skipped": why}
            PILs.clear(); metadatas.clear(); pgs_infos.clear()
            # Stop, so the normal loop below restarts the camera with the normal exposure
            # (a running camera applies new controls only a couple of long frames later).
            picam2.stop()
            restore_normal_controls()
            pgs_on = False
    #HDR loop (normal photos: the flash and attract lights on for the whole frame)
    for i in (range(num_photos) if not pgs_infos else []):
        #middleexposure = camera_settings["ExposureTime"]
        
        picam2.set_controls({"ExposureTime":exposure_times[i] })
        print("exp  ",exposure_times[i],"  ",i)
        #picam2.set_controls({"NoiseReductionMode":controls.draft.NoiseReductionModeEnum.HighQuality})
        start_camera_or_warn() #need to restart camera or wait a couple frames for settings to change

        time.sleep(exposureset_delay)#need some time for the settings to sink into the camera)
        
        flashOn()
        try:
            try:
                # Bounded wait: a camera that "started" but delivers no frames
                # (ribbon out) raises TimeoutError instead of hanging forever.
                request = picam2.capture_request(flush=True, wait=CAPTURE_TIMEOUT_S)
            except TypeError:
                # very old picamera2 without numeric wait; the SIGALRM watchdog
                # and the detached flash watchdog still cover a hang
                request = picam2.capture_request(flush=True)
        except Exception as e:
            flashOff()
            warn_no_camera(f"no frame from camera: {e.__class__.__name__}: {e}")
        finally:
            flashOff()
        #if not onlyflash:
            #flashOff()
        flashtime=time.time()-start

        keep_frame(request, PILs, metadatas)

        picam2.stop()
        print("picture take time: "+str(flashtime))
        
    # Gathered once per run for the EXIF: which sensor libcamera says this is,
    # and the most recent diagnostics readings already logged. Nothing is
    # measured here -- that would cost seconds per photo.
    try:
        camera_sensor_name = picam2.camera_properties.get("Model", "")
    except Exception:
        camera_sensor_name = ""
    latest_diagnostics = mothbox_exif.read_latest_diagnostics() if mothbox_exif else {}

    # Saving loop (can be done later)
    i=0
    for img in PILs:  
          exif_data=metadatas[i]
          pil_image = img
          is_jpeg_bytes = isinstance(img, tuple)       # YUV capture: ("jpeg", bytes, size)
          img_size = img[2] if is_jpeg_bytes else img.size
          # Save the image using PIL to get the image data on disk
          folderPath= "/home/pi/Desktop/Mothbox/photos/" #can't use relative directories with cron
          if not os.path.exists(folderPath):
            os.makedirs(folderPath)
          os.chmod(folderPath, 0o777)  # mode=0o777 for read write for all users

          folderPath = create_dated_folder(folderPath)
          
          
          print(ImageFileType)
          
          # Only append the HDR tag if we are taking more than 1 bracketed photo
          hdr_suffix = f"_HDR{i}" if num_photos > 1 else ""
          
          if ImageFileType==1: #png
              filepath = folderPath + computerName + "_" + timestamp + hdr_suffix + ".png"
          elif ImageFileType==0: #jpeg
              filepath = folderPath + computerName + "_" + timestamp + hdr_suffix + ".jpg"
          elif ImageFileType==2: #bmp
              filepath = folderPath + computerName + "_" + timestamp + hdr_suffix + ".bmp"

        
          # --- EXIF: built by mothbox_exif.py from the REAL capture metadata ---
          # (actual exposure / gain / lens position, camera module facts, GPS,
          # and the latest diagnostics readings already on disk). Any failure
          # in there just saves the photo without EXIF -- never loses it.
          save_kwargs = {"quality": JPEG_QUALITY}
          if mothbox_exif is not None:
              exif_bytes = mothbox_exif.build_exif_bytes(
                  metadata=exif_data,
                  requested_exposure_us=exposure_times[i],
                  image_size=img_size,
                  capture_time=now,
                  utc_offset_hours=utc_offset_hours,
                  computer_name=computerName,
                  software_version=softwareversion,
                  sensor_name=camera_sensor_name,
                  lat=gps_lat, lon=gps_lon,
                  diagnostics=latest_diagnostics,
                  hdr_index=i, hdr_count=num_photos,
                  image_id=computerName + "_" + timestamp + hdr_suffix,
                  body_model=MOTHBOX_BODY,
                  device=MOTHBOX_DEVICE,
                  pseudo_global=pgs_infos[i] if i < len(pgs_infos) else pgs_note,
              )
              if exif_bytes:
                  save_kwargs["exif"] = exif_bytes
          if is_jpeg_bytes:
              data, exif_err = capture_yuv.add_exif(img[1], save_kwargs.get("exif"))
              if exif_err:
                  print(f"[TakePhoto] could not add EXIF ({exif_err}) -- saving without it")
              capture_yuv.write_atomically(filepath, data)
          else:
              # Encoded in memory first, so a photo with its final name is always
              # complete: Cloud_Backup.py may upload it the moment it appears.
              encoded = io.BytesIO()
              img.save(encoded, format={0: "JPEG", 1: "PNG", 2: "BMP"}[ImageFileType], **save_kwargs)
              capture_yuv.write_atomically(filepath, encoded.getbuffer())
          print("Image saved to "+filepath)
          i=i+1


def determinePiModel():

  # Check Raspberry Pi model using CPU info
  cpuinfo = open("/proc/cpuinfo", "r")
  model = None  # Initialize model variable outside the loop
  themodel=None

  for line in cpuinfo:
    #print(line)
    if line.startswith("Model"):
      model = line.split(":")[1].strip()
      break
  cpuinfo.close()

  # Execute function based on model
  print(model)
  if model:  # Check if model was found
    if "Pi 4" in model:  # Model identifier for Raspberry Pi 4
      themodel=4
    elif "Pi 5" in model:  # Model identifier for Raspberry Pi 5
      themodel=5
    else:
      print("Unknown Raspberry Pi model detected. Going to treat as model 5")
      themodel=5
  else:
    print("Error: Could not read Raspberry Pi model information.")
    themodel=5
  return themodel

def get_storage_info(path):
    """
    Gets the total and available storage space of a path.
    Args:
        path: The path to the storage device.

    Returns:
        A tuple containing the total and available storage in bytes.
    """
    try:
        stat = os.statvfs(path)
        return stat.f_blocks * stat.f_bsize, stat.f_bavail * stat.f_bsize
    except OSError:
        return 0, 0  # Handle non-existent or inaccessible storages

#---------------MAIN CODE--------------------- #

print("----------------- STARTING TAKEPHOTO-------------------")
now = datetime.now()
formatted_time = now.strftime("%Y-%m-%d %H:%M:%S")  # Adjust the format as needed

print(f"Current time: {formatted_time}")


#First check and see if we have enough storage left to keep taking photos, or else do nothing
# Get total and available space on desktop and external storage
desktop_total, desktop_available = get_storage_info(desktop_path)
print("Desktop Total    Storage: \t" + str(desktop_total))

print("Desktop Available Storage: \t" + str(desktop_available))
x=extra_photo_storage_minimum

print("Minimum storage needed: \t" +str(x * 1024**3))

if desktop_available < x * 1024**3:  # x GB in bytes
    print("not enough space to take more photos")
    quit()




#First figure out if this is a Pi4 or a Pi5
rpiModel=None
rpiModel=determinePiModel()

#default resolution
width=9000
height=6000

#the Pi4 can't really handle the FULL resolution, but pi5 can!
if(rpiModel==5):
    width=9248
    height=6944


#I don't really know why we need this below code, but it's here. it may have been an earlier attempt to find the pi model
if platform.system() == "Windows":
	print(platform.uname().node)
else:
	#computerName = os.uname()[1]
	print(os.uname()[1])   # doesnt work on windows


#HDR Controls
JPEG_QUALITY = 96
CAPTURE_TIMEOUT_S = 20   # a healthy capture takes ~1 s; see flash watchdog notes above
num_photos = 1
exposuretime_width = 18000
middleexposure=500 # requested exposure (us). Below the OwlSight's floor, so it is clamped to the minimum the sensor mode allows


#global onlyflash
#onlyflash=False



#control_values_fpath = "/boot/firmware/mothbox_custom/system/controls.txt"
#control_values = get_control_values(control_values_fpath)

#onlyflash = control_values.get("OnlyFlash", "True").lower() == "true"
#onlyflash = read_control(CONTROL_ROOT / "onlyflash.txt", "onlyflash", "0")

#LastCalibration = float(control_values.get("LastCalibration", 0))
LastCalibration= float(read_control(CONTROL_ROOT / "lastcalibration.txt", "lastcalibration", 0))


#computerName = control_values.get("name", "wrong")
computerName = read_control(CONTROL_ROOT / "name.txt", "name", "errorname")
softwareversion = read_control(CONTROL_ROOT / "softwareversion.txt", "softwareversion", "5")
# GPS fix written by GPS.py at boot; "n/a" (or missing) simply means no GPS tags.
gps_lat = read_control(CONTROL_ROOT / "lat.txt", "lat", None)
gps_lon = read_control(CONTROL_ROOT / "lon.txt", "lon", None)

# Read UTC offset (stored as a float like 2.0 or -5.5 cuz fun timezones like kathmandu)
utc_offset_hours = float(read_control(CONTROL_ROOT / "utc.txt", "utc", 0))

'''
if(onlyflash):
    print("operating in always on flash mode")
'''


#------- Setting up camera settings -------------

'''
#This is for getting min and max details for certain settings, (See the picam pdf manual)
print(picam2.camera_controls["AnalogueGain"])
min_gain, max_gain, default_gain = picam2.camera_controls["AnalogueGain"]
'''
#This will be the path to the CSV holding the settings whether it is the one on the disk or the external CSV
global chosen_settings_path
default_path = "/boot/firmware/mothbox_custom/camera_settings.csv"
chosen_settings_path=default_path

#camera_settings = load_camera_settings("camera_settings.csv")#CRONTAB CAN'T TAKE RELATIVE LINKS! 
camera_settings = load_camera_settings()

    
#before calibration, set these values to the default we read in


calib_lens_position = float(read_control(AF_LENS_PATH, "aflensposition", 6.0))
human_lens_position = camera_settings.get("LensPosition", None)

calib_exposure      = float(read_control(AF_EXPOSURE_PATH, "exposuretime", 500))
human_exposure = camera_settings["ExposureTime"]
human_gain = camera_settings.get("AnalogueGain", None)

calib_gain          = float(read_control(AF_GAIN_PATH, "autogain", 1.0))

AutoCalibration = camera_settings.pop("AutoCalibration",1) #defaults to what is set above if not in the files being read
AutoCalibrationPeriod = int(camera_settings.pop("AutoCalibrationPeriod",1000))
extract_af_limits(camera_settings)


#Start up cameras
# No camera (cable loose, ribbon backwards, dead module) is the one fault a
# box in the field cannot show any other way while ACTIVE, so mirror the
# Scheduler's standby warning: blink the lights 8 times, then give up on this
# photo. Cron will try again next minute and warn again.
def warn_no_camera(reason):
    """
    Give up on THIS photo, quietly.

    Deliberately does NOT blink the 8x warning or touch camera.txt. The box
    cannot have been unplugged mid-session, so a camera error here is almost
    always transient -- usually a previous TakePhoto still holding the camera
    ("Camera __init__ sequence did not complete"). On 2026-10-05 that fired 12
    times in one session on a healthy box: 12 spurious 8-blink alarms, ~96 s of
    extra full-brightness lights, and a false "CAMERA DISCONNECTED" banner.
    Detecting a genuinely absent camera is the Scheduler's job, once, at boot.
    """
    print(f"[TakePhoto] camera unavailable ({reason}) -- skipping this photo, will retry next cycle")
    if mothbox_hw is not None:
        try:
            mothbox_hw.flash_off()      # the flash must never be left on
        except Exception:
            pass
        if _attract_dimmed:
            # A pseudo-global photo had switched the Mothbeams off: put them back on, or
            # the trap would stay dark until the next photo.
            try:
                mothbox_hw.attract_on()
            except Exception:
                pass
    else:
        run_cmd("python /home/pi/Desktop/Mothbox/Flash_Off.py")
    _disarm_flash_watchdog()
    sys.exit(0)

# Whole-photo watchdog inside this process: if anything in the camera path
# blocks (a camera that starts but never delivers a frame), give up, kill the
# flash, warn. SIGALRM is delivered while picamera2 waits on Python-level
# events, which is where these hangs happen.
import signal
PHOTO_WATCHDOG_S = 150

def _photo_watchdog(signum, frame):
    warn_no_camera(f"photo did not complete within {PHOTO_WATCHDOG_S}s")

signal.signal(signal.SIGALRM, _photo_watchdog)
signal.alarm(PHOTO_WATCHDOG_S)

# Picamera2() alone is enough. global_camera_info() used to run first, which
# builds and tears down a whole CameraManager -- a second full libcamera
# enumeration on every photo, for no benefit, since Picamera2() reports the
# same failure.
try:
    picam2 = Picamera2()
except SystemExit:
    raise
except Exception as e:
    warn_no_camera(f"{e.__class__.__name__}: {e}")

def start_camera_or_warn(**kwargs):
    """
    picam2.start() that treats failure as "no camera". A ribbon that is
    unplugged after boot does NOT vanish from libcamera's list (the ov64a40
    overlay registered the sensor at boot, so Picamera2() still succeeds);
    the first real I2C / streaming access is what fails, with
    'Failed to start camera: Remote I/O error'. Every camera start in this
    file goes through here so that case blinks the warning too.
    """
    try:
        picam2.start(**kwargs)
    except Exception as e:
        warn_no_camera(f"camera failed to start: {e}")


#----Autocalibration ---------

current_time = int(time.time())
timesincelastcalibration= current_time - LastCalibration
print("Last calibration was   ",timesincelastcalibration,"  seconds ago \n Autocalibration period is   ", AutoCalibrationPeriod)
recalibrated= False
if AutoCalibration and (timesincelastcalibration > AutoCalibrationPeriod):
    print("Do Autocalibrate")
    recalibrated=True
    print(current_time)
    #picam2.configure(preview_config)
    #picam2.configure(capture_config_fastAuto)
    run_calibration()       # never returns: it restarts this script (restart_script)
else:
    print("Don't Autocalibration")

# ------ Prepare to take actual photo -----------
#reload camera settings after possible calibration
camera_settings = load_camera_settings()
AutoCalibration = camera_settings.pop("AutoCalibration",1) #defaults to what is set above if not in the files being read
AutoCalibrationPeriod = int(camera_settings.pop("AutoCalibrationPeriod",1000))
extract_af_limits(camera_settings)

if AutoCalibration:
    None
else:
    calib_lens_position = human_lens_position
    calib_exposure = human_exposure
    if human_gain is not None:      # use the CSV gain, not the stale autogain.txt value
        calib_gain = float(human_gain)


#remove settings that aren't actually in picamera2
oldsettingsnames = camera_settings.pop("Name",computerName) #defaults to what is set above if not in the files being read
ImageFileType = int(camera_settings.pop("ImageFileType",0))
_vf = camera_settings.pop("VerticalFlip", "auto")
if str(_vf).strip().lower() in ("auto", ""):
    # Camera is mounted upside-down in the DIY enclosure, upright in the Pro.
    VerticalFlip = mothbox_hw.vertical_flip_default() if mothbox_hw else 0
else:
    VerticalFlip = int(float(_vf))
print(f"VerticalFlip: {VerticalFlip} (setting was {_vf!r})")
onlyflash =int(camera_settings.pop("onlyflash",0))
# Pseudo-global shutter rows (PseudoGlobalShutter, PGS_*): not picamera2 controls.
PGS_CONFIG = pseudo_global.read_config(camera_settings) if pseudo_global is not None else {"enabled": False}
for _k in ("PseudoGlobalShutter", "PGS_FlashUs", "PGS_WindowMs", "PGS_AmbientLimit", "PGS_Sync",
           "PGS_UseLightSensor", "PGS_MaxLux"):
    camera_settings.pop(_k, None)
print(f"[TakePhoto] pseudo-global settings: {PGS_CONFIG}")

#HDR settings
num_photos = int(camera_settings.pop("HDR",num_photos)) #defaults to what is set above if not in the files being read

exposuretime_width = int(camera_settings.pop("HDR_width",exposuretime_width))
if(num_photos<1 or num_photos==2):
    num_photos=1

# YUV on boxes with little RAM (see capture_yuv.py); CaptureFormat in
# camera_settings.csv can force it: auto (default), yuv, rgb.
_capture_setting = camera_settings.pop("CaptureFormat", "auto")
_ram = capture_yuv.ram_mb()
CAPTURE_FORMAT, _why = capture_yuv.choose_format(_capture_setting, _ram, ImageFileType)
print(f"[TakePhoto] capture format {CAPTURE_FORMAT} ({_why}; {_ram} MB RAM)")
if CAPTURE_FORMAT == capture_yuv.RGB and _ram is not None and _ram < capture_yuv.LOW_RAM_MB:
    print("[TakePhoto] WARNING: RGB capture on a low-RAM Pi -- it may run out of memory")

capture_main = {"size": (width, height), "format": CAPTURE_FORMAT, }
# sYCC (full-range BT.601) is what JPEG expects -- the YUV path writes the
# camera's YUV straight into the JPEG, so it has to be this.
capture_config = picam2.create_still_configuration(main=capture_main,raw=None, lores=None,
                                                   colour_space=ColorSpace.Sycc())
capture_config_flipped =  picam2.create_still_configuration(main=capture_main, transform=Transform(vflip=True, hflip=True), raw=None, lores=None,
                                                            colour_space=ColorSpace.Sycc())
# Configure once, with the right orientation. There used to be a warm-up here
# (configure, start for 1 s, stop, configure again): every full-resolution
# start allocates and clears the camera's working buffers (~600 MB at 64 MP),
# and the second configure discarded the controls the warm-up had set anyway.
# takePhoto_Manual() applies the controls and runs the camera for 3 s before
# the first frame, which is what lets exposure and the lens settle.
if(VerticalFlip):
    picam2.configure(capture_config_flipped)
else:
    picam2.configure(capture_config)
capture_yuv.mem_report("capture configured")


if camera_settings:
    print(camera_settings)
    print(calib_lens_position, calib_exposure, calib_gain)
    camera_settings["LensPosition"] = float(calib_lens_position)
    camera_settings["ExposureTime"] = int(calib_exposure)
    camera_settings["AnalogueGain"] = float(calib_gain)
    picam2.set_controls(camera_settings)

takePhoto_Manual()


picam2.stop()
signal.alarm(0)
_disarm_flash_watchdog()
record_photo_taken(PHOTO_STARTED)  # Only called on successful capture completion
try:
    # cloud_upload EACH_PHOTO: upload it now, in the background. Anything else: does nothing.
    import Cloud_Backup
    if Cloud_Backup.launch_after_photo():
        print("[TakePhoto] cloud upload started in the background (see logs/Cloud_log.txt)")
except Exception as e:
    print(f"[TakePhoto] cloud upload not started: {e}")
quit()

