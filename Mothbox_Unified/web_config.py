#!/usr/bin/python3
"""
web_config.py -- edit the Mothbox settings from a phone.

A tiny web server (Python standard library only; the box is offline in the
field, so there are no packages to install). Scheduler.py starts it, detached,
in the modes that have wifi: DEBUG, PARTY and HI POWER. A phone on the box's
hotspot -- or any laptop on the same LAN or wired network -- opens the box's
address (shown on the e-ink footer) and gets:

    /                                home page: links to the two editors
    /camera_settings_editor.html     the existing single-file editors,
    /mothbox_settings_editor.html    served as they are
    /camera_settings.csv             GET = read, PUT = save (what the editors
    /mothbox_settings.csv            already do when opened over http)

Nothing else is served: the allowlist is exact, so there is no path to traverse.
Why it is built this way, and how to change it: WEB_CONFIG.md.

WRITING TO THE BOOT PARTITION. The settings files live on the FAT boot
partition, and rewriting files there during power cuts is what corrupted boxes
in Oct 2026 (see mothbox_paths.py). So this server writes ONLY when a person
presses Save, validates first, writes <file>.tmp, fsyncs, os.replace()s it, and
syncs -- the same sequence Scheduler.update_csv_setting uses. Never on a timer,
never on GET.

SECRETS. wifipass, cloud_password, cloud_api_key and cloud_api_secret are
plaintext in the CSV. Anyone who can reach the server could read them, so GET
shows a placeholder instead; a PUT that still carries the placeholder keeps the
stored value. (There is no web login; access control is the hotspot password.)

Run by hand for testing:
    python3 web_config.py --port 8080 --dir ../mothbox_custom_Unified --state-dir /tmp/mbstate
"""
import argparse
import csv
import fcntl
import html
import io
import os
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

try:
    import mothbox_paths
    DEFAULT_DIR = str(mothbox_paths.BOOT_CUSTOM)
    DEFAULT_STATE = str(mothbox_paths.STATE_ROOT)
except Exception:                              # running on a dev machine
    DEFAULT_DIR = os.path.join(HERE, "..", "mothbox_custom_Unified")
    DEFAULT_STATE = "/tmp/mothbox_state"

PORT_FILE = "/run/mothbox_web_port"           # net_info.web_port() reads it (the e-ink footer)
MAX_BODY = 256 * 1024                          # the real files are ~10-20 KB
PLACEHOLDER = "********"                       # shown instead of a stored secret
SECRET_KEYS = {"wifipass", "wifipassword", "cloud_password", "cloud_api_key", "cloud_api_secret"}

PAGES = {                                      # URL path -> (file name, content type)
    "/camera_settings_editor.html":  ("camera_settings_editor.html",  "text/html; charset=utf-8"),
    "/mothbox_settings_editor.html": ("mothbox_settings_editor.html", "text/html; charset=utf-8"),
}
CSVS = {                                       # URL path -> file name
    "/camera_settings.csv":  "camera_settings.csv",
    "/mothbox_settings.csv": "mothbox_settings.csv",
}

# Camera values TakePhoto.auto_cast_value() turns into numbers. If one of them
# cannot be cast, TakePhoto decides the file is corrupt and restores the
# defaults -- silently erasing the user's whole camera file. So reject it here.
# (Copied, not imported: importing TakePhoto pulls in picamera2.)
CAM_FLOATS = {"LensPosition", "AnalogueGain", "ExposureValue", "LensPositionMin", "LensPositionMax"}
CAM_INTS = {"ExposureTime", "AwbMode", "AfTrigger", "AfRange", "AfSpeed", "AfMode", "HDR", "HDR_width",
            "AutoCalibration", "AutoCalibrationPeriod", "ImageFileType", "VerticalFlip", "onlyflash"}

_write_lock = threading.Lock()


class Rejected(Exception):
    """The PUT was refused; the message goes back to the person in the editor."""


# ---------------------------------------------------------------- CSV helpers

def decode(raw):
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")           # Excel on Windows, same fallback Scheduler uses


def parse_rows(text):
    return list(csv.reader(io.StringIO(text, newline="")))


def dump_rows(rows):
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue()


def header_ok(rows):
    head = [c.strip().upper() for c in rows[0]] if rows else []
    return head[:3] == ["SETTING", "VALUE", "DETAILS"]


