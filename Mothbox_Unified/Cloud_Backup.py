#!/usr/bin/python3
"""
Cloud_Backup.py -- upload new photos to a server with rclone.

The cloud is a second backup, next to the USB drive, and it follows the same
rule: fresh photos stay in photos/ until a backup is PROVEN to have them, and
only then move to photos_backedup/. photos_backedup/ keeps them as long as
possible; only when the SD card runs low are its oldest nights deleted to keep
the box going. photos/ itself is never deleted from.

When a photo may leave photos/ (may_leave_photos):
  - every backup that is switched on must have it: the USB drive when one is
    plugged in, the cloud when cloud upload is on;
  - except when the SD card is low: then one confirmed copy is enough, so a
    dead internet connection or a full USB drive cannot stop the box.

With cloud_delete_after_upload, such a photo is deleted instead of moved.

Two settings in mothbox_settings.csv say when it uploads.
cloud_upload -- in which modes:
  off            never (also: False)
  hi_power       only in HI POWER (the HI switch, or hi_power_always), the mode
                 that runs wifi and stays awake (also: True)
  active_wired   in Active, over a network cable (Active switches only the wifi
                 radio off, and still sleeps between windows), and in HI POWER
cloud_when -- how often:
  each_photo          right after each photo
  batch_anytime       every cloud_interval minutes, also during capture windows
                      (also: anytime)
  batch_after_window  when a window ends, then every cloud_interval minutes until
                      the next one opens (default; also: between_windows)
active_wired can't wait until after the window, because the box powers off then:
with batch_after_window it uses each_photo.

each_photo, and batches in Active, send the newest photos first, a few at a time:
after an outage the latest photo still arrives first and the backlog follows.
What is left when the box powers off (after a short last try, --final) carries on
in the next window.

It is started by Backup_Files.py (which cron already runs) and, for each_photo,
by TakePhoto.py. It is its own process with its own lock, so a slow upload never
holds up the USB backup or a photo, and only one upload runs at a time.
The connection comes from the cloud_* settings (FTP, FTPS, SFTP, WebDAV, S3),
or from an rclone.conf copied next to mothbox_settings.csv (any service
rclone supports, e.g. Google Drive or Dropbox).

By hand:
    python3 Cloud_Backup.py --test   check the connection and upload one small
                                     test file (any mode, needs internet)
    python3 Cloud_Backup.py --now    upload now, ignoring the interval

By the firmware: --photo (TakePhoto.py, after a photo) and --final
(Scheduler.py, active_wired, just before the box powers off).
"""
import csv
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

DESKTOP = Path("/home/pi/Desktop/Mothbox")
PHOTOS = DESKTOP / "photos"
BACKEDUP = DESKTOP / "photos_backedup"
LOGS = DESKTOP / "logs"
LOG_FILE = LOGS / "Cloud_log.txt"

try:
    from mothbox_paths import STATE_ROOT, SETTINGS_CSV, BOOT_CUSTOM, LEGACY_ROOT, resolve_read, ensure_state_dir
except Exception:                       # module missing -> old layout, still runs
    BOOT_CUSTOM = Path("/boot/firmware/mothbox_custom")
    LEGACY_ROOT = BOOT_CUSTOM / "system" / "controls"
    STATE_ROOT = LEGACY_ROOT
    SETTINGS_CSV = BOOT_CUSTOM / "mothbox_settings.csv"

    def resolve_read(p):
        return p

    def ensure_state_dir():
        return STATE_ROOT

LEDGER = STATE_ROOT / "cloud_confirmed.txt"       # photos the server is proven to have
LAST_ATTEMPT = STATE_ROOT / "last_cloud_upload.txt"
LAST_LOGS = STATE_ROOT / "last_cloud_logs.txt"    # uploading in rounds: when the logs and status last went up
STATUS_FILE = STATE_ROOT / "cloud_status.json"
RCLONE_CONF_BOOT = BOOT_CUSTOM / "rclone.conf"    # where people put it
RCLONE_CONF = STATE_ROOT / "rclone.conf"          # the copy rclone uses (it may rewrite tokens; never on FAT)
CLOUD_LOCK = "/run/mothbox_cloud.lock"
BACKUP_LOCK = "/run/mothbox_backup.lock"          # Backup_Files.py's; held only while moving photos

PART_SUFFIX = ".part"         # a photo still being written (capture_yuv.write_atomically renames it when done)
INTERVAL_DEFAULT, INTERVAL_MIN, INTERVAL_MAX = 60, 10, 1440
OFF, HI_POWER, ACTIVE_WIRED = "off", "hi_power", "active_wired"    # cloud_upload
EACH_PHOTO, BATCH_ANYTIME, BATCH_AFTER_WINDOW = "each_photo", "batch_anytime", "batch_after_window"    # cloud_when
RETRY_MIN = 5                 # each_photo: cron looks for unsent photos this often (each new photo does too)
LOGS_EVERY_MIN = 60           # in rounds: logs and the status file go up this often, and at the end of a window
ROUND_LIMIT_S = 600           # in rounds: one round; rclone does not always notice a dead connection
BATCH_LIMIT_S = 6 * 3600      # a batch in HI POWER: the whole run
FINAL_LIMIT_S = 240           # --final, all of it (Scheduler.FINAL_UPLOAD_TIMEOUT_S is the backstop)
CAMERA_WAIT_S = 180           # 1 GB Pi: longest wait for a photo in progress (TakePhoto gives up at 150 s)
REMOTE_NAME = "MOTHBOX"       # the remote built from the cloud_* settings
TRUE_WORDS = ("true", "1", "yes", "on")


