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

PHOTO_ROOTS = ("/home/pi/Desktop/Mothbox/photos", "/home/pi/Desktop/Mothbox/photos_backedup")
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

# CAPTIVE PORTAL. A phone joining wifi asks a well-known web address "is there internet?".
# The hotspot has none, so Android marks it "no internet" and may flip Chrome to mobile data
# mid-page (ERR_NETWORK_CHANGED). Hotspot DNS points every name at this box (see
# webapp/setup_hotspot.sh), so those questions arrive here. The web_portal setting picks the answer:
#   redirect (default)  "sign in to network": the phone offers to open this app, and afterwards uses the network
#   internet            "yes, internet": plain success replies, so the phone just stays on the network
#   off                 no special handling
PORTAL_KEY, PORTAL_MODES, PORTAL_DEFAULT = "web_portal", ("redirect", "internet", "off"), "redirect"
PROBES = {                                     # path -> (status, content type, body) when answering "internet"
    "/generate_204": (204, "text/plain", ""),                                   # Android, Chrome
    "/gen_204": (204, "text/plain", ""),
    "/hotspot-detect.html": (200, "text/html", "<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>"),
    "/library/test/success.html": (200, "text/html", "<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>"),  # Apple
    "/connecttest.txt": (200, "text/plain", "Microsoft Connect Test"),          # Windows
    "/ncsi.txt": (200, "text/plain", "Microsoft NCSI"),
    "/success.txt": (200, "text/plain", "success\n"),                           # Firefox
}
IPV4 = re.compile(r"^[0-9]{1,3}(\.[0-9]{1,3}){3}$")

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

    def portal_mode(self):
        mode = self.read_setting(PORTAL_KEY, PORTAL_DEFAULT).lower()
        return mode if mode in PORTAL_MODES else PORTAL_DEFAULT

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

STYLE = """
 body{font-family:system-ui,sans-serif;margin:0;padding:1.2rem;background:#f4f1ea;color:#222;max-width:34rem;margin:auto}
 h1{margin:.2rem 0 1rem}
 a.card,button.card{display:block;width:100%;box-sizing:border-box;padding:1.1rem;margin:.8rem 0;border:0;border-radius:.7rem;
        background:#fff;color:#222;text-decoration:none;box-shadow:0 1px 3px #0003;font:inherit;font-size:1.15rem;text-align:left}
 a.card small{display:block;color:#666;font-size:.85rem;margin-top:.25rem}
 label{display:block;margin:.9rem 0 .25rem}
 input{width:100%;box-sizing:border-box;padding:.8rem;font-size:1.2rem;border:1px solid #999;border-radius:.5rem}
 button.go{margin-top:1rem;padding:.9rem 1.4rem;font-size:1.1rem;border:0;border-radius:.5rem;background:#2a6;color:#fff}
 .msg{padding:.7rem;border-radius:.5rem;margin:.8rem 0}.bad{background:#fdd}.good{background:#dfd}
 h2{font-size:1rem;color:#666;margin:1.4rem 0 .3rem;text-transform:uppercase;letter-spacing:.05em}
 table{width:100%;border-collapse:collapse;background:#fff;border-radius:.6rem;box-shadow:0 1px 3px #0003}
 th{text-align:left;font-weight:normal;color:#666;padding:.55rem .8rem;width:40%}td{padding:.55rem .8rem}tr+tr{border-top:1px solid #eee}
 .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(7rem,1fr));gap:.5rem}
 a.th{display:block;background:#fff;border-radius:.4rem;box-shadow:0 1px 3px #0003;text-decoration:none;color:#222;font-size:.75rem;text-align:center;overflow:hidden}
 a.th img{display:block;width:100%;height:auto;aspect-ratio:4/3;object-fit:cover;background:#ddd}a.th span{display:block;padding:.25rem}
 pre.log{white-space:pre-wrap;word-break:break-word;font:.72rem/1.35 ui-monospace,monospace;background:#fff;padding:.6rem;border-radius:.4rem;box-shadow:0 1px 3px #0003}
 img.big{width:100%;height:auto;border-radius:.4rem;background:#ddd}h1.small{font-size:1.1rem}
 ol.steps{padding-left:1.4rem}ol.steps li{margin:.5rem 0}ol.steps li.done{color:#666}ol.steps li.now{font-weight:bold}
 .soon,.net,.hint{color:#666;font-size:.9rem}.net{margin-top:1.6rem}
"""


