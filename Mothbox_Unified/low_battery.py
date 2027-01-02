#!/usr/bin/python3
"""
low_battery.py -- optional: turn the Mothbox off before it over-discharges its battery.

OFF by default. It is for a box wired straight to a battery that has no protection of its own (a car
battery, a bare pack), instead of an external charge controller. Three rows in mothbox_settings.csv:

    bat_shutoff        True / False (default False)
    bat_shutoffVolts   below this the box shuts down gracefully (default 9.0)
    bat_restartVolts   ...and runs again only once the battery is back up to this (default 10.5)

9.0 / 10.5 suit a "12 V" lithium-ion pack (3 cells). A 12 V lead-acid (car) battery is already ruined
well above 9 V: about 11.8 / 12.4 there.

Why two voltages: a battery springs back when the load goes away. With one number the box would
switch off, see a "recovered" battery at its next wake-up, and drain it a little more every time.

HOW IT WORKS (Scheduler.py)
  At boot, in ACTIVE and HI POWER, before wifi, camera or lights: read the voltage. Below the limit
  -- or still below the restart voltage after an earlier shutoff -- the box goes straight back to
  sleep until the next scheduled window, where it looks again.
  In a session: a reading about once a minute, never while a photo is being taken. Three low ones in
  a row (so a moment of sag can't do it) end the session the normal way: lights off, final backup,
  wake alarm, power off.
  DEBUG and PARTY are never shut off: a person is standing there, and a wrong number in the settings
  must be fixable from the web app.

When the voltage can't be read (a DIY without a sensor) or isn't a battery's (the Pi powered over
USB-C reads next to nothing), the box carries on as if this were off: a broken sensor must never cost
a deployment its photos. A missing sensor is shown on the display.

State: low_battery.txt in the state folder (latched, volts, restart, problem), on the SD card's ext4,
so a shutoff is remembered with the power gone.

    python3 low_battery.py        # by hand: what the box reads and would do (changes nothing)
"""
import collections
import os
import time

STATE_FILE = "low_battery.txt"

DEFAULT_SHUTOFF_V = 9.0
DEFAULT_RESTART_V = 10.5
MIN_V, MAX_V = 6.0, 30.0    # limits a setting may have; a reading under MIN_V is not the battery input
MIN_GAP_V = 0.5             # restart is always at least this far above shutoff

CHECK_EVERY_S = 60          # in a session
LOW_READS = 3               # low readings in a row before the box goes off
MAX_BUSY_SKIPS = 10         # a photo in progress postpones a reading, but not for ever

OK, LOW, NO_READING, NOT_BATTERY = "ok", "low", "no_reading", "not_battery"

Config = collections.namedtuple("Config", "enabled off_v on_v notes")


def _volts(value, default, name, notes):
    try:
        v = float(str(value).strip())
    except (TypeError, ValueError):
        v = None
    if v is None or not MIN_V <= v <= MAX_V:             # also catches nan
        if value is not None:
            notes.append(f"{name} '{value}' is not a voltage between {MIN_V:g} and {MAX_V:g} -- using {default:g}")
        return default
    return v


def config(settings):
    """Config from the settings dict. Anything missing or unreadable falls back to its default (off)."""
    settings = settings or {}
    notes = []
    enabled = str(settings.get("bat_shutoff", "")).strip().lower() in ("true", "1", "yes", "on")
    off_v = _volts(settings.get("bat_shutoffVolts"), DEFAULT_SHUTOFF_V, "bat_shutoffVolts", notes)
    on_v = _volts(settings.get("bat_restartVolts"), max(DEFAULT_RESTART_V, off_v + MIN_GAP_V),
                  "bat_restartVolts", notes)
    if on_v < off_v + MIN_GAP_V:
        notes.append(f"bat_restartVolts {on_v:g} has to be above bat_shutoffVolts {off_v:g} "
                     f"-- using {off_v + MIN_GAP_V:g}")
        on_v = off_v + MIN_GAP_V
    return Config(enabled, off_v, on_v, notes)


def judge(volts, cfg, latched):
    """ok | low | no_reading | not_battery. `latched`: the box went off for this, and isn't back up yet."""
    if volts is None or volts < 0:
        return NO_READING
    if volts < MIN_V:
        return NOT_BATTERY
    return LOW if volts < (cfg.on_v if latched else cfg.off_v) else OK


