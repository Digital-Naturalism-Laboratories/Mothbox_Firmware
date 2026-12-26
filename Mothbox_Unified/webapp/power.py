#!/usr/bin/python3
"""
power.py -- the web app's Restart and Shut down.

Pulling the power out while the box is writing is how SD cards get corrupted (the Oct 2026 field
failures), so the web app offers a clean way to turn the box off, or restart it, from the phone.

What happens, in order (in a background thread, so the phone gets its page first):
  1. the session state becomes "shutting_down", so cron starts no photo meanwhile (session.py);
  2. every light off (and the Light test's show stopped);
  3. the e-ink shows "SHUT DOWN -- safe to unplug" (with when it wakes up again) or "RESTARTING":
     an e-ink screen stays up with no power, so a box that is off never shows the QR codes;
  4. sync, then `shutdown -h now` / `shutdown -r now` -- what Scheduler.py's own power-off uses.

The same guards as Scheduler.power_off():
  * the first-boot disk unpacking must have finished (cutting it short corrupts the card);
  * a staged bootloader (EEPROM) update turns a shut down into a restart, which finishes it;
  * not while a photo is being taken.

    Power().plan("shutdown") -> dict for the confirm page;  Power().start("shutdown") -> (ok, message)
"""
import os
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

WAKEALARM = "/sys/class/rtc/rtc0/wakealarm"
UPDATE_DISPLAY = "/home/pi/Desktop/Mothbox/UpdateDisplay.py"
ACTIONS = ("restart", "shutdown")
DELAY_S = 3                      # the phone gets its page before the box goes


def wake_alarm(path=WAKEALARM, now=None):
    """The clock chip's wake-up time (epoch seconds) if one is set and still ahead, else None."""
    now = time.time() if now is None else now
    try:
        with open(path) as f:
            text = f.read().strip()
        t = int(text) if text else None
    except (OSError, ValueError):
        return None
    return t if t and t > now else None


def _sbin(name):
    """A tool by its full path: /usr/sbin is not on cron's PATH, which the web app inherits."""
    search = os.pathsep.join([os.environ.get("PATH", ""), "/usr/sbin", "/sbin", "/usr/bin", "/bin"])
    return shutil.which(name, path=search) or f"/usr/sbin/{name}"


def _default_expanding():
    try:
        from firstboot_guard import filesystem_needs_expansion
        return bool(filesystem_needs_expansion())
    except Exception:
        return False


def _default_eeprom_pending():
    try:
        import eeprom_safe
        return bool(eeprom_safe.should_reboot_before_poweroff())
    except Exception:
        return False


def _default_lights_off():
    import mothbox_hw
    mothbox_hw.all_lights_off()


def _default_set_state():
    import session
    session.write_state(session.SHUTTING_DOWN)


def _default_display(title, lines):
    try:
        subprocess.run([sys.executable, UPDATE_DISPLAY, "--message", title, *lines],
                       capture_output=True, timeout=150)
    except Exception as e:
        print(f"[power] could not draw the notice ({e})", flush=True)


def _default_run(cmd):
    return subprocess.run(cmd, capture_output=True, timeout=30)


class Power:
    __test__ = False

    def __init__(self, busy=None, expanding=None, eeprom_pending=None, lights_off=None, set_state=None,
                 display=None, run=None, sleep=time.sleep, delay_s=DELAY_S, wake=wake_alarm, before=None):
        self.busy = busy or (lambda: "")              # "" or why not now (a photo is being taken...)
        self.expanding = expanding or _default_expanding
        self.eeprom_pending = eeprom_pending or _default_eeprom_pending
        self.lights_off = lights_off or _default_lights_off
        self.set_state = set_state or _default_set_state
        self.display = display or _default_display
        self.run = run or _default_run
        self.sleep, self.delay_s, self.wake = sleep, delay_s, wake
        self.before = before                           # e.g. stop the Light test's show
        self.started = None                            # the action under way, once started
        self._lock = threading.Lock()

    def plan(self, action):
        """What pressing it would do: dict(ok, why, action, wake, eeprom)."""
        if action not in ACTIONS:
            return dict(ok=False, why="Unknown action.", action=action, wake=None, eeprom=False)
        if self.started:
            return dict(ok=False, why=f"The box is already {'restarting' if self.started == 'restart' else 'shutting down'}.",
                        action=action, wake=None, eeprom=False)
        if self.expanding():
            return dict(ok=False, why=("The box is still unpacking its disk (its first start after flashing). Cutting "
                                       "that short can ruin the card: wait until the screen shows the status, then try again."),
                        action=action, wake=None, eeprom=False)
        why = self.busy()
        if why:
            return dict(ok=False, why=why, action=action, wake=None, eeprom=False)
        eeprom = action == "shutdown" and self.eeprom_pending()
        return dict(ok=True, why="", action=action, wake=self.wake() if action == "shutdown" else None, eeprom=eeprom)

    def start(self, action):
        """Start it (in the background). Returns (ok, message)."""
        with self._lock:
            p = self.plan(action)
            if not p["ok"]:
                return False, p["why"]
            real = "restart" if p["eeprom"] else action
            self.started = real
        threading.Thread(target=self._go, args=(real, p["wake"]), daemon=True).start()
        if real == "restart" and action == "shutdown":
            return True, ("A bootloader update is waiting, so the box restarts instead to finish it. "
                          "Shut it down again once it is back.")
        return True, "Restarting." if real == "restart" else "Shutting down."

    def _go(self, action, wake):
        self.sleep(self.delay_s)
        for step, fn in (("session state", self.set_state), ("show stop", self.before), ("lights off", self.lights_off)):
            if fn is None:
                continue
            try:
                fn()
            except Exception as e:
                print(f"[power] {step} failed ({e}) -- going on", flush=True)
        if action == "shutdown":
            import display_render
            when = display_render.format_when(wake) if wake else None
            lines = (["Safe to unplug.", "Wakes up by itself", f"at {when}."] if when else
                     ["Safe to unplug.", "Switch the power off and on", "to start it again."])
            self.display("SHUT DOWN", lines)
        else:
            self.display("RESTARTING", ["Back in about a minute."])
        print(f"[power] {action} from the web app", flush=True)
        self.run(["sync"])
        r = self.run([_sbin("shutdown"), "-r" if action == "restart" else "-h", "now"])
        if getattr(r, "returncode", 0) != 0:
            # Still running: say so in the log, and let the person try again.
            print(f"[power] shutdown command failed ({getattr(r, 'stderr', b'')!r})", flush=True)
            self.started = None
