#!/usr/bin/python3
"""
web_config.py -- edit the Mothbox settings from a phone.

A tiny web server (Python standard library only; the box is offline in the
field, so there are no packages to install). Scheduler.py starts it, detached,
in the modes that have wifi: DEBUG, PARTY and HI POWER. A phone on the box's
hotspot -- or any laptop on the same LAN or wired network -- opens the box's
address (shown on the e-ink footer) and gets:

    /                                home page
    /camera_settings_editor.html     the existing single-file editors,
    /mothbox_settings_editor.html    served as they are
    /camera_settings.csv             GET = read, PUT = save (what the editors
    /mothbox_settings.csv            already do when opened over http)
    /status, /status.json            what the box is doing (box_status.py)
    /photos/..., /img/...            the photos (photo_browser.py)
    /logs/...                        the log files (log_browser.py)
    /testphoto, /lights              Debug mode: a test photo, the light test (POST acts)
    /clock                           the box's clock next to the phone's; POST sets it from the phone
    /pin, /login, /logout            the optional PIN
    /static/*.png, /apple-touch-icon.png, /manifest.webmanifest
                                     icons for a phone's home screen (no sign-in)

Nothing else is served: the allowlist is exact, so there is no path to traverse.
Why it is built this way, and how to change it: README.md in this folder.

WRITING TO THE BOOT PARTITION. The settings files live on the FAT boot
partition, and rewriting files there during power cuts is what corrupted boxes
in Oct 2026 (see mothbox_paths.py). So this server writes ONLY when a person
presses Save, validates first, writes <file>.tmp, fsyncs, os.replace()s it, and
syncs -- the same sequence Scheduler.update_csv_setting uses. Never on a timer,
never on GET.

SECRETS. wifipass, cloud_password, cloud_api_key, cloud_api_secret and web_pin
are plaintext in the CSV. Anyone who can reach the server could read them, so GET
shows a placeholder instead; a PUT that still carries the placeholder keeps the
stored value.

PIN (optional, OFF by default). The box's hotspot is an OPEN network and the box
also joins shared wifi, so anyone nearby may be able to reach this server. A PIN
of 4-8 digits, set on the /pin page, makes every page ask for it first (a session
cookie then lasts 12 hours; 5 wrong tries lock logins for a minute). It is stored
as the web_pin row of mothbox_settings.csv, so a forgotten PIN is reset the usual
Mothbox way: put the SD card in a computer and clear that value. The settings
editor can never change it: a saved settings file always keeps the stored web_pin.

Run by hand for testing:
    python3 webapp/web_config.py --port 8080 --dir ../mothbox_custom_Unified --state-dir /tmp/mbstate
"""
import argparse
import contextlib
import csv
import errno
import fcntl
import hmac
import mimetypes
import html
import io
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote

HERE = os.path.dirname(os.path.abspath(__file__))          # .../Mothbox/webapp
PARENT = os.path.dirname(HERE)                             # .../Mothbox: net_info, display_render, mothbox_paths ...
sys.path.insert(0, PARENT)
sys.path.insert(0, HERE)
import clock_sync
import light_test
import power as power_mod
import log_browser
import photo_browser
import take_test_photo

try:
    import mothbox_paths
    DEFAULT_DIR = str(mothbox_paths.BOOT_CUSTOM)
    DEFAULT_STATE = str(mothbox_paths.STATE_ROOT)
except Exception:                              # running on a dev machine
    DEFAULT_DIR = os.path.join(PARENT, "..", "mothbox_custom_Unified")
    DEFAULT_STATE = "/tmp/mothbox_state"

PHOTO_ROOTS = ("/home/pi/Desktop/Mothbox/photos", "/home/pi/Desktop/Mothbox/photos_backedup",
               "/home/pi/Desktop/Mothbox/photos_test")       # the Test photo's other types (nights ending in _tests)
PORT_FILE = "/run/mothbox_web_port"           # net_info.web_port() reads it (the e-ink footer)
MAX_BODY = 256 * 1024                          # the real files are ~10-20 KB
PLACEHOLDER = "********"                       # shown instead of a stored secret
SECRET_KEYS = {"wifipass", "wifipassword", "cloud_password", "cloud_api_key", "cloud_api_secret", "web_pin"}

PIN_KEY = "web_pin"
PIN_RE = re.compile(r"^[0-9]{4,8}$")           # a number pad is what a phone offers
PIN_DETAILS = (" web app PIN (4-8 digits) for the settings pages you open from a phone. Blank = no PIN (default). "
               "Change it in the web app. A forgotten PIN: clear this value on the SD card. Stored as plain text")
COOKIE = "mb_session"
SESSION_S = 12 * 3600                          # a signed-in phone stays signed in this long
MAX_FAILS, FAIL_WINDOW_S = 5, 60               # wrong PINs allowed per window, over ALL clients
MAX_FORM = 4096

