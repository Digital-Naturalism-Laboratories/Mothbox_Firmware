#!/usr/bin/python3
"""
log_browser.py -- the data side of the web app's Logs pages.

Lists the files in the logs folder (whatever is there: the cron entries on the image decide the
names) and reads the END of one, because the newest lines are the interesting ones and a log can
be huge (Diagnostics may grow to 200 MB). Whole files are downloaded in chunks by web_config.py.

Safety: as in photo_browser.py, a name from a URL is only compared with what os.scandir()
returns; it is never used to build a path. Symlinks and hidden files are not listed.

    Logs(folder).files() / .find(name) / .tail(item, kb)
"""
import os

LOG_DIR = "/home/pi/Desktop/Mothbox/logs"
DEFAULT_KB = 100                   # about 1000 lines: enough for a boot, light for a phone
MAX_KB = 3200                      # "show earlier" stops here; download the file for more
MORE_FACTOR = 4


class Logs:
    def __init__(self, folder=LOG_DIR):
        self.folder = str(folder)

    def files(self):
        """[{name, size, mtime, path}], most recently written first."""
        out = []
        try:
            with os.scandir(self.folder) as it:
                for e in it:
                    if e.name.startswith("."):
                        continue
                    try:
                        if e.is_symlink() or not e.is_file():
                            continue
                        st = e.stat()
                    except OSError:
                        continue
                    out.append(dict(name=e.name, size=st.st_size, mtime=st.st_mtime, path=e.path))
        except OSError:
            pass
        return sorted(out, key=lambda f: (-f["mtime"], f["name"]))

    def find(self, name):
        for f in self.files():
            if f["name"] == name:
                return f
        return None

    def tail(self, item, kb=DEFAULT_KB):
        """
        The last `kb` KB of a file as text: dict(text, total, shown, cut, kb).
        `cut` is True when earlier lines were left out. The first, probably partial, line of a
        cut read is dropped so the text always starts at the start of a line.
        """
        kb = max(1, min(int(kb), MAX_KB))
        with open(item["path"], "rb") as f:
            total = os.fstat(f.fileno()).st_size
            start = max(0, total - kb * 1024)
            f.seek(start)
            data = f.read(total - start)
        if start > 0:
            nl = data.find(b"\n")
            data = data[nl + 1:] if nl != -1 else b""
        text = data.decode("utf-8", "replace").replace("\x00", "")
        return dict(text=text, total=total, shown=len(data), cut=start > 0, kb=kb)

    def more_kb(self, kb):
        """The next 'show earlier' size, or None when already at the limit."""
        return None if kb >= MAX_KB else min(kb * MORE_FACTOR, MAX_KB)


if __name__ == "__main__":
    import sys
    L = Logs(sys.argv[1] if len(sys.argv) > 1 else LOG_DIR)
    for f in L.files():
        print(f"{f['size']:>10}  {f['name']}")
