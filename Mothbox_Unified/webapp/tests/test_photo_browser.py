#!/usr/bin/python3
"""
The Photos pages list nightly folders, make small cached thumbnails, and must never
hand out anything but the camera's own image files.

    python3 webapp/tests/test_photo_browser.py
"""
import os, sys, shutil, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # Mothbox_Unified/webapp
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(ROOT))                                   # Mothbox_Unified
import photo_browser as pb
from PIL import Image

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

tmp = tempfile.mkdtemp()
fresh, old, cache = (os.path.join(tmp, d) for d in ("photos", "photos_backedup", "cache"))

def photo(root, night, name, size=(800, 600), fmt="JPEG"):
    d = os.path.join(root, night); os.makedirs(d, exist_ok=True)
    Image.new("RGB", size, (200, 120, 40)).save(os.path.join(d, name), fmt)
    return os.path.join(d, name)

N1, N2, N3 = "luna_2025-06-09", "luna_2025-06-10", "oldname_2025-06-08"
photo(fresh, N2, "luna_2025-06-10T21-30-00-05-00.jpg")
photo(fresh, N2, "luna_2025-06-10T21-31-00-05-00_HDR0.jpg")
photo(fresh, N2, "luna_2025-06-10T21-31-00-05-00_HDR1.jpg")
photo(old, N1, "luna_2025-06-09T22-00-00-05-00.jpg")
photo(fresh, N1, "luna_2025-06-09T23-00-00-05-00.png", fmt="PNG")     # same night in both folders
photo(old, N3, "oldname_2025-06-08T20-00-00-05-00.jpg")
os.makedirs(os.path.join(fresh, "luna_2025-06-11"))                  # an empty night
open(os.path.join(fresh, N2, "notes.txt"), "w").write("hi")          # not a photo
open(os.path.join(fresh, N2, ".hidden.jpg"), "w").write("x")
os.symlink("/etc/passwd", os.path.join(fresh, N2, "link.jpg"))       # a symlink is never listed
P = pb.Photos([fresh, old], cache)

check("nights: newest first by date (even across box names), empty ones left out, folders merged",
      P.nights(), [(N2, 3), (N1, 2), (N3, 1)])
names = [p["name"] for p in P.photos(N2)]
check("photos: newest first, only real image files", names, [
      "luna_2025-06-10T21-31-00-05-00_HDR1.jpg", "luna_2025-06-10T21-31-00-05-00_HDR0.jpg", "luna_2025-06-10T21-30-00-05-00.jpg"])
check("a night in both folders lists both photos", len(P.photos(N1)), 2)
check("no such night", P.photos("nope"), None)

# --- names from a URL are only compared, never used as paths
for night, name in ((N2, "../photos_backedup/%s/oldname_2025-06-08T20-00-00-05-00.jpg" % N3), ("..", "x.jpg"), (N2, "link.jpg"),
                    (N2, ".hidden.jpg"), (N2, "notes.txt"), (N2 + "/", names[0]), (f"{fresh}/{N2}", names[0]), (N2, "/etc/passwd")):
    check(f"find({night!r}, {name!r}) is None", P.find(night, name), None)
p = P.find(N2, names[0])
check("find a real photo", (p["name"], os.path.isfile(p["path"])), (names[0], True))

# --- captions and sizes
check("caption", pb.caption("luna_2025-06-10T21-31-00-05-00_HDR1.jpg"), "21:31:00 HDR1")
check("caption without HDR", pb.caption("luna_2025-06-10T21-30-00-05-00.jpg"), "21:30:00")
check("caption of an odd name", pb.caption("IMG_0001.jpg"), "IMG_0001.jpg")
check("size MB", pb.format_size(12_300_000), "12.3 MB")
check("size KB", pb.format_size(4200), "4 KB")

