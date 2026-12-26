#!/usr/bin/python3
"""
photo_browser.py -- the data side of the web app's Photos pages.

The camera saves  photos/<name>_<YYYY-MM-DD>/<name>_<timestamp>[_HDRn].jpg  (also .png/.bmp),
and the backup moves finished nights to photos_backedup/. Both are browsed as one list.

Safety: a name from a URL is never used to build a path. It is only compared with what
os.listdir() really returns, so "..", slashes, symlinks and made-up names cannot reach
anything else.

Thumbnails (200 px) and previews (1600 px) are made on demand and cached on the ext4 state
folder, keyed by file name + modification time + size. JPEGs are decoded at reduced size
(PIL draft mode), so even a 64 MP photo takes a fraction of a second. PNG/BMP of that size
would need a lot of RAM and time, so they get no thumbnail past MAX_DECODE_MB.

    Photos(roots, cache_dir).nights() / .photos(night) / .find(night, name) / .image(item, "thumb")
"""
import hashlib
import os
import re
import threading
import time

THUMB_PX, PREVIEW_PX = 200, 1600
SIZES = {"thumb": (THUMB_PX, 65), "view": (PREVIEW_PX, 80)}      # name -> (longest side, JPEG quality)
EXTENSIONS = (".jpg", ".jpeg", ".png", ".bmp")
MAX_DECODE_MB = 60                 # a PNG/BMP bigger than this gets no thumbnail (JPEGs are always fine)
CACHE_MAX_FILES = 3000             # prune down to 80 % of this
AT_ONCE = {"thumb": 2, "view": 1}  # made at the same time. A 1600 px preview decodes a 64 MP JPEG at half size
                                   # (~48 MB): one at a time on a 1 GB Pi, the camera is more important
LISTING_MAX_AGE_S = 30             # a night's file list is re-read when its folder changes, or after this
TIME_IN_NAME = re.compile(r"T(\d\d)-(\d\d)-(\d\d)")
HDR_IN_NAME = re.compile(r"_(HDR\d+)\.[A-Za-z]+$")
DATE_IN_NIGHT = re.compile(r"(\d{4}-\d\d-\d\d)$")


def _real_files(folder):
    """[(name, size, mtime)] of the image files in a folder (never symlinks)."""
    out = []
    try:
        with os.scandir(folder) as it:
            for e in it:
                if e.name.startswith(".") or not e.name.lower().endswith(EXTENSIONS):
                    continue
                try:
                    if e.is_symlink() or not e.is_file():
                        continue
                    st = e.stat()
                except OSError:
                    continue
                out.append((e.name, st.st_size, st.st_mtime))
    except OSError:
        pass
    return out


def night_sort_key(name):
    """Newest first: by the date at the end of the folder name, whatever the box was called then."""
    m = DATE_IN_NIGHT.search(name)
    return (m.group(1) if m else "", name)


def caption(name):
    """'21:30:00 HDR1' from a photo's file name, or the name itself if it has no timestamp."""
    m = TIME_IN_NAME.search(name)
    if not m:
        return name
    h = HDR_IN_NAME.search(name)
    return f"{m.group(1)}:{m.group(2)}:{m.group(3)}" + (f" {h.group(1)}" if h else "")


