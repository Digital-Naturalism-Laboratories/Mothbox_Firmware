#!/usr/bin/python3
"""
The phone-config web server must serve only its allowlist, refuse any save that
would break the firmware, keep stored secrets out of GET responses, and never
leave a stray .tmp file on the boot partition.

Starts the real server on a free port against a temp copy of the shipped
mothbox_custom_Unified folder.

    python3 webapp/tests/test_web_config.py
"""
import os, sys, shutil, tempfile, threading, urllib.request, urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # Mothbox_Unified/webapp
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(ROOT))                                   # Mothbox_Unified (net_info ...)
import web_config as wc

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

SRC = os.path.join(ROOT, "..", "..", "mothbox_custom_Unified")
tmp = tempfile.mkdtemp()
cust, state = os.path.join(tmp, "custom"), os.path.join(tmp, "state")
os.makedirs(cust)
for n in ("camera_settings.csv", "mothbox_settings.csv", "camera_settings_editor.html",
          "mothbox_settings_editor.html", "timezone_list.txt"):
    shutil.copy(os.path.join(SRC, n), cust)

server = wc.make_server(wc.Store(cust, state), 0, host="127.0.0.1")
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{port}"

def req(method, path, body=None):
    r = urllib.request.Request(BASE + path, data=body, method=method)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")

def on_disk(name):
    with open(os.path.join(cust, name), encoding="utf-8") as f:
        return f.read()

# --- GET allowlist
check("home page", req("GET", "/")[0], 200)
check("home title has no name before the box has one (never 'customName')", "customName" in req("GET", "/")[1], False)
os.makedirs(state, exist_ok=True)
with open(os.path.join(state, "name.txt"), "w") as f: f.write("name=GreenMothLuna\n")
check("home title shows the box's real name from name.txt", "<h1>Mothbox GreenMothLuna</h1>" in req("GET", "/")[1], True)
check("home links to both editors", all(l in req("GET", "/")[1] for l in
      ("/mothbox_settings_editor.html", "/camera_settings_editor.html")), True)
os.makedirs(state, exist_ok=True)
with open(os.path.join(state, "name.txt"), "w") as f: f.write("name=TestMoth\n")
st_code, st_html = req("GET", "/status")
check("status page", st_code, 200)
check("status page shows the box name and the sections", all(w in st_html for w in ("TestMoth", "Schedule", "Storage", "Network")), True)
check("status page links home", 'href="/"' in st_html, True)
check("home links to the status page", "/status" in req("GET", "/")[1], True)
import json as _json
sj = _json.loads(req("GET", "/status.json")[1])
check("status JSON has the name, alerts and sections", (sj["name"], isinstance(sj["alerts"], list), len(sj["sections"]) >= 5), ("TestMoth", True, True))
check("status page never shows a secret", "hunter2" in st_html + req("GET", "/status.json")[1], False)
check("camera editor served", req("GET", "/camera_settings_editor.html")[0], 200)
check("settings editor served", req("GET", "/mothbox_settings_editor.html")[0], 200)
check("camera csv served", req("GET", "/camera_settings.csv")[1], on_disk("camera_settings.csv"))
for bad in ("/timezone_list.txt", "/../etc/passwd", "/%2e%2e/etc/passwd", "/system/controls/softwareversion.txt", "/nope"):
    check(f"GET {bad} is 404", req("GET", bad)[0], 404)
check("PUT to a non-config path is 404", req("PUT", "/timezone_list.txt", b"x")[0], 404)

# --- secrets never leave the box
settings = on_disk("mothbox_settings.csv")
secret_rows = settings.replace("cloud_password,,", "cloud_password,hunter2,").replace("cloud_api_secret,,", "cloud_api_secret,topsecret,")
with open(os.path.join(cust, "mothbox_settings.csv"), "w", encoding="utf-8", newline="") as f:
    f.write(secret_rows)
got = req("GET", "/mothbox_settings.csv")[1]
check("GET hides cloud_password", "hunter2" in got, False)
check("GET hides cloud_api_secret", "topsecret" in got, False)
check("GET shows a placeholder", wc.PLACEHOLDER in got, True)
check("GET leaves non-secrets alone", "cloud_service," in got and "runtime," in got, True)

# --- saving: the editor sends back what it was given, placeholders and all
check("PUT unchanged (masked) file", req("PUT", "/mothbox_settings.csv", got.encode())[0], 200)
after = on_disk("mothbox_settings.csv")
check("stored secret survives a masked save", "hunter2" in after and "topsecret" in after, True)
check("placeholder is never written to disk", wc.PLACEHOLDER in after, False)
changed = got.replace("cloud_password,********", "cloud_password,newpass")
check("PUT with a new secret", req("PUT", "/mothbox_settings.csv", changed.encode())[0], 200)
check("new secret is stored", "newpass" in on_disk("mothbox_settings.csv"), True)
check("backup of the previous file kept",
      os.path.exists(os.path.join(state, "web_backup", "mothbox_settings.csv.prev")), True)