def page(title, body, head=""):
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{html.escape(title)}</title>{head}<style>{STYLE}</style></head><body>{body}</body></html>'
            ).encode("utf-8")


def home_page(name="", pin_on=False):
    net = ""
    try:
        import net_info
        links = net_info.get_links()
        if links:
            net = "Reachable at: " + ", ".join(
                f"http://{l['ip']}/ ({html.escape(l['name'] or l['kind'])})" for l in links)
    except Exception:
        pass
    pin_line = ("PIN is <b>on</b>" if pin_on else "PIN is <b>off</b> &mdash; anyone on this network can change settings")
    signout = ('<form method="post" action="/logout"><button class="card">Sign out</button></form>' if pin_on else "")
    return page("Mothbox", f"""
<h1>Mothbox {html.escape(name)}</h1>
<a class="card" href="/mothbox_settings_editor.html">Mothbox settings
  <small>Name, schedule, time zone, power, wifi, cloud upload</small></a>
<a class="card" href="/camera_settings_editor.html">Camera settings
  <small>Focus, exposure, calibration, image format</small></a>
<a class="card" href="/status">Box status
  <small>Mode, schedule, power, storage, last photo, network</small></a>
<a class="card" href="/photos">Photos
  <small>Browse the nights, see thumbnails, download full-size photos</small></a>
<a class="card" href="/testphoto">Test photo
  <small>Take a photo now to check the view and focus. Debug mode only; the UV lights switch on when you press the button</small></a>
<a class="card" href="/logs">Logs
  <small>Read the box's log files on the phone, or download them</small></a>
<a class="card" href="/pin">Web app PIN<small>{pin_line}</small></a>
{signout}
<p class="net">{net}</p>""")


def status_page(st):
    alerts = "".join(f'<p class="msg bad">{html.escape(a)}</p>' for a in st.get("alerts", []))
    sections = "".join(
        f'<h2>{html.escape(sec["title"])}</h2><table>' +
        "".join(f"<tr><th>{html.escape(str(k))}</th><td>{html.escape(str(v))}</td></tr>" for k, v in sec["rows"]) +
        "</table>" for sec in st.get("sections", []))
    when = time.strftime("%H:%M:%S", time.localtime(st.get("updated", time.time())))
    return page("Mothbox status", f"""
<p><a href="/">&larr; Home</a></p>
<h1>{html.escape(st.get("name", ""))} status</h1>
{alerts}{sections}
<p class="hint">Updated {when}. This page refreshes itself every 30 seconds.
<a href="/status.json">As JSON</a></p>""", head='<meta http-equiv="refresh" content="30">')


def nights_page(nights):
    if not nights:
        body = '<p class="hint">No photos on the box yet.</p>'
    else:
        body = "".join(
            f'<a class="card" href="/photos/{quote(n, safe="")}">{html.escape(n)}'
            f'<small>{c} photo{"" if c == 1 else "s"}</small></a>' for n, c in nights)
    return page("Mothbox photos", f'<p><a href="/">&larr; Home</a></p><h1>Photos</h1>{body}')


def grid_page(night, items):
    n = quote(night, safe="")
    cells = "".join(
        f'<a class="th" href="/photos/{n}/{quote(p["name"], safe="")}">'
        f'<img loading="lazy" width="200" height="150" alt="" src="/img/thumb/{n}/{quote(p["name"], safe="")}">'
        f'<span>{html.escape(photo_browser.caption(p["name"]))}</span></a>' for p in items)
    count = f'{len(items)} photo{"" if len(items) == 1 else "s"}, newest first'
    return page(f"Photos {night}", f"""
<p><a href="/photos">&larr; All nights</a></p>
<h1>{html.escape(night)}</h1><p class="hint">{count}. Tap a photo to see it or download it.</p>
<div class="grid">{cells}</div>""")


