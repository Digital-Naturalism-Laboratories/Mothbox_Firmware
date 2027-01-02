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
NOLOOK = lambda profile: ""          # no nmcli on a dev machine: the profile name is used
check("footer for wifi client", ni.footer_text(links, lookup=NOLOOK), "FieldNet http://192.168.1.5")
check("footer uses the real network name, not the profile name",
      ni.footer_text(ni.build_links({"wlan0": ("connected", "preconfigured")}, {"wlan0": "192.168.1.5"}),
                     lookup=lambda p: "Radio snack" if p == "preconfigured" else ""), "Radio snack http://192.168.1.5")

hot = ni.build_links(ni.parse_nmcli_devices("wlan0:wifi:connected:AccessPopup\n"), {"wlan0": "10.42.0.1"})
check("hotspot recognised by profile name", hot[0]["kind"], "hotspot")

both = ni.build_links(ni.parse_nmcli_devices("wlan0:wifi:connected:FieldNet\neth0:ethernet:connected:Wired connection 1\n"),
                      {"wlan0": "192.168.1.5", "eth0": "192.168.0.20"})
check("wired listed first", [l["iface"] for l in both], ["eth0", "wlan0"])
check("wired link kind", both[0]["kind"], "wired")

check("no address yet -> no link", ni.build_links({"wlan0": ("connected", "FieldNet")}, {}), [])
check("offline footer is empty", ni.footer_text([], lookup=NOLOOK), "")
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
check("footer adds a non-default port", ni.footer_text(links, 8080, lookup=NOLOOK), "FieldNet http://192.168.1.5:8080")
check("footer omits port 80", ni.footer_text(links, 80, lookup=NOLOOK), "FieldNet http://192.168.1.5")

# --- per-box hotspot name
check("hotspot name from the box name", ni.hotspot_ssid_for("nastyMara"), "mothbox-nastyMara")
check("accents folded", ni.hotspot_ssid_for("ñandúAmarillo"), "mothbox-nanduAmarillo")
check("junk characters dropped", ni.hotspot_ssid_for("my box!/1"), "mothbox-mybox1")
check("no name yet -> plain prefix", (ni.hotspot_ssid_for(""), ni.hotspot_ssid_for(None), ni.hotspot_ssid_for("日本")), ("mothbox",) * 3)
check("never longer than a wifi name can be", len(ni.hotspot_ssid_for("x" * 100).encode()), 32)

calls = []
def fake_run(saved, active):
    def run(cmd):
        calls.append(cmd)
        if cmd[:3] == ["nmcli", "-g", "802-11-wireless.ssid"]: return saved + "\n"
        if "--active" in cmd: return active
        return ""
    return run
d = tempfile.mkdtemp(); sf = os.path.join(d, "state", "hotspot_ssid.txt")
check("returns the name", ni.apply_hotspot_name("nastyMara", sf, run=fake_run("mothboxwifi", "AccessPopup\n")), "mothbox-nastyMara")
check("name file written", open(sf).read(), "mothbox-nastyMara\n")
check("profile changed", ["nmcli", "connection", "modify", "AccessPopup", "802-11-wireless.ssid", "mothbox-nastyMara"] in calls, True)
check("hotspot re-upped because it is up", ["nmcli", "connection", "up", "AccessPopup"] in calls, True)
calls.clear()
ni.apply_hotspot_name("nastyMara", sf, run=fake_run("mothbox-nastyMara", "AccessPopup\n"))
check("already right: nothing changed, hotspot not disturbed", [c for c in calls if c[1] in ("connection",) and c[2] in ("modify", "up")], [])
calls.clear()
ni.apply_hotspot_name("nastyMara", sf, run=fake_run("mothboxwifi", "Radio snack\n"))
check("hotspot not up: profile changed but not brought up", (["nmcli", "connection", "up", "AccessPopup"] in calls, any(c[2:3] == ["modify"] for c in calls)), (False, True))
calls.clear()
ni.apply_hotspot_name("nastyMara", sf, run=fake_run("", ""))
check("no profile yet: left for accesspopup to create", any(c[2:3] == ["modify"] for c in calls), False)
check("unwritable state dir: returns '' and does not raise", ni.apply_hotspot_name("x", "/proc/nope/x.txt", run=fake_run("", "")), "")

# --- the Debug-mode network screen (QR codes)
check("QR address is all capitals with a slash (compact alphanumeric QR)", ni.url_for("10.0.0.1", 80, qr=True), "HTTP://10.0.0.1/")
check("printed address", ni.url_for("10.0.0.1"), "http://10.0.0.1")
check("QR address with another port", ni.url_for("10.0.0.2", 8080, qr=True), "HTTP://10.0.0.2:8080/")
hot_links = ni.build_links(ni.parse_nmcli_devices("wlan0:wifi:connected:AccessPopup\n"), {"wlan0": "10.0.0.1"})
scr = ni.network_screen(hot_links, 80, lookup=lambda p: "mothbox-nastyMara")
check("hotspot screen", scr, dict(state="ready", kind="hotspot", network="mothbox-nastyMara", url="http://10.0.0.1",
                                  qr_url="HTTP://10.0.0.1/", qr_wifi="WIFI:T:nopass;S:mothbox-nastyMara;;"))