# --- saving: refusals leave the file untouched
before = on_disk("camera_settings.csv")
good_cam = before
code, msg = req("PUT", "/camera_settings.csv", b"A,B,C\nx,1,y\n")
check("bad header refused", code, 400)
code, msg = req("PUT", "/camera_settings.csv", good_cam.replace("AfMode, 0,", "AfMode,banana,").encode())
check("non-numeric camera value refused", (code, "AfMode" in msg), (400, True))
code, msg = req("PUT", "/camera_settings.csv", b"SETTING,VALUE,DETAILS\n")
check("empty file refused", code, 400)
code, msg = req("PUT", "/camera_settings.csv", b"x" * (wc.MAX_BODY + 1))
check("oversized body refused", code, 413)
bad_tz = on_disk("mothbox_settings.csv").replace("timezone,", "timezone,Mars/Olympus,", 1)
code, msg = req("PUT", "/mothbox_settings.csv", bad_tz.encode())
check("unknown timezone refused", (code, "timezone" in msg.lower()), (400, True))
check("refused saves changed nothing", on_disk("camera_settings.csv"), before)

# --- a good camera save, CRLF + BOM like Excel writes
excel = ("﻿" + good_cam.replace("\n", "\r\n")).encode("utf-8")
check("Excel-style file accepted", req("PUT", "/camera_settings.csv", excel)[0], 200)
check("saved with plain newlines, no BOM", ("\r" in on_disk("camera_settings.csv"), on_disk("camera_settings.csv").startswith("﻿")), (False, False))
check("VerticalFlip auto accepted", "VerticalFlip,auto" in on_disk("camera_settings.csv"), True)

# =====================================================================
# PIN: optional, off by default, set and changed from the web app
# =====================================================================
import http.client, urllib.parse, re

