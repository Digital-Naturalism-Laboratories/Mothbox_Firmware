#!/usr/bin/python3
"""
net_info.py -- how can a phone or laptop reach this Mothbox right now?

Used by the e-ink display (footer) and the web app's home page. It never
assumes which role the wifi radio has: wlan0 may be a CLIENT of a known network
or the box's own HOTSPOT (the AccessPopup NetworkManager profile), and eth0 may
be plugged in as well. See WEB_CONFIG.md for the priority decision (wifi client
first, hotspot as the fallback).

Pure parsing functions are separate from the commands that feed them so the
tests can use canned output.
"""
import subprocess
import sys

PORT_FILE = "/run/mothbox_web_port"   # written by web_config.py while it runs; /run is cleared at boot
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


def hotspot_ssid():
    """The hotspot's own network name (what the phone joins), or '' if unknown."""
    out = _run(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", HOTSPOT_PROFILE])
    return out.strip()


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


def footer_text(links, port=80):
    """
    Short text for the e-ink footer, e.g. 'FieldNet 192.168.1.5' or
    'AccessPopup 10.42.0.1'. '' when there is no address. The hotspot shows its real
    SSID (the name a phone sees) when nmcli can tell us. A port other than 80 is
    appended (the server falls back to 8080 when it may not use 80).
    """
    link = primary(links)
    if not link:
        return ""
    name = link["name"]
    if link["kind"] == "hotspot":
        name = hotspot_ssid() or name
    addr = link["ip"] + (f":{port}" if port not in (None, 80) else "")
    return f"{name} {addr}"


def display_text():
    """What UpdateDisplay shows: '' unless the web app is actually up AND we have an address."""
    port = web_port()
    return footer_text(get_links(), port) if port else ""


def signature(links):
    """Stable string for 'did the addresses change?' checks."""
    return "|".join(f"{l['iface']}={l['ip']}" for l in links)


def watch(refresh, current=display_text, step_s=15, sleep=None, max_checks=None):
    """
    Debug / Party / HI POWER: the address often arrives AFTER the boot display was drawn
    (DHCP, a hotspot coming up, a cable plugged in later). Poll, and call refresh() whenever
    the text the display would show changes. Cheap: one nmcli + one ip call per step.
    Runs until the box powers off (a detached process; max_checks is for the tests).
    """
    import time
    sleep = sleep or time.sleep
    last = current()
    n = 0
    while max_checks is None or n < max_checks:
        sleep(step_s)
        n += 1
        now = current()
        if now != last:
            last = now
            try:
                refresh()
            except Exception:
                pass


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
    if len(sys.argv) > 1 and sys.argv[1] == "--watch":
        watch(_refresh_display)
        sys.exit(0)
    for l in get_links():
        print(l)
    print("footer:", display_text() or "(offline, or web app not running)")