# --- thumbnails
t = P.image(p, "thumb")
check("thumbnail made, small, a JPEG", (os.path.isfile(t), max(Image.open(t).size) <= 200, Image.open(t).format), (True, True, "JPEG"))
m = os.path.getmtime(t)
check("same file again is the cached one", P.image(p, "thumb"), t)
big = photo(fresh, N2, "luna_2025-06-10T22-00-00-05-00.jpg", size=(4000, 3000))
pv = P.image(P.find(N2, "luna_2025-06-10T22-00-00-05-00.jpg"), "view")
check("preview is at most 1600 px and keeps the shape", (max(Image.open(pv).size) <= 1600, round(Image.open(pv).size[0] / Image.open(pv).size[1], 2)), (True, 1.33))
check("PNG gets a thumbnail too", P.image(P.find(N1, "luna_2025-06-09T23-00-00-05-00.png"), "thumb") is not None, True)
check("unknown size is refused", P.image(p, "huge"), None)
# a changed photo (same name, new content) must not show the old thumbnail
time.sleep(0.01); Image.new("RGB", (800, 600), (0, 0, 255)).save(p["path"], "JPEG"); os.utime(p["path"], (time.time() + 5,) * 2)
t2 = P.image(P.find(N2, names[0]), "thumb")
check("a replaced photo gets a new thumbnail", t2 != t, True)
check("..showing the new picture", Image.open(t2).getpixel((10, 10))[2] > 200, True)
# a broken photo gives no thumbnail, not an exception
bad = os.path.join(fresh, N2, "luna_2025-06-10T23-00-00-05-00.jpg"); open(bad, "wb").write(b"not a jpeg")
check("a broken photo gives None", P.image(P.find(N2, os.path.basename(bad)), "thumb"), None)
check("no stray .tmp in the cache", [f for f in os.listdir(cache) if f.endswith(".tmp")], [])

# --- the cache stays bounded
pb.CACHE_MAX_FILES = 10
for i in range(15):
    photo(fresh, "x_2025-01-01", f"x_2025-01-01T00-00-{i:02d}-05-00.jpg", size=(50, 50))
for q in P.photos("x_2025-01-01"):
    P.image(q, "thumb")
check("cache pruned to the limit", len(os.listdir(cache)) <= 10, True)
check("an empty roots list is fine", pb.Photos(["/nonexistent"], cache).nights(), [])

# --- a night's file list is read once, not once per thumbnail
L_root = os.path.join(tmp, "listing"); night_dir = os.path.join(L_root, "box_2026-12-16"); os.makedirs(night_dir)
for i in range(3):
    Image.new("RGB", (40, 30)).save(os.path.join(night_dir, f"box_2026_12_16__21_0{i}_00.jpg"))
LP = pb.Photos([L_root], os.path.join(tmp, "lcache"))
reads = []
real = pb._real_files
pb._real_files = lambda d: reads.append(d) or real(d)
try:
    for i in range(3):
        LP.find("box_2026-12-16", f"box_2026_12_16__21_0{i}_00.jpg")
    check("three lookups in one night read the folder once", len(reads), 1)
    time.sleep(0.02)
    Image.new("RGB", (40, 30)).save(os.path.join(night_dir, "box_2026_12_16__21_09_00.jpg"))
    os.utime(night_dir, ns=(time.time_ns(), time.time_ns() + 10**9))       # some filesystems keep coarse mtimes
    check("a new photo is seen at once (the folder changed)",
          LP.find("box_2026-12-16", "box_2026_12_16__21_09_00.jpg") is not None and len(reads) == 2, True)
    LP.clock = lambda: time.monotonic() + pb.LISTING_MAX_AGE_S + 1
    LP.find("box_2026-12-16", "box_2026_12_16__21_00_00.jpg")
    check("an old listing is read again", len(reads), 3)
finally:
    pb._real_files = real
check("one full-size preview at a time, two thumbnails", (pb.AT_ONCE["view"], pb.AT_ONCE["thumb"]), (1, 2))

shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