def viewer_page(night, p):
    n, f = quote(night, safe=""), quote(p["name"], safe="")
    return page(p["name"], f"""
<p><a href="/photos/{n}">&larr; {html.escape(night)}</a></p>
<h1 class="small">{html.escape(photo_browser.caption(p["name"]))}</h1>
<a href="/img/full/{n}/{f}"><img class="big" alt="{html.escape(p["name"])}" src="/img/view/{n}/{f}"></a>
<a class="card" href="/img/download/{n}/{f}" download="{html.escape(p["name"])}">Download full size
  <small>{html.escape(p["name"])} &middot; {photo_browser.format_size(p["size"])}</small></a>
<p class="hint"><a href="/img/full/{n}/{f}">Open the full-size photo in the browser</a> (large: it may take a while on a phone).</p>""")


def _when(epoch):
    return time.strftime("%d %b %H:%M", time.localtime(epoch))


def logs_page(files, now):
    if not files:
        body = '<p class="hint">No log files yet.</p>'
    else:
        body = "".join(
            f'<a class="card" href="/logs/{quote(f["name"], safe="")}">{html.escape(f["name"])}'
            f'<small>{photo_browser.format_size(f["size"])} &middot; last written {_when(f["mtime"])}</small></a>' for f in files)
    return page("Mothbox logs", f'<p><a href="/">&larr; Home</a></p><h1>Logs</h1>{body}')


TESTPHOTO_STEPS = (
    "The Mothbeams (UV) switch on <b>at once</b>.",
    "About 3 seconds later the camera starts and takes the photo, and the flash fires.",
    "Everything switches off again, and the photo appears here with a link to the full-size version. "
    "It is saved with the other photos, like a scheduled one.",
)


CALIBRATE_STEP = ("Before the photo the camera <b>re-focuses and re-measures the light</b>, every time, so you can adjust "
                  "the box or the target and check again. This adds up to a minute or two.")
NO_CALIBRATE_NOTE = ("Auto-calibration is turned off in the camera settings, so the camera keeps its saved focus and exposure.")


def testphoto_steps(now=None, recalibrates=True):
    """The numbered list of what happens. `now` = index of the step in progress (earlier ones are ticked); None = all plain."""
    steps = list(TESTPHOTO_STEPS)
    if recalibrates:
        steps[1] = steps[1] + " " + CALIBRATE_STEP
    items = []
    for i, text in enumerate(steps):
        mark, cls = ("", "")
        if now is not None and i < now:
            mark, cls = "&#10003; ", "done"
        elif i == now:
            mark, cls = "&#9654; ", "now"
        items.append(f'<li class="{cls}">{mark}{text}</li>')
    return '<ol class="steps">' + "".join(items) + "</ol>"