def _stored_secrets(path):
    """{key: value} of the secrets currently in the file (last occurrence wins, like the firmware)."""
    found = {}
    try:
        with open(path, "rb") as f:
            rows = parse_rows(decode(f.read()))
    except OSError:
        return found
    for r in rows[1:]:
        if len(r) >= 2 and r[0].strip() in SECRET_KEYS:
            found[r[0].strip()] = r[1]
    return found


def mask_secrets(text):
    rows = parse_rows(text)
    for r in rows[1:]:
        if len(r) >= 2 and r[0].strip() in SECRET_KEYS and r[1].strip():
            r[1] = PLACEHOLDER
    return dump_rows(rows)


def unmask_secrets(rows, stored):
    for r in rows[1:]:
        if len(r) >= 2 and r[0].strip() in SECRET_KEYS and r[1] == PLACEHOLDER:
            r[1] = stored.get(r[0].strip(), "")


# ----------------------------------------------------------------- validation

def validate_common(rows):
    if not rows or not header_ok(rows):
        raise Rejected("The first row must be SETTING,VALUE,DETAILS.")
    data = [r for r in rows[1:] if any(c.strip() for c in r)]
    if not data:
        raise Rejected("The file has no settings in it.")
    for r in data:
        if not r[0].strip() or len(r) < 2:
            raise Rejected(f"Bad row: {','.join(r)[:60]!r}")


def validate_camera(rows):
    for r in rows[1:]:
        if len(r) < 2:
            continue
        key, value = r[0].strip(), r[1].strip()
        try:
            if key in CAM_FLOATS:
                float(value)
            elif key == "VerticalFlip" and value.lower() == "auto":
                pass
            elif key in CAM_INTS:
                int(float(value))
        except ValueError:
            raise Rejected(f"{key} must be a number (got {value!r}).")


def validate_settings(rows, tz_file):
    tzs = None
    try:
        with open(tz_file, encoding="utf-8") as f:
            tzs = {ln.strip() for ln in f if ln.strip()}
    except OSError:
        pass
    for r in rows[1:]:
        if len(r) >= 2 and r[0].strip() == "timezone" and tzs and r[1].strip() not in tzs:
            raise Rejected(f"Unknown timezone {r[1].strip()!r}.")


# -------------------------------------------------------------------- storage

