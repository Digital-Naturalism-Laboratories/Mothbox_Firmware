#!/usr/bin/python3
"""
Cloud upload (Cloud_Backup.py): reading the settings, building the rclone
connection, and above all the rule for when a photo may leave photos/:

    every backup that is on must have it (the USB drive when one is plugged
    in, the cloud when cloud upload is on); when the SD card is low, one
    confirmed copy is enough, so the box keeps going.

Runs anywhere; no rclone needed. If rclone is installed, the last part also
uploads to a local folder through rclone for real.

    python3 tests/test_cloud_backup.py
"""
import os, shutil, sys, tempfile, time
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import Cloud_Backup as cb

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

tmp = Path(tempfile.mkdtemp(prefix="mothbox_cloud_test_"))

def write(path, data=b"x", age_s=600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    t = time.time() - age_s
    os.utime(path, (t, t))
    return path

# --- the rule ---------------------------------------------------------------
leave = cb.may_leave_photos
check("cloud on, no USB: leaves once the server has it", leave(True, True, False, False, False), True)
check("cloud on, no USB: stays until then", leave(True, False, False, False, False), False)
check("cloud and USB: waits for both", (leave(True, True, True, False, False), leave(True, False, True, True, False),
                                        leave(True, True, True, True, False)), (False, False, True))
check("SD card low: one confirmed copy is enough", (leave(True, False, True, True, True), leave(True, True, True, False, True)),
      (True, True))
check("SD card low: but never with no copy at all", leave(True, False, True, False, True), False)
check("USB only (cloud off): as before", (leave(False, False, True, True, False), leave(False, False, True, False, False)),
      (True, False))
check("no backup on at all: stays", leave(False, False, False, False, True), False)

# --- settings ---------------------------------------------------------------
csv_path = tmp / "mothbox_settings.csv"
csv_path.write_text("﻿SETTING,VALUE,DETAILS\r\ncloud_upload, True ,x\r\ncloud_service,SFTP,x\r\n"
                    "cloud_interval,5,x\r\ncloud_when,ANYTIME,x\r\n", encoding="utf-8")
cfg = cb.cloud_config(cb.read_settings(csv_path))
check("settings: Excel BOM and CRLF, values trimmed, interval kept to 10+",
      (cfg["enabled"], cfg["service"], cfg["interval_min"], cfg["when"]), (True, "sftp", 10, "batch_anytime"))
d = cb.cloud_config({})
check("defaults: off, every 60 min, after the window", (d["enabled"], d["interval_min"], d["when"], d["service"]),
      (False, 60, "batch_after_window", ""))
check("old free-text services still read",
      [cb.normalize_service(v) for v in ("Amazon S3 (or S3-compatible)", "WebDAV", "rclone", "Nextcloud", "Antenna")],
      ["s3", "webdav", "rclone_conf", "webdav", "antenna"])
check("cloud_upload: every value, old ones too, spelling forgiven",
      [[cb.upload_where(v) for v in vs] for vs in (("off", "False", "0", "no", "", None), ("hi_power", "True", "yes", "1", "HI POWER", " Hi-Power "),
                                                   ("active_wired", "ACTIVE_WIRED", "active wired", " Active-Wired "))],
      [["off"] * 6, ["hi_power"] * 6, ["active_wired"] * 4])
check("cloud_when: every value, old ones too, spelling forgiven",
      [[cb.upload_when(v) for v in vs] for vs in (("each_photo", "Each Photo", "EACH-PHOTO"), ("batch_anytime", "anytime", "Batch Anytime"),
                                                  ("batch_after_window", "between_windows", "", None))],
      [["each_photo"] * 3, ["batch_anytime"] * 3, ["batch_after_window"] * 4])
check("typos: off, and batch_after_window", [cb.upload_where(v) for v in ("active_wire", "EACH_PHOTO", "BATCHES")] + [cb.upload_when("each_foto")],
      ["off"] * 3 + ["batch_after_window"])
def warned(where, when=None):
    """Which problems are reported, by the value that is used instead."""
    return [w.rsplit("using ", 1)[1] for w in cb.settings_warnings({"cloud_upload": where, "cloud_when": when})]
check("warnings: typos and the pair that can't work, nothing else",
      [warned("active_wire"), warned("hi_power", "each_foto"), warned("active_wired", "batch_after_window"), warned("active_wired"),
       warned("active_wired", "each_photo"), warned("active_wired", "batch_anytime"), warned("True", "between_windows"), warned("False", "x"), warned(None)],
      [["off"], ["batch_after_window"], ["each_photo"], ["each_photo"], [], [], [], [], []])

MODES = ("HI_POW", "ACTIVE", "DEBUG", "PARTY", "STANDBY", "")
def modes(where):
    return [m for m in MODES if cb.cloud_needed({"cloud_upload": where}, m)]
check("which modes upload", [modes(w) for w in ("off", "hi_power", "active_wired")], [[], ["HI_POW"], ["HI_POW", "ACTIVE"]])
def timing(where, when, interval="90"):
    c = cb.cloud_config({"cloud_upload": where, "cloud_when": when, "cloud_interval": interval})
    return c["when"], c["interval_min"]
WHENS = ("each_photo", "batch_anytime", "batch_after_window")
check("hi_power: every timing works, cloud_interval is for batches", [timing("hi_power", w) for w in WHENS],
      [("each_photo", 5), ("batch_anytime", 90), ("batch_after_window", 90)])
check("active_wired: after the window becomes each photo", [timing("active_wired", w) for w in WHENS],
      [("each_photo", 5), ("batch_anytime", 90), ("each_photo", 5)])
import session as _s
STATES = (_s.BOOTING, _s.WAITING, _s.ACTIVE, _s.SHUTTING_DOWN, _s.DEBUG)
def times(when):
    return [s for s in STATES if cb.when_allows(cb.cloud_config({"cloud_upload": "True", "cloud_when": when})["when"], s)]
check("True with an old cloud_when: the same modes and times as before",
      (modes("True"), times("between_windows"), times("anytime")), (["HI_POW"], [_s.WAITING], [_s.WAITING, _s.ACTIVE]))
each_cfg = cb.cloud_config({"cloud_upload": "active_wired", "cloud_when": "each_photo"})
check("deleting is off unless asked for", (each_cfg["delete"], cb.cloud_config({"cloud_delete_after_upload": "True"})["delete"]),
      (False, True))

# --- is there a network? ------------------------------------------------------
HEAD = "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
LAN = "eth0\t0000A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\n"
DEFAULT = "eth0\t00000000\t0100A8C0\t0003\t0\t0\t100\t00000000\n"
route = tmp / "route"
def routes(text):
    route.write_text(text)
    return cb.has_network(route)
check("a network means a default route", (routes(HEAD), routes(HEAD + LAN), routes(HEAD + LAN + DEFAULT)), (False, False, True))

# --- how it uploads -------------------------------------------------------------
def tuned(small, camera):
    n, flags = cb.transfer_flags(small, camera)
    return n, flags[flags.index("--transfers") + 1], "--buffer-size" in flags
check("4 photos at once", [tuned(False, c) for c in (True, False)], [(4, "4", False)] * 2)
check("1 GB Pi: one at a time while the camera may run, two otherwise", [tuned(True, c) for c in (True, False)],
      [(1, "1", True), (2, "2", False)])

# --- the connection -----------------------------------------------------------
ob = lambda pw: "OBSCURED(" + pw + ")"
base = cb.cloud_config({"cloud_upload": "True"})
def spec(**kw):
    c = dict(base, **kw)
    return cb.remote_spec(c, ob, kw.pop("conf", None) if "conf" in kw else None)

root, env, err = spec(service="sftp", url="sftp://u123-sub1.your-storagebox.de:23", user="u123-sub1",
                      password="pw", folder="mothboxes")
P = "RCLONE_CONFIG_MOTHBOX_"
check("sftp (Hetzner): host, port, user, obscured password",
      (root, env[P + "TYPE"], env[P + "HOST"], env[P + "PORT"], env[P + "USER"], env[P + "PASS"], err),
      ("MOTHBOX:mothboxes", "sftp", "u123-sub1.your-storagebox.de", "23", "u123-sub1", "OBSCURED(pw)", None))
root, env, err = spec(service="ftps", url="u123.your-storagebox.de", user="u", password="p")
check("ftps: FTP with explicit TLS, no port given", (env[P + "TYPE"], env.get(P + "EXPLICIT_TLS"), P + "PORT" in env, root),
      ("ftp", "true", False, "MOTHBOX:"))
check("ftp: missing password named", spec(service="ftp", url="h", user="u")[2], "ftp needs a password (cloud_password)")
root, env, err = spec(service="s3", key="AK", secret="SK", folder="bucket/box")
check("s3 without an endpoint is AWS", (env[P + "PROVIDER"], env[P + "ACCESS_KEY_ID"], root), ("AWS", "AK", "MOTHBOX:bucket/box"))
root, env, err = spec(service="s3", key="AK", secret="SK", folder="b", url="https://s3.example.org", region="eu")
check("s3 with an endpoint", (env[P + "PROVIDER"], env[P + "ENDPOINT"], env[P + "REGION"]), ("Other", "https://s3.example.org", "eu"))
check("webdav needs https://", spec(service="webdav", url="cloud.example.org")[2] is not None, True)
check("unsupported service explained", "rclone_conf" in spec(service="antenna")[2], True)
check("empty service explained", "cloud_service is empty" in spec(service="")[2], True)
conf = "# made by rclone config\n[gdrive]\ntype = drive\n\n[other]\ntype = local\n"
check("rclone.conf: the first remote", cb.remote_spec(dict(base, service="rclone_conf", folder="moths"), ob, conf)[0],
      "gdrive:moths")
check("rclone.conf: remote:folder as written", cb.remote_spec(dict(base, service="rclone_conf", folder="other:x"), ob, conf)[0],
      "other:x")
check("rclone.conf missing", cb.remote_spec(dict(base, service="rclone_conf"), ob, None)[2] is not None, True)
check("remote paths join", (cb.rjoin("MOTHBOX:", "a"), cb.rjoin("MOTHBOX:x", "a", "b.json"), cb.rjoin("r:x/", "a")),
      ("MOTHBOX:a", "MOTHBOX:x/a/b.json", "r:x/a"))

# --- the ledger and moving --------------------------------------------------------
photos, backedup, usb = tmp / "photos", tmp / "photos_backedup", tmp / "usb" / "photos_backup_box"
a = write(photos / "night1" / "a.jpg", b"aaaa")
b = write(photos / "night1" / "b.jpg", b"bbbbbb")
part = write(photos / "night1" / "c.jpg.part", b"c", age_s=600)
ready = cb.ready_photos(photos)
check("a photo still being written (.part) is not uploaded, however old", sorted(ready), ["night1/a.jpg", "night1/b.jpg"])
check("a photo is ready the moment it has its final name",
      "night1/z.jpg" in (write(photos / "night1" / "z.jpg", b"z", age_s=0), cb.ready_photos(photos))[1], True)
(photos / "night1" / "z.jpg").unlink()
ledger_path = tmp / "cloud_confirmed.txt"
cb.write_ledger(ready, ledger_path)
ledger = cb.read_ledger(ledger_path)
check("ledger round trip", ledger, ready)
check("confirmed while unchanged", cb.in_cloud(ledger, photos, a), True)
write(photos / "night1" / "b.jpg", b"bbbbbb-changed")
check("a photo changed since its upload is not confirmed", cb.in_cloud(ledger, photos, photos / "night1" / "b.jpg"), False)

write(usb / "night1" / "a.jpg", b"aaaa")
moved, waiting = cb.move_confirmed(ledger, photos, backedup, [usb], storage_low=False)
check("USB plugged in and has it: moves", (moved, (backedup / "night1" / "a.jpg").exists(), a.exists()), (1, True, False))
check("changed photo dropped from the ledger, to upload again", sorted(ledger), [])
check("unconfirmed and new photos stay in photos/", sorted(p.name for p in (photos / "night1").iterdir()), ["b.jpg", "c.jpg.part"])

d2 = write(photos / "night2" / "d.jpg", b"dd")
ledger = {"night2/d.jpg": cb.file_key(d2)}
moved, waiting = cb.move_confirmed(ledger, photos, backedup, [usb], storage_low=False)
check("on the server but not yet on the plugged-in USB drive: waits", (moved, waiting, d2.exists()), (0, 1, True))
moved, waiting = cb.move_confirmed(ledger, photos, backedup, [usb], storage_low=True)
check("...unless the SD card is low", (moved, d2.exists()), (1, False))
e = write(photos / "night2" / "e.jpg", b"e")
ledger = {"night2/e.jpg": cb.file_key(e)}
check("no USB drive: the server alone is enough", cb.move_confirmed(ledger, photos, backedup, [], storage_low=False), (1, 0))

g, h, k = (write(photos / "night3" / n, n.encode()) for n in ("g.jpg", "h.jpg", "k.jpg"))
write(usb / "night3" / "g.jpg", b"g.jpg")
ledger = {"night3/g.jpg": cb.file_key(g), "night3/h.jpg": cb.file_key(h)}
check("deleting: only what the server and the plugged-in USB drive both have",
      (cb.move_confirmed(ledger, photos, backedup, [usb], storage_low=False, delete=True), g.exists(), h.exists(), k.exists()),
      ((1, 1), False, True, True))
check("deleting: nothing goes to photos_backedup", (backedup / "night3").exists(), False)
write(h, b"changed since")
check("deleting: a photo changed since its upload is kept",
      (cb.move_confirmed(ledger, photos, backedup, [], storage_low=False, delete=True), h.exists()), ((0, 0), True))
shutil.rmtree(photos / "night3")

# --- freeing space -------------------------------------------------------------------
for n in ("2026-11-01", "2026-11-02", "2026-11-03"):
    write(backedup / n / "p.jpg")
free = [0]
def fake_free():
    free[0] += 1
    return free[0]
cb.purge_backedup_until(backedup, target_free=3, free_fn=fake_free)
check("SD card low: the oldest backed-up nights go first, only until there is room",
      sorted(p.name for p in backedup.iterdir()), ["2026-11-03", "night1", "night2"])
check("photos/ is never purged", (photos / "night1" / "b.jpg").exists(), True)

# --- the interval -----------------------------------------------------------------------
cb.LAST_ATTEMPT = tmp / "last_cloud_upload.txt"
check("first upload is due", cb.attempt_due(60), True)
cb.LAST_ATTEMPT.write_text(str(time.time() - 30 * 60))
check("30 min after: not due at 60", (cb.attempt_due(60), cb.attempt_due(30)), (False, True))

cb.LAST_ATTEMPT.write_text(str(time.time() + 9e6))
check("the clock was set back: due, not waiting for it to catch up", cb.attempt_due(60), True)

# --- the whole upload, through real rclone to a local folder ------------------------------
if shutil.which("rclone"):
    import session
    box = tmp / "box"
    cb.DESKTOP, cb.PHOTOS, cb.BACKEDUP, cb.LOGS = box, box / "photos", box / "photos_backedup", box / "logs"
    cb.STATE_ROOT = box / "state"; cb.STATE_ROOT.mkdir(parents=True)
    cb.LEDGER, cb.STATUS_FILE = cb.STATE_ROOT / "cloud_confirmed.txt", cb.STATE_ROOT / "cloud_status.json"
    cb.LAST_ATTEMPT = cb.STATE_ROOT / "last.txt"
    cb.CLOUD_LOCK, cb.BACKUP_LOCK = str(tmp / "cloud.lock"), str(tmp / "backup.lock")
    cb.RCLONE_CONF_BOOT, cb.RCLONE_CONF = tmp / "boot_rclone.conf", cb.STATE_ROOT / "rclone.conf"
    cb.RCLONE_CONF_BOOT.write_text("[server]\ntype = local\n")
    server = tmp / "server"
    cb.box_mode = lambda: "HI_POW"
    cb.usb_backup_roots = lambda name: []
    cb.safety_bytes = lambda: 0
    session.read_state = lambda path=None: session.WAITING
    write(cb.PHOTOS / "2026-11-05" / "one.jpg", b"1" * 1000)
    write(cb.PHOTOS / "2026-11-05" / "two.jpg", b"2" * 2000)
    write(cb.PHOTOS / "2026-11-05" / "fresh.jpg.part", b"3", age_s=5)
    write(cb.LOGS / "Backup_log.txt", b"log")
    cfg = cb.cloud_config({"cloud_upload": "True", "cloud_service": "rclone_conf", "cloud_bucket": f"server:{server}"})
    code = cb.upload(cfg, "box", now_flag=True)
    up = server / "photos_backup_box" / "2026-11-05"
    check("rclone: uploaded, proven, then moved to photos_backedup",
          (code, sorted(p.name for p in up.iterdir()), sorted(p.name for p in (cb.BACKEDUP / "2026-11-05").iterdir())),
          (0, ["one.jpg", "two.jpg"], ["one.jpg", "two.jpg"]))
    check("rclone: the photo still being written stays in photos/",
          sorted(p.name for p in (cb.PHOTOS / "2026-11-05").iterdir()), ["fresh.jpg.part"])
    check("rclone: logs and a status file uploaded",
          ((server / "logs_box" / "Backup_log.txt").exists(), (server / "status_box.json").exists()), (True, True))

    # --- active_wired in Active, the same way ----------------------------------------
    import threading
    cb.LAST_LOGS = cb.STATE_ROOT / "last_logs.txt"
    cb.box_mode = lambda: "ACTIVE"
    cb.has_network = lambda: True
    cb.low_ram = lambda: False
    state = [session.ACTIVE]
    session.read_state = lambda path=None: state[0]
    real_run = cb.run_rclone
    rounds = []                       # the photos in each rclone copy
    def listed(args):
        return Path(args[args.index("--files-from-raw") + 1]).read_text().split()
    hook = [None]
    copies = []                       # (--transfers, --retries) of each
    def spy(args, env, **kw):
        if args[0] == "copy" and "--files-from-raw" in args:
            rounds.append([os.path.basename(p) for p in listed(args)])
            copies.append(tuple(args[args.index(f) + 1] for f in ("--transfers", "--retries")))
            if hook[0]:
                got = hook[0](args, env, kw)
                if got != "go on":
                    return got
        return real_run(args, env, **kw)
    cb.run_rclone = spy

    def fresh_box(photos=0, **settings):
        global server
        for d in (cb.PHOTOS, cb.BACKEDUP, server):
            shutil.rmtree(d, ignore_errors=True)
        for f in (cb.LEDGER, cb.LAST_LOGS, cb.LAST_ATTEMPT):
            Path(f).unlink(missing_ok=True)
        cb.PHOTOS.mkdir(parents=True)
        for i in range(photos):                # p0 is the newest
            write(cb.PHOTOS / "n1" / f"p{i}.jpg", b"%d" % i * 500, age_s=60 * (i + 1))
        rounds.clear(); copies.clear(); hook[0] = None; state[0] = session.ACTIVE
        return cb.cloud_config(dict({"cloud_upload": "active_wired", "cloud_when": "each_photo", "cloud_service": "rclone_conf",
                                     "cloud_bucket": f"server:{server}"}, **settings))
    def names(folder):
        return sorted(p.name for p in Path(folder).rglob("*") if p.is_file())
    def on_server():
        return names(server / "photos_backup_box")

    cfg = fresh_box(photos=6)
    code = cb.upload(cfg, "box", photo=True)
    check("each photo: newest first, 4 at a time, until none are left",
          (code, rounds, on_server()), (0, [["p0.jpg", "p1.jpg", "p2.jpg", "p3.jpg"], ["p4.jpg", "p5.jpg"]], [f"p{i}.jpg" for i in range(6)]))
    check("each photo: then moved, but the night folder stays while the window is open",
          (names(cb.PHOTOS), names(cb.BACKEDUP), (cb.PHOTOS / "n1").is_dir()), ([], [f"p{i}.jpg" for i in range(6)], True))
    check("each photo: status file and logs go up the first time", ((server / "status_box.json").exists(), (server / "logs_box").exists()), (True, True))
    (server / "status_box.json").unlink()
    write(cb.PHOTOS / "n1" / "q.jpg", b"q", age_s=0)
    cb.upload(cfg, "box", photo=True)
    check("each photo: ...but not again with every photo", ("q.jpg" in on_server(), (server / "status_box.json").exists()), (True, False))

    cfg = fresh_box(photos=6, cloud_delete_after_upload="True")
    def new_photo(args, env, kw):
        if len(rounds) == 1:
            write(cb.PHOTOS / "n1" / "new.jpg", b"new", age_s=0)
        return "go on"
    hook[0] = new_photo
    cb.upload(cfg, "box", photo=True)
    check("a photo taken during a backlog goes in the very next round", rounds[1], ["new.jpg", "p4.jpg", "p5.jpg"])
    check("deleting: uploaded photos are gone from the box, nothing in photos_backedup",
          (names(cb.PHOTOS), names(cb.BACKEDUP), len(on_server())), ([], [], 7))

    cfg = fresh_box(photos=1)
    real_logs_due = cb.box_status_fields
    def late(*a):                     # after the last look for photos, before the lock is dropped
        if len(rounds) == 1:
            write(cb.PHOTOS / "n1" / "late.jpg", b"late", age_s=0)
        return real_logs_due(*a)
    cb.box_status_fields = late
    cb.upload(cfg, "box", photo=True)
    cb.box_status_fields = real_logs_due
    check("a photo taken just as the upload finishes is not missed", on_server(), ["late.jpg", "p0.jpg"])

    cfg = fresh_box(photos=1)
    held = cb.take_lock(cb.CLOUD_LOCK)
    check("only one upload at a time", (cb.upload(cfg, "box", photo=True), rounds), (0, []))
    held.close()

    cfg = fresh_box(photos=9, cloud_delete_after_upload="True")
    hook[0] = lambda args, env, kw: 1
    check("server out of reach: gives up after two rounds, deletes nothing",
          (cb.upload(cfg, "box", photo=True), len(rounds), len(names(cb.PHOTOS))), (1, 2, 9))
    hook[0] = lambda args, env, kw: -9
    check("rclone killed (out of memory): nothing is lost", (cb.upload(cfg, "box", photo=True), len(names(cb.PHOTOS))), (1, 9))
    hook[0] = None
    check("...and it catches up when the connection is back", (cb.upload(cfg, "box", photo=True), len(on_server()), names(cb.PHOTOS)), (0, 9, []))

    cfg = fresh_box(photos=3, cloud_delete_after_upload="True")
    cb.low_ram = lambda: True
    waits = []
    cb.wait_for_camera = lambda *a: waits.append(len(rounds))
    hook[0] = lambda args, env, kw: 1 if listed(args) == ["n1/p0.jpg"] else "go on"
    cb.upload(cfg, "box", photo=True)
    check("1 GB Pi: one at a time, waiting for the camera before each; a bad photo doesn't block the rest",
          (rounds, waits, names(cb.PHOTOS), on_server()), ([["p0.jpg"], ["p1.jpg"], ["p2.jpg"]], [0, 1, 2], ["p0.jpg"], ["p1.jpg", "p2.jpg"]))
    cb.low_ram = lambda: False

    cfg = fresh_box(photos=6)
    def closing(args, env, kw):
        state[0] = session.SHUTTING_DOWN
        return "go on"
    hook[0] = closing
    cb.upload(cfg, "box", photo=True)
    check("the window closes: finishes its round, then makes way for --final", (len(rounds), len(on_server())), (1, 4))
    check("after the window, a normal upload does nothing", (cb.upload(cfg, "box", photo=True), len(rounds)), (0, 1))
    hook[0] = None
    cb.LAST_LOGS.write_text(str(time.time()))
    cb.upload(cfg, "box", final=True)
    check("--final sends the rest, with the logs and status", (len(on_server()), (server / "status_box.json").exists()), (6, True))

    cfg = fresh_box(photos=1)
    state[0] = session.SHUTTING_DOWN
    limit, cb.FINAL_LIMIT_S = cb.FINAL_LIMIT_S, 6
    held = cb.take_lock(cb.CLOUD_LOCK)
    threading.Timer(3, held.close).start()
    t0 = time.monotonic()
    code = cb.upload(cfg, "box", final=True)
    check("--final waits for a running upload, and stays inside its limit", (code, time.monotonic() - t0 < 9), (0, True))
    cb.FINAL_LIMIT_S = limit

    cfg = fresh_box(photos=1)
    cb.has_network = lambda: False
    check("Active with no cable: rclone is never started", (cb.upload(cfg, "box", photo=True), rounds), (0, []))
    cb.has_network = lambda: True

    # batches in Active: the same rounds, started by cloud_interval
    cfg = fresh_box(photos=6, cloud_when="batch_anytime", cloud_interval="30")
    cb.LAST_ATTEMPT.write_text(str(time.time() - 10 * 60))
    check("batches in Active: nothing before the interval is up", (cb.upload(cfg, "box"), rounds), (0, []))
    cb.LAST_ATTEMPT.write_text(str(time.time() - 31 * 60))
    check("batches in Active: then newest first, in rounds, one try each",
          (cb.upload(cfg, "box"), [r[0] for r in rounds], copies, len(on_server())), (0, ["p0.jpg", "p4.jpg"], [("4", "1")] * 2, 6))
    write(cb.PHOTOS / "n1" / "q.jpg", b"q", age_s=0)
    check("batches in Active: the next photo waits for the next batch", (cb.upload(cfg, "box"), "q.jpg" in on_server()), (0, False))
    state[0] = session.SHUTTING_DOWN
    check("batches in Active: --final sends it, whatever the interval", (cb.upload(cfg, "box", final=True), "q.jpg" in on_server()), (0, True))
    cfg = fresh_box(photos=2, cloud_when="batch_anytime")
    cb.low_ram = lambda: True
    cb.upload(cfg, "box")
    check("batches in Active, 1 GB Pi: one at a time during a window", rounds, [["p0.jpg"], ["p1.jpg"]])
    cb.low_ram = lambda: False

    # HI POWER: batches in one go, each_photo in rounds
    cb.box_mode = lambda: "HI_POW"
    for where in ("True", "active_wired"):
        cfg = fresh_box(photos=6, cloud_upload=where, cloud_when="anytime")
        check(f"HI POWER, {where}: a batch goes in one run, with 3 tries",
              (cb.upload(cfg, "box"), len(rounds), copies, len(on_server())), (0, 1, [("4", "3")], 6))
    cfg = fresh_box(photos=2, cloud_upload="hi_power", cloud_when="batch_anytime")
    cb.low_ram, state[0] = (lambda: True), session.WAITING
    cb.upload(cfg, "box")
    check("HI POWER, 1 GB Pi: batch_anytime goes one at a time even between windows (one may open)", copies, [("1", "3")])
    cfg = fresh_box(photos=2, cloud_upload="hi_power", cloud_when="between_windows")
    check("HI POWER: batch_after_window waits for the window to end", (cb.upload(cfg, "box"), rounds), (0, []))
    state[0] = session.WAITING
    cb.upload(cfg, "box")
    check("...then two at a time on a 1 GB Pi", (copies, len(on_server())), ([("2", "3")], 2))
    cb.low_ram = lambda: False
    cfg = fresh_box(photos=6, cloud_upload="hi_power")
    check("HI POWER, each_photo: in rounds", (cb.upload(cfg, "box", photo=True), len(rounds)), (0, 2))
    cfg = fresh_box(photos=1, cloud_upload="hi_power")
    check("--final is for active_wired only", (cb.upload(cfg, "box", final=True), rounds), (0, []))
    cb.box_mode = lambda: "ACTIVE"
    check("hi_power does nothing in Active", (cb.upload(cfg, "box", now_flag=True), rounds), (0, []))

    # what rclone is really started with, using a stand-in for it
    fake = tmp / "bin"; fake.mkdir()
    (fake / "rclone").write_text(f"#!/bin/sh\ncat /proc/self/oom_score_adj > {tmp}/oom\ncat > {tmp}/stdin\n[ \"$1\" = hang ] && exec sleep 60\nexit 0\n")
    (fake / "rclone").chmod(0o755)
    path, os.environ["PATH"] = os.environ["PATH"], f"{fake}:{os.environ['PATH']}"
    code = real_run(["x"], {}, text="hello")
    check("rclone is the first to be killed when memory runs out, and gets its input",
          (code, (tmp / "oom").read_text().strip(), (tmp / "stdin").read_text()), (0, "1000", "hello"))
    t0 = time.monotonic()
    check("a stuck upload is stopped at its limit", (real_run(["hang"], {}, timeout_s=1), time.monotonic() - t0 < 5), (None, True))
    os.environ["PATH"] = path

    # starting it
    started = []
    real_popen, cb.subprocess.Popen = cb.subprocess.Popen, lambda cmd, **kw: started.append(cmd[2:])
    cb.LOG_FILE = cb.LOGS / "Cloud_log.txt"
    state[0] = session.ACTIVE
    def after_photo(where, when, mode, st=session.ACTIVE):
        started.clear(); state[0] = st
        cb.read_settings = lambda path=None: {"cloud_upload": where, "cloud_when": when}
        cb.box_mode = lambda: mode
        return cb.launch_after_photo(), list(started)
    check("after a photo, each_photo starts an upload in every mode cloud_upload runs in",
          [after_photo("active_wired", "each_photo", "ACTIVE"), after_photo("active_wired", "each_photo", "HI_POW"),
           after_photo("hi_power", "each_photo", "HI_POW"), after_photo("active_wired", "batch_after_window", "ACTIVE")], [(True, [["--photo"]])] * 4)
    check("...but not in other modes, with batches, or when it is off",
          [after_photo("active_wired", "each_photo", "DEBUG", session.DEBUG), after_photo("hi_power", "each_photo", "ACTIVE"),
           after_photo("True", "anytime", "HI_POW"), after_photo("active_wired", "batch_anytime", "ACTIVE"), after_photo("off", "each_photo", "ACTIVE")],
          [(False, [])] * 5)
    cb.subprocess.Popen = real_popen
else:
    print("SKIP rclone not installed here (the real upload to a local folder)")

shutil.rmtree(tmp)
if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