def testphoto_page(st, found, available, why, recalibrates=True):
    """
    st: TestPhoto.status(); found: [(night, photo item)] for the files it saved that are in the photo list;
    available/why: TestPhoto.availability(). No JavaScript: a running job just refreshes the page.
    """
    state = st["state"]
    button = lambda label: f'<form method="post" action="/testphoto"><button class="go">{label}</button></form>'
    if available:
        again = lambda label: button(label)
    else:
        again = lambda label: f'<p class="msg bad">{html.escape(why)}</p>'
    head = ""
    if state == "running":
        head = '<meta http-equiv="refresh" content="3">'
        now = 0 if st.get("phase") == "lights" else 1
        body = (f'<p class="msg good">Working&hellip; {int(st["elapsed"])} s. The lights are on: do not look into the box. '
                f'This page updates by itself.</p>' + testphoto_steps(now, recalibrates))
    elif state == "done" and found:
        night, p = found[0]
        n, f = quote(night, safe=""), quote(p["name"], safe="")
        more = "".join(
            f'<a href="/photos/{quote(nt, safe="")}/{quote(q["name"], safe="")}">{html.escape(photo_browser.caption(q["name"]))}</a> '
            for nt, q in found[1:])
        body = (f'<a href="/photos/{n}/{f}"><img class="big" alt="test photo" src="/img/view/{n}/{f}"></a>'
                f'<p class="hint">{html.escape(photo_browser.caption(p["name"]))} &middot; {photo_browser.format_size(p["size"])}. '
                f'Saved with the other photos of {html.escape(night)}. <a href="/photos/{n}/{f}">Open it to see or download the full size.</a></p>'
                + (f'<p class="hint">The rest of the HDR set: {more}</p>' if more else "")
                + '<p class="hint">The lights are off again.</p>'
                + again("Take another"))
    elif state == "done":
        body = ('<p class="msg good">The photo was taken, but it is not in the photo list yet. '
                '<a href="/photos">Look in Photos.</a></p>' + again("Take another"))
    elif state == "failed":
        tail = ("<pre class=\"log\">" + html.escape("\n".join(st.get("output") or [])) + "</pre>") if st.get("output") else ""
        body = (f'<p class="msg bad">{html.escape(st["message"])}</p>{tail}'
                '<p class="hint">The lights have been switched off again. <a href="/logs/TestPhoto_log.txt">The whole log of this test</a></p>' + again("Try again"))
    elif available:
        body = ('<p class="msg bad"><b>The lights switch on the moment you press the button.</b> The Mothbeams (UV) are bright '
                'and the flash is brighter: keep your eyes and skin away from the box, and do not look into it.</p>'
                '<p class="hint">Takes a photo now, exactly like a scheduled one, and saves it with the others. What happens:</p>'
                + testphoto_steps(None, recalibrates)
                + ("" if recalibrates else f'<p class="hint">{NO_CALIBRATE_NOTE}</p>') +
                '<p class="hint">If the box ever restarts when the lights come on, this page stops answering until it is back: '
                'reload it after a minute.</p>' + button("Take a test photo"))
    else:
        body = f'<p class="msg bad">{html.escape(why)}</p>'
    return page("Test photo", f'<p><a href="/">&larr; Home</a></p><h1>Test photo</h1>{body}', head=head)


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
<p><a href="/logs">&larr; All logs</a></p>
<h1 class="small">{html.escape(item["name"])}</h1>
<p class="hint">{note} Newest lines are at the bottom.</p>
<a class="card" href="/logs/{n}/download" download="{html.escape(item["name"])}">Download</a>
<pre class="log">{text}</pre>
<p id="end"><a href="/logs/{n}">Refresh</a> &middot; <a href="/logs">All logs</a></p>
<script>if(!location.hash)document.getElementById("end").scrollIntoView();</script>""")


def login_page(next_path="/", message="", bad=True):
    msg = f'<p class="msg {"bad" if bad else "good"}">{html.escape(message)}</p>' if message else ""
    return page("Mothbox sign in", f"""
<h1>Mothbox</h1>{msg}
<form method="post" action="/login">
 <input type="hidden" name="next" value="{html.escape(next_path)}">
 <label for="pin">PIN</label>
 <input id="pin" name="pin" type="password" inputmode="numeric" autocomplete="off" autofocus>
 <button class="go">Sign in</button>
</form>
<p class="hint">Forgot it? Put the SD card in a computer and clear <b>web_pin</b> in mothbox_settings.csv.</p>""")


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
</form>
<p><a href="/">&larr; Home</a></p>""")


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
    if path in PAGES or path in ("/", "/pin", "/status", "/testphoto"):
        return path
    return path if path.startswith(("/photos", "/logs")) and "//" not in path and "\\" not in path and ".." not in path else "/"


# --------------------------------------------------------------------- server

def browser_of(user_agent):
    """'Firefox/133.0', 'Chrome/120', 'Android-captive-portal-check'... from a User-Agent, for the log."""
    ua = user_agent or ""
    for token in ("Firefox", "SamsungBrowser", "EdgA", "OPR", "Chrome", "CaptiveNetworkSupport", "Safari", "Dalvik", "curl"):
        m = re.search(re.escape(token) + r"[/ ]?([0-9]+)?", ua)
        if m:
            return token + (("/" + m.group(1)) if m.group(1) else "")
    return (ua[:25] or "no-UA").replace(" ", "_")


