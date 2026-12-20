#!/usr/bin/python3
"""
mothbox_hw.py -- hardware abstraction layer for the unified Mothbox firmware.

One firmware image runs on two builds. Both are a Raspberry Pi 5 with the
Arducam 64MP OwlSight camera; they differ in everything wired to the GPIO:

  Mothbox PRO   custom PCB. Lights are MOSFET channels driven straight from
                GPIO (active HIGH) behind a switchable 12 V rail. Sensors
                (INA219 voltage, LTR-303 light, DS18B20 temperature) and the
                three PCA9555 I/O expanders that read the config DIP switches
                all sit behind a switchable 3.3 V sensor rail.

  Mothbox DIY   Pi 5 + 3-channel relay HAT (relay inputs are active LOW),
                an optional INA260 voltage sensor, an optional e-paper
                display, and two optional jumper pins for OFF / DEBUG mode.

How a board is identified
-------------------------
A Pro PCB carries five I2C chips a DIY never has: three PCA9555 switch
expanders (0x20-0x27), a light sensor (LTR-303 @0x29 on old boards,
LTR-F216A @0x53 on new), and an INA219 @0x40. Finding ANY of them means
"pro". Detection raises the Pro's switched 3.3 V sensor rail (GPIO 27, active
LOW), probes at 0.2 / 1.0 / 2.5 s until evidence appears, then puts the rail
back. On a DIY board GPIO 27 is unconnected and the bus holds nothing but,
optionally, an INA260 (told apart from the INA219 by its TI id) -> "diy".

Board revisions differ in what the rail switches (measured with
scripts/i2c_survey.py, Sept 2026):
    old Pro PCB   expanders ALWAYS powered; light sensor + INA219 behind the rail
    new Pro PCB   all five chips behind the rail
Never assume a chip needs the rail, or that it doesn't.

Scheduler.py runs detect_hardware() at every boot and caches the answer in
<controls>/hardware.txt; every other script just reads the cache, so there is
no I2C traffic per photo. A `hardware` row in mothbox_settings.csv
(auto | pro | diy) overrides detection for unusual builds. If detection cannot
run at all (no smbus2, no /dev/i2c-1) the firmware assumes PRO, the default
product.

Everything that touches a pin lives here, once, so the entry-point scripts
(Attract_On.py, Flash_Off.py, ...) are one-liners and cannot drift apart.
"""
import csv
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

# Control files live on the JOURNALED ext4 root now, not the FAT boot
# partition -- see mothbox_paths.py for why (Oct 2026: FAT corruption bricked
# deployed boxes). Writes go to STATE_ROOT; reads fall back to the old boot
# location so a box upgrading in place keeps its existing values.
try:
    from mothbox_paths import STATE_ROOT as _STATE_ROOT, resolve_read as _resolve_read, ensure_state_dir as _ensure_state_dir
    _ensure_state_dir()
    CONTROL_ROOT = _STATE_ROOT
except Exception:                       # module missing -> old behaviour, still runs
    CONTROL_ROOT = Path("/boot/firmware/mothbox_custom/system/controls")
    def _resolve_read(p):
        return p
HARDWARE_FILE = CONTROL_ROOT / "hardware.txt"
SETTINGS_CSV  = Path("/boot/firmware/mothbox_custom/mothbox_settings.csv")

VALID_HARDWARE = ("pro", "diy")
DEFAULT_HARDWARE = "pro"          # what we assume when we cannot tell

# ---------------------------------------------------------------- pin maps --
PRO = dict(
    CH1=5, CH2=6, CH3=9, CHEXT=22,   # attract light channels, active HIGH
    CHEXT_PCB_BUG_PIN=7,             # early PCBs wired EXT to GPIO7 (SPI CE1) -- driven via pinctrl
    FLASH=19,                        # flash MOSFET, active HIGH
    RAIL_12V=23,                     # 12 V MOSFET Q8 enable, active HIGH (lights)
    RAIL_3V3=27,                     # 3.3 V MOSFET Q11 enable, active LOW (sensors + switch expanders)
)
DIY = dict(
    RELAY_ATTRACT_A=26,              # relay ch1, active LOW
    RELAY_FLASH=20,                  # relay ch2, active LOW
    RELAY_ATTRACT_B=21,              # relay ch3, active LOW
    JUMPER_OFF=16,                   # grounded -> OFF mode
    JUMPER_DEBUG=12,                 # grounded -> DEBUG mode
)

