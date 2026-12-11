#!/usr/bin/python3
"""
The phone-config web server must serve only its allowlist, refuse any save that
would break the firmware, keep stored secrets out of GET responses, and never
leave a stray .tmp file on the boot partition.

Starts the real server on a free port against a temp copy of the shipped
mothbox_custom_Unified folder.

    python3 tests/test_web_config.py
"""
import os, sys, shutil, tempfile, threading, urllib.request, urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import web_config as wc

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

SRC = os.path.join(ROOT, "..", "mothbox_custom_Unified")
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
check("home links to both editors", all(l in req("GET", "/")[1] for l in
      ("/mothbox_settings_editor.html", "/camera_settings_editor.html")), True)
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

# --- no litter on the boot partition
check("no stray .tmp files", [n for n in os.listdir(cust) if n.endswith(".tmp")], [])

server.shutdown()
shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