def read_volts(reads=3, gap_s=0.5, read_power=None, sleep=time.sleep):
    """The middle one of a few readings, or None if there is no reading."""
    if read_power is None:
        import mothbox_hw
        read_power = mothbox_hw.read_power
    got = []
    for i in range(reads):
        if i:
            sleep(gap_s)
        try:
            v = float(read_power().get("voltage_v", -1))
        except Exception:
            continue
        if v >= 0:
            got.append(v)
    return sorted(got)[len(got) // 2] if got else None


# ------------------------------------------------------------------ the state file

def read_state(state_dir):
    out = {}
    try:
        with open(os.path.join(str(state_dir), STATE_FILE)) as f:
            for line in f:
                if "=" in line:
                    k, v = line.strip().split("=", 1)
                    out[k] = v
    except OSError:
        pass
    return out


def is_latched(state_dir):
    return read_state(state_dir).get("latched") == "1"


def write_state(state_dir, latched, volts, cfg, problem=""):
    """Only when something changed that matters (not for every new reading): this is an SD card."""
    old = read_state(state_dir)
    new = dict(latched="1" if latched else "0", volts="" if volts is None else f"{volts:.2f}",
               restart=f"{cfg.on_v:g}", problem=problem)
    if old and all(old.get(k) == new[k] for k in ("latched", "restart", "problem")):
        return
    path = os.path.join(str(state_dir), STATE_FILE)
    with open(path + ".tmp", "w") as f:
        f.write("".join(f"{k}={v}\n" for k, v in new.items()))
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".tmp", path)


def clear_state(state_dir):
    """The setting is off: forget an old shutoff."""
    try:
        os.remove(os.path.join(str(state_dir), STATE_FILE))
    except OSError:
        pass


def display_alerts(state_dir):
    """For the display's alert bar and the Status page."""
    st = read_state(state_dir)
    if st.get("latched") == "1":
        return [f"LOW BATTERY: OFF UNTIL {st.get('restart', '?')}V"]
    return ["NO VOLTAGE SENSOR"] if st.get("problem") == NO_READING else []


# ------------------------------------------------------------------ the two checks

def boot_check(state_dir, cfg, may_shut_off=True, volts=None, read=read_volts, log=print):
    """
    At boot. True if the box should go straight back to sleep. Remembers (latches) a shutoff, and
    forgets it once the battery is back up. may_shut_off=False (DEBUG, PARTY): never start one.
    """
    for note in cfg.notes if cfg.enabled else ():
        log(f"Low battery shutoff: {note}")
    if not cfg.enabled:
        clear_state(state_dir)
        return False
    was = is_latched(state_dir)
    volts = read() if volts is None else volts
    verdict = judge(volts, cfg, was)
    if verdict == NO_READING:
        log("Low battery shutoff is ON, but this box has no working voltage sensor -- "
            "it CANNOT protect the battery. Carrying on without it.")
        write_state(state_dir, False, None, cfg, NO_READING)
        return False
    if verdict == NOT_BATTERY:
        log(f"Low battery shutoff: {volts:.2f} V is not a battery (powered over USB-C?) -- ignored.")
        write_state(state_dir, was, volts, cfg)
        return False
    if verdict == OK:
        log(f"Battery {volts:.2f} V: fine" + (" again after a low battery shutoff." if was else ".")
            + f" (off below {cfg.off_v:g} V, back on at {cfg.on_v:g} V)")
        write_state(state_dir, False, volts, cfg)
        return False
    if not may_shut_off:
        log(f"Battery {volts:.2f} V is low, but this mode is never shut off.")
        write_state(state_dir, was, volts, cfg)
        return False
    log(f"Battery {volts:.2f} V is " + (f"not back up to {cfg.on_v:g} V yet" if was else f"below {cfg.off_v:g} V")
        + " -- going back to sleep.")
    write_state(state_dir, True, volts, cfg)
    return True


class Watch:
    """In a session: call it on every pass of the loop; True once the box has to go off."""

    def __init__(self, state_dir, cfg, read=lambda: read_volts(reads=1), photo_running=lambda: False,
                 now=time.time, log=print):
        self.state_dir, self.cfg = state_dir, cfg
        self.read, self.photo_running, self.now, self.log = read, photo_running, now, log
        self.last = now()           # boot_check has just looked
        self.low = 0
        self.skips = 0

    def __call__(self):
        t = self.now()
        # (a clock that was set back must not stop the checks)
        if not self.cfg.enabled or 0 <= t - self.last < CHECK_EVERY_S:
            return False
        if self.skips < MAX_BUSY_SKIPS and self.photo_running():
            self.skips += 1         # the flash pulls the voltage down, and it shares the sensor's power rail
            return False
        self.last, self.skips = t, 0
        volts = self.read()
        if judge(volts, self.cfg, latched=False) != LOW:
            self.low = 0
            return False
        self.low += 1
        self.log(f"Battery {volts:.2f} V, below {self.cfg.off_v:g} V ({self.low} of {LOW_READS})")
        if self.low < LOW_READS:
            return False
        write_state(self.state_dir, True, volts, self.cfg)
        return True


if __name__ == "__main__":
    import box_info
    _cfg = config(box_info.read_settings())
    _v = read_volts()
    _latched = is_latched(box_info.STATE_DIR)
    for _n in _cfg.notes:
        print(_n)
    print(f"Low battery shutoff: {'ON' if _cfg.enabled else 'off'} "
          f"(off below {_cfg.off_v:g} V, back on at {_cfg.on_v:g} V)")
    print(f"Battery now: {'no reading' if _v is None else f'{_v:.2f} V'} -> {judge(_v, _cfg, _latched)}"
          + ("  (waiting for the restart voltage)" if _latched else ""))