def log(msg):
    print(f"[Cloud {datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def read_settings(path=None):
    """SETTING -> VALUE from mothbox_settings.csv. Missing or unreadable file -> {}."""
    path = Path(SETTINGS_CSV if path is None else path)
    if not path.exists():
        return {}
    for enc in ("utf-8-sig", "latin-1"):
        try:
            with open(path, newline="", encoding=enc) as f:
                reader = csv.DictReader(f)
                if not reader.fieldnames:
                    return {}
                reader.fieldnames = [h.strip().lstrip("﻿").upper() for h in reader.fieldnames]
                if "SETTING" not in reader.fieldnames or "VALUE" not in reader.fieldnames:
                    return {}
                out = {}
                for row in reader:
                    key = (row.get("SETTING") or "").strip().lstrip("﻿")
                    if key:
                        out[key] = (row.get("VALUE") or "").strip()
                return out
        except UnicodeDecodeError:
            continue
        except OSError as e:
            log(f"could not read the settings ({e})")
            return {}
    return {}


def is_true(value):
    return str(value or "").strip().lower() in TRUE_WORDS


def normalize_service(value):
    """The cloud_service setting, from the editor or typed by hand, as one of
    ftp / ftps / sftp / webdav / s3 / rclone_conf. Anything else is returned
    as typed (and reported as unsupported)."""
    v = str(value or "").strip().lower()
    if v in ("ftp", "ftps", "sftp", "webdav", "s3", "rclone_conf"):
        return v
    if v in ("rclone", "rclone.conf", "rclone conf"):
        return "rclone_conf"
    if "s3" in v:
        return "s3"
    if v in ("nextcloud", "owncloud"):
        return "webdav"
    return v


def _word(value):
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


# Every accepted spelling, the settings' original values included.
WHERE_WORDS = dict({w: HI_POWER for w in TRUE_WORDS + (HI_POWER,)}, active_wired=ACTIVE_WIRED,
                   **{w: OFF for w in ("", OFF, "false", "0", "no", "none")})
WHEN_WORDS = {EACH_PHOTO: EACH_PHOTO, BATCH_ANYTIME: BATCH_ANYTIME, "anytime": BATCH_ANYTIME,
              BATCH_AFTER_WINDOW: BATCH_AFTER_WINDOW, "between_windows": BATCH_AFTER_WINDOW, "": BATCH_AFTER_WINDOW}


def upload_where(value):
    """The cloud_upload setting: OFF, HI_POWER or ACTIVE_WIRED. Anything unknown is OFF."""
    return WHERE_WORDS.get(_word(value), OFF)


def upload_when(value):
    """The cloud_when setting: EACH_PHOTO, BATCH_ANYTIME or BATCH_AFTER_WINDOW (also for anything unknown)."""
    return WHEN_WORDS.get(_word(value), BATCH_AFTER_WINDOW)


def effective_when(where, when):
    """In Active the box powers off after the window, so active_wired can't wait until then."""
    return EACH_PHOTO if where == ACTIVE_WIRED and when == BATCH_AFTER_WINDOW else when


def runs_in(where, mode):
    """Does cloud_upload upload in this mode?"""
    return (mode == "HI_POW" and where in (HI_POWER, ACTIVE_WIRED)) or (mode == "ACTIVE" and where == ACTIVE_WIRED)


def settings_warnings(settings):
    """What to tell the user about cloud_upload and cloud_when: typos, and the pair that can't work."""
    warnings = []
    where, when = settings.get("cloud_upload"), settings.get("cloud_when")
    if _word(where) not in WHERE_WORDS:
        warnings.append(f"cloud_upload '{str(where).strip()}' is not off, hi_power or active_wired -- using off")
    if upload_where(where) == OFF:
        return warnings
    if _word(when) not in WHEN_WORDS:
        warnings.append(f"cloud_when '{str(when).strip()}' is not each_photo, batch_anytime or batch_after_window "
                        f"-- using batch_after_window")
    if effective_when(upload_where(where), upload_when(when)) != upload_when(when):
        warnings.append("cloud_upload active_wired does not work with cloud_when batch_after_window, because the box "
                        "powers off after the window -- using each_photo")
    return warnings


def cloud_config(settings):
    try:
        interval = int(str(settings.get("cloud_interval", INTERVAL_DEFAULT)).strip() or INTERVAL_DEFAULT)
    except ValueError:
        interval = INTERVAL_DEFAULT
    interval = min(max(interval, INTERVAL_MIN), INTERVAL_MAX)
    where = upload_where(settings.get("cloud_upload"))
    when = effective_when(where, upload_when(settings.get("cloud_when")))
    if when == EACH_PHOTO:
        interval = RETRY_MIN                        # cloud_interval is for batches
    return {
        "where": where,
        "enabled": where != OFF,
        "delete": is_true(settings.get("cloud_delete_after_upload")),
        "service": normalize_service(settings.get("cloud_service")),
        "url": settings.get("cloud_url", "").strip(),
        "folder": settings.get("cloud_bucket", "").strip().strip("/"),
        "region": settings.get("cloud_region", "").strip(),
        "user": settings.get("cloud_user", "").strip(),
        "password": settings.get("cloud_password", ""),
        "key": settings.get("cloud_api_key", "").strip(),
        "secret": settings.get("cloud_api_secret", "").strip(),
        "interval_min": interval,
        "when": when,
        "bwlimit": settings.get("cloud_bwlimit", "").strip(),
    }


def read_kv(path, key, default=None):
    """One key=value control file (name.txt, mode.txt, ...)."""
    path = resolve_read(Path(path))
    try:
        with open(path) as f:
            for line in f:
                if "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip() == key:
                        return v.strip()
    except OSError:
        pass
    return default


def box_name():
    return read_kv(STATE_ROOT / "name.txt", "name", "errorname")


def box_mode():
    return read_kv(STATE_ROOT / "mode.txt", "mode", "")


def safety_bytes():
    try:
        gb = int(read_kv(LEGACY_ROOT / "safetygb.txt", "safetygb", 9))
    except (TypeError, ValueError):
        gb = 9
    return gb * 1024 ** 3


def cloud_needed(settings=None, mode=None):
    """Is the cloud one of this box's backups right now? Then photos wait in
    photos/ for it as well as for the USB drive. Only in the modes
    cloud_upload runs in: in any other, nothing would ever upload them."""
    settings = read_settings() if settings is None else settings
    mode = box_mode() if mode is None else mode
    return runs_in(upload_where(settings.get("cloud_upload")), mode)


def has_network(route_file="/proc/net/route"):
    """Is there a default route, i.e. any way out to the internet?"""
    try:
        with open(route_file) as f:
            rows = [line.split() for line in f][1:]
    except OSError:
        return True                         # can't tell: let rclone find out
    return any(len(c) > 7 and c[1] == "00000000" and c[7] == "00000000" for c in rows)


def offline(mode):
    """In Active the only network is a cable: with none plugged in, don't spend
    battery on rclone's timeouts after every photo."""
    return mode == "ACTIVE" and not has_network()


# ---------------------------------------------------------------------------
# The rule: when a photo may leave photos/
# ---------------------------------------------------------------------------
def may_leave_photos(cloud_needed, in_cloud, usb_needed, on_usb, storage_low):
    """A photo moves from photos/ to photos_backedup/ (where it can later be
    deleted to free space) once every backup that is switched on has it. When
    the SD card is low, one confirmed copy is enough, so the box keeps going."""
    have = []
    if cloud_needed:
        have.append(bool(in_cloud))
    if usb_needed:
        have.append(bool(on_usb))
    if not have:
        return False            # no backup at all: it stays where it is
    return all(have) or (storage_low and any(have))


# ---------------------------------------------------------------------------
# The ledger: photos the server is proven to have
#   one line per photo: <path relative to photos/> TAB <size> TAB <mtime>
# A photo only counts as confirmed while its size and time still match.
# ---------------------------------------------------------------------------
def file_key(path):
    st = os.stat(path)
    return st.st_size, int(st.st_mtime)


def read_ledger(path=None):
    path = LEDGER if path is None else path
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) == 3:
                    try:
                        out[parts[0]] = (int(parts[1]), int(parts[2]))
                    except ValueError:
                        continue
    except OSError:
        pass
    return out