I2C_BUS        = 1
PCA9555_ADDRS  = (0x20, 0x21, 0x22)          # where the switch map expects them
PCA9555_RANGE  = tuple(range(0x20, 0x28))    # every address a PCA9555 can be strapped to
# After raising the sensor rail, probe at each of these delays (seconds,
# cumulative) until Pro evidence appears. Older PCBs bring the rail up slower.
SETTLE_STEPS   = (0.2, 1.0, 2.5)
LTR303_ADDR    = 0x29              # light sensor on old-revision Pro PCBs   (part id reg 0x86 == 0xA0)
LTRF216A_ADDR  = 0x53              # light sensor on new-revision Pro PCBs   (part id reg 0x06 == 0xB1)
INA_ADDR       = 0x40
INA260_MFR_ID  = 0x5449            # "TI", register 0xFE -- the INA219 has no such register

# PCA9555 registers
_REG_IN0, _REG_IN1, _REG_CFG0, _REG_CFG1 = 0x00, 0x01, 0x06, 0x07

# Pro config-switch map: name -> (expander address, pin). Copied from the
# original GetConfigSwitches.py so the switches.txt keys stay identical.
SWITCH_MAP = {
    "Active": (0x20, "P1_0"),
    "Debug":  (0x22, "P0_0"),
    "C1":     (0x22, "P0_6"),   # Party mode
    "U1":     (0x22, "P0_7"),   # Switch-schedule mode
    "h1": (0x21, "P0_7"), "h2": (0x21, "P0_6"), "h3": (0x21, "P0_5"), "h4": (0x21, "P0_4"),
    "h5": (0x21, "P0_3"), "h6": (0x21, "P0_2"), "h7": (0x21, "P0_1"), "h8": (0x21, "P0_0"),
    "h9": (0x21, "P1_7"), "h10": (0x21, "P1_6"), "h11": (0x21, "P1_5"), "h12": (0x21, "P1_4"),
    "h13": (0x21, "P1_3"), "h14": (0x21, "P1_0"), "h15": (0x21, "P1_1"), "h16": (0x21, "P1_2"),
    "h17": (0x20, "P0_6"), "h18": (0x20, "P0_5"), "h19": (0x20, "P0_4"), "h20": (0x20, "P0_3"),
    "h21": (0x20, "P0_2"), "h22": (0x20, "P0_1"), "h23": (0x20, "P0_0"), "h00": (0x20, "P0_7"),
    "d1": (0x20, "P1_7"), "d2": (0x20, "P1_6"), "d3": (0x20, "P1_5"), "d4": (0x20, "P1_4"),
    "d5": (0x20, "P1_3"), "d6": (0x20, "P1_2"), "d0": (0x20, "P1_1"),
    "A1": (0x22, "P0_5"), "A2": (0x22, "P0_4"), "A3": (0x22, "P0_3"),
    "EXT": (0x22, "P0_2"), "HI": (0x22, "P0_1"),
}
SWITCH_NAMES = list(SWITCH_MAP)     # order used when writing switches.txt