def make_handler(store, auth, photos=None, logs=None, testphoto=None):
    logs = logs or log_browser.Logs(log_browser.LOG_DIR)
    testphoto = testphoto or take_test_photo.TestPhoto(camera_csv=store.path("camera_settings.csv"))
    photos = photos or photo_browser.Photos(PHOTO_ROOTS, os.path.join(store.state, "thumbs"))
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
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
                self.send_header("Cache-Control", "private, max-age=86400" if cache else "no-store")
                if download:
                    self.send_header("Content-Disposition", 'attachment; filename="%s"' % download.replace('"', ""))
                self.end_headers()
                shutil.copyfileobj(f, self.wfile, 64 * 1024)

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

        # ---- captive portal
        def _portal_url(self):
            ip, port = self.connection.getsockname()[:2]
            return f"http://{ip}/" if port == 80 else f"http://{ip}:{port}/"

        def _foreign_host(self):
            """True when the request was for some other website (hotspot DNS sent it here)."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
            return bool(host) and not IPV4.match(host) and host not in ("localhost", "mothbox") \
                and not host.endswith(".local")

        def _portal(self, path):
            """-> True if the request was a phone's internet check (or a stray website) and has been answered."""
            mode = store.portal_mode()
            if mode == "off":
                return False
            if path in PROBES:
                if mode == "internet":
                    code, ctype, body = PROBES[path]
                    self._send(code, body, ctype + "; charset=utf-8")
                else:
                    self._send(302, b"", headers=(("Location", self._portal_url()),))
                return True
            if mode == "redirect" and self._foreign_host():
                self._send(302, b"", headers=(("Location", self._portal_url()),))
                return True
            return False

        # ---- GET pages (signed in already): URL path -> handler(self, pin_on)
        def _home(self, pin_on):
            self._html(200, home_page(_box_name(store), pin_on))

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
            available, why = testphoto.availability()
            self._html(200, testphoto_page(st, found, available, why, testphoto.will_recalibrate()))

        def _status_json(self, pin_on):
            self._send(200, json.dumps(self._gather(), indent=1), "application/json; charset=utf-8")

        def _gather(self):
            import box_status
            return box_status.gather(store.state, store.path("mothbox_settings.csv"))

        # ---- GET
        def do_GET(self):
            path = unquote(self.path.split("?", 1)[0])
            query = self.path.split("?", 1)[1] if "?" in self.path else ""
            if self._portal(path):                     # before sign-in: a phone's check carries no cookie
                return
            try:
                pin_on = bool(auth.pin())
            except OSError as e:
                return self._send(500, f"Cannot read the settings file: {e}")
            try:
                if path == "/login":
                    if not pin_on or self._authed():
                        return self._redirect("/")
                    nxt = safe_next(unquote((parse_qs(query).get("next") or ["/"])[0]))
                    return self._html(200, login_page(nxt))
                if not self._authed():
                    if path in PAGES or path in ROUTES and path != "/status.json" or path.startswith(("/photos", "/logs")):
                        return self._redirect("/login?next=" + quote(path if path != "/index.html" else "/"))
                    return self._send(401, "PIN required. Open the Mothbox home page and sign in.")
                route = ROUTES.get(path)
                if route:
                    route(self, pin_on)
                elif (path.startswith("/photos") or path.startswith("/img/")) and self._photo_route(path) is not False:
                    pass
                elif path.startswith("/logs") and self._log_route(path, query) is not False:
                    pass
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
            if path not in ("/login", "/logout", "/pin", "/testphoto"):
                return self._send(404, "Not found")
            if path == "/testphoto":                      # the button: no form fields, but the same sign-in as everything else
                try:
                    if not self._authed():
                        return self._send(401, "PIN required. Open the Mothbox home page and sign in.")
                except OSError as e:
                    return self._send(500, f"Cannot read the settings file: {e}")
                ok, msg = testphoto.start()
                print(f"[web_config] test photo: {msg}", flush=True)
                return self._redirect("/testphoto")
            form = self._form()
            if form is None:
                return self._send(400, "Bad form")
            try:
                if path == "/login":
                    return self._post_login(form)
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
              "/status": Handler._status, "/status.json": Handler._status_json, "/testphoto": Handler._testphoto}
    return Handler


def _box_name(store):
    """The name the box is actually using, as the e-ink display shows it (best effort).

    The Scheduler writes it to name.txt: the generated name, or the manual one. The `name` row of
    mothbox_settings.csv is only the request ('customName' means 'make one up'), so it is no use here."""
    try:
        import box_status
        return box_status.read_control(store.state, "name.txt", "name", "")
    except Exception:
        return ""


def make_server(store, port, host="0.0.0.0", auth=None, photos=None, logs=None, testphoto=None):
    return ThreadingHTTPServer((host, port), make_handler(store, auth or Auth(store), photos, logs, testphoto))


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