def write_ledger(entries, path=None):
    path = LEDGER if path is None else path
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for rel in sorted(entries):
            size, mtime = entries[rel]
            f.write(f"{rel}\t{size}\t{mtime}\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def in_cloud(ledger, photos_root, file_path):
    """Is this photo (an absolute path under photos_root) confirmed on the server?"""
    rel = os.path.relpath(str(file_path), str(photos_root))
    want = ledger.get(rel)
    if want is None:
        return False
    try:
        return file_key(file_path) == want
    except OSError:
        return False


def ready_photos(photos_root):
    """{relative path: (size, mtime)} of every finished photo. TakePhoto.py writes
    <name>.part and renames it, so a file with its final name is complete."""
    out = {}
    for root, _dirs, files in os.walk(str(photos_root)):
        for name in files:
            if name.endswith(PART_SUFFIX):
                continue
            p = os.path.join(root, name)
            try:
                out[os.path.relpath(p, str(photos_root))] = file_key(p)
            except OSError:
                continue
    return out


# ---------------------------------------------------------------------------
# Where it uploads to
# ---------------------------------------------------------------------------
def split_host(url):
    """'sftp://u123.your-storagebox.de:23/x' -> ('u123.your-storagebox.de', '23')."""
    u = url.strip()
    if "://" in u:
        u = u.split("://", 1)[1]
    u = u.split("/", 1)[0]
    host, port = u, ""
    if ":" in u:
        h, p = u.rsplit(":", 1)
        if p.isdigit():
            host, port = h, p
    return host, port


def first_remote_in_conf(text):
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]") and len(line) > 2:
            return line[1:-1].strip()
    return None


def rjoin(root, *parts):
    """Join rclone remote paths: 'MOTHBOX:' + 'a' -> 'MOTHBOX:a'; 'MOTHBOX:x' + 'a' -> 'MOTHBOX:x/a'."""
    out = root
    for p in parts:
        out = out + p if out.endswith(":") or out.endswith("/") else out + "/" + p
    return out