# ------------------------------------------------------------- utilities --
def _run(cmd, timeout=10):
    """Run a command, never raise. Returns (returncode, stdout)."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return r.returncode, r.stdout or ""
    except Exception:
        return -1, ""


def _gpio():
    """RPi.GPIO (the rpi-lgpio shim on Pi 5), configured for BCM numbering."""
    import RPi.GPIO as GPIO
    GPIO.setwarnings(False)
    GPIO.setmode(GPIO.BCM)
    return GPIO


def _out_many(pins, high):
    """
    Drive several pins in ONE pinctrl call ("pinctrl set 5,6,9,22 op dh").

    Each `sudo pinctrl` is a fork + exec + PAM stack. attract_on() used to pay
    that six times, and TakePhoto calls it four times per photo -- on a
    thermally throttled Pi that added up to seconds of pure overhead per
    frame, with the flash lit for all of it. Falls back to one call per pin
    if the batched form is rejected.
    """
    pins = [p for p in pins if p is not None]
    if not pins:
        return
    rc, _ = _run(["sudo", "pinctrl", "set", ",".join(str(p) for p in pins),
                  "op", "dh" if high else "dl"])
    if rc != 0:
        for p in pins:
            _out(p, high)


def _out(pin, high):
    """
    Drive a pin as an output at the given level.

    Uses `pinctrl`, which pokes the pad registers directly and takes NO kernel
    line claim. That matters because on the Pi 5 RPi.GPIO is the rpi-lgpio shim
    over the gpio character device, where a claimed line belongs to the
    claiming process until it exits. Scheduler.py lives for the whole session
    and calls into this module (hardware detection), so if it claimed GPIO 27
    every later script needing the sensor rail failed with 'GPIO busy'. The
    codebase already drives GPIO 7 this way. The pad keeps its level after the
    command returns, exactly as it did when the old one-shot scripts exited.

    Falls back to RPi.GPIO (with `initial=` so an active-low relay does not
    glitch) if pinctrl is unavailable.
    """
    rc, _ = _run(["sudo", "pinctrl", "set", str(pin), "op", "dh" if high else "dl"])
    if rc == 0:
        return
    GPIO = _gpio()
    level = GPIO.HIGH if high else GPIO.LOW
    GPIO.setup(pin, GPIO.OUT, initial=level)
    GPIO.output(pin, level)


def _pin_state(pin):
    """
    ("op"|"ip"|other, "hi"|"lo") from pinctrl, without re-claiming the pin
    through RPi.GPIO (which can reset its level). None if pinctrl failed.
    e.g. "19: op dh pn | hi // GPIO19 = output"
    """
    rc, out = _run(["sudo", "pinctrl", "get", str(pin)])
    if rc != 0 or not out:
        return None
    m = re.search(r"^\s*\d+:\s+(\S+).*?\|\s*(hi|lo)\b", out, re.M)
    return (m.group(1), m.group(2)) if m else None


def _driven(pin, high):
    """True only if pinctrl reports the pin is an OUTPUT driven to that level."""
    st = _pin_state(pin)
    return bool(st and st[0] == "op" and st[1] == ("hi" if high else "lo"))


def _swap16(v):
    return ((v & 0xFF) << 8) | (v >> 8)


def _signed16(v):
    return v - 0x10000 if v > 0x7FFF else v


def _read_kv(path):
    out = {}
    try:
        with open(_resolve_read(path)) as f:
            for line in f:
                if "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def _write_kv(path, pairs):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(path) + ".tmp"
    with open(tmp, "w") as f:
        for k, v in pairs.items():
            f.write(f"{k}={v}\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ------------------------------------------------------------- detection --
def settings_override():
    """'pro' / 'diy' if mothbox_settings.csv forces it, else None ('auto')."""
    try:
        with open(SETTINGS_CSV, newline="", encoding="utf-8-sig", errors="replace") as f:
            for row in csv.reader(f):
                if len(row) >= 2 and row[0].strip().lower() == "hardware":
                    v = row[1].strip().lower()
                    return v if v in VALID_HARDWARE else None
    except OSError:
        pass
    return None


def _i2c_open():
    import smbus2
    return smbus2.SMBus(I2C_BUS)


def _probe(bus, addr):
    """
    Is a chip answering at this address?

    Probing I2C has no single safe method -- i2cdetect(8) picks per address and
    warns that a bare "receive byte" can lock up some chips. This used to do
    exactly that (`bus.read_byte(addr)`), and the PCA9555 expanders did not
    reliably answer it: on doblarQuinde (Oct 2026) detection reported
    i2c ['0x29','0x40'] -- no expanders -- while in the SAME boot
    _read_pro_switches() happily did register reads on 0x20-0x22. The chips
    were present; the probe was wrong. The box then read all-zero switches,
    concluded Active=0, and shut itself down on four scheduled wakeups.

    So probe the way the code actually talks to these chips: read register
    0x00, which is a valid readable register on every device the Mothbox has
    (PCA9555 Input Port 0, LTR-303 ALS_CONTR, LTR-F216A MAIN_CTRL,
    INA219/INA260 Configuration). Fall back to the other two methods only if
    that fails, so a chip with an unreadable register 0 is still found.
    """
    for method in (lambda: bus.read_byte_data(addr, 0x00),   # how we really use them
                   lambda: bus.read_byte(addr),              # the old way, as a fallback
                   lambda: bus.write_quick(addr)):           # last resort
        try:
            method()
            return True
        except Exception:
            continue
    return False


def _light_sensor(bus):
    """'ltr-f216a' | 'ltr-303' | 'none', verified by part id like scripts/readLightSensor.py."""
    try:
        if bus.read_byte_data(LTRF216A_ADDR, 0x06) == 0xB1:
            return "ltr-f216a"
    except Exception:
        pass
    try:
        if bus.read_byte_data(LTR303_ADDR, 0x86) == 0xA0:
            return "ltr-303"
    except Exception:
        pass
    return "none"


def _ina260_present(bus):
    try:
        return _swap16(bus.read_word_data(INA_ADDR, 0xFE)) == INA260_MFR_ID
    except Exception:
        return False


def _pro_evidence(bus):
    """
    One probe pass. Returns (found_addresses, evidence) where evidence lists the
    Pro-only chips that answered. ANY of them is proof of a Pro PCB -- a DIY
    build has nothing on I2C except, optionally, an INA260 at 0x40.
    """
    found = [a for a in (*PCA9555_RANGE, LTR303_ADDR, LTRF216A_ADDR, INA_ADDR) if _probe(bus, a)]
    evidence = []
    expanders = [a for a in found if a in PCA9555_RANGE]
    if expanders:
        evidence.append("expanders@" + ",".join(hex(a) for a in expanders))
    light = _light_sensor(bus)
    if light != "none":
        evidence.append(light)
    if INA_ADDR in found and not _ina260_present(bus):
        evidence.append("ina219")          # INA219 has no TI id register; INA260 does
    return found, evidence, light


def detect_hardware(write_cache=True, verbose=True):
    """
    Work out which Mothbox this is. Returns a dict:
      hardware       'pro' | 'diy'
      detected_by    'settings' | 'i2c:<evidence>' | 'i2c-none' | 'fallback-...'
      i2c_found      list of addresses that answered
      voltage_sensor 'ina219' | 'ina260' | 'none'
      light_sensor   'ltr-f216a' (new PCBs) | 'ltr-303' (old PCBs) | 'none'
      settle_s       how long after raising the rail the evidence appeared

    A Pro PCB carries five I2C chips (three switch expanders, a light sensor,
    an INA219); finding ANY of them means Pro. The probe is repeated at
    SETTLE_STEPS after the sensor rail is raised, because older boards bring
    that rail up slowly. Only a bus with nothing but an (optional) INA260 is
    called DIY. If I2C cannot be probed at all, DEFAULT_HARDWARE (pro) wins.
    """
    info = {"hardware": DEFAULT_HARDWARE, "detected_by": "fallback-default",
            "i2c_found": [], "voltage_sensor": "none", "light_sensor": "none",
            "settle_s": None}

    forced = settings_override()

    rail_was_on = None
    bus = None
    try:
        bus = _i2c_open()
    except Exception as e:
        info["detected_by"] = f"fallback-no-i2c ({e.__class__.__name__})"
    if bus is not None:
        try:
            try:
                st = _pin_state(PRO["RAIL_3V3"])
                rail_was_on = bool(st and st[0] == "op" and st[1] == "lo")
                if not rail_was_on:
                    _out(PRO["RAIL_3V3"], False)     # active LOW -> on
            except Exception:
                pass

            found, evidence, light = [], [], "none"
            elapsed = 0.0
            # Always allow the retries. The rail already being up says nothing
            # about whether the bus is ready yet, and a single shot is how a
            # transient miss became a permanent "this is a DIY" verdict.
            for step in SETTLE_STEPS:
                if step > elapsed:
                    time.sleep(step - elapsed)
                    elapsed = step
                found, evidence, light = _pro_evidence(bus)
                if evidence:
                    break
            info["i2c_found"] = found
            info["light_sensor"] = light
            info["settle_s"] = elapsed
            if evidence:
                info["hardware"], info["detected_by"] = "pro", "i2c:" + "+".join(evidence)
            else:
                info["hardware"], info["detected_by"] = "diy", "i2c-none"
            if INA_ADDR in found:
                info["voltage_sensor"] = "ina260" if _ina260_present(bus) else "ina219"
        finally:
            try:
                bus.close()
            except Exception:
                pass
            if rail_was_on is False:
                try:
                    _out(PRO["RAIL_3V3"], True)      # back off
                except Exception:
                    pass

    if forced:
        info["hardware"], info["detected_by"] = forced, "settings"

    info["detected_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    if verbose:
        print(f"[mothbox_hw] hardware={info['hardware']} ({info['detected_by']}) "
              f"i2c={[hex(a) for a in info['i2c_found']] or 'none'} "
              f"voltage_sensor={info['voltage_sensor']} light_sensor={info['light_sensor']} "
              f"settle={info['settle_s']}s")
    if write_cache:
        try:
            _write_kv(HARDWARE_FILE, {
                "hardware": info["hardware"], "detected_by": info["detected_by"],
                "i2c_found": ",".join(hex(a) for a in info["i2c_found"]),
                "voltage_sensor": info["voltage_sensor"],
                "light_sensor": info["light_sensor"],
                "settle_s": info["settle_s"],
                "detected_at": info["detected_at"],
            })
        except Exception as e:
            print(f"[mothbox_hw] could not write {HARDWARE_FILE}: {e}")
    return info


def hardware_info():
    """Cached detection result (dict of strings), detecting if there is no cache."""
    kv = _read_kv(HARDWARE_FILE)
    if kv.get("hardware") in VALID_HARDWARE:
        return kv
    info = detect_hardware(write_cache=True, verbose=False)
    return {k: str(v) for k, v in info.items()}


def get_hardware():
    """'pro' or 'diy'. Cache -> detect -> default. Never raises."""
    try:
        hw = hardware_info().get("hardware")
        return hw if hw in VALID_HARDWARE else DEFAULT_HARDWARE
    except Exception:
        return DEFAULT_HARDWARE


def is_pro():
    return get_hardware() == "pro"


def is_diy():
    return get_hardware() == "diy"


def body_name():
    return "Mothbox Pro" if is_pro() else "Mothbox DIY"


def vertical_flip_default():
    """Camera is mounted upside-down in the DIY enclosure."""
    return 0 if is_pro() else 1


# ------------------------------------------------------------------ rails --
def rail_12v(on):
    """Pro lights rail. No-op on DIY (relays switch the lights directly)."""
    if is_pro():
        _out(PRO["RAIL_12V"], bool(on))


def rail_3v3(on):
    """Pro sensor rail (active LOW). No-op on DIY."""
    if is_pro():
        _out(PRO["RAIL_3V3"], not on)


def rail_3v3_is_on():
    if not is_pro():
        return False
    return _driven(PRO["RAIL_3V3"], high=False)


def flash_is_on():
    """Is the flash currently being driven on? Read via pinctrl, never by re-claiming the pin."""
    if is_pro():
        return _driven(PRO["FLASH"], high=True)
    return _driven(DIY["RELAY_FLASH"], high=False)       # relay: LOW = on


# ----------------------------------------------------------------- lights --
def attract_on():
    if is_pro():
        rail_12v(True)
        _out_many([PRO["CH3"], PRO["CH2"], PRO["CH1"], PRO["CHEXT"],
                   PRO["CHEXT_PCB_BUG_PIN"]], True)
    else:
        _out_many([DIY["RELAY_ATTRACT_A"], DIY["RELAY_ATTRACT_B"]], False)
        # Relay inputs float LOW (= relay ON) before anything drives them, so
        # make the flash relay's OFF state explicit unless the flash is in use.
        if not flash_is_on():
            _out(DIY["RELAY_FLASH"], True)
    print("Attract Lights On")


def attract_off(respect_flash=True):
    """
    Attract lights off. The Pro's 12 V rail is shared with the flash, and on
    the DIY the relay HAT is shared too, so if the flash is on right now it is
    left alone (a photo may be in progress).
    """
    flash_busy = respect_flash and flash_is_on()
    if is_pro():
        _out_many([PRO["CH3"], PRO["CH2"], PRO["CH1"], PRO["CHEXT"],
                   PRO["CHEXT_PCB_BUG_PIN"]], False)
        if flash_busy:
            print("Flash is on -- leaving the shared 12V rail up for it")
        else:
            rail_12v(False)
    else:
        _out_many([DIY["RELAY_ATTRACT_A"], DIY["RELAY_ATTRACT_B"]], True)
        if flash_busy:
            print("Flash is on -- leaving its relay alone")
        else:
            _out(DIY["RELAY_FLASH"], True)
    print("Attract Lights Off")


def attract_channels_off():
    """
    Attract lights off but the Pro's 12 V rail left UP, for a pseudo-global-shutter
    photo: the scene goes dark while the flash (on the same rail) stays ready to fire.
    On the DIY this is attract_off() leaving the flash relay alone.
    """
    if is_pro():
        rail_12v(True)
        _out_many([PRO["CH3"], PRO["CH2"], PRO["CH1"], PRO["CHEXT"],
                   PRO["CHEXT_PCB_BUG_PIN"]], False)
    else:
        _out_many([DIY["RELAY_ATTRACT_A"], DIY["RELAY_ATTRACT_B"]], True)
    print("Attract Lights Off (rail kept up for the flash)")


def pseudo_global_flash_pin():
    """
    The GPIO the flash can be pulsed on for a pseudo-global-shutter photo, or None.
    Only the Pro: its flash is a MOSFET that switches in microseconds. The DIY's flash
    is a mechanical relay (5-15 ms to close, and it bounces), so a 0.8 ms flash is
    impossible there and it takes normal photos.
    """
    return PRO["FLASH"] if is_pro() else None


def flash_on():
    if is_pro():
        _out(PRO["FLASH"], True)
        rail_12v(True)
    else:
        _out(DIY["RELAY_FLASH"], False)


def flash_off():
    if is_pro():
        _out(PRO["FLASH"], False)          # rail stays up for the attract lights
    else:
        _out(DIY["RELAY_FLASH"], True)


def all_lights_off():
    """Everything dark, rails down. Used by DEBUG mode and shutdown paths."""
    if is_pro():
        _out_many([PRO["CH3"], PRO["CH2"], PRO["CH1"], PRO["CHEXT"], PRO["FLASH"],
                   PRO["CHEXT_PCB_BUG_PIN"]], False)
        rail_12v(False)
    else:
        _out_many([DIY["RELAY_ATTRACT_A"], DIY["RELAY_ATTRACT_B"], DIY["RELAY_FLASH"]], True)
    print("All Lights Off")


# --------------------------------------------------- one light at a time --
# The web app's Light test (webapp/light_test.py, Debug mode) switches each light on its own.
# Pro channel -> the A1/A2/A3 marked on the board. NOT in number order -- checked by lighting each one on a
# Pro (Dec 2026): CH3 (GPIO 9) = A1, CH1 (GPIO 5) = A2, CH2 (GPIO 6) = A3. CHEXT = EXT (plus the early-PCB GPIO 7 twin).
_PRO_LIGHTS = (("A1", "Attract A1", ("CH3",)), ("A2", "Attract A2", ("CH1",)), ("A3", "Attract A3", ("CH2",)),
               ("EXT", "External attractor", ("CHEXT", "CHEXT_PCB_BUG_PIN")), ("FLASH", "Photo flash", ("FLASH",)))
_DIY_LIGHTS = (("A", "Attract A", ("RELAY_ATTRACT_A",)), ("B", "Attract B", ("RELAY_ATTRACT_B",)),
               ("FLASH", "Photo flash", ("RELAY_FLASH",)))


def test_lights():
    """[(key, label)] of the lights this board can switch one by one."""
    return [(k, label) for k, label, _ in (_PRO_LIGHTS if is_pro() else _DIY_LIGHTS)]


def _light_pins(key):
    pins, table = (PRO, _PRO_LIGHTS) if is_pro() else (DIY, _DIY_LIGHTS)
    for k, _label, names in table:
        if k == key:
            return [pins[n] for n in names]
    raise ValueError(f"no light called {key!r} on this board")


def light_is_on(key):
    """Is this light being driven on right now? (pinctrl, never by re-claiming the pin)"""
    pin = _light_pins(key)[0]
    return _driven(pin, high=is_pro())                    # Pro MOSFETs: HIGH = on; DIY relays: LOW = on


def light_set(key, on):
    """
    One light on or off. On the Pro the 12 V rail comes up first, and goes down again once
    the last light is off (it feeds all of them). On the DIY the relays switch the lights directly.
    """
    pins = _light_pins(key)
    if is_pro():
        if on:
            rail_12v(True)
            _out_many(pins, True)
        else:
            _out_many(pins, False)
            if not any(light_is_on(k) for k, _ in test_lights() if k != key):
                rail_12v(False)
    else:
        _out_many(pins, not on)
    print(f"{key} {'on' if on else 'off'}")


# ------------------------------------------------------------- party show --
# PARTY mode's light show (Party.py), also the web app's Light test "party" (webapp/light_test.py):
# the flash, then the Mothbeams, then everything, over and over. Switching every light and the
# 12 V rail this often is also a good stress test of the lights and the power supply.
PARTY_STEP_S = 0.2


def party(step_s=PARTY_STEP_S, stop=None, sleep=time.sleep):
    """
    Run the party show until stop() returns True (never, by default: Party mode runs until killed).
    step_s is the pause after each step, or a function returning it (so the speed can change while it
    runs). Every light is off when it returns.
    """
    steps = (flash_on, all_lights_off, attract_on, all_lights_on, all_lights_off)
    try:
        while True:
            for step in steps:
                if stop is not None and stop():
                    return
                step()
                sleep(step_s() if callable(step_s) else step_s)
    finally:
        all_lights_off()


def all_lights_on():
    """Everything lit. Used by PARTY mode."""
    if is_pro():
        rail_12v(True)
        _out_many([PRO["CH3"], PRO["CH2"], PRO["CH1"], PRO["CHEXT"], PRO["FLASH"],
                   PRO["CHEXT_PCB_BUG_PIN"]], True)
    else:
        _out_many([DIY["RELAY_ATTRACT_A"], DIY["RELAY_ATTRACT_B"], DIY["RELAY_FLASH"]], False)
    print("All Lights On")


# ------------------------------------------------------------------ power --
def _read_ina219(bus):
    """Port of scripts/read_Vin.py: calibration 4096, 33 mOhm shunt on the Pro PCB."""
    bus.write_word_data(INA_ADDR, 0x05, _swap16(4096))
    raw_v = _swap16(bus.read_word_data(INA_ADDR, 0x02)) >> 3
    raw_i = _signed16(_swap16(bus.read_word_data(INA_ADDR, 0x04)))
    return raw_v * 0.004, raw_i * 0.0003


def _read_ina260(bus):
    """INA260: bus voltage 1.25 mV/LSB (reg 0x02), current 1.25 mA/LSB signed (reg 0x01)."""
    raw_v = _swap16(bus.read_word_data(INA_ADDR, 0x02))
    raw_i = _signed16(_swap16(bus.read_word_data(INA_ADDR, 0x01)))
    return raw_v * 0.00125, raw_i * 0.00125


def read_power():
    """
    {'voltage_v': float, 'current_a': float, 'sensor': 'ina219'|'ina260'|'none'}
    voltage_v is -1 when nothing could be read. On the Pro this raises the
    sensor rail if needed and restores it afterwards.
    """
    result = {"voltage_v": -1.0, "current_a": 0.0, "sensor": "none"}
    sensor = hardware_info().get("voltage_sensor", "none")
    if sensor == "none":
        sensor = "ina219" if is_pro() else "ina260"   # cache from an older boot; try anyway
    rail_was_on = None
    try:
        if is_pro():
            rail_was_on = rail_3v3_is_on()
            if not rail_was_on:
                rail_3v3(True)
                time.sleep(0.2)
        bus = _i2c_open()
        try:
            v, i = (_read_ina219 if sensor == "ina219" else _read_ina260)(bus)
        finally:
            bus.close()
        result.update(voltage_v=round(v, 3), current_a=round(i, 3), sensor=sensor)
    except Exception as e:
        print(f"[mothbox_hw] voltage read failed ({sensor}): {e}")
    finally:
        if rail_was_on is False:
            try:
                rail_3v3(False)
            except Exception:
                pass
    return result


# ------------------------------------------------------------ light sensor --
def read_lux():
    """
    Ambient light in lux, read now, or None (DIY, no sensor, or a read error).

    Uses the same reader Diagnostics.py logs every session with,
    scripts/readLightSensor.py (LTR-F216A on new Pro PCBs, LTR-303 on old ones), and
    raises the sensor rail first as Diagnostics does, restoring it afterwards. Read it
    with the attract lights OFF, or the sensor measures the Mothbox's own lights.
    Takes about 1 s.
    """
    if not is_pro():
        return None
    rail_was_on = None
    sensor = None
    try:
        rail_was_on = rail_3v3_is_on()
        if not rail_was_on:
            rail_3v3(True)
            time.sleep(0.5)
        import importlib.util
        import sys
        script = Path(__file__).resolve().parent / "scripts" / "readLightSensor.py"
        # It imports ltr303.py (the old-PCB sensor's library) from its own folder.
        if str(script.parent) not in sys.path:
            sys.path.insert(0, str(script.parent))
        spec = importlib.util.spec_from_file_location("readLightSensor", script)
        reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        name, sensor = reader.find_sensor(bus_num=I2C_BUS)
        if sensor is None:
            return None
        time.sleep(0.5)                      # first conversion, as readLightSensor.py waits
        lux = sensor.read_lux()[0]
        return round(float(lux), 3)
    except Exception as e:
        print(f"[mothbox_hw] light sensor read failed: {e}")
        return None
    finally:
        bus = getattr(sensor, "bus", None)
        if bus is not None:
            try:
                bus.close()
            except Exception:
                pass
        if rail_was_on is False:
            try:
                rail_3v3(False)
            except Exception:
                pass


# --------------------------------------------------------------- switches --
def _read_pro_switches(bus):
    ports = {}
    for addr in PCA9555_ADDRS:
        bus.write_byte_data(addr, _REG_CFG0, 0xFF)   # all inputs
        bus.write_byte_data(addr, _REG_CFG1, 0xFF)
        time.sleep(0.02)
        p0 = (~bus.read_byte_data(addr, _REG_IN0)) & 0xFF   # switches pull LOW when on
        p1 = (~bus.read_byte_data(addr, _REG_IN1)) & 0xFF
        ports[addr] = (p0, p1)
    out = {}
    for name, (addr, pin) in SWITCH_MAP.items():
        port, bit = pin.split("_")
        out[name] = (ports[addr][0 if port == "P0" else 1] >> int(bit)) & 1
    return out


def _read_diy_jumpers():
    GPIO = _gpio()
    for pin in (DIY["JUMPER_OFF"], DIY["JUMPER_DEBUG"]):
        GPIO.setup(pin, GPIO.IN, pull_up_down=GPIO.PUD_UP)
    time.sleep(0.05)
    off_grounded   = GPIO.input(DIY["JUMPER_OFF"]) == GPIO.LOW
    debug_grounded = GPIO.input(DIY["JUMPER_DEBUG"]) == GPIO.LOW
    out = {name: 0 for name in SWITCH_NAMES}
    if off_grounded:
        out.update(Active=0, Debug=0)
    elif debug_grounded:
        out.update(Active=1, Debug=1)
    else:
        out.update(Active=1, Debug=0)
    return out


def fail_safe_switches(reason=""):
    """
    What to assume when the switches cannot be trusted: ACTIVE, CSV schedule.

    The box exists to collect data. If we cannot read the DIP switches, the
    only safe assumption is that it should be running -- a box that wrongly
    runs costs some battery, a box that wrongly powers off costs the whole
    night and looks, from outside, exactly like a dead unit.

    Everything except Active is left 0 on purpose. In particular U1=0 forces
    the CSV schedule; trusting a switch schedule we could not read would give
    an empty hour list and the box would never wake again.
    """
    if reason:
        print(f"[mothbox_hw] !! Switches unreadable ({reason}) -- assuming ACTIVE with the CSV "
              f"schedule. NOT powering off on an unreadable switch.")
    out = {name: 0 for name in SWITCH_NAMES}
    out["Active"] = 1
    return out


def _expanders_were_detected():
    """
    Did hardware detection actually see a PCA9555 this boot?

    If it did not, a switch read that appears to succeed cannot be trusted: an
    unpowered or absent expander reads as 0xFF, which inverts to "every switch
    off" -- indistinguishable from a user deliberately switching the box off.
    Oct 2026: doblarQuinde woke correctly at 02:00 and 04:00, read all-zero
    switches, concluded Active=0, and shut straight back down. Its detection
    line said i2c ['0x29','0x40'] on every one of those boots -- no expanders.
    """
    try:
        found = hardware_info().get("i2c_found", "")
        addrs = {a.strip().lower() for a in str(found).split(",") if a.strip()}
        return any(hex(a) in addrs for a in PCA9555_RANGE)
    except Exception:
        return True          # cannot tell -> do not cry wolf


def read_switches():
    """
    Every switch in SWITCH_NAMES -> 0/1.

    Pro: the DIP switches via the three PCA9555 expanders, with the sensor
    rail raised. If the bus read fails, OR the expanders were never seen
    during detection, fall back to fail_safe_switches() (ACTIVE) rather than
    reporting zeros that would be read as "switched off".

    DIY: only Active and Debug exist, from the two jumper pins; everything
    else is 0, which makes the Scheduler fall back to the CSV schedule.
    """
    if not is_pro():
        return _read_diy_jumpers()

    rail_was_on = rail_3v3_is_on()
    if not rail_was_on:
        rail_3v3(True)
        time.sleep(0.5)      # was 0.15s -- give the expanders time to come up
    try:
        try:
            bus = _i2c_open()
        except Exception as e:
            return fail_safe_switches(f"cannot open I2C: {e.__class__.__name__}")
        try:
            last_err = None
            for attempt in (1, 2, 3):
                try:
                    switches = _read_pro_switches(bus)
                    break
                except Exception as e:
                    last_err = e
                    time.sleep(0.4)
            else:
                return fail_safe_switches(f"expanders did not answer after 3 tries: {last_err}")
        finally:
            bus.close()
    finally:
        if not rail_was_on:
            rail_3v3(False)

    # The read "worked", but if detection never saw an expander this boot then
    # all-zeros is far more likely to be a silent bus than a real OFF switch.
    if not any(switches.values()) and not _expanders_were_detected():
        return fail_safe_switches("every switch read 0 and no PCA9555 was detected this boot")
    return switches


if __name__ == "__main__":
    import json
    print(json.dumps(detect_hardware(write_cache=False), indent=1))