class Store:
    """The two CSVs in `directory`; backups and the write lock live in `state_dir` (ext4)."""

    def __init__(self, directory, state_dir):
        self.dir = directory
        self.state = state_dir

    def path(self, name):
        return os.path.join(self.dir, name)

    def read(self, name):
        with open(self.path(name), "rb") as f:
            return f.read()

    def get_csv(self, name):
        text = decode(self.read(name))
        return mask_secrets(text) if name == "mothbox_settings.csv" else text

    def put_csv(self, name, raw):
        """Validate and atomically replace. Raises Rejected with a reason for the editor to show."""
        if len(raw) > MAX_BODY:
            raise Rejected("File is too large.")
        rows = parse_rows(decode(raw))
        validate_common(rows)
        if name == "camera_settings.csv":
            validate_camera(rows)
        else:
            validate_settings(rows, self.path("timezone_list.txt"))

        with _write_lock:
            os.makedirs(self.state, exist_ok=True)
            with open(os.path.join(self.state, "web_config.lock"), "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                target = self.path(name)
                if name == "mothbox_settings.csv":
                    unmask_secrets(rows, _stored_secrets(target))
                self._backup(target, name)
                self._atomic_write(target, dump_rows(rows))

    def _backup(self, target, name):
        """One-deep copy of the file being replaced, on ext4, so a bad save can be undone by hand."""
        try:
            if os.path.exists(target):
                bdir = os.path.join(self.state, "web_backup")
                os.makedirs(bdir, exist_ok=True)
                shutil.copyfile(target, os.path.join(bdir, name + ".prev"))
        except OSError as e:
            print(f"[web_config] backup of {name} failed ({e}); saving anyway")

    @staticmethod
    def _atomic_write(path, content):
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", newline="") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.remove(tmp)                 # never leave a stray .tmp on the boot partition
            except OSError:
                pass
            raise
        os.sync()


# ----------------------------------------------------------------- home page

HOME = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mothbox</title>
<style>
 body{{font-family:system-ui,sans-serif;margin:0;padding:1.2rem;background:#f4f1ea;color:#222;max-width:34rem;margin:auto}}
 h1{{margin:.2rem 0 1rem}}
 a.card{{display:block;padding:1.1rem;margin:.8rem 0;border-radius:.7rem;background:#fff;color:#222;
        text-decoration:none;box-shadow:0 1px 3px #0003;font-size:1.15rem}}
 a.card small{{display:block;color:#666;font-size:.85rem;margin-top:.25rem}}
 .soon{{color:#888;font-size:.9rem;margin-top:1.4rem}}
 .net{{color:#555;font-size:.85rem;margin-top:1.6rem}}
</style></head><body>
<h1>Mothbox {name}</h1>
<a class="card" href="/mothbox_settings_editor.html">Mothbox settings
  <small>Name, schedule, time zone, power, wifi, cloud upload</small></a>
<a class="card" href="/camera_settings_editor.html">Camera settings
  <small>Focus, exposure, calibration, image format</small></a>
<p class="soon">Coming later: box status, photo browser.</p>
<p class="net">{net}</p>
</body></html>
"""


def home_page(name=""):
    net = ""
    try:
        import net_info
        links = net_info.get_links()
        net = "Reachable at: " + ", ".join(
            f"http://{l['ip']}/ ({html.escape(l['name'] or l['kind'])})" for l in links)
    except Exception:
        pass
    return HOME.format(name=html.escape(name), net=net or "").encode("utf-8")


# --------------------------------------------------------------------- server

def make_handler(store):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Mothbox"

        def log_message(self, fmt, *args):
            print(f"[web_config] {self.address_string()} {fmt % args}", flush=True)

        def _send(self, code, body=b"", ctype="text/plain; charset=utf-8"):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")     # an editor must never see a stale CSV
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            try:
                if path in ("/", "/index.html"):
                    self._send(200, home_page(_box_name(store)), "text/html; charset=utf-8")
                elif path in PAGES:
                    fname, ctype = PAGES[path]
                    self._send(200, store.read(fname), ctype)
                elif path in CSVS:
                    self._send(200, store.get_csv(CSVS[path]), "text/csv; charset=utf-8")
                else:
                    self._send(404, "Not found")
            except FileNotFoundError:
                self._send(404, "File missing on the box")
            except Exception as e:
                self._send(500, f"Server error: {e}")

        def do_PUT(self):
            path = self.path.split("?", 1)[0]
            if path not in CSVS:
                return self._send(404, "Not found")
            length = self.headers.get("Content-Length")
            if length is None or not length.isdigit():
                return self._send(411, "Content-Length required")
            if int(length) > MAX_BODY:
                return self._send(413, "File is too large.")
            raw = self.rfile.read(int(length))
            try:
                store.put_csv(CSVS[path], raw)
            except Rejected as e:
                return self._send(400, str(e))
            except Exception as e:
                return self._send(500, f"Could not save: {e}")
            print(f"[web_config] saved {CSVS[path]}", flush=True)
            self._send(200, "Saved")

    return Handler


def _box_name(store):
    """The box's name from its settings file, for the page title (best effort)."""
    try:
        for r in parse_rows(decode(store.read("mothbox_settings.csv")))[1:]:
            if len(r) >= 2 and r[0].strip() == "name":
                return r[1].strip()
    except Exception:
        pass
    return ""


def make_server(store, port, host="0.0.0.0"):
    return ThreadingHTTPServer((host, port), make_handler(store))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--port", type=int, default=0, help="default: 80, else 8080 if 80 is not allowed")
    ap.add_argument("--dir", default=DEFAULT_DIR, help="folder holding the CSVs and editors")
    ap.add_argument("--state-dir", default=DEFAULT_STATE, help="folder for the lock and backups (ext4)")
    args = ap.parse_args()

    store = Store(args.dir, args.state_dir)
    server = None
    for port in ([args.port] if args.port else [80, 8080]):
        try:
            server = make_server(store, port)
            break
        except OSError as e:
            print(f"[web_config] cannot listen on port {port}: {e}", flush=True)
    if server is None:
        sys.exit(1)
    print(f"[web_config] serving {args.dir} on port {server.server_address[1]}", flush=True)
    # Tell the display which port to show. /run is a RAM disk emptied at boot, so a
    # stale file can never advertise a server that is not running.
    try:
        with open(PORT_FILE, "w") as f:
            f.write(str(server.server_address[1]))
    except OSError:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            os.remove(PORT_FILE)
        except OSError:
            pass


if __name__ == "__main__":
    main()