cli = ni.network_screen(links, 80, lookup=lambda p: "FieldNet")
check("a saved network never gets a join-wifi QR (it would need its password)", "qr_wifi" in cli, False)
check("saved network screen names the network", (cli["kind"], cli["network"]), ("wifi", "FieldNet"))
check("wired screen", ni.network_screen(both, 80, lookup=NOLOOK)["network"], "LAN cable")
check("web app not running -> off", ni.network_screen(links, None), dict(state="off"))
check("no address yet -> waiting", ni.network_screen([], 80), dict(state="waiting"))
check("wifi QR escapes reserved characters", ni.wifi_qr_text('a;b,c:d"e\\f'), 'WIFI:T:nopass;S:a\\;b\\,c\\:d\\"e\\\\f;;')

# --- Debug: the hotspot is kept steady (AccessPopup rescans paused once)
paused, logged = [], []
keeper = ni.hotspot_keeper(is_hotspot=iter([False, True, True]).__next__, pause=lambda: paused.append(1) or True,
                           log=lambda *a, **k: logged.append(a[0]))
for _ in range(3):
    keeper("x")
check("rescans paused once, only when the hotspot is up", len(paused), 1)
check("and it is logged", "paused until the next boot" in logged[0], True)
check("pause asks systemd to stop the AccessPopup timer",
      ni.pause_hotspot_rescan(run=lambda cmd: 0 if cmd == ["systemctl", "stop", "AccessPopup.timer"] else 1), True)
each_seen = []
ni.watch(lambda: None, current=lambda: "A 1", sleep=lambda s: None, max_checks=2, each=each_seen.append)
check("watch runs `each` after every poll", each_seen, ["A 1", "A 1"])

# ---- hotspot address
calls.clear()
def fake_addr(ssid, addr, active):
    def run(cmd):
        calls.append(cmd)
        if cmd[:3] == ["nmcli", "-g", "802-11-wireless.ssid"]: return ssid + "\n"
        if cmd[:3] == ["nmcli", "-g", "ipv4.addresses"]: return addr + "\n"
        if "--active" in cmd: return active
        return ""
    return run
check("old address replaced", ni.apply_hotspot_address(run=fake_addr("mothboxwifi", "192.168.50.5/24", "AccessPopup\n")), True)
check("modify sets 10.0.0.1/24 and clears the gateway", ["nmcli", "connection", "modify", "AccessPopup", "ipv4.addresses", "10.0.0.1/24", "ipv4.gateway", ""] in calls, True)
check("hotspot that is up is brought up again", ["nmcli", "connection", "up", "AccessPopup"] in calls, True)
calls.clear()
check("already right: untouched", (ni.apply_hotspot_address(run=fake_addr("x", "10.0.0.1/24", "AccessPopup\n")), any(c[2:3] == ["modify"] for c in calls)), (False, False))
calls.clear()
check("no profile yet: untouched", (ni.apply_hotspot_address(run=fake_addr("", "", "")), any(c[2:3] == ["modify"] for c in calls)), (False, False))
calls.clear()
ni.apply_hotspot_address(run=fake_addr("x", "192.168.50.5/24", "Radio snack\n"))
check("not up: changed but not brought up", (["nmcli", "connection", "up", "AccessPopup"] in calls, any(c[2:3] == ["modify"] for c in calls)), (False, True))
def boom(cmd): raise OSError("no nmcli")
check("no nmcli: returns False, does not raise", ni.apply_hotspot_address(run=boom), False)

# ---- hotspot without a password
def fake_psk(psk, active):
    def run(cmd):
        calls.append(cmd)
        if "802-11-wireless-security.psk" in cmd: return psk + "\n"
        if "--active" in cmd: return active
        return ""
    return run
REMOVE = ["nmcli", "connection", "modify", "AccessPopup", "remove", "802-11-wireless-security"]
UP = ["nmcli", "connection", "up", "AccessPopup"]
calls.clear()
check("the built-in password is removed, and an active hotspot restarted after that",
      (ni.apply_hotspot_open(run=fake_psk("lunaluna", "AccessPopup\n")), calls.index(REMOVE) < calls.index(UP)), (True, True))
check("nmcli is asked to show the password (-s), or it would answer <hidden>", calls[0][:2], ["nmcli", "-s"])
for what, psk in (("open already", ""), ("somebody's own password", "my-own-password")):
    calls.clear()
    check(f"{what}: untouched", (ni.apply_hotspot_open(run=fake_psk(psk, "AccessPopup\n")), len(calls)), (False, 1))
calls.clear()
check("not up: changed, not started", (ni.apply_hotspot_open(run=fake_psk("lunaluna", "Radio snack\n")), UP in calls), (True, False))
check("no nmcli: does not raise", ni.apply_hotspot_open(run=boom), False)

# --- WEB_CONFIG: which modes run the web app
check("default (missing): Debug only", [ni.web_app_enabled(None, m) for m in ("DEBUG", "HI_POW", "PARTY", "ACTIVE")], [True, False, False, False])
check("DEBUG", [ni.web_app_enabled("DEBUG", m) for m in ("DEBUG", "HI_POW", "PARTY")], [True, False, False])
check("DEBUG_HIPOWER: Debug and HI POWER, never Party", [ni.web_app_enabled("DEBUG_HIPOWER", m) for m in ("DEBUG", "HI_POW", "PARTY", "ACTIVE")], [True, True, False, False])
check("OFF: never", [ni.web_app_enabled("OFF", m) for m in ("DEBUG", "HI_POW")], [False, False])
check("spelling is forgiven", [ni.web_config_value(v) for v in ("debug", " debug_hipower ", "DEBUG-HI-POWER", "off", "none")],
      ["DEBUG", "DEBUG_HIPOWER", "DEBUG_HIPOWER", "OFF", "OFF"])
check("junk means the default, Debug only", ni.web_config_value("sometimes"), "DEBUG")

if failures:
    print(f"\n{failures} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