def raw(method, path, body=None, cookie=None, form=None, host=None):
    """Like req(), but no redirects followed, cookies by hand, headers returned."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {}
    if cookie: h["Cookie"] = cookie
    if host: h["Host"] = host
    if form is not None:
        body = urllib.parse.urlencode(form).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read().decode("utf-8")
    hdrs = {k.lower(): v for k, v in r.getheaders()}
    c.close()
    return r.status, data, hdrs

def cookie_of(hdrs):
    m = re.match(r"(mb_session=[^;]*)", hdrs.get("set-cookie", ""))
    return m.group(1) if m else None

check("PIN is off by default: pages open", raw("GET", "/mothbox_settings_editor.html")[0], 200)
check("PIN off: /login just goes home", raw("GET", "/login")[0:1] + (raw("GET", "/login")[2].get("location"),), (303, "/"))
check("PIN off: PIN page offers to set one", "Set a PIN" in raw("GET", "/pin")[1] or "No PIN is set" in raw("GET", "/pin")[1], True)

# --- setting a PIN (nobody is signed in, none is needed yet)
code, body, h = raw("POST", "/pin", form={"new": "12", "again": "12"})
check("a 2-digit PIN is refused", code, 400)
code, body, h = raw("POST", "/pin", form={"new": "1234", "again": "9999"})
check("mismatched PINs refused", code, 400)
code, body, h = raw("POST", "/pin", form={"new": "12ab", "again": "12ab"})
check("non-digit PIN refused", code, 400)
code, body, h = raw("POST", "/pin", form={"new": "", "again": ""})
check("blank new PIN refused when none is set", code, 400)
check("nothing was written by the refusals", "web_pin,1" in on_disk("mothbox_settings.csv"), False)
code, body, h = raw("POST", "/pin", form={"new": "4821", "again": "4821"})
check("setting a PIN works", code, 200)
mine = cookie_of(h)
check("and signs the setter in", mine is not None, True)
check("PIN stored in the settings file", "web_pin,4821," in on_disk("mothbox_settings.csv"), True)
check("the stored row keeps its explanation", "Blank = no PIN" in on_disk("mothbox_settings.csv"), True)
check("still no .tmp litter", [n for n in os.listdir(cust) if n.endswith(".tmp")], [])

# --- with a PIN, everything asks first
code, body, h = raw("GET", "/")
check("home redirects to sign in", (code, h.get("location")), (303, "/login?next=/"))
code, body, h = raw("GET", "/camera_settings_editor.html")
check("editor page redirects to sign in, remembering where", (code, h.get("location")), (303, "/login?next=/camera_settings_editor.html"))
check("status page redirects to sign in", (raw("GET", "/status")[0], raw("GET", "/status")[2].get("location")), (303, "/login?next=/status"))
check("status JSON is refused without sign-in", raw("GET", "/status.json")[0], 401)
check("CSV GET is 401", raw("GET", "/mothbox_settings.csv")[0], 401)
check("CSV PUT is 401", raw("PUT", "/camera_settings.csv", body=good_cam.encode())[0], 401)
check("PIN POST needs sign in", raw("POST", "/pin", form={"current": "4821", "new": "", "again": ""})[0], 303)
check("login page shows", raw("GET", "/login?next=/pin")[0], 200)
check("a forged cookie does nothing", raw("GET", "/mothbox_settings.csv", cookie="mb_session=abc")[0], 401)

# --- signing in
code, body, h = raw("POST", "/login", form={"pin": "0000", "next": "/"})
check("wrong PIN", (code, cookie_of(h)), (401, None))
code, body, h = raw("POST", "/login", form={"pin": "4821", "next": "/camera_settings_editor.html"})
phone = cookie_of(h)
check("right PIN signs in and goes to the page asked for", (code, h.get("location"), phone is not None), (303, "/camera_settings_editor.html", True))
check("cookie is HttpOnly + SameSite", ("HttpOnly" in h["set-cookie"], "SameSite=Strict" in h["set-cookie"]), (True, True))
code, body, h = raw("POST", "/login", form={"pin": "4821", "next": "http://evil.example/"})
check("login never redirects off the box", h.get("location"), "/")
check("signed in: editor page", raw("GET", "/camera_settings_editor.html", cookie=phone)[0], 200)
check("signed in: CSV read", raw("GET", "/camera_settings.csv", cookie=phone)[0], 200)
check("signed in: CSV save", raw("PUT", "/camera_settings.csv", body=good_cam.encode(), cookie=phone)[0], 200)
check("PIN is masked in the settings GET", "4821" in raw("GET", "/mothbox_settings.csv", cookie=phone)[1], False)

# --- the settings editor can never change the PIN
cur = raw("GET", "/mothbox_settings.csv", cookie=phone)[1]
check("saving the masked file keeps the PIN", raw("PUT", "/mothbox_settings.csv", body=cur.encode(), cookie=phone)[0], 200)
check("  ...still 4821", "web_pin,4821," in on_disk("mothbox_settings.csv"), True)
tampered = cur.replace("web_pin,********", "web_pin,1111")
raw("PUT", "/mothbox_settings.csv", body=tampered.encode(), cookie=phone)
check("an editor-sent PIN value is ignored", "web_pin,4821," in on_disk("mothbox_settings.csv"), True)
without = "\n".join(l for l in cur.split("\n") if not l.startswith("web_pin,"))
raw("PUT", "/mothbox_settings.csv", body=without.encode(), cookie=phone)
check("a file without the web_pin row (Stock settings) keeps the PIN", "web_pin,4821," in on_disk("mothbox_settings.csv"), True)
check("exactly one web_pin row", on_disk("mothbox_settings.csv").count("\nweb_pin,"), 1)

# --- changing the PIN
code, body, h = raw("POST", "/pin", cookie=phone, form={"current": "0000", "new": "5555", "again": "5555"})
check("changing needs the CURRENT PIN", (code, "web_pin,4821," in on_disk("mothbox_settings.csv")), (400, True))
other = cookie_of(raw("POST", "/login", form={"pin": "4821", "next": "/"})[2])
code, body, h = raw("POST", "/pin", cookie=phone, form={"current": "4821", "new": "5555", "again": "5555"})
fresh = cookie_of(h)
check("change succeeds", (code, "web_pin,5555," in on_disk("mothbox_settings.csv")), (200, True))
check("the changer stays signed in", raw("GET", "/camera_settings.csv", cookie=fresh)[0], 200)
check("other signed-in phones are signed out", raw("GET", "/camera_settings.csv", cookie=other)[0], 401)
check("the old session is dead", raw("GET", "/camera_settings.csv", cookie=phone)[0], 401)

# --- brute force: wrong tries lock everyone out for a minute
t = [1000.0]
srv_auth = wc.Auth(wc.Store(cust, state), clock=lambda: t[0])
res = [srv_auth.check_pin("0000") for _ in range(wc.MAX_FAILS)]
check("wrong tries are counted", res, ["wrong"] * wc.MAX_FAILS)
check("then locked, even for the right PIN", srv_auth.check_pin("5555"), "locked")
t[0] += wc.FAIL_WINDOW_S + 1
check("lock lifts after the window", srv_auth.check_pin("5555"), "ok")
for _ in range(wc.MAX_FAILS):
    raw("POST", "/login", form={"pin": "0000", "next": "/"})
check("over HTTP: locked login says 429", raw("POST", "/login", form={"pin": "5555", "next": "/"})[0], 429)

# --- sign out, and turning the PIN off
# The lockout above is still counting on this server, so carry on with a fresh server (and a fresh Auth).
server.shutdown()
server = wc.make_server(wc.Store(cust, state), 0, host="127.0.0.1")
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
code, body, h = raw("POST", "/login", form={"pin": "5555", "next": "/"})
mine = cookie_of(h)
code, body, h = raw("POST", "/logout", cookie=mine, form={})
check("sign out kills the session", (code, raw("GET", "/camera_settings.csv", cookie=mine)[0]), (303, 401))
mine = cookie_of(raw("POST", "/login", form={"pin": "5555", "next": "/"})[2])
code, body, h = raw("POST", "/pin", cookie=mine, form={"current": "5555", "new": "", "again": ""})
check("blank new PIN turns it off", (code, "web_pin,," in on_disk("mothbox_settings.csv")), (200, True))
check("off again: pages open without sign-in", raw("GET", "/mothbox_settings_editor.html")[0], 200)

# --- forgotten PIN: editing the file on the SD card is the reset
raw("POST", "/pin", form={"new": "7777", "again": "7777"})
check("PIN on again", raw("GET", "/mothbox_settings.csv")[0], 401)
with open(os.path.join(cust, "mothbox_settings.csv"), encoding="utf-8") as f:
    txt = f.read()
with open(os.path.join(cust, "mothbox_settings.csv"), "w", encoding="utf-8", newline="") as f:
    f.write(txt.replace("web_pin,7777,", "web_pin,,"))
check("clearing web_pin on the card removes the PIN, no restart needed", raw("GET", "/mothbox_settings.csv")[0], 200)

# =====================================================================
# Captive portal: how the hotspot answers phones' "is there internet?" checks
# =====================================================================
def set_portal(value):
    txt = on_disk("mothbox_settings.csv")
    lines = [l for l in txt.split("\n") if not l.startswith("web_portal,")]
    if value is not None:
        lines.insert(len(lines) - 1, f"web_portal,{value},x")
    with open(os.path.join(cust, "mothbox_settings.csv"), "w", encoding="utf-8", newline="") as f:
        f.write("\n".join(lines))

set_portal(None)                       # no row at all: the default
code, body, h = raw("GET", "/generate_204")
check("default is the portal: Android's check is redirected to the app", (code, h.get("location", "").startswith("http://127.0.0.1:")), (302, True))
check("Apple's check redirected too", raw("GET", "/hotspot-detect.html")[0], 302)
check("a stray website is sent to the app", (raw("GET", "/", host="www.example.com")[0], raw("GET", "/news", host="example.org")[0]), (302, 302))
check("the box's own names are not redirected", (raw("GET", "/", host="mothbox.local")[0], raw("GET", "/", host="127.0.0.1")[0]), (200, 200))
set_portal("redirect")
check("explicit redirect same", raw("GET", "/gen_204")[0], 302)
set_portal("internet")
check("internet mode: Android check gets 204", (raw("GET", "/generate_204")[0], raw("GET", "/generate_204")[1]), (204, ""))
check("internet mode: Apple gets Success", "Success" in raw("GET", "/hotspot-detect.html")[1], True)
check("internet mode: Windows text", raw("GET", "/connecttest.txt")[1], "Microsoft Connect Test")
check("internet mode: strays are not redirected", raw("GET", "/", host="www.example.com")[0], 200)
set_portal("off")
check("off: probes are plain 404s", raw("GET", "/generate_204")[0], 404)
set_portal("nonsense")
check("a bad value falls back to the default", raw("GET", "/generate_204")[0], 302)
set_portal("redirect")
# probes are answered before sign-in: a phone's check carries no cookie
raw("POST", "/pin", form={"new": "1357", "again": "1357"})
check("with a PIN set, probes still answered (no sign-in loop)", raw("GET", "/generate_204")[0], 302)
check("...while the app itself still asks for the PIN", raw("GET", "/mothbox_settings.csv")[0], 401)
with open(os.path.join(cust, "mothbox_settings.csv"), encoding="utf-8") as f:
    txt = f.read()
with open(os.path.join(cust, "mothbox_settings.csv"), "w", encoding="utf-8", newline="") as f:
    f.write(txt.replace("web_pin,1357,", "web_pin,,"))

# --- no litter on the boot partition
check("no stray .tmp files", [n for n in os.listdir(cust) if n.endswith(".tmp")], [])

server.shutdown()
shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