def remote_spec(cfg, obscure, conf_text=None):
    """
    (remote root, extra environment, problem). The environment defines the
    remote for rclone (RCLONE_CONFIG_<NAME>_<OPTION>), so no config file is
    written for the simple services. `obscure` turns a password into rclone's
    obscured form. `conf_text` is the rclone.conf to use for rclone_conf.
    """
    s = cfg["service"]
    env = {}
    prefix = f"RCLONE_CONFIG_{REMOTE_NAME}_"
    folder = cfg["folder"]

    if s == "rclone_conf":
        if conf_text is None:
            return None, {}, f"cloud_service is rclone_conf, but there is no rclone.conf next to mothbox_settings.csv"
        if ":" in folder:
            return folder, {}, None
        name = first_remote_in_conf(conf_text)
        if not name:
            return None, {}, "rclone.conf has no remote in it (run `rclone config` to make one)"
        return f"{name}:{folder}", {}, None

    if s in ("ftp", "ftps", "sftp"):
        host, port = split_host(cfg["url"])
        missing = [n for n, v in (("server (cloud_url)", host), ("user (cloud_user)", cfg["user"]),
                                   ("password (cloud_password)", cfg["password"])) if not v]
        if missing:
            return None, {}, f"{s} needs a " + ", ".join(missing)
        env[prefix + "TYPE"] = "sftp" if s == "sftp" else "ftp"
        env[prefix + "HOST"] = host
        env[prefix + "USER"] = cfg["user"]
        env[prefix + "PASS"] = obscure(cfg["password"])
        if port:
            env[prefix + "PORT"] = port
        if s == "ftps":
            env[prefix + "EXPLICIT_TLS"] = "true"
    elif s == "webdav":
        if not cfg["url"].lower().startswith(("http://", "https://")):
            return None, {}, "webdav needs the full address in cloud_url, starting with https://"
        env[prefix + "TYPE"] = "webdav"
        env[prefix + "URL"] = cfg["url"]
        env[prefix + "VENDOR"] = "other"
        if cfg["user"]:
            env[prefix + "USER"] = cfg["user"]
        if cfg["password"]:
            env[prefix + "PASS"] = obscure(cfg["password"])
    elif s == "s3":
        missing = [n for n, v in (("access key (cloud_api_key)", cfg["key"]), ("secret (cloud_api_secret)", cfg["secret"]),
                                   ("bucket (cloud_bucket)", folder)) if not v]
        if missing:
            return None, {}, "s3 needs a " + ", ".join(missing)
        env[prefix + "TYPE"] = "s3"
        env[prefix + "PROVIDER"] = "Other" if cfg["url"] else "AWS"
        env[prefix + "ACCESS_KEY_ID"] = cfg["key"]
        env[prefix + "SECRET_ACCESS_KEY"] = cfg["secret"]
        if cfg["region"]:
            env[prefix + "REGION"] = cfg["region"]
        if cfg["url"]:
            env[prefix + "ENDPOINT"] = cfg["url"]
    elif s == "":
        return None, {}, "cloud_service is empty: choose ftp, ftps, sftp, webdav, s3 or rclone_conf"
    else:
        return None, {}, (f"cloud_service '{s}' is not supported directly. Use ftp, ftps, sftp, webdav or s3, "
                          f"or make an rclone.conf for it and set cloud_service to rclone_conf")
    return f"{REMOTE_NAME}:{folder}", env, None


def sync_rclone_conf():
    """Copy rclone.conf from the boot partition to the state folder when it
    changed, and return its text (None if there is none). rclone rewrites the
    file when it refreshes a login token, and that must never happen on FAT."""
    try:
        boot = RCLONE_CONF_BOOT.read_bytes()
    except OSError:
        return None
    try:
        current = RCLONE_CONF.read_bytes()
    except OSError:
        current = None
    if current is None or (boot != current and RCLONE_CONF_BOOT.stat().st_mtime > RCLONE_CONF.stat().st_mtime):
        ensure_state_dir()
        tmp = str(RCLONE_CONF) + ".tmp"
        with open(tmp, "wb") as f:
            f.write(boot)
        os.chmod(tmp, 0o600)
        os.replace(tmp, RCLONE_CONF)
        current = boot
    return current.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# Running rclone
# ---------------------------------------------------------------------------
def rclone_obscure(password):
    r = subprocess.run(["rclone", "obscure", "-"], input=password, capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"rclone obscure failed: {r.stderr.strip()}")
    return r.stdout.strip()


def low_ram():
    """A 1 GB Pi: the camera needs most of its memory (see capture_yuv.py)."""
    try:
        import capture_yuv
        ram = capture_yuv.ram_mb()
        return ram is not None and ram < capture_yuv.LOW_RAM_MB
    except Exception:
        return False


def transfer_flags(small, camera):
    """
    (files at once, rclone flags) for uploading photos. Several at once is what
    fills a high-latency link such as Starlink, where one connection can't.
    Not more than 4: some SFTP/FTP servers limit connections. On a 1 GB Pi
    (small) while the camera may run (camera), one at a time with no read buffer.
    """
    n, extra = 4, []
    if small:
        n, extra = (1, ["--buffer-size", "0"]) if camera else (2, [])
    return n, ["--transfers", str(n), "--checkers", "4", "--order-by", "modtime,descending",
               "--s3-no-check-bucket"] + extra


def common_flags(cfg, retries=3):
    flags = ["--contimeout", "30s", "--timeout", "2m", "--retries", str(retries), "--low-level-retries", "10",
             "--stats", "5m", "--stats-one-line", "--stats-log-level", "NOTICE"]
    if cfg.get("bwlimit"):
        flags += ["--bwlimit", cfg["bwlimit"]]
    return flags