PAGES = {                                      # URL path -> (file name, content type)
    "/camera_settings_editor.html":  ("camera_settings_editor.html",  "text/html; charset=utf-8"),
    "/mothbox_settings_editor.html": ("mothbox_settings_editor.html", "text/html; charset=utf-8"),
}
STATIC_DIR = os.path.join(HERE, "static")
STATIC = {                                     # URL path -> file in webapp/static/ (no sign-in: icons only)
    "/static/moth.png": "moth.png", "/static/icon-192.png": "icon-192.png", "/static/icon-512.png": "icon-512.png",
    "/apple-touch-icon.png": "apple-touch-icon.png",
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
        if len(r) >= 2 and r[0].strip() in ("bat_shutoffVolts", "bat_restartVolts"):
            import low_battery
            try:
                ok = low_battery.MIN_V <= float(r[1].strip()) <= low_battery.MAX_V
            except ValueError:
                ok = False
            if not ok:
                raise Rejected(f"{r[0].strip()} must be a voltage from {low_battery.MIN_V:g} to "
                               f"{low_battery.MAX_V:g} (got {r[1].strip()!r}).")
        if len(r) >= 2 and r[0].strip().upper() == "WEB_CONFIG":
            import net_info
            v = r[1].strip().upper().replace("-", "_").replace(" ", "_")
            if v and net_info.web_config_value(v) != net_info._WEB_CONFIG_ALIASES.get(v, v):
                raise Rejected(f"WEB_CONFIG must be OFF, DEBUG or DEBUG_HIPOWER (got {r[1].strip()!r}).")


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

        with self._locked():
            target = self.path(name)
            if name == "mothbox_settings.csv":
                unmask_secrets(rows, _stored_secrets(target))
                self._keep_stored_pin(rows, target)
            self._commit(name, rows)

    @contextlib.contextmanager
    def _locked(self):
        """One writer at a time: threads of this server, and any other process using the lock file."""
        with _write_lock:
            os.makedirs(self.state, exist_ok=True)
            with open(os.path.join(self.state, "web_config.lock"), "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                yield

    def _commit(self, name, rows):
        target = self.path(name)
        self._backup(target, name)
        self._atomic_write(target, dump_rows(rows))

    # -- the PIN lives in the settings file, but only the PIN page changes it
    def _stored_rows(self):
        with open(self.path("mothbox_settings.csv"), "rb") as f:
            return parse_rows(decode(f.read()))

    def read_pin(self):
        """The PIN, or '' when there is none. Raises OSError if the file cannot be read
        (the caller then fails closed instead of treating an unreadable file as 'no PIN')."""
        pin = ""
        for r in self._stored_rows()[1:]:
            if len(r) >= 2 and r[0].strip() == PIN_KEY:
                pin = r[1].strip()
        return pin

    def _keep_stored_pin(self, rows, target):
        """A saved settings file never changes the PIN: drop whatever the editor sent for
        web_pin and put the stored row back (in the same place if it was there)."""
        try:
            with open(target, "rb") as f:
                stored = [r for r in parse_rows(decode(f.read()))[1:]
                          if len(r) >= 2 and r[0].strip() == PIN_KEY]
        except OSError:
            stored = []
        keep = stored[-1] if stored else None
        idx = [i for i, r in enumerate(rows) if i and r and r[0].strip() == PIN_KEY]
        at = idx[0] if idx else None
        for i in reversed(idx):
            del rows[i]
        if keep is not None:
            row = list(keep)
            rows.insert(at if at is not None else len(rows), row)

    def read_setting(self, key, default=""):
        """A value from the settings file (last occurrence wins); `default` if absent or unreadable."""
        value = default
        try:
            for r in self._stored_rows()[1:]:
                if len(r) >= 2 and r[0].strip() == key:
                    value = r[1].strip()
        except OSError:
            pass
        return value

    def set_pin(self, new_pin):
        """Write the web_pin row ('' turns the PIN off). Same safe write as any save."""
        with self._locked():
            rows = self._stored_rows()
            hit = [r for r in rows[1:] if len(r) >= 2 and r[0].strip() == PIN_KEY]
            if hit:
                for r in hit:
                    r[1] = new_pin
            else:
                rows.append([PIN_KEY, new_pin, PIN_DETAILS])
            self._commit("mothbox_settings.csv", rows)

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


# ----------------------------------------------------------------------- pages
#
# One look for every page: a coloured bar with the moth and the box's name (tap it for Home),
# a breadcrumb trail, then the page. Each part of the app has its own colour, so a glance
# says where you are. Colours, light and dark, follow the settings editors (*_editor.html).

SECTIONS = {             # section -> (breadcrumb label, link, accent colour)
    "home":     ("Home", "/", "#5b2a86"),
    "settings": ("Settings", None, "#3f7d5c"),
    "status":   ("Status", "/status", "#2b5c8a"),
    "clock":    ("Clock", "/clock", "#1f6f78"),
    "photos":   ("Photos", "/photos", "#8a5a12"),
    "logs":     ("Logs", "/logs", "#4f5b66"),
    "test":     ("Tests", None, "#a5361f"),
    "pin":      ("PIN", "/pin", "#6b4f8a"),
    "power":    ("Restart or shut down", "/power", "#5a5f66"),
}

STYLE = """
 :root{--bg:#f6f5f2;--panel:#fff;--ink:#1d2321;--muted:#64706c;--line:#d9d6cf;--bad:#fdecea;--badink:#b3261e;--good:#e5f2ea;--goodink:#2f6f4f}
 @media (prefers-color-scheme:dark){:root{--bg:#14181a;--panel:#1c2124;--ink:#e7e9e7;--muted:#9aa5a1;--line:#333b3e;--bad:#3a1c19;--badink:#ff9b92;--good:#18301f;--goodink:#7fc79f}}
 *{box-sizing:border-box}[hidden]{display:none!important}
 body{font:16px/1.45 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;margin:0;background:var(--bg);color:var(--ink)}
 header.bar{background:var(--accent);color:#fff;padding:.55rem 1rem;position:sticky;top:0;z-index:5}
 header.bar a{color:#fff;text-decoration:none;display:flex;align-items:center;gap:.55rem;font-size:1.05rem;max-width:34rem;margin:auto}
 header.bar img{width:30px;height:30px;image-rendering:pixelated;background:#fff;border-radius:6px;padding:2px}
 nav.crumbs{max-width:34rem;margin:.7rem auto 0;padding:0 1rem;font-size:.9rem;color:var(--muted)}
 nav.crumbs a{color:var(--accent);text-decoration:none;font-weight:600}nav.crumbs span{margin:0 .35rem}
 main{max-width:34rem;margin:auto;padding:.3rem 1rem 3rem}
 h1{margin:.4rem 0 1rem;font-size:1.45rem}h1.small{font-size:1.1rem;word-break:break-all}
 h2{font-size:.8rem;color:var(--muted);margin:1.5rem 0 .35rem;text-transform:uppercase;letter-spacing:.07em}
 a.card,button.card{display:block;width:100%;padding:.95rem 1rem;margin:.6rem 0;border:0;border-left:6px solid var(--c,var(--accent));
        border-radius:.6rem;background:var(--panel);color:var(--ink);text-decoration:none;box-shadow:0 1px 3px #0003;font:inherit;font-size:1.1rem;text-align:left;cursor:pointer}
 a.card small,button.card small{display:block;color:var(--muted);font-size:.85rem;margin-top:.15rem}
 label{display:block;margin:.9rem 0 .25rem}
 input{width:100%;padding:.8rem;font-size:1.2rem;border:1px solid var(--line);border-radius:.5rem;background:var(--panel);color:var(--ink)}
 button.go{margin-top:1rem;padding:.9rem 1.4rem;font-size:1.1rem;border:0;border-radius:.5rem;background:var(--accent);color:#fff;cursor:pointer}
 .msg{padding:.7rem .8rem;border-radius:.5rem;margin:.8rem 0}.bad{background:var(--bad);color:var(--badink)}.good{background:var(--good);color:var(--goodink)}
 table{width:100%;border-collapse:collapse;background:var(--panel);border-radius:.6rem;box-shadow:0 1px 3px #0003}
 th{text-align:left;font-weight:normal;color:var(--muted);padding:.55rem .8rem;width:40%}td{padding:.55rem .8rem}tr+tr{border-top:1px solid var(--line)}
 .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(7rem,1fr));gap:.5rem}
 a.th{display:block;background:var(--panel);border-radius:.4rem;box-shadow:0 1px 3px #0003;text-decoration:none;color:var(--ink);font-size:.75rem;text-align:center;overflow:hidden}
 a.th img{display:block;width:100%;height:auto;aspect-ratio:4/3;object-fit:cover;background:var(--line)}a.th span{display:block;padding:.25rem}
 pre.log{white-space:pre-wrap;word-break:break-word;font:.72rem/1.35 ui-monospace,monospace;background:var(--panel);padding:.6rem;border-radius:.4rem;box-shadow:0 1px 3px #0003}
 img.big{width:100%;height:auto;border-radius:.4rem;background:var(--line)}
 ol.steps{padding-left:1.4rem}ol.steps li{margin:.5rem 0}
 .lights{display:grid;grid-template-columns:1fr 1fr;gap:.7rem;margin:1rem 0}
 .lights button{width:100%;min-height:6.5rem;border-radius:.8rem;border:3px solid var(--line);background:var(--panel);color:var(--ink);
        font:inherit;font-size:1.15rem;font-weight:600;cursor:pointer;padding:.6rem}
 .lights button small{display:block;font-size:.85rem;font-weight:normal;color:var(--muted);margin-top:.3rem}
 .lights button.on{background:#f2c200;border-color:#b58f00;color:#1d2321}.lights button.on small{color:#4a3d00}
 .lights button.uv.on{background:#7b3fd1;border-color:#4b1f8f;color:#fff}.lights button.uv.on small{color:#e6d9ff}
 .lights form:last-child:nth-child(odd){grid-column:1/-1}
 .hint{color:var(--muted);font-size:.9rem}.net{margin-top:1.6rem}
 main p a,main td a{color:var(--accent);font-weight:600}
 .kinds{display:grid;gap:.5rem;margin:1rem 0}
 .kinds label.kind{display:flex;gap:.7rem;align-items:flex-start;padding:.7rem .8rem;background:var(--panel);border:2px solid var(--line);border-radius:.6rem;cursor:pointer}
 .kinds label.kind:has(input:checked){border-color:var(--accent)}.kinds label.off{opacity:.55;cursor:default}
 .kinds input{margin-top:.25rem;width:auto;transform:scale(1.3)}.kinds small{display:block;color:var(--muted);font-size:.85rem;margin-top:.15rem}
 .speed{display:flex;align-items:center;gap:.8rem;margin:.8rem 0}.speed span{font-size:1.05rem}
 .speed button{padding:.7rem 1.1rem;font:inherit;border-radius:.5rem;border:2px solid var(--line);background:var(--panel);color:var(--ink);cursor:pointer}
 button.toggle{display:block;width:100%;text-align:left;padding:.8rem 1rem;font:inherit;border-radius:.6rem;border:2px solid var(--line);background:var(--panel);color:var(--ink);cursor:pointer}
 button.toggle.on{border-color:var(--accent)}button.toggle small{display:block;color:var(--muted);font-size:.85rem}
"""

_box_name_source = [lambda: ""]          # make_handler() points this at the box's name.txt


def head_links():
    """Icons, so the app can be put on a phone's home screen (the hotspot address never changes)."""
    return ('<link rel="icon" href="/static/moth.png"><link rel="apple-touch-icon" href="/apple-touch-icon.png">'
            '<link rel="manifest" href="/manifest.webmanifest">')


def page(title, body, head="", section="home", crumbs=()):
    """
    A whole page. `section` picks the colour; `crumbs` are the steps after Home, as (label, link)
    pairs -- the last one is where you are (its link may be None).
    """
    try:
        name = _box_name_source[0]() or ""
    except Exception:
        name = ""
    accent = SECTIONS.get(section, SECTIONS["home"])[2]
    trail = ""
    if crumbs:
        parts = ['<a href="/">Home</a>']
        for i, (label, link) in enumerate(crumbs):
            last = i == len(crumbs) - 1
            parts.append(f"<b>{html.escape(label)}</b>" if last or not link else
                         f'<a href="{html.escape(link)}">{html.escape(label)}</a>')
        trail = '<nav class="crumbs">' + "<span>&rsaquo;</span>".join(parts) + "</nav>"
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta name="theme-color" content="{accent}">{head_links()}'
            f'<title>{html.escape(title)}</title>{head}<style>{STYLE}</style></head>'
            f'<body style="--accent:{accent}">'
            f'<header class="bar"><a href="/"><img src="/static/moth.png" alt="">'
            f'<span>Mothbox <b>{html.escape(name)}</b></span></a></header>'
            f'{trail}<main>{body}</main></body></html>').encode("utf-8")


def manifest(name):
    """The web app manifest: the home-screen name and icons."""
    short = f"Mothbox {name}".strip()
    return json.dumps({
        "name": short, "short_name": short[:12], "start_url": "/", "display": "standalone",
        "background_color": "#f6f5f2", "theme_color": SECTIONS["home"][2],
        "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                  {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
    }, indent=1)


def card(href, title, sub, section, method="get"):
    c = SECTIONS[section][2]
    if method == "post":
        return (f'<form method="post" action="{href}"><button class="card" style="--c:{c}">{title}'
                f'<small>{sub}</small></button></form>')
    return f'<a class="card" style="--c:{c}" href="{href}">{title}<small>{sub}</small></a>'


# The box's clock, compared with the phone's in the browser: a banner when they differ by more than 2 minutes.
# It must come AFTER the banner in the page (it looks the banner up), and the banner relies on the
# [hidden]{display:none!important} rule in STYLE: without it, a.card's display:block shows it always.
CLOCK_CHECK_JS = """<script>(function(){var b=document.getElementById("clockwarn");if(!b)return;
var off=(+b.dataset.box)-Date.now()/1000;if(Math.abs(off)>120||b.dataset.lost=="1"){b.hidden=false;}})();</script>"""


def clock_banner(box_s, lost=False):
    """Hidden unless the box's clock is lost, or 2+ minutes off this phone's (checked in the browser)."""
    return (f'<a id="clockwarn" class="card" hidden data-box="{box_s:.0f}" data-lost="{1 if lost else 0}" '
            f'style="--c:#b3261e" href="/clock"><b>The box\'s clock is wrong</b>'
            f'<small>{"It lost power (CLOCK LOST). " if lost else "It is more than 2 minutes off this phone. "}'
            f'Tap to set it from this phone.</small></a>')


def home_page(name="", pin_on=False, box_s=None, clock_lost=False):
    net = ""
    try:
        import net_info
        links = net_info.get_links()
        if links:
            net = "This Mothbox is at: " + ", ".join(
                f"http://{l['ip']}/ ({html.escape(net_info.link_label(l))})" for l in links)
    except Exception:
        pass
    pin_line = ("A PIN is <b>on</b>: phones must sign in." if pin_on else
                "<b>No PIN</b>: anyone on this network can change the settings. Set one here.")
    return page("Mothbox", f"""
<h1>Mothbox {html.escape(name)}</h1>
{clock_banner(time.time() if box_s is None else box_s, clock_lost)}{CLOCK_CHECK_JS}
<h2>Basic Setup</h2>
{card("/mothbox_settings_editor.html", "Mothbox settings", "Time and place, schedule, name, wifi, power, cloud upload", "settings")}
{card("/clock", "Clock", "The box's time next to this phone's; set it from this phone", "clock")}
<h2>Advanced Setup</h2>
{card("/camera_settings_editor.html", "Camera settings", "Focus, exposure, calibration, image format", "settings")}
<h2>Check</h2>
{card("/lights", "Light test", "Each light on and off by itself, or Party Mode (Debug mode)", "test")}
{card("/testphoto", "Take a test photo", "One photo now, or the calibration, a photo without the flash... (Debug mode)", "test")}
{card("/status", "Status", "What the box is doing: mode, schedule, battery, storage, alerts", "status")}
<h2>See Activity</h2>
{card("/photos", "Photos", "Browse the nights, see and download photos", "photos")}
{card("/logs", "Logs", "Read or download the box's log files", "logs")}
<h2>The box</h2>
{card("/power", "Restart or shut down", "Turn the box off safely before unplugging it, or start it again", "power")}
<h2>Access</h2>
{card("/pin", "Web app PIN", pin_line, "pin")}
{card("/logout", "Sign out", "Sign this phone out", "pin", method="post") if pin_on else ""}
<p class="hint net">{net}</p>
<p class="hint">Tip: add this page to your phone's home screen. On the box's own hotspot it is always at the same address.</p>""")


def status_page(st):
    alerts = "".join(f'<p class="msg bad">{html.escape(a)}</p>' for a in st.get("alerts", []))
    sections = "".join(
        f'<h2>{html.escape(sec["title"])}</h2><table>' +
        "".join(f"<tr><th>{html.escape(str(k))}</th><td>{html.escape(str(v))}</td></tr>" for k, v in sec["rows"]) +
        "</table>" for sec in st.get("sections", []))
    when = time.strftime("%H:%M:%S", time.localtime(st.get("updated", time.time())))
    return page("Mothbox status", f"""
<h1>Status</h1>
{alerts}{sections}
<p class="hint">Updated {when}. This page refreshes itself every 30 seconds.
<a href="/status.json">As JSON</a></p>""", head='<meta http-equiv="refresh" content="30">',
                section="status", crumbs=[("Status", None)])


def nights_page(nights):
    if not nights:
        body = '<p class="hint">No photos on the box yet.</p>'
    else:
        c = SECTIONS["photos"][2]
        body = "".join(
            f'<a class="card" style="--c:{c}" href="/photos/{quote(n, safe="")}">{html.escape(n)}'
            f'<small>{n_ph} photo{"" if n_ph == 1 else "s"}</small></a>' for n, n_ph in nights)
    return page("Mothbox photos", f'<h1>Photos</h1>{body}', section="photos", crumbs=[("Photos", None)])


def grid_page(night, items):
    n = quote(night, safe="")
    cells = "".join(
        f'<a class="th" href="/photos/{n}/{quote(p["name"], safe="")}">'
        f'<img loading="lazy" width="200" height="150" alt="" src="/img/thumb/{n}/{quote(p["name"], safe="")}">'
        f'<span>{html.escape(photo_browser.caption(p["name"]))}</span></a>' for p in items)
    count = f'{len(items)} photo{"" if len(items) == 1 else "s"}, newest first'
    return page(f"Photos {night}", f"""
<h1 class="small">{html.escape(night)}</h1><p class="hint">{count}. Tap a photo to see it or download it.</p>
<div class="grid">{cells}</div>""", section="photos", crumbs=[("Photos", "/photos"), (night, None)])


def viewer_page(night, p):
    n, f = quote(night, safe=""), quote(p["name"], safe="")
    return page(p["name"], f"""
<h1 class="small">{html.escape(photo_browser.caption(p["name"]))}</h1>
<a href="/img/full/{n}/{f}"><img class="big" alt="{html.escape(p["name"])}" src="/img/view/{n}/{f}"></a>
{card(f"/img/download/{n}/{f}", "Download full size", f'{html.escape(p["name"])} &middot; {photo_browser.format_size(p["size"])}', "photos").replace('<a ', f'<a download="{html.escape(p["name"])}" ', 1)}
<p class="hint"><a href="/img/full/{n}/{f}">Open the full-size photo in the browser</a> (large: it may take a while on a phone).</p>""",
                section="photos", crumbs=[("Photos", "/photos"), (night, f"/photos/{n}"), (photo_browser.caption(p["name"]), None)])


def _when(epoch):
    return time.strftime("%d %b %H:%M", time.localtime(epoch))


def logs_page(files, now):
    if not files:
        body = '<p class="hint">No log files yet.</p>'
    else:
        body = "".join(card(f'/logs/{quote(f["name"], safe="")}', html.escape(f["name"]),
                            f'{photo_browser.format_size(f["size"])} &middot; last written {_when(f["mtime"])}', "logs")
                       for f in files)
    return page("Mothbox logs", f'<h1>Logs</h1><p class="hint">Most recently written first.</p>{body}',
                section="logs", crumbs=[("Logs", None)])


def testphoto_steps(recalibrates):
    focus = ("The camera starts and <b>re-focuses and re-measures the light</b> first (a calibration is due). "
             "This adds up to a minute or two."
             if recalibrates else
             "The camera starts with its saved focus and exposure (the last calibration is recent, or "
             "auto-calibration is off in the camera settings).")
    steps = (focus,
             "The Mothbeams (UV) and the flash switch on for the photo.",
             "Everything switches off again, and the photo appears here with a link to the full size. "
             "It is saved with the other photos, exactly like a scheduled one.")
    return '<ol class="steps">' + "".join(f"<li>{s}</li>" for s in steps) + "</ol>"


def kind_choices(kinds, selected, disabled):
    """The radio list of test photo types. disabled: {kind: why} for types that can't run now."""
    out = []
    for key, (label, what) in kinds.items():
        why = disabled.get(key)
        checked = " checked" if key == selected and not why else ""
        dis = " disabled" if why else ""
        out.append(f'<label class="kind{" off" if why else ""}"><input type="radio" name="kind" value="{key}" required{checked}{dis}>'
                   f'<span><b>{html.escape(label)}</b><small>{html.escape(why or what)}</small></span></label>')
    return '<div class="kinds">' + "".join(out) + "</div>"


def results_rows(results):
    """What test_camera.py reported, as table rows."""
    rows = []
    cal = results.get("calibration")
    if cal:
        focus = f'{cal.get("focus", "?")} (lens {cal.get("lens", "?")})'
        rows += [["Calibration", "new" + (" (no flash: auto)" if cal.get("kind") == "auto" else "")],
                 ["Focus", focus + ("" if cal.get("af") == "Focused" else f' -- autofocus {cal.get("af", "?").lower()}, kept the old focus')],
                 ["Exposure", f'{cal.get("exposure_us", "?")} µs'], ["Gain", cal.get("gain", "?")]]
    st = results.get("settings")
    if st and not cal:
        rows += [["Focus", f'{st.get("focus", "?")} (lens {st.get("lens", "?")})'], ["Exposure", f'{st.get("exposure_us", "?")} µs'],
                 ["Gain", st.get("gain", "?")], ["Calibration used", st.get("source", "?")]]
    pgs = results.get("pgs")
    if pgs and pgs.get("ok") == "yes":
        rows.append(["Ambient light", f'{pgs.get("ambient", "?")} (the flash alone: {pgs.get("target", "?")}; the box allows '
                     f'{pgs.get("limit", "?")} of it)' + (" -- too bright for a clean pseudo-global photo, taken anyway"
                                                           if pgs.get("too_bright") == "yes" else "")])
        rows.append(["Flash", f'{pgs.get("pulse_us", "?")} µs, gain {pgs.get("gain", "?")}, Mothbeams off {pgs.get("lights_off_s", "?")} s'])
    ph = results.get("photo")
    if ph:
        rows.append(["Photo", f'exposure {ph.get("exposure_us", "?")} µs, gain {ph.get("gain", "?")}, flash {ph.get("flash", "?")}'])
    return rows


def _table(rows):
    return ("<table>" + "".join(f"<tr><th>{html.escape(str(k))}</th><td>{html.escape(str(v))}</td></tr>" for k, v in rows)
            + "</table>") if rows else ""


def testphoto_page(st, found, available, why, recalibrates=True, wait_s=0, kinds=None, disabled=None):
    """
    st: TestPhoto.status(); found: [(night, photo item)] for the files it saved that are in the photo list;
    available/why: Debug mode (and the camera free) at all; disabled: {kind: why} for single types (the default
    while photo_interval runs, the pseudo-global shutter on a DIY). No JavaScript: a running job refreshes the page.
    """
    import take_test_photo
    kinds = kinds or take_test_photo.KINDS
    disabled = disabled or {}
    state = st["state"]
    kind = st.get("kind", "normal")
    label = kinds.get(kind, ("Test photo", ""))[0]
    selected = kind if kind in kinds else "normal"

    def form(button_label):
        if not available:
            return f'<p class="msg bad">{html.escape(why)}</p>'
        return (f'<form method="post" action="/testphoto">{kind_choices(kinds, selected, disabled)}'
                f'<button class="go">{button_label}</button></form>')

    head = f'<meta http-equiv="refresh" content="{min(wait_s + 1, 60)}">' if wait_s and state != "running" else ""
    res = _table(results_rows(st.get("results") or {}))
    if state == "running":
        head = '<meta http-equiv="refresh" content="3">'
        body = (f'<p class="msg good"><b>{html.escape(label)}</b>: working&hellip; {int(st["elapsed"])} s. The lights may be on: '
                f'do not look into the box. This page updates by itself.</p>'
                + (testphoto_steps(recalibrates) if kind == "normal" else ""))
    elif state == "done" and found:
        night, p = found[0]
        n, f = quote(night, safe=""), quote(p["name"], safe="")
        more = "".join(
            f'<a href="/photos/{quote(nt, safe="")}/{quote(q["name"], safe="")}">{html.escape(photo_browser.caption(q["name"]))}</a> '
            for nt, q in found[1:])
        where = ("Saved with the other photos of " + html.escape(night) if kind == "normal" else
                 f"Saved with the test photos ({html.escape(night)}), not with the data")
        body = (f'<p class="msg good"><b>{html.escape(label)}</b></p>'
                f'<a href="/photos/{n}/{f}"><img class="big" alt="test photo" src="/img/view/{n}/{f}"></a>'
                f'<p class="hint">{html.escape(photo_browser.caption(p["name"]))} &middot; {photo_browser.format_size(p["size"])}. '
                f'{where}. <a href="/photos/{n}/{f}">Open it to see or download the full size.</a></p>'
                + (f'<p class="hint">The rest of the HDR set: {more}</p>' if more else "") + res
                + '<p class="hint">The lights are off again.</p><h2>Another</h2>' + form("Take a test photo"))
    elif state == "done" and kind == "calibrate":
        body = (f'<p class="msg good"><b>Calibration done.</b> The next test photos use it; the box\'s own photos keep '
                f'their own calibration (they calibrate by themselves in a session).</p>{res}'
                '<p class="hint">The lights are off again.</p><h2>Another</h2>' + form("Take a test photo"))
    elif state == "done":
        body = ('<p class="msg good">The photo was taken, but it is not in the photo list yet. '
                '<a href="/photos">Look in Photos.</a></p>' + res + form("Take another"))
    elif state == "failed":
        tail = ("<pre class=\"log\">" + html.escape("\n".join(st.get("output") or [])) + "</pre>") if st.get("output") else ""
        body = (f'<p class="msg bad"><b>{html.escape(label)}</b>: {html.escape(st["message"])}</p>{tail}{res}'
                '<p class="hint">The lights have been switched off again. <a href="/logs/TestPhoto_log.txt">The whole log of this test</a></p>'
                + form("Try again"))
    elif available:
        body = ('<p class="msg bad"><b>The lights switch on during the photo.</b> The Mothbeams (UV) are bright '
                'and the flash is brighter: keep your eyes and skin away from the box, and do not look into it.</p>'
                '<p class="hint">The default takes a photo exactly like a scheduled one. What happens then:</p>'
                + testphoto_steps(recalibrates) +
                '<p class="hint">The other types are for testing: they are saved apart from the data (Photos, the nights '
                'ending in <i>_tests</i>) and never change the box\'s own settings or calibration.</p>'
                + form("Take a test photo"))
    else:
        body = f'<p class="msg bad">{html.escape(why)}</p>'
    return page("Test photo", f'<h1>Take a test photo</h1>{body}', head=head,
                section="test", crumbs=[("Test photo", None)])


def lights_page(lights, available, why, seconds_left=None, message="", party=None, flash_left=None):
    """
    The Light test: one big button per light, lit when the light is on (a form POST each, so no JavaScript);
    'All off'; and Party Mode with its speed and 'run until stopped'.
    party: dict(running, speed, forever, left) from LightTest.
    """
    import light_test
    party = party or {}
    if not available:
        body = f'<p class="msg bad">{html.escape(why)}</p>'
    else:
        buttons = "".join(
            f'<form method="post" action="/lights/{quote(key, safe="")}">'
            f'<button class="{"" if key == "FLASH" else "uv "}{"on" if on else ""}">{html.escape(label)}'
            f'<small>{"ON &middot; tap to switch off" if on else "off &middot; tap to switch on"}</small></button></form>'
            for key, label, on in lights)
        timer = (f'<p class="hint">Everything switches off by itself {seconds_left} s after the last press.</p>'
                 if seconds_left is not None else
                 '<p class="hint">The lights switch off by themselves 2 minutes after the last press.</p>')
        if flash_left is not None:
            timer += (f'<p class="hint">The flash switches off by itself in {flash_left} s: its LEDs overheat if it '
                      f'stays on.</p>')
        msg = f'<p class="msg good">{html.escape(message)}</p>' if message else ""
        speed = light_test.speed_label(party.get("speed", 1))
        if party.get("running"):
            state = (f'<p class="msg good"><b>Party Mode running</b> at {speed} &mdash; '
                     + ("it runs until you stop it." if party.get("forever") or party.get("left") is None
                        else f'it stops by itself in {party["left"]} s.') + "</p>")
            start_stop = '<form method="post" action="/lights/party/stop"><button class="go">Stop Party Mode</button></form>'
        else:
            state = ""
            start_stop = '<form method="post" action="/lights/party/start"><button class="go">Start Party Mode</button></form>'
        forever = party.get("forever")
        party_html = (
            '<h2>Party Mode</h2>'
            '<p class="hint">The same light show the box runs in Party mode: the flash, the Mothbeams, everything, over and over. It also '
            'stress-tests the lights and the power supply. ' +
            (f'Runs {light_test.PARTY_RUN_S} s unless "Run until stopped" is on.' if not forever else "") + '</p>'
            + state + start_stop +
            '<div class="speed">'
            '<form method="post" action="/lights/party/slower"><button>Slower</button></form>'
            f'<span>Speed <b>{speed}</b></span>'
            '<form method="post" action="/lights/party/faster"><button>Faster</button></form></div>'
            f'<form method="post" action="/lights/party/{"forever-off" if forever else "forever-on"}">'
            f'<button class="toggle{" on" if forever else ""}">Run until stopped: <b>{"ON" if forever else "off"}</b>'
            f'<small>{"tap to stop by itself again" if forever else "tap to keep it going until you stop it"}</small></button></form>')
        body = (msg + '<p class="msg bad"><b>Do not look into the lights.</b> The Mothbeams (UV) are bright and the flash '
                'is brighter: keep your eyes and skin away from them.</p>'
                f'<div class="lights">{buttons}</div>'
                '<form method="post" action="/lights/off"><button class="go">All off</button></form>' + timer + party_html)
    busy = seconds_left is not None or party.get("running") or flash_left is not None
    head = f'<meta http-equiv="refresh" content="{5 if party.get("running") else 15}">' if busy else ""
    return page("Light test", f'<h1>Light test</h1>{body}', head=head, section="test", crumbs=[("Light test", None)])


def power_page(message="", bad=False):
    msg = f'<p class="msg {"bad" if bad else "good"}">{html.escape(message)}</p>' if message else ""
    return page("Restart or shut down", f"""
<h1>Restart or shut down</h1>{msg}
{card("/power/restart", "Restart", "Starts the box again, the way it starts after switching it on: it reads the switches and the settings again. Back in about a minute.", "power")}
{card("/power/shutdown", "Shut down", "Turns the box off safely. Do this before unplugging it: pulling the power while it writes can ruin the SD card.", "power")}""",
                section="power", crumbs=[("Restart or shut down", None)])


def power_confirm_page(plan, message=""):
    """Are you sure? plan: Power.plan(action)."""
    action = plan["action"]
    what = "Restart" if action == "restart" else "Shut down"
    if not plan["ok"]:
        body = f'<p class="msg bad">{html.escape(plan["why"])}</p>'
    else:
        if action == "restart":
            lead = ("The box restarts: the web app stops for about a minute, and this page reloads by itself. Everything "
                    "starts as after switching it on (the mode switches are read again).")
        elif plan.get("eeprom"):
            lead = ("A bootloader update is waiting, so the box will <b>restart</b> instead, to finish it. Shut it down "
                    "again once it is back.")
        else:
            import display_render
            when = display_render.format_when(plan["wake"]) if plan.get("wake") else None
            lead = ("The lights go off, the screen says <b>SHUT DOWN</b>, and then it is safe to unplug. " +
                    (f"It wakes up by itself at <b>{html.escape(when)}</b> (its clock chip's alarm), "
                     f"or when its power is switched off and on." if when else
                     "No wake-up is set, so it stays off until its power is switched off and on again."))
        msg = f'<p class="msg bad">{html.escape(message)}</p>' if message else ""
        body = (f'{msg}<p>{lead}</p><form method="post" action="/power/{action}">'
                f'<button class="go">Yes, {what.lower()} now</button></form><p><a href="/power">Cancel</a></p>')
    return page(what, f"<h1>{what}</h1>{body}", section="power", crumbs=[("Restart or shut down", "/power"), (what, None)])


def power_done_page(action, message):
    if action == "restart" or message.startswith("A bootloader update"):
        head = '<meta http-equiv="refresh" content="90;url=/">'
        body = (f'<p class="msg good">{html.escape(message)}</p><p>The box is restarting. This page tries the home page '
                f'again in 90 seconds; if your phone left the box\'s wifi meanwhile, join it again.</p>')
    else:
        head = ""
        body = (f'<p class="msg good">{html.escape(message)}</p><p>In a few seconds the lights go off and the screen '
                f'says <b>SHUT DOWN</b>. Then it is safe to unplug the box.</p>')
    return page("Restart or shut down", f"<h1>{'Restarting' if 'restart' in action else 'Shutting down'}</h1>{body}", head=head,
                section="power", crumbs=[("Restart or shut down", None)])


def clock_page(box_s, box_zone, lost, ntp, mode, message="", bad=False, zone_note=""):
    """
    The box's clock next to this phone's, live (a few lines of JavaScript), and the button that sets the box
    from the phone. The phone's time is put into the form when the button is pressed, so it is the exact time.
    """
    when = time.strftime("%a %d %b %Y, %H:%M:%S", time.localtime(box_s))
    msg = f'<p class="msg {"bad" if bad else "good"}">{html.escape(message)}</p>' if message else ""
    note = f'<p class="msg bad">{html.escape(zone_note)}</p>' if zone_note else ""
    lost_line = ('<p class="msg bad"><b>CLOCK LOST:</b> the clock chip lost power (a dead or missing coin cell), so the '
                 'box\'s time is wrong and so is its schedule. Set it from this phone.</p>' if lost else "")
    ntp_line = ('<p class="hint">This box also has network time (the internet), which keeps it exact and will '
                'correct anything set here.</p>' if ntp else "")
    restart = ("" if str(mode).upper() == "DEBUG" else
               '<p class="hint">A session may already have worked out its times with the old clock: restart the box '
               'after setting it.</p>')
    return page("Mothbox clock", f"""
<h1>Clock</h1>{msg}{note}{lost_line}
<table>
<tr><th>The box</th><td id="boxt" data-box="{box_s:.3f}">{html.escape(when)} <small>({html.escape(box_zone)})</small></td></tr>
<tr><th>This phone</th><td id="phonet">(needs JavaScript)</td></tr>
<tr><th>Difference</th><td id="diff">?</td></tr>
</table>
<form method="post" action="/clock" id="setform">
 <input type="hidden" name="ms" id="ms"><input type="hidden" name="off" id="off"><input type="hidden" name="tz" id="tz">
 <button class="go">Set the box's clock to this phone's time</button>
</form>
<p class="hint">Only press this if this phone's clock is right (phones set themselves from the mobile network).</p>
{ntp_line}{restart}
<script>(function(){{
 var loaded=Date.now(), box=+document.getElementById("boxt").dataset.box*1000;
 function fmt(d){{var a=Math.round(Math.abs(d)/1000);if(a<=2)return "the same (within 2 s)";
  var h=Math.floor(a/3600),m=Math.floor(a%3600/60),s=a%60;
  return (h?h+" h "+m+" min":m?m+" min "+s+" s":s+" s")+(d<0?" behind":" ahead of")+" this phone";}}
 function tick(){{var now=Date.now(),b=box+(now-loaded);
  document.getElementById("phonet").textContent=new Date(now).toLocaleString();
  document.getElementById("diff").textContent="The box is "+fmt(b-now);}}
 tick();setInterval(tick,1000);
 document.getElementById("setform").addEventListener("submit",function(){{
  document.getElementById("ms").value=Date.now();
  document.getElementById("off").value=-new Date().getTimezoneOffset();
  try{{document.getElementById("tz").value=Intl.DateTimeFormat().resolvedOptions().timeZone||"";}}catch(e){{}}}});
}})();</script>""", section="clock", crumbs=[("Clock", None)])


def log_page(item, t, more_kb):
    n = quote(item["name"], safe="")
    if t["cut"]:
        note = (f'Showing the last {photo_browser.format_size(t["shown"])} of {photo_browser.format_size(t["total"])}. ')
        if more_kb:
            note += f'<a href="/logs/{n}?kb={more_kb}">Show earlier lines</a> or '
        note += "download the whole file."
    else:
        note = f'The whole file ({photo_browser.format_size(t["total"])}).'
    text = html.escape(t["text"]) if t["text"] else "(empty)"
    return page(item["name"], f"""
<h1 class="small">{html.escape(item["name"])}</h1>
<p class="hint">{note} Newest lines are at the bottom.</p>
{card(f"/logs/{n}/download", "Download", "The whole file", "logs").replace('<a ', f'<a download="{html.escape(item["name"])}" ', 1)}
<pre class="log">{text}</pre>
<p id="end"><a href="/logs/{n}">Refresh</a> &middot; <a href="/logs">All logs</a></p>
<script>if(!location.hash)document.getElementById("end").scrollIntoView();</script>""",
                section="logs", crumbs=[("Logs", "/logs"), (item["name"], None)])


def login_page(next_path="/", message="", bad=True):
    msg = f'<p class="msg {"bad" if bad else "good"}">{html.escape(message)}</p>' if message else ""
    return page("Mothbox sign in", f"""
<h1>Sign in</h1>{msg}
<form method="post" action="/login">
 <input type="hidden" name="next" value="{html.escape(next_path)}">
 <label for="pin">PIN</label>
 <input id="pin" name="pin" type="password" inputmode="numeric" autocomplete="off" autofocus>
 <button class="go">Sign in</button>
</form>
<p class="hint">Forgot it? Put the SD card in a computer and clear <b>web_pin</b> in mothbox_settings.csv.</p>""", section="pin")


def pin_page(pin_on, message="", bad=True):
    msg = f'<p class="msg {"bad" if bad else "good"}">{html.escape(message)}</p>' if message else ""
    cur = ('<label for="cur">Current PIN</label><input id="cur" name="current" type="password" '
           'inputmode="numeric" autocomplete="off">' if pin_on else "")
    lead = ("A PIN is set. Change it here, or leave the new PIN blank to turn the PIN off." if pin_on else
            "No PIN is set: anyone who can reach this box's wifi can change its settings. "
            "Set a PIN of 4 to 8 digits to protect it.")
    return page("Mothbox PIN", f"""
<h1>Web app PIN</h1>{msg}
<p>{lead}</p>
<form method="post" action="/pin">
 {cur}
 <label for="new">New PIN (4-8 digits{", blank = no PIN" if pin_on else ""})</label>
 <input id="new" name="new" type="password" inputmode="numeric" autocomplete="off">
 <label for="again">New PIN again</label>
 <input id="again" name="again" type="password" inputmode="numeric" autocomplete="off">
 <button class="go">Save PIN</button>
</form>""", section="pin", crumbs=[("PIN", None)])


# ------------------------------------------------------------------- sign-in

class Auth:
    """Optional PIN, sessions held in memory (a restart signs everyone out), global brute-force limit."""

    def __init__(self, store, clock=time.monotonic):
        self.store, self.clock = store, clock
        self.sessions = {}                     # token -> expiry
        self.fails = []                        # times of recent wrong PINs
        self.lock = threading.Lock()

    def pin(self):
        return self.store.read_pin()

    def authed(self, cookie_header):
        if not self.pin():
            return True
        try:
            token = cookies.SimpleCookie(cookie_header or "")[COOKIE].value
        except (KeyError, cookies.CookieError):
            return False
        with self.lock:
            exp = self.sessions.get(token)
            return bool(exp and exp > self.clock())

    def check_pin(self, candidate):
        """-> 'ok' | 'wrong' | 'locked'. Wrong tries count against everyone, so guessing
        from many phones does not help."""
        now = self.clock()
        with self.lock:
            self.fails = [t for t in self.fails if now - t < FAIL_WINDOW_S]
            if len(self.fails) >= MAX_FAILS:
                return "locked"
            good = hmac.compare_digest(candidate.encode("utf-8"), self.pin().encode("utf-8"))
            if not good:
                self.fails.append(now)
            return "ok" if good else "wrong"

    def new_session(self):
        token = secrets.token_urlsafe(24)
        with self.lock:
            now = self.clock()
            self.sessions = {t: e for t, e in self.sessions.items() if e > now}
            self.sessions[token] = now + SESSION_S
        return token

    def end_sessions(self, token=None):
        with self.lock:
            if token:
                self.sessions.pop(token, None)
            else:
                self.sessions.clear()

    def token_from(self, cookie_header):
        try:
            return cookies.SimpleCookie(cookie_header or "")[COOKIE].value
        except (KeyError, cookies.CookieError):
            return None


def session_cookie(token):
    if token is None:
        return f"{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
    return f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_S}"