def format_size(n):
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{max(1, n // 1000)} KB"


class Photos:
    def __init__(self, roots, cache_dir):
        self.roots = [str(r) for r in roots]
        self.cache_dir = str(cache_dir)
        self._busy = {kind: threading.Semaphore(n) for kind, n in AT_ONCE.items()}
        self._listings = {}                # night folder path -> (mtime_ns, read at, files)
        self._listing_lock = threading.Lock()
        self.clock = time.monotonic

    # ---- what is there
    def _night_dirs(self):
        """{night name: [folder paths]} -- the same night can be in photos/ and photos_backedup/."""
        found = {}
        for root in self.roots:
            try:
                with os.scandir(root) as it:
                    for e in it:
                        if not e.name.startswith(".") and e.is_dir(follow_symlinks=False):
                            found.setdefault(e.name, []).append(e.path)
            except OSError:
                continue
        return found

    def nights(self):
        """[(night name, photo count)], newest night first. Empty folders are left out."""
        out = []
        for name, dirs in self._night_dirs().items():
            n = len({f[0] for d in dirs for f in self._files(d)})
            if n:
                out.append((name, n))
        return sorted(out, key=lambda t: night_sort_key(t[0]), reverse=True)

    def _files(self, folder):
        """
        _real_files(folder), remembered. A night's grid asks for hundreds of thumbnails, and
        each one is looked up in the listing: re-reading a folder of thousands of photos for
        every one of them was the slow part. The list is read again when the folder changes
        (a photo added or removed changes its mtime) or after LISTING_MAX_AGE_S.
        """
        try:
            mtime = os.stat(folder).st_mtime_ns
        except OSError:
            return []
        now = self.clock()
        with self._listing_lock:
            hit = self._listings.get(folder)
            if hit and hit[0] == mtime and now - hit[1] < LISTING_MAX_AGE_S:
                return hit[2]
        files = _real_files(folder)
        with self._listing_lock:
            self._listings[folder] = (mtime, now, files)
        return files

    def photos(self, night):
        """[{name, size, mtime}] of one night, newest first; None if there is no such night."""
        dirs = self._night_dirs().get(night)
        if dirs is None:
            return None
        files = {}
        for d in dirs:
            for name, size, mtime in self._files(d):
                files[name] = dict(name=name, size=size, mtime=mtime, path=os.path.join(d, name))
        return sorted(files.values(), key=lambda p: p["name"], reverse=True)

    def find(self, night, name):
        """The photo (as in photos()) or None. `night` and `name` must match a real listing exactly."""
        items = self.photos(night)
        for p in items or []:
            if p["name"] == name:
                # The listing may be a few seconds old: a file rewritten in place (no change to
                # its folder) must still get a fresh size and time, so its thumbnail is remade.
                try:
                    st = os.stat(p["path"], follow_symlinks=False)
                except OSError:
                    return None
                return dict(p, size=st.st_size, mtime=st.st_mtime)
        return None

    # ---- thumbnails and previews
    def _cache_path(self, item, kind):
        key = f"{item['path']}|{item['mtime']}|{item['size']}|{kind}"
        return os.path.join(self.cache_dir, hashlib.sha1(key.encode()).hexdigest()[:24] + f"_{kind}.jpg")

    def image(self, item, kind):
        """Path of the cached JPEG (made now if needed) for kind 'thumb' or 'view'; None if it can't be made."""
        if kind not in SIZES:
            return None
        dst = self._cache_path(item, kind)
        if os.path.exists(dst):
            os.utime(dst, None)                                  # recently used: survives pruning
            return dst
        if not item["name"].lower().endswith((".jpg", ".jpeg")) and item["size"] > MAX_DECODE_MB * 1e6:
            return None
        with self._busy[kind]:
            if os.path.exists(dst):                              # another request made it while we waited
                return dst
            try:
                self._make(item["path"], dst, *SIZES[kind])
            except Exception as e:                               # half-written photo, odd file: no thumbnail, try later
                print(f"[photo_browser] no {kind} for {item['name']}: {e}", flush=True)
                return None
        self._prune()
        return dst

    def _make(self, src, dst, px, quality):
        from PIL import Image, ImageOps
        os.makedirs(self.cache_dir, exist_ok=True)
        with Image.open(src) as im:
            im.draft("RGB", (px * 2, px * 2))                    # JPEG only: decode at 1/2, 1/4 or 1/8 size
            im = ImageOps.exif_transpose(im)
            im.thumbnail((px, px))
            tmp = f"{dst}.{threading.get_ident()}.tmp"
            im.convert("RGB").save(tmp, "JPEG", quality=quality)
        os.replace(tmp, dst)

    def _prune(self):
        try:
            names = [os.path.join(self.cache_dir, n) for n in os.listdir(self.cache_dir) if n.endswith(".jpg")]
            if len(names) <= CACHE_MAX_FILES:
                return
            names.sort(key=lambda p: os.path.getmtime(p))
            for p in names[: len(names) - int(CACHE_MAX_FILES * 0.8)]:
                os.remove(p)
        except OSError:
            pass


if __name__ == "__main__":
    import sys
    roots = sys.argv[1:] or ["/home/pi/Desktop/Mothbox/photos", "/home/pi/Desktop/Mothbox/photos_backedup"]
    for n, c in Photos(roots, "/tmp/mothbox_thumbs").nights():
        print(f"{n}  {c} photos")