def low_priority(cmd):
    """Run behind the camera: lowest CPU and disk priority, where available."""
    pre = []
    if shutil.which("ionice"):
        pre += ["ionice", "-c3"]
    if shutil.which("nice"):
        pre += ["nice", "-n", "19"]
    return pre + cmd


def _first_to_go():
    """If memory runs out, Linux kills the upload (it is only tried again), never the camera."""
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass


def run_rclone(args, env, should_stop=None, timeout_s=BATCH_LIMIT_S, text=None):
    """Run one rclone command, its output going to our log; `text` is its input.
    Stops it early when should_stop() says so (a capture window opening).
    Returns the exit code, or None if it was stopped."""
    full_env = dict(os.environ, **env)
    p = subprocess.Popen(low_priority(["rclone"] + args), env=full_env, preexec_fn=_first_to_go,
                         stdin=subprocess.DEVNULL if text is None else subprocess.PIPE)
    if text is not None:
        try:
            p.stdin.write(text.encode("utf-8"))
            p.stdin.close()
        except OSError:
            pass                            # it already gave up; the exit code says so
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return p.wait(timeout=min(10, max(0.1, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            pass
        if (should_stop and should_stop()) or time.monotonic() >= deadline:
            p.terminate()
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                p.kill()
            return None


# ---------------------------------------------------------------------------
# Moving and freeing space
# ---------------------------------------------------------------------------
def free_bytes(path=None):
    try:
        return shutil.disk_usage(str(DESKTOP if path is None else path)).free
    except OSError:
        return 0


def usb_backup_roots(name):
    """The photos_backup_<name> folders on every USB drive that is plugged in."""
    roots = []
    try:
        mounts = os.listdir("/media")
    except OSError:
        return roots
    for m in mounts:
        if m == "pi" or "mmcblk" in m:
            continue
        p = Path("/media") / m
        if p.is_dir() and os.path.ismount(p):
            roots.append(p / f"photos_backup_{name}")
    return roots


def on_usb(usb_roots, rel, size):
    for root in usb_roots:
        try:
            if os.path.getsize(root / rel) == size:
                return True
        except OSError:
            continue
    return False


def move_confirmed(ledger, photos_root, backedup_root, usb_roots, storage_low, delete=False):
    """Move the photos the server has from photos/ to photos_backedup/ -- or
    delete them (cloud_delete_after_upload) -- if the USB drive (when one is
    plugged in) has them too. Returns (moved or deleted, waiting for USB) and
    drops those and vanished photos from the ledger."""
    moved = waiting = 0
    for rel in sorted(ledger):
        src = os.path.join(str(photos_root), rel)
        if not os.path.exists(src):
            del ledger[rel]                 # Backup_Files moved it, or it is gone
            continue
        if not in_cloud(ledger, photos_root, src):
            del ledger[rel]                 # changed since it was uploaded: upload again
            continue
        size = ledger[rel][0]
        if not may_leave_photos(True, True, bool(usb_roots), on_usb(usb_roots, rel, size), storage_low):
            waiting += 1
            continue
        if delete:
            os.remove(src)
        else:
            dest = os.path.join(str(backedup_root), rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(src, dest)
        del ledger[rel]
        moved += 1
    return moved, waiting


def remove_empty_dirs(folder):
    for root, dirs, _files in os.walk(str(folder), topdown=False):
        for d in dirs:
            try:
                os.rmdir(os.path.join(root, d))
            except OSError:
                pass


def dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(str(path)):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def purge_backedup_until(folder, target_free, free_fn=None):
    """Delete the oldest nights in photos_backedup/ until the SD card has
    target_free bytes free. Everything in photos_backedup/ is confirmed on the
    USB drive or the server. Never touches photos/."""
    free_fn = free_bytes if free_fn is None else free_fn
    folder = Path(folder)
    if not folder.exists():
        return 0
    purged = 0
    for sub in sorted(d for d in folder.iterdir() if d.is_dir()):
        if free_fn() >= target_free:
            break
        size = dir_size(sub)
        shutil.rmtree(sub)
        purged += 1
        log(f"SD card low: deleted the oldest backed-up night {sub.name} ({size / 1e9:.2f} GB)")
    return purged


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------
def write_status(**fields):
    status = {"time": datetime.now().isoformat(timespec="seconds")}
    status.update(fields)
    try:
        ensure_state_dir()
        tmp = str(STATUS_FILE) + ".tmp"
        with open(tmp, "w") as f:
            json.dump(status, f, indent=1)
        os.replace(tmp, STATUS_FILE)
    except OSError as e:
        log(f"could not write the status file ({e})")
    return status


def software_version():
    return read_kv(LEGACY_ROOT / "softwareversion.txt", "softwareversion", "")


# ---------------------------------------------------------------------------
# Starting it (from Backup_Files.py)
# ---------------------------------------------------------------------------
def attempt_due(interval_min, now=None, path=None):
    now = time.time() if now is None else now
    try:
        last = float(Path(LAST_ATTEMPT if path is None else path).read_text().strip())
    except (OSError, ValueError):
        return True
    elapsed_min = (now - last) / 60.0
    # In the future: the clock was set back since. Waiting for it could take years.
    return elapsed_min < -1 or elapsed_min >= interval_min - 0.55


def record_attempt(path=None):
    path = LAST_ATTEMPT if path is None else path
    try:
        ensure_state_dir()
        tmp = str(path) + ".tmp"
        with open(tmp, "w") as f:
            f.write(str(time.time()))
        os.replace(tmp, path)
    except OSError as e:
        log(f"could not record the upload time ({e})")


def launch_if_enabled(now=False):
    """Called by Backup_Files.py on every run. Starts this script in the
    background when an upload could happen; costs nothing when it is off."""
    settings = read_settings()
    if not cloud_needed(settings):
        return False
    cfg = cloud_config(settings)
    if not now and not attempt_due(cfg["interval_min"]):
        return False
    if not _launch(cfg, ["--now"] if now else []):
        return False
    print("[Backup] cloud upload started in the background (see logs/Cloud_log.txt)")
    return True


def launch_after_photo():
    """Called by TakePhoto.py when a photo is saved. Starts an upload of it in
    the background with each_photo; costs nothing otherwise."""
    settings = read_settings()
    cfg = cloud_config(settings)
    return cfg["when"] == EACH_PHOTO and cloud_needed(settings) and _launch(cfg, ["--photo"])


def _launch(cfg, args):
    if offline(box_mode()):
        return False
    try:
        import session
        if not when_allows(cfg["when"], session.read_state()):
            return False
    except Exception:
        pass                                # let the upload itself decide
    script = os.path.abspath(__file__)
    LOGS.mkdir(parents=True, exist_ok=True)
    with open(LOG_FILE, "a") as out:
        subprocess.Popen(["python3", script] + args,
                         stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    return True


# ---------------------------------------------------------------------------
# The upload
# ---------------------------------------------------------------------------
def when_allows(when, state):
    import session
    if when == BATCH_AFTER_WINDOW:
        return state == session.WAITING
    return state in (session.ACTIVE, session.WAITING)


def take_lock(path, wait_s=0):
    import fcntl
    try:
        fh = open(path, "w")
    except OSError as e:
        log(f"could not open the lock {path} ({e}); continuing anyway")
        return True
    deadline = time.time() + wait_s
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except OSError:
            if time.time() >= deadline:
                fh.close()
                return None
            time.sleep(2)


def prepare_remote(cfg):
    if not shutil.which("rclone"):
        return None, None, "rclone is not installed (sudo apt install rclone)"
    conf_text = sync_rclone_conf() if cfg["service"] == "rclone_conf" else None
    try:
        root, env, problem = remote_spec(cfg, rclone_obscure, conf_text)
    except Exception as e:
        return None, None, str(e)
    if problem:
        return None, None, problem
    if cfg["service"] == "rclone_conf":
        env = dict(env, RCLONE_CONFIG=str(RCLONE_CONF))
    return root, env, None


def run_test(cfg, name):
    """--test: can the box reach the server and write to it?"""
    root, env, problem = prepare_remote(cfg)
    if problem:
        log(f"TEST FAILED: {problem}")
        return 1
    dest = rjoin(root, f"mothbox_test_{name}.txt")
    log(f"testing {cfg['service']} -> {root}")
    p = subprocess.run(["rclone", "rcat", dest] + common_flags(cfg), env=dict(os.environ, **env),
                       input=f"Mothbox {name} can upload here ({datetime.now():%Y-%m-%d %H:%M:%S}).\n", text=True)
    if p.returncode != 0:
        log(f"TEST FAILED: rclone exit {p.returncode} (see the lines above)")
        return 1
    log(f"TEST OK: wrote {dest}. You can delete that file.")
    return 0


def drop_lock(lock):
    if hasattr(lock, "close"):              # True when the lock file could not be opened
        lock.close()


def upload(cfg, name, now_flag=False, photo=False, final=False):
    import session

    if not cfg["enabled"]:
        log("cloud_upload is off.")
        return 0
    if final and cfg["where"] != ACTIVE_WIRED:
        return 0
    mode = box_mode()
    if not runs_in(cfg["where"], mode):
        log(f"not uploading: the box is in {mode or 'an unknown'} mode; cloud_upload {cfg['where']} needs " +
            ("Active or HI POWER." if cfg["where"] == ACTIVE_WIRED else "HI POWER (the HI switch, or hi_power_always)."))
        return 0
    state = session.read_state()
    if not final and not when_allows(cfg["when"], state):
        log(f"not uploading now: session is '{state}', cloud_when is {cfg['when']}.")
        return 0
    if offline(mode):
        log("no network (is the cable plugged in?) -- the photos wait in photos/.")
        return 0
    if not (now_flag or photo or final) and not attempt_due(cfg["interval_min"]):
        return 0
    if cfg["when"] == EACH_PHOTO or mode == "ACTIVE":
        return upload_rounds(cfg, name, final=final, send_logs=now_flag or final)
    return upload_batch(cfg, name)


def not_uploaded(ledger):
    """{relative path: (size, mtime)} of the photos the server is not proven to have."""
    return {rel: key for rel, key in ready_photos(PHOTOS).items() if ledger.get(rel) != key}


def copy_photos(rels, photos_dest, flags, env, always_check, should_stop=None, limit_s=BATCH_LIMIT_S,
                check_limit_s=3600):
    """Upload these photos. Returns (the ones proven to be on the server, rclone copy's exit code)."""
    ensure_state_dir()
    list_path = STATE_ROOT / "cloud_upload_list.txt"
    match_path = STATE_ROOT / "cloud_upload_matched.txt"
    list_path.write_text("".join(rel + "\n" for rel in rels), encoding="utf-8")
    code = run_rclone(["copy", str(PHOTOS), photos_dest, "--files-from-raw", str(list_path), "--no-traverse"] + flags,
                      env, should_stop=should_stop, timeout_s=limit_s)
    if code == 0 and not always_check:
        # rclone copy compares every file with the original after sending it. A
        # separate check could wrongly miss one the server has already fetched.
        return set(rels), code
    try:
        match_path.unlink()
    except OSError:
        pass
    run_rclone(["check", str(PHOTOS), photos_dest, "--one-way", "--files-from-raw", str(list_path),
                "--match", str(match_path)] + flags, env, timeout_s=check_limit_s)
    try:
        matched = {l.strip("\n") for l in match_path.read_text(encoding="utf-8").splitlines() if l.strip()}
    except OSError:
        matched = set()
    return matched, code


def confirm(ledger, sent, arrived):
    """Enter the photos that arrived in the ledger -- unless the file changed (or
    went) while it was being sent. Returns how many."""
    count = 0
    for rel in arrived:
        if rel not in sent:
            continue
        try:
            if file_key(PHOTOS / rel) != sent[rel]:
                continue
        except OSError:
            continue
        ledger[rel] = sent[rel]
        count += 1
    write_ledger(ledger)
    return count


def clear_confirmed(cfg, name, ledger, wait_s):
    """Move (or delete) what is proven, under Backup_Files.py's lock so the two
    never move the same photo. Returns (moved or deleted, waiting for USB)."""
    import session
    storage_low = free_bytes() < safety_bytes()
    backup_lock = take_lock(BACKUP_LOCK, wait_s=wait_s)
    if backup_lock is None:
        log("the USB backup is busy -- clearing confirmed photos next time.")
        return 0, 0
    try:
        moved, waiting_usb = move_confirmed(ledger, PHOTOS, BACKEDUP, usb_backup_roots(name), storage_low,
                                            delete=cfg["delete"])
        write_ledger(ledger)
        if session.read_state() != session.ACTIVE:
            remove_empty_dirs(PHOTOS)       # never in a window: TakePhoto.py may be about to save into one
        if moved:
            log(f"deleted {moved} confirmed photo(s) from the SD card." if cfg["delete"] else
                f"moved {moved} confirmed photo(s) to photos_backedup.")
        if waiting_usb:
            log(f"{waiting_usb} photo(s) are on the server but waiting for the USB backup too.")
        if free_bytes() < safety_bytes():
            purge_backedup_until(BACKEDUP, safety_bytes())
    finally:
        drop_lock(backup_lock)
    return moved, waiting_usb


def box_status_fields(cfg, name, uploaded, moved):
    return dict(name=name, version=software_version(), uploaded=uploaded, moved=moved,
                photos_waiting=len(ready_photos(PHOTOS)), free_gb=round(free_bytes() / 1e9, 2),
                service=cfg["service"])


def send_status(status, root, name, flags, env, timeout_s=300):
    if run_rclone(["rcat", rjoin(root, f"status_{name}.json")] + flags, env, timeout_s=timeout_s,
                  text=json.dumps(status, indent=1)) != 0:
        log("could not upload the status file.")


# --- A batch in HI POWER: everything that is waiting, in one go ----------------
def upload_batch(cfg, name):
    import session
    lock = take_lock(CLOUD_LOCK)
    if lock is None:
        log("another upload is still running -- skipping this one.")
        return 0
    record_attempt()

    root, env, problem = prepare_remote(cfg)
    if problem:
        log(f"cannot upload: {problem}")
        write_status(ok=False, error=problem)
        return 1

    def window_opened():
        return cfg["when"] == BATCH_AFTER_WINDOW and session.read_state() != session.WAITING

    flags = common_flags(cfg)
    photos_dest = rjoin(root, f"photos_backup_{name}")
    logs_dest = rjoin(root, f"logs_{name}")
    log(f"--- upload start: {cfg['service']} -> {photos_dest}")

    code = run_rclone(["mkdir", photos_dest] + flags, env, timeout_s=300)
    if code != 0:
        problem = "could not reach the server (no internet, or wrong settings)" if code is not None else "stopped"
        log(f"cannot upload: {problem}")
        write_status(ok=False, error=problem)
        return 1

    ledger = read_ledger()
    todo = not_uploaded(ledger)
    uploaded = 0
    stopped = False
    if todo:
        log(f"{len(todo)} photo(s) to upload ({sum(k[0] for k in todo.values()) / 1e9:.2f} GB)")
        # One rclone run for the whole batch: with batch_anytime, a window may open during it.
        camera = cfg["when"] == BATCH_ANYTIME or session.read_state() == session.ACTIVE
        _n, tuning = transfer_flags(low_ram(), camera)
        arrived, code = copy_photos(sorted(todo), photos_dest, tuning + flags, env, always_check=True,
                                    should_stop=window_opened)
        if code is None:
            stopped = True
            log("a capture window opened (or the upload ran too long) -- stopped; it carries on next time.")
        elif code != 0:
            log(f"rclone copy exit {code}: some photos did not upload; they are tried again next time.")
        uploaded = confirm(ledger, todo, arrived)
        log(f"{uploaded} of {len(todo)} photo(s) confirmed on the server.")
    else:
        log("no new photos to upload.")

    if not stopped:
        run_rclone(["copy", str(LOGS), logs_dest] + flags, env, timeout_s=1800)
    moved, _waiting = clear_confirmed(cfg, name, ledger, wait_s=300)
    status = write_status(ok=not stopped, **box_status_fields(cfg, name, uploaded, moved))
    send_status(status, root, name, flags, env)
    log("--- upload done")
    return 0


# --- In rounds: the newest few, look again, and so on until none are left ------
# For each_photo, and for batches in Active, where the box may power off partway.
def photo_in_progress():
    """Is TakePhoto.py running? (Never by trying its lock: that could make it skip a photo.)"""
    return subprocess.run(["pgrep", "-f", "Mothbox/TakePhoto.py"], capture_output=True).returncode == 0


def wait_for_camera(max_s=CAMERA_WAIT_S):
    deadline = time.monotonic() + max_s
    while photo_in_progress() and time.monotonic() < deadline:
        time.sleep(2)


def upload_rounds(cfg, name, final=False, send_logs=False):
    end = time.monotonic() + FINAL_LIMIT_S if final else None

    def left(limit_s):
        """This step's time limit: --final shares one limit between all its steps."""
        return limit_s if end is None else max(0, min(limit_s, end - time.monotonic()))

    lock = take_lock(CLOUD_LOCK, wait_s=left(FINAL_LIMIT_S) if final else 0)
    if lock is None:
        log("another upload is still running" + (" -- out of time." if final else "; it will take this photo too."))
        return 0
    record_attempt()
    root, env, problem = prepare_remote(cfg)
    if problem:
        log(f"cannot upload: {problem}")
        write_status(ok=False, error=problem)
        return 1

    while True:
        ok = _upload_rounds_locked(cfg, name, root, env, final, send_logs, left)
        drop_lock(lock)
        # each_photo: one saved in the last moments found the lock taken and gave up. Look once more.
        if final or cfg["when"] != EACH_PHOTO or not ok or not _may_go_on(final, left) or not not_uploaded(read_ledger()):
            return 0 if ok else 1
        lock = take_lock(CLOUD_LOCK)
        if lock is None:
            return 0                        # a newer upload has taken over


def _may_go_on(final, left):
    import session
    return left(ROUND_LIMIT_S) > 5 if final else when_allows(EACH_PHOTO, session.read_state())


def _upload_rounds_locked(cfg, name, root, env, final, send_logs, left):
    """Everything there is to upload, newest first. False if some of it did not get through."""
    import session
    flags = common_flags(cfg, retries=1)     # the next round or run tries again: this one must not drag on
    photos_dest = rjoin(root, f"photos_backup_{name}")
    ledger = read_ledger()
    small = low_ram()
    uploaded = moved = empty_rounds = 0
    failed = set()                          # not tried again this run, so one bad file can't hold up the rest
    ok = True

    def waiting():
        return {rel: key for rel, key in not_uploaded(ledger).items() if rel not in failed}

    while _may_go_on(final, left):
        if not waiting():
            break
        state = session.read_state()
        if small and state == session.ACTIVE:
            wait_for_camera()               # 1 GB Pi: don't start an upload on top of a photo
            state = session.read_state()
        todo = waiting()                    # again: the photo just taken goes first
        if not todo:
            break
        count, tuning = transfer_flags(small, camera=state == session.ACTIVE)
        newest = sorted(todo, key=lambda rel: (todo[rel][1], rel), reverse=True)[:count]
        started = time.monotonic()
        arrived, code = copy_photos(newest, photos_dest, tuning + flags, env, always_check=False,
                                    limit_s=left(ROUND_LIMIT_S), check_limit_s=left(120))
        got = confirm(ledger, todo, arrived)
        uploaded += got
        log(f"{got} of {len(newest)} photo(s) uploaded in {time.monotonic() - started:.0f}s; "
            f"{len(todo) - got} still to go.")
        failed.update(rel for rel in newest if ledger.get(rel) != todo[rel])
        moved += clear_confirmed(cfg, name, ledger, wait_s=0)[0]
        empty_rounds = 0 if got else empty_rounds + 1
        if empty_rounds == 2:
            why = "it took too long" if code is None else f"rclone exit {code}"
            log(f"nothing gets through ({why}): no internet, or wrong settings? The photos wait in photos/.")
            break
    if failed:
        ok = False                          # tried again next time
    moved += clear_confirmed(cfg, name, ledger, wait_s=left(30))[0]

    fields = box_status_fields(cfg, name, uploaded, moved)
    if not ok:
        fields["error"] = f"{len(failed)} photo(s) did not upload (no internet, or wrong settings?)"
    status = write_status(ok=ok, **fields)
    if empty_rounds:
        return False                        # the server can't be reached: the logs can't go either
    if (send_logs or attempt_due(LOGS_EVERY_MIN, path=LAST_LOGS)) and left(300) > 5:
        send_status(status, root, name, flags, env, timeout_s=left(60))
        if run_rclone(["copy", str(LOGS), rjoin(root, f"logs_{name}")] + flags, env, timeout_s=left(300)) == 0:
            record_attempt(LAST_LOGS)
    return ok


def main(argv):
    settings = read_settings()
    cfg = cloud_config(settings)
    name = box_name()
    if "--test" in argv:
        return run_test(cfg, name)
    for warning in settings_warnings(settings):
        log(warning)
    return upload(cfg, name, now_flag="--now" in argv, photo="--photo" in argv, final="--final" in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