def safe_next(path):
    """Only ever send people back to one of our own pages."""
    if path in PAGES or path in ("/", "/pin", "/status", "/testphoto", "/lights", "/clock", "/power",
                                 "/power/restart", "/power/shutdown"):
        return path
    return path if path.startswith(("/photos", "/logs")) and "//" not in path and "\\" not in path and ".." not in path else "/"


# --------------------------------------------------------------------- server

def copy_exactly(src, dst, n, chunk=64 * 1024):
    """
    Copy exactly n bytes (the Content-Length already sent), never more: a log is often still being
    written while it downloads, and bytes past the announced length would corrupt the response.
    Returns how many were copied (fewer only if the file shrank meanwhile).
    """
    done = 0
    while done < n:
        b = src.read(min(chunk, n - done))
        if not b:
            break
        dst.write(b)
        done += len(b)
    return done


def browser_of(user_agent):
    """'Firefox/133.0', 'Chrome/120', 'Android-captive-portal-check'... from a User-Agent, for the log."""
    ua = user_agent or ""
    for token in ("Firefox", "SamsungBrowser", "EdgA", "OPR", "Chrome", "CaptiveNetworkSupport", "Safari", "Dalvik", "curl"):
        m = re.search(re.escape(token) + r"[/ ]?([0-9]+)?", ua)
        if m:
            return token + (("/" + m.group(1)) if m.group(1) else "")
    return (ua[:25] or "no-UA").replace(" ", "_")


