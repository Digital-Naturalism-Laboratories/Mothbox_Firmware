#!/usr/bin/python3
"""
net_info must turn nmcli / ip output into the right 'how do I reach this box'
list for wifi client, hotspot and wired cases, and never raise when offline.

    python3 tests/test_net_info.py
"""
import os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import net_info as ni

failures = 0
def check(label, got, want):
    global failures
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"     got:  {got!r}\n     want: {want!r}")
        failures += 1

IP = """1: lo    inet 127.0.0.1/8 scope host lo
2: eth0    inet 192.168.0.20/24 brd 192.168.0.255 scope global dynamic eth0
3: wlan0    inet 10.42.0.1/24 brd 10.42.0.255 scope global noprefixroute wlan0
"""
addrs = ni.parse_ip_addrs(IP)
check("loopback ignored", "lo" in addrs, False)
check("addresses parsed", addrs, {"eth0": "192.168.0.20", "wlan0": "10.42.0.1"})

NM_CLIENT = "wlan0:wifi:connected:FieldNet\neth0:ethernet:unavailable:\nlo:loopback:connected (externally):lo\n"
dev = ni.parse_nmcli_devices(NM_CLIENT)
check("only connected wifi/ethernet kept", dev, {"wlan0": ("connected", "FieldNet")})

links = ni.build_links(dev, {"wlan0": "192.168.1.5"})
check("wifi client", links, [{"iface": "wlan0", "kind": "wifi", "name": "FieldNet", "ip": "192.168.1.5"}])
check("footer for wifi client", ni.footer_text(links), "FieldNet 192.168.1.5")

hot = ni.build_links(ni.parse_nmcli_devices("wlan0:wifi:connected:AccessPopup\n"), {"wlan0": "10.42.0.1"})
check("hotspot recognised by profile name", hot[0]["kind"], "hotspot")

both = ni.build_links(ni.parse_nmcli_devices("wlan0:wifi:connected:FieldNet\neth0:ethernet:connected:Wired connection 1\n"),
                      {"wlan0": "192.168.1.5", "eth0": "192.168.0.20"})
check("wired listed first", [l["iface"] for l in both], ["eth0", "wlan0"])
check("wired link kind", both[0]["kind"], "wired")

check("no address yet -> no link", ni.build_links({"wlan0": ("connected", "FieldNet")}, {}), [])
check("offline footer is empty", ni.footer_text([]), "")
check("garbage input does not raise", (ni.parse_nmcli_devices("???"), ni.parse_ip_addrs(None)), ({}, {}))
check("profile name containing a colon", ni.parse_nmcli_devices("wlan0:wifi:connected:My\\:Net\n"), {"wlan0": ("connected", "My:Net")})
check("signature changes with the address",
      ni.signature(links) != ni.signature(ni.build_links(dev, {"wlan0": "192.168.1.6"})), True)

# --- watch(): refresh the display exactly when the text changes
seq = iter(["", "", "FieldNet 192.168.1.5", "FieldNet 192.168.1.5", "AccessPopup 10.42.0.1"])
refreshes = []
ni.watch(lambda: refreshes.append(1), current=lambda: next(seq), sleep=lambda s: None, max_checks=3)
check("watch refreshes when an address appears, not on every poll", len(refreshes), 1)
seq2 = iter(["A 1", "A 1", "A 1"])
refreshes.clear()
ni.watch(lambda: refreshes.append(1), current=lambda: next(seq2), sleep=lambda s: None, max_checks=2)
check("watch does nothing while the text is unchanged", refreshes, [])
def boom(): raise RuntimeError("display busy")
seq3 = iter(["", "X 1", "Y 2"])
ni.watch(boom, current=lambda: next(seq3), sleep=lambda s: None, max_checks=2)
check("watch survives a failing refresh", True, True)

# --- the port file: footer shows the port only when it is not 80
import tempfile
pf = os.path.join(tempfile.mkdtemp(), "port")
check("no port file -> web app not running", ni.web_port(pf), None)
open(pf, "w").write("8080")
check("port file read", ni.web_port(pf), 8080)
check("footer adds a non-default port", ni.footer_text(links, 8080), "FieldNet 192.168.1.5:8080")
check("footer omits port 80", ni.footer_text(links, 80), "FieldNet 192.168.1.5")

if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
