#!/usr/bin/python3
"""
The Logs pages list the files in the logs folder and read only the end of them.
Names from a URL must never reach any other file.

    python3 webapp/tests/test_log_browser.py
"""
import os, sys, shutil, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # Mothbox_Unified/webapp
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(ROOT))                                   # Mothbox_Unified
import log_browser as lb

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

tmp = tempfile.mkdtemp()
d = os.path.join(tmp, "logs"); os.makedirs(d)
def write(name, data, age=0):
    p = os.path.join(d, name)
    open(p, "wb").write(data if isinstance(data, bytes) else data.encode())
    t = time.time() - age; os.utime(p, (t, t))
    return p

write("Scheduler_log.txt", "boot\nmode DEBUG\nall good\n", age=10)
write("TakePhoto_log.txt", "".join(f"line {i:05d}\n" for i in range(20000)), age=5)      # ~220 KB
write("Old.log", "old\n", age=9999)
write("empty.txt", "")
write("binary.log", b"ok line\n\x00\x00\xff\xfebroken\nlast\n")
write(".hidden", "secret")
os.makedirs(os.path.join(d, "subdir"))
os.symlink("/etc/passwd", os.path.join(d, "passwd_link.log"))
L = lb.Logs(d)

names = [f["name"] for f in L.files()]
check("the order is by last write", names[:3], sorted(names[:3], key=lambda n: -os.path.getmtime(os.path.join(d, n))))
check("hidden, symlink and folder are not listed", {".hidden", "passwd_link.log", "subdir"} & set(names), set())
check("the real ones are", set(names), {"Scheduler_log.txt", "TakePhoto_log.txt", "Old.log", "empty.txt", "binary.log"})
check("a missing folder is an empty list", lb.Logs("/nonexistent").files(), [])

# --- names are only compared
for bad in ("../logs/Old.log", "..", "passwd_link.log", ".hidden", "subdir", "Old.log/", "/etc/passwd", os.path.join(d, "Old.log"), "nope"):
    check(f"find({bad!r}) is None", L.find(bad), None)
check("find a real log", L.find("Old.log")["name"], "Old.log")

# --- tail
small = L.tail(L.find("Scheduler_log.txt"))
check("a small file is shown whole", (small["text"], small["cut"], small["total"]), ("boot\nmode DEBUG\nall good\n", False, 25))
big = L.tail(L.find("TakePhoto_log.txt"), 100)
lines = big["text"].splitlines()
check("a big file is cut", (big["cut"], big["total"] > 200_000, big["shown"] <= 100 * 1024), (True, True, True))
check("the cut starts at the start of a line", lines[0].startswith("line "), True)
check("the newest line is last", lines[-1], "line 19999")
check("lines are in order and complete", all(l.startswith("line ") and len(l) == 10 for l in lines), True)
more = L.tail(L.find("TakePhoto_log.txt"), 400)
check("showing earlier gives more", more["shown"] > big["shown"] and more["text"].endswith(big["text"]), True)
check("asking for too much is capped", L.tail(L.find("TakePhoto_log.txt"), 10**9)["kb"], lb.MAX_KB)
check("asking for nothing gives at least 1 KB", L.tail(L.find("TakePhoto_log.txt"), 0)["kb"], 1)
whole = L.tail(L.find("TakePhoto_log.txt"), lb.MAX_KB)
check("a file under the cap is shown whole", (whole["cut"], whole["text"].count("\n")), (False, 20000))
check("an empty file", (L.tail(L.find("empty.txt"))["text"], L.tail(L.find("empty.txt"))["cut"]), ("", False))
b = L.tail(L.find("binary.log"))
check("binary junk is shown without crashing, NULs removed", ("\x00" in b["text"], b["text"].startswith("ok line")), (False, True))
check("show-earlier steps up and stops", (L.more_kb(100), L.more_kb(lb.MAX_KB), L.more_kb(1000)), (400, None, lb.MAX_KB))

shutil.rmtree(tmp, ignore_errors=True)
# --- downloads send exactly the size announced, even while the log grows
import io
sys.path.insert(0, ROOT)
import web_config as wc
class Growing(io.BytesIO):
    """A log someone keeps appending to while it is read."""
    def read(self, n=-1):
        b = super().read(n)
        pos = self.tell(); self.seek(0, 2); self.write(b"more\n" * 10); self.seek(pos)
        return b
src, out = Growing(b"x" * 200_000), io.BytesIO()
check("a growing log: exactly the announced bytes are sent", (wc.copy_exactly(src, out, 200_000), len(out.getvalue())), (200_000, 200_000))
check("a log that shrank: copies what is there and says so", wc.copy_exactly(io.BytesIO(b"abc"), io.BytesIO(), 10), 3)

if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