def make_handler(store, auth, photos=None, logs=None, testphoto=None, lighttest=None, set_clock=None, power=None):
    logs = logs or log_browser.Logs(log_browser.LOG_DIR)
    testphoto = testphoto or take_test_photo.TestPhoto(camera_csv=store.path("camera_settings.csv"))
    photos = photos or photo_browser.Photos(PHOTO_ROOTS, os.path.join(store.state, "thumbs"))
    # The light test waits while any photo is being taken (the web app's test photo, or TakePhoto by hand).
    lighttest = lighttest or light_test.LightTest(
        busy=lambda: testphoto.status()["state"] == "running" or take_test_photo._default_running())
    _box_name_source[0] = lambda: _box_name(store)
    set_clock = set_clock or clock_sync.set_clock

    def _power_busy():
        if testphoto.status()["state"] == "running":
            return "A test photo is being taken: wait for it to finish, then try again."
        if take_test_photo._default_running():
            return "A photo is being taken right now: wait a minute, then try again."
        return ""
    power = power or power_mod.Power(busy=_power_busy, before=lighttest.all_off)
    class Handler(BaseHTTPRequestHandler):
        server_version = "Mothbox"

        timeout = 30        # an idle or half-open connection (browsers open spare ones) is dropped, not kept for ever

        def log_message(self, fmt, *args):
            # Timestamp, client, which browser and which address it asked for: enough to tell a
            # Firefox attempt from a Chrome one when a phone cannot load the page.
            print(f"[web_config] {time.strftime('%H:%M:%S')} {self.address_string()} "
                  f"{browser_of(self.headers.get('User-Agent'))} host={self.headers.get('Host', '-')} {fmt % args}", flush=True)

        def setup(self):
            super().setup()
            # A connection that arrives but never sends a request would otherwise leave no trace at all.
            print(f"[web_config] {time.strftime('%H:%M:%S')} {self.client_address[0]} connected", flush=True)

        def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", headers=()):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")     # an editor must never see a stale CSV
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _html(self, code, body, headers=()):
            self._send(code, body, "text/html; charset=utf-8", headers)

        def _send_file(self, path, ctype, cache=False, download=None):
            """A big file (a full-size photo) in chunks, never read into memory whole."""
            try:
                f = open(path, "rb")
            except OSError:
                return self._send(404, "File missing on the box")
            with f:
                size = os.fstat(f.fileno()).st_size
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "private, max-age=86400" if cache else "no-store")
                if download:
                    self.send_header("Content-Disposition", 'attachment; filename="%s"' % download.replace('"', ""))
                self.end_headers()
                if copy_exactly(f, self.wfile, size) < size:
                    self.close_connection = True      # it shrank (a log trimmed mid-download): end it, don't hang

        def _photo_route(self, path):
            """/photos, /photos/<night>, /photos/<night>/<photo>, /img/<kind>/<night>/<photo>. True if handled."""
            parts = path.strip("/").split("/")
            if parts[0] == "photos" and len(parts) == 1:
                self._html(200, nights_page(photos.nights()))
            elif parts[0] == "photos" and len(parts) == 2:
                items = photos.photos(parts[1])
                self._html(200, grid_page(parts[1], items)) if items is not None else self._send(404, "No such night")
            elif parts[0] == "photos" and len(parts) == 3:
                p = photos.find(parts[1], parts[2])
                self._html(200, viewer_page(parts[1], p)) if p else self._send(404, "No such photo")
            elif parts[0] == "img" and len(parts) == 4:
                kind, p = parts[1], photos.find(parts[2], parts[3])
                if not p:
                    return self._send(404, "No such photo")
                if kind in photo_browser.SIZES:
                    img = photos.image(p, kind)
                    return self._send_file(img, "image/jpeg", cache=True) if img else self._send(404, "No preview for this photo")
                if kind in ("full", "download"):
                    ctype = mimetypes.guess_type(p["name"])[0] or "application/octet-stream"
                    return self._send_file(p["path"], ctype, download=p["name"] if kind == "download" else None)
                self._send(404, "Not found")
            else:
                return False
            return True

        def _log_route(self, path, query):
            """/logs, /logs/<file> (?kb=N), /logs/<file>/download. False if the path is not one of those."""
            parts = path.strip("/").split("/")
            if parts[0] != "logs" or len(parts) > 3:
                return False
            if len(parts) == 1:
                return self._html(200, logs_page(logs.files(), time.time()))
            item = logs.find(parts[1])
            if not item:
                return self._send(404, "No such log")
            if len(parts) == 3:
                if parts[2] != "download":
                    return False
                return self._send_file(item["path"], "text/plain; charset=utf-8", download=item["name"])
            try:
                kb = int((parse_qs(query).get("kb") or [log_browser.DEFAULT_KB])[0])
            except ValueError:
                kb = log_browser.DEFAULT_KB
            t = logs.tail(item, kb)
            self._html(200, log_page(item, t, logs.more_kb(t["kb"])))

        def _redirect(self, where, headers=()):
            self._send(303, b"", headers=(("Location", where), *headers))

        def _authed(self):
            return auth.authed(self.headers.get("Cookie"))

        def _form(self):
            length = self.headers.get("Content-Length", "")
            if not length.isdigit() or int(length) > MAX_FORM:
                return None
            raw = self.rfile.read(int(length)).decode("utf-8", "replace")
            return {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}

        # ---- GET pages (signed in already): URL path -> handler(self, pin_on)
        def _home(self, pin_on):
            self._html(200, home_page(_box_name(store), pin_on, time.time(), _clock_lost(store)))

        def _clock(self, pin_on, message="", bad=False, zone_note=""):
            import box_info
            zone = box_info.read_control(store.state, "timezone.txt", "timezone", "") or time.strftime("%Z")
            mode = box_info.read_control(store.state, "mode.txt", "mode", "")
            self._html(200, clock_page(time.time(), zone, _clock_lost(store), clock_sync.clock_battery.ntp_synced(),
                                       mode, message, bad, zone_note))

        def _pin(self, pin_on):
            self._html(200, pin_page(pin_on))

        def _status(self, pin_on):
            self._html(200, status_page(self._gather()))

        def _testphoto(self, pin_on):
            st = testphoto.status()
            found = []
            for p in st.get("paths", []) if st["state"] == "done" else []:
                night = os.path.basename(os.path.dirname(p))
                item = photos.find(night, os.path.basename(p))
                if item:
                    found.append((night, item))
            available, why = testphoto.availability("flash")          # Debug mode at all (no photo_interval)
            if available and lighttest.party_running():
                available, why = False, "The light test's Party Mode is running: stop it on the Light test page first."
            disabled = {}
            wait = testphoto.wait_s() if available else 0
            if wait:
                # Only the default (TakePhoto) keeps to photo_interval; the page reloads when it can run again.
                disabled["normal"] = f"Possible again in {wait} s: the box takes at most one photo every photo_interval minutes."
            if not testphoto.pgs_possible():
                disabled["pgs"] = "Mothbox Pro only: a DIY's flash is a relay, too slow for a pseudo-global flash."
            self._html(200, testphoto_page(st, found, available, why, testphoto.will_recalibrate(), wait,
                                           disabled=disabled))

        def _lights(self, pin_on):
            available, why = lighttest.availability()
            lights = lighttest.lights() if available else []
            party = dict(running=lighttest.party_running(), speed=lighttest.speed, forever=lighttest.forever,
                         left=lighttest.party_seconds_left())
            self._html(200, lights_page(lights, available, why, lighttest.seconds_left(), party=party,
                                        flash_left=lighttest.flash_seconds_left()))

        def _power(self, pin_on):
            self._html(200, power_page())

        def _power_route(self, path):
            """GET /power/restart or /power/shutdown: are you sure?"""
            action = path[len("/power/"):]
            if action not in power_mod.ACTIONS:
                return self._send(404, "Not found")
            self._html(200, power_confirm_page(power.plan(action)))

        def _status_json(self, pin_on):
            self._send(200, json.dumps(self._gather(), indent=1), "application/json; charset=utf-8")

        def _gather(self):
            import box_status
            return box_status.gather(store.state, store.path("mothbox_settings.csv"))

        # ---- GET
        def do_GET(self):
            path = unquote(self.path.split("?", 1)[0])
            query = self.path.split("?", 1)[1] if "?" in self.path else ""
            try:
                pin_on = bool(auth.pin())
            except OSError as e:
                return self._send(500, f"Cannot read the settings file: {e}")
            if path in STATIC:                       # icons: no sign-in, may be cached
                return self._send_file(os.path.join(STATIC_DIR, STATIC[path]), "image/png", cache=True)
            if path == "/manifest.webmanifest":
                return self._send(200, manifest(_box_name(store)), "application/manifest+json")
            try:
                if path == "/login":
                    if not pin_on or self._authed():
                        return self._redirect("/")
                    nxt = safe_next(unquote((parse_qs(query).get("next") or ["/"])[0]))
                    return self._html(200, login_page(nxt))
                if not self._authed():
                    if path in PAGES or path in ROUTES and path != "/status.json" or path.startswith(("/photos", "/logs", "/power")):
                        return self._redirect("/login?next=" + quote(path if path != "/index.html" else "/"))
                    return self._send(401, "PIN required. Open the Mothbox home page and sign in.")
                route = ROUTES.get(path)
                if route:
                    route(self, pin_on)
                elif (path.startswith("/photos") or path.startswith("/img/")) and self._photo_route(path) is not False:
                    pass
                elif path.startswith("/logs") and self._log_route(path, query) is not False:
                    pass
                elif path.startswith("/power/"):
                    self._power_route(path)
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

        # ---- POST: sign in / out, change PIN
        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path.startswith("/lights/"):               # a light button: no form fields, same sign-in as the rest
                try:
                    if not self._authed():
                        return self._send(401, "PIN required. Open the Mothbox home page and sign in.")
                except OSError as e:
                    return self._send(500, f"Cannot read the settings file: {e}")
                key = unquote(path[len("/lights/"):])
                party = {"party/start": lighttest.party_start, "party/stop": lighttest.party_stop,
                         "party/faster": lambda: lighttest.party_speed(+1), "party/slower": lambda: lighttest.party_speed(-1),
                         "party/forever-on": lambda: lighttest.party_forever(True),
                         "party/forever-off": lambda: lighttest.party_forever(False)}
                try:
                    if key == "off":
                        ok, msg = lighttest.all_off()
                    elif key in party:
                        ok, msg = party[key]()
                    else:
                        ok, msg = lighttest.toggle(key)
                except Exception as e:
                    ok, msg = False, f"could not switch the light: {e}"
                print(f"[web_config] light test: {msg}", flush=True)
                return self._redirect("/lights")
            if path.startswith("/power/"):                # Restart / Shut down, after the confirm page
                try:
                    if not self._authed():
                        return self._send(401, "PIN required. Open the Mothbox home page and sign in.")
                except OSError as e:
                    return self._send(500, f"Cannot read the settings file: {e}")
                action = path[len("/power/"):]
                if action not in power_mod.ACTIONS:
                    return self._send(404, "Not found")
                ok, msg = power.start(action)
                print(f"[web_config] power: {action}: {msg}", flush=True)
                if not ok:
                    return self._html(409, power_confirm_page(power.plan(action), msg))
                return self._html(200, power_done_page(action, msg))
            if path not in ("/login", "/logout", "/pin", "/testphoto", "/clock"):
                return self._send(404, "Not found")
            if path == "/testphoto":                      # the button: which type, same sign-in as everything else
                try:
                    if not self._authed():
                        return self._send(401, "PIN required. Open the Mothbox home page and sign in.")
                except OSError as e:
                    return self._send(500, f"Cannot read the settings file: {e}")
                form = self._form() or {}
                if lighttest.party_running():
                    ok, msg = False, "Party Mode is running"
                else:
                    ok, msg = testphoto.start(form.get("kind", "normal"))
                print(f"[web_config] test photo: {msg}", flush=True)
                return self._redirect("/testphoto")
            form = self._form()
            if form is None:
                return self._send(400, "Bad form")
            try:
                if path == "/login":
                    return self._post_login(form)
                if path == "/clock":
                    if not self._authed():
                        return self._send(401, "PIN required. Open the Mothbox home page and sign in.")
                    ok, msg = set_clock(form.get("ms"), state_dir=store.state)
                    note = clock_sync.zone_warning(form.get("off"), form.get("tz", "")) if ok else ""
                    return self._clock(bool(auth.pin()), msg, not ok, note)
                if path == "/logout":
                    auth.end_sessions(auth.token_from(self.headers.get("Cookie")))
                    return self._redirect("/login" if auth.pin() else "/", (("Set-Cookie", session_cookie(None)),))
                return self._post_pin(form)
            except OSError as e:
                self._send(500, f"Cannot read or save the settings file: {e}")
            except Exception as e:
                self._send(500, f"Server error: {e}")

        def _post_login(self, form):
            if not auth.pin():
                return self._redirect("/")
            nxt = safe_next(form.get("next", "/"))
            result = auth.check_pin(form.get("pin", ""))
            if result == "locked":
                return self._html(429, login_page(nxt, "Too many wrong tries. Wait a minute and try again."))
            if result == "wrong":
                return self._html(401, login_page(nxt, "Wrong PIN."))
            self._redirect(nxt, (("Set-Cookie", session_cookie(auth.new_session())),))

        def _post_pin(self, form):
            pin_on = bool(auth.pin())
            if pin_on and not self._authed():
                return self._redirect("/login?next=/pin")
            if pin_on:                                    # the current PIN is asked again, and counts toward the limit
                result = auth.check_pin(form.get("current", ""))
                if result == "locked":
                    return self._html(429, pin_page(pin_on, "Too many wrong tries. Wait a minute and try again."))
                if result == "wrong":
                    return self._html(400, pin_page(pin_on, "The current PIN is wrong."))
            new, again = form.get("new", "").strip(), form.get("again", "").strip()
            if new != again:
                return self._html(400, pin_page(pin_on, "The two new PINs are not the same."))
            if new and not PIN_RE.match(new):
                return self._html(400, pin_page(pin_on, "A PIN is 4 to 8 digits, numbers only."))
            if not new and not pin_on:
                return self._html(400, pin_page(pin_on, "Type a new PIN, twice."))
            store.set_pin(new)
            auth.end_sessions()                           # everyone else must sign in again with the new PIN
            if new:
                print("[web_config] PIN changed", flush=True)
                return self._html(200, pin_page(True, "PIN saved. Other phones must sign in again.", bad=False),
                                  (("Set-Cookie", session_cookie(auth.new_session())),))
            print("[web_config] PIN turned off", flush=True)
            self._html(200, pin_page(False, "PIN turned off.", bad=False), (("Set-Cookie", session_cookie(None)),))

        # ---- PUT: save a settings file
        def do_PUT(self):
            path = unquote(self.path.split("?", 1)[0])
            if path not in CSVS:
                return self._send(404, "Not found")
            try:
                if not self._authed():
                    return self._send(401, "PIN required. Open the Mothbox home page and sign in.")
            except OSError as e:
                return self._send(500, f"Cannot read the settings file: {e}")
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

    ROUTES = {"/": Handler._home, "/index.html": Handler._home, "/pin": Handler._pin,
              "/status": Handler._status, "/status.json": Handler._status_json, "/testphoto": Handler._testphoto,
              "/lights": Handler._lights, "/clock": Handler._clock, "/power": Handler._power}
    return Handler


