#!/usr/bin/python3
"""
net_info.py -- how can a phone or laptop reach this Mothbox right now?

Used by the e-ink display (footer) and the web app's home page. It never
assumes which role the wifi radio has: wlan0 may be a CLIENT of a known network
or the box's own HOTSPOT (the AccessPopup NetworkManager profile), and eth0 may
be plugged in as well. See webapp/README.md for the priority decision (wifi client
first, hotspot as the fallback).

Pure parsing functions are separate from the commands that feed them so the
tests can use canned output.
"""
import os
import re
import subprocess
import sys
import unicodedata

PORT_FILE = "/run/mothbox_web_port"   # written by webapp/web_config.py while it runs; /run is cleared at boot
HOTSPOT_PROFILE = "AccessPopup"     # NetworkManager profile name of the box's own hotspot
INTERFACES = ("eth0", "wlan0")      # wired first: it is the more reliable way in


def parse_nmcli_devices(text):
    """
    `nmcli -t -f DEVICE,TYPE,STATE,CONNECTION dev` -> {device: (state, connection)}.
    Only ethernet and wifi devices, only the ones that are connected.
    """
    out = {}
    for line in (text or "").splitlines():
        parts = line.split(":")
        if len(parts) < 4:
            continue
        dev, typ, state = parts[0], parts[1], parts[2]
        conn = ":".join(parts[3:])           # a profile name may contain ':' (escaped as '\:')
        conn = conn.replace("\\:", ":")
        if typ in ("ethernet", "wifi") and state == "connected":
            out[dev] = (state, conn)
    return out


def parse_ip_addrs(text):
    """`ip -4 -o addr show` -> {device: first IPv4 address} (loopback ignored)."""
    out = {}
    for line in (text or "").splitlines():
        parts = line.split()
        # "2: wlan0    inet 192.168.1.5/24 brd ... scope global ..."
        if len(parts) < 4 or parts[2] != "inet":
            continue
        dev, addr = parts[1], parts[3].split("/")[0]
        if dev == "lo" or addr.startswith("127."):
            continue
        out.setdefault(dev, addr)
    return out


def build_links(devices, addrs):
    """
    Combine the two parses into a list of dicts, one per reachable interface:
      {"iface": "wlan0", "kind": "wifi"|"hotspot"|"wired", "name": SSID/profile, "ip": "1.2.3.4"}
    An interface with no address yet is left out.
    """
    links = []
    for dev in INTERFACES:
        ip = addrs.get(dev)
        if not ip:
            continue
        _state, conn = devices.get(dev, ("", ""))
        if dev == "eth0":
            kind, name = "wired", "LAN"
        elif conn == HOTSPOT_PROFILE:
            kind, name = "hotspot", conn
        else:
            kind, name = "wifi", conn
        links.append({"iface": dev, "kind": kind, "name": name, "ip": ip})
    return links


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return ""