def _clock_lost(store):
    try:
        return clock_sync.clock_battery.was_clock_lost(store.state)
    except Exception:
        return False


def _box_name(store):
    """The name the box is actually using, as the e-ink display shows it (best effort).

    The Scheduler writes it to name.txt: the generated name, or the manual one. The `name` row of
    mothbox_settings.csv is only the request ('customName' means 'make one up'), so it is no use here."""
    try:
        import box_status
        return box_status.read_control(store.state, "name.txt", "name", "")
    except Exception:
        return ""


def make_server(store, port, host="0.0.0.0", auth=None, photos=None, logs=None, testphoto=None, lighttest=None,
                set_clock=None, power=None):
    return ThreadingHTTPServer((host, port), make_handler(store, auth or Auth(store), photos, logs, testphoto, lighttest,
                                                          set_clock, power))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--port", type=int, default=0, help="default: 80 (8080 when not run as root)")
    ap.add_argument("--dir", default=DEFAULT_DIR, help="folder holding the CSVs and editors")
    ap.add_argument("--state-dir", default=DEFAULT_STATE, help="folder for the lock and backups (ext4)")
    args = ap.parse_args()

    # Started from cron (via Scheduler.py), whose PATH is only /usr/bin:/bin. Tools in sbin (hwclock) must be found.
    os.environ["PATH"] = os.pathsep.join(p for p in (os.environ.get("PATH", ""), "/usr/sbin", "/sbin") if p)
    store = Store(args.dir, args.state_dir)
    server = None
    port = args.port or 80
    try:
        server = make_server(store, port)
    except PermissionError:
        # Not root (run by hand on a dev machine): ports below 1024 are not allowed.
        if args.port:
            print(f"[web_config] not allowed to listen on port {port}", flush=True)
            sys.exit(1)
        port = 8080
        try:
            server = make_server(store, port)
        except OSError as e:
            print(f"[web_config] cannot listen on port {port}: {e}", flush=True)
            sys.exit(1)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            # Already running (Scheduler.py was run again by hand). That copy owns the port
            # file the display reads, so leave everything as it is.
            print(f"[web_config] port {port} is already in use -- the web app is probably already running", flush=True)
            sys.exit(0)
        print(f"[web_config] cannot listen on port {port}: {e}", flush=True)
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