def get_links():
    """Live view of the box's network addresses. Never raises; [] when offline."""
    devices = parse_nmcli_devices(_run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev"]))
    addrs = parse_ip_addrs(_run(["ip", "-4", "-o", "addr", "show"]))
    return build_links(devices, addrs)


def ssid_of(profile):
    """The wifi network name a NetworkManager profile joins or broadcasts, or '' if unknown.
    (A profile's NAME is not always the network's: the Pi Imager one is 'preconfigured'.)"""
    if not profile:
        return ""
    return _run(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", profile]).strip()


def hotspot_ssid():
    """The hotspot's own network name (what the phone joins), or '' if unknown."""
    return ssid_of(HOTSPOT_PROFILE)


def link_label(link, lookup=ssid_of):
    """What a person would call this connection: the wifi network's real name, or 'LAN cable'."""
    if link["kind"] == "wired":
        return "LAN cable"
    return lookup(link["name"]) or link["name"]


def url_for(ip, port=80, qr=False):
    """
    The address to open. For the e-ink text: 'http://10.0.0.1' (':8080' only when not 80).
    For a QR code (qr=True): 'HTTP://10.0.0.1/' -- all capitals, so the QR code can use
    its compact alphanumeric mode (digits, capitals and a few symbols: 5.5 bits a character
    instead of 8). That is a smaller grid with bigger squares in the same space, which scans
    more reliably off a small e-ink panel. Browsers treat the scheme case-insensitively.
    """
    addr = ip + (f":{port}" if port not in (None, 80) else "")
    return f"HTTP://{addr}/" if qr else f"http://{addr}"


def _wifi_escape(s):
    """Escape the characters the WIFI: QR format reserves."""
    return "".join("\\" + c if c in '\\;,:"' else c for c in str(s))


def wifi_qr_text(ssid):
    """A 'join this network' QR payload for an OPEN network (the hotspot has no password)."""
    return f"WIFI:T:nopass;S:{_wifi_escape(ssid)};;"


def primary(links):
    """The link to advertise first: wired when plugged in (it never drops), else wifi/hotspot."""
    return links[0] if links else None


def web_port(path=PORT_FILE):
    """Port the web app is listening on, or None when it is not running."""
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def footer_text(links, port=80, lookup=ssid_of):
    """
    Short text for the e-ink footer, e.g. 'FieldNet http://192.168.1.5' or
    'mothbox-nastyMara http://10.0.0.1'. '' when there is no address. Wifi shows the
    network's real name (what the phone sees), not the NetworkManager profile name. A port
    other than 80 is appended (the server only uses another one when started by hand).
    """
    link = primary(links)
    if not link:
        return ""
    return f"{link_label(link, lookup)} {url_for(link['ip'], port)}"


def display_text():
    """What UpdateDisplay shows: '' unless the web app is actually up AND we have an address."""
    port = web_port()
    return footer_text(get_links(), port) if port else ""


def network_screen(links, port, lookup=ssid_of):
    """
    What the Debug-mode e-ink network screen shows (display_render.render_network):
      state    'off' (the web app is not running) | 'waiting' (no address yet) | 'ready'
      kind     'hotspot' | 'wifi' | 'wired'
      network  the network to join ('mothbox-nastyMara', 'FieldNet', 'LAN cable')
      url      'http://10.0.0.1'          (printed)
      qr_url   'HTTP://10.0.0.1/'         (the QR code)
      qr_wifi  'WIFI:T:nopass;S:...;;'        (hotspot only: the box's own open network.
               Never for a saved network -- that would put its password on the screen)
    """
    if not port:
        return dict(state="off")
    link = primary(links)
    if not link:
        return dict(state="waiting")
    network = link_label(link, lookup)
    out = dict(state="ready", kind=link["kind"], network=network,
               url=url_for(link["ip"], port), qr_url=url_for(link["ip"], port, qr=True))
    if link["kind"] == "hotspot":
        out["qr_wifi"] = wifi_qr_text(network)
    return out


def display_network():
    """Live network_screen() for UpdateDisplay. Never raises."""
    try:
        out = network_screen(get_links(), web_port())
        if out["state"] == "waiting":
            out["hotspot"] = hotspot_ssid()       # the name the hotspot will have, if it comes up
        return out
    except Exception:
        return dict(state="off")


def signature(links):
    """Stable string for 'did the addresses change?' checks."""
    return "|".join(f"{l['iface']}={l['ip']}" for l in links)


# ------------------------------------------------------------- per-box hotspot name
#
# Workshops power on many Mothboxes at once, so each box names its own hotspot after
# itself: "mothbox-<box name>" (the box name is the one on the display, e.g. nastyMara).
# The accesspopup script reads the name from SSID_FILE when it (re)creates the hotspot
# profile (webapp/setup_hotspot.sh patches it to), and apply_hotspot_name() also changes
# the saved profile directly, so a rename or a first boot takes effect without waiting.

SSID_PREFIX = "mothbox-"
SSID_FILE = "/var/lib/mothbox/state/hotspot_ssid.txt"


def hotspot_ssid_for(name):
    """'mothbox-' + the box name, made safe for a wifi name: plain letters and digits
    (accents folded: ñandú -> nandu), at most 32 bytes. '' name gives the plain prefix
    without the dash ('mothbox') so a box that has no name yet still has a valid SSID."""
    folded = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode("ascii")
    clean = re.sub(r"[^A-Za-z0-9]", "", folded)
    if not clean:
        return SSID_PREFIX.rstrip("-")
    return (SSID_PREFIX + clean)[:32]


def apply_hotspot_name(name, ssid_file=SSID_FILE, run=None):
    """
    Make the hotspot carry this box's own name. Called by Scheduler.py at boot; never raises.
      1. write SSID_FILE (what the patched accesspopup script reads);
      2. if the saved AccessPopup profile has a different SSID, change it;
      3. if the hotspot is up right now, bring it up again so the new name shows
         (only when the name actually changed: a first boot or a rename).
    Returns the SSID, or '' if it could not be set. `run` is for the tests.
    """
    ssid = hotspot_ssid_for(name)
    try:
        os.makedirs(os.path.dirname(ssid_file), exist_ok=True)
        tmp = ssid_file + ".tmp"
        with open(tmp, "w") as f:
            f.write(ssid + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, ssid_file)
    except OSError:
        return ""

    def sh(cmd):
        if run:
            return run(cmd)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout

    try:
        saved = sh(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", HOTSPOT_PROFILE]).strip()
        if not saved or saved == ssid:
            return ssid                      # no profile yet (the script will create it with this name), or already right
        sh(["nmcli", "connection", "modify", HOTSPOT_PROFILE, "802-11-wireless.ssid", ssid])
        active = sh(["nmcli", "-t", "-f", "NAME", "connection", "show", "--active"]).splitlines()
        if HOTSPOT_PROFILE in [a.strip() for a in active]:
            sh(["nmcli", "connection", "up", HOTSPOT_PROFILE])
    except Exception:
        pass
    return ssid


# ------------------------------------------------------------- web app on or off
#
# WEB_CONFIG in mothbox_settings.csv (6.2.1, from Scripsi's review): which modes run the web app.
# The web app runs as root, over plain http, protected at most by a PIN -- fine for a person standing
# at the box in Debug, too open for a box that sits on a shared network for hours in HI POWER.
#   OFF            never
#   DEBUG          Debug mode only (the default)
#   DEBUG_HIPOWER  Debug and HI POWER
# Party mode never runs it (a light show: nobody configures a box during it).

WEB_CONFIG_DEFAULT = "DEBUG"
WEB_CONFIG_MODES = {"OFF": (), "DEBUG": ("DEBUG",), "DEBUG_HIPOWER": ("DEBUG", "HI_POW")}
_WEB_CONFIG_ALIASES = {"DEBUG_HI_POWER": "DEBUG_HIPOWER", "DEBUG_HI_POW": "DEBUG_HIPOWER",
                       "DEBUG_AND_HIPOWER": "DEBUG_HIPOWER", "NONE": "OFF", "FALSE": "OFF", "0": "OFF"}


def web_config_value(value):
    """The WEB_CONFIG setting, tidied: OFF, DEBUG or DEBUG_HIPOWER. Missing or unknown -> DEBUG."""
    v = str(value or "").strip().upper().replace("-", "_").replace(" ", "_")
    v = _WEB_CONFIG_ALIASES.get(v, v)
    return v if v in WEB_CONFIG_MODES else WEB_CONFIG_DEFAULT


def web_app_enabled(setting, mode):
    """Should the web app run in this mode (mode.txt's value: DEBUG, HI_POW, PARTY, ACTIVE...)?"""
    return str(mode or "").strip().upper() in WEB_CONFIG_MODES[web_config_value(setting)]


# ------------------------------------------------------------- hotspot address
#
# The hotspot used to sit at 192.168.50.5. 10.0.0.1 is shorter to type and remember. The same on
# every box: each hotspot is its own network, and a phone joins one at a time. The accesspopup
# script only uses its own value when it has to create the profile again (webapp/setup_hotspot.sh
# patches that too); apply_hotspot_address() fixes the saved profile at every boot.

HOTSPOT_IP = "10.0.0.1"
HOTSPOT_PREFIX = 24


def apply_hotspot_address(ip=HOTSPOT_IP, run=None):
    """
    Make the saved hotspot profile use `ip`/24 (the box itself is the only host that needs to know
    the gateway: the hotspot has no uplink, so no gateway is set). Called by Scheduler.py at boot;
    never raises. Does nothing when the address is already right, or when there is no profile yet.
    A hotspot that is up is brought up again so phones get the new address (once, after an update).
    Returns True if the profile was changed.
    """
    want = f"{ip}/{HOTSPOT_PREFIX}"

    def sh(cmd):
        if run:
            return run(cmd)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout

    try:
        if not sh(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", HOTSPOT_PROFILE]).strip():
            return False                     # no profile yet: accesspopup creates it with its own (patched) address
        saved = sh(["nmcli", "-g", "ipv4.addresses", "connection", "show", HOTSPOT_PROFILE]).strip()
        if saved == want:
            return False
        sh(["nmcli", "connection", "modify", HOTSPOT_PROFILE, "ipv4.addresses", want, "ipv4.gateway", ""])
        active = sh(["nmcli", "-t", "-f", "NAME", "connection", "show", "--active"]).splitlines()
        if HOTSPOT_PROFILE in [a.strip() for a in active]:
            sh(["nmcli", "connection", "up", HOTSPOT_PROFILE])
        return True
    except Exception:
        return False


# ------------------------------------------------------------- hotspot without a password
#
# The hotspot is open on purpose: anyone at the box can join, and the display's QR code says "no
# password". Images up to 6.2.1 shipped a saved profile with AccessPopup's built-in password, and
# accesspopup put it back whenever it created the profile again (webapp/setup_hotspot.sh fixes the
# script; this fixes the saved profile at every boot). Only that built-in password is removed: a
# password somebody chose for their own box stays.

SHIPPED_HOTSPOT_PASSWORD = "lunaluna"


def apply_hotspot_open(run=None):
    """
    Take the built-in password off the saved hotspot profile. Called by Scheduler.py at boot; never
    raises. A hotspot that is up is brought up again, so it applies straight away.
    Returns True if the profile was changed.
    """
    def sh(cmd):
        if run:
            return run(cmd)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout

    try:
        # -s: without it nmcli prints <hidden> instead of the password
        psk = sh(["nmcli", "-s", "-g", "802-11-wireless-security.psk", "connection", "show", HOTSPOT_PROFILE]).strip()
        if psk != SHIPPED_HOTSPOT_PASSWORD:
            return False                     # open already, no profile yet, or somebody's own password
        sh(["nmcli", "connection", "modify", HOTSPOT_PROFILE, "remove", "802-11-wireless-security"])
        active = sh(["nmcli", "-t", "-f", "NAME", "connection", "show", "--active"]).splitlines()
        if HOTSPOT_PROFILE in [a.strip() for a in active]:
            sh(["nmcli", "connection", "up", HOTSPOT_PROFILE])
        return True
    except Exception:
        return False


RESCAN_TIMER = "AccessPopup.timer"   # AccessPopup's every-2-minutes "is a saved network in range?" check


def pause_hotspot_rescan(run=None):
    """
    Stop AccessPopup's 2-minute check until the next boot. While the hotspot is up that check
    scans for saved networks (`iw ... scan ap-force`), which can drop the phone that is using
    the web app. Only for DEBUG, where a person is standing at the box: the hotspot then
    stays up even if a saved network comes into range, and the next boot starts the timer
    again. Returns True if it was stopped. Never raises.
    """
    try:
        if run:
            return run(["systemctl", "stop", RESCAN_TIMER]) == 0
        return subprocess.run(["systemctl", "stop", RESCAN_TIMER], capture_output=True, timeout=15).returncode == 0
    except Exception:
        return False


def watch(refresh, current=display_text, step_s=15, sleep=None, max_checks=None, each=None):
    """
    Debug / Party / HI POWER: the address often arrives AFTER the boot display was drawn
    (DHCP, a hotspot coming up, a cable plugged in later). Poll, and call refresh() whenever
    the text the display would show changes. Cheap: one nmcli + one ip call per step.
    `each(text)` (optional) runs after every poll. Runs until the box powers off (a detached
    process; max_checks is for the tests).
    """
    import time
    sleep = sleep or time.sleep
    last = current()
    n = 0
    while max_checks is None or n < max_checks:
        sleep(step_s)
        n += 1
        now = current()
        if each:
            try:
                each(now)
            except Exception:
                pass
        if now != last:
            last = now
            try:
                refresh()
            except Exception:
                pass


def hotspot_keeper(is_hotspot=None, pause=pause_hotspot_rescan, log=print):
    """
    A watch() `each` for DEBUG: the first time the hotspot is seen up, stop AccessPopup's
    rescans (pause_hotspot_rescan) so the phone on it is not dropped every 2 minutes.
    """
    is_hotspot = is_hotspot or (lambda: (primary(get_links()) or {}).get("kind") == "hotspot")
    done = []

    def each(_text):
        if done or not is_hotspot():
            return
        done.append(1)
        ok = pause()
        log(f"[net_info] hotspot is up in Debug mode: AccessPopup rescans "
            f"{'paused until the next boot' if ok else 'could NOT be paused'}", flush=True)
    return each


def _refresh_display():
    try:
        subprocess.run(["python3", "/home/pi/Desktop/Mothbox/UpdateDisplay.py", "--refresh"],
                       capture_output=True, timeout=180)
    except Exception:
        pass


if __name__ == "__main__":
    # By hand:
    #   python3 net_info.py          show how this box can be reached
    #   python3 net_info.py --watch  what Scheduler runs in the background in wifi modes
    #   (--watch --debug: also keep the hotspot steady, see hotspot_keeper)
    if len(sys.argv) > 1 and sys.argv[1] == "--watch":
        watch(_refresh_display, each=hotspot_keeper() if "--debug" in sys.argv[2:] else None)
        sys.exit(0)
    for l in get_links():
        print(l)
    print("footer:", display_text() or "(offline, or web app not running)")
    print("debug screen:", display_network())
