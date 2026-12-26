# Settings from a phone (web config app)

Connect to the Mothbox from a phone or laptop and edit its two settings files in
a browser, without taking the SD card out.

## For the image maintainer (what to do when this is merged)

**Two things live outside this repository and must be done on the image master, once.** Everything else is
ordinary firmware (Python standard library only: no new packages, no systemd units, no firewall changes).

| Outside-the-repo change | Why | Done by |
|---|---|---|
| `/usr/bin/accesspopup`: the `ap_ssid=` line reads `/var/lib/mothbox/state/hotspot_ssid.txt` | every box names its own hotspot `mothbox-<box name>` (workshops) | `webapp/setup_hotspot.sh` |
| `/usr/bin/accesspopup`: `192.168.50.5` / `.254` become `10.0.0.1` / `10.0.0.254` | the hotspot address is short to type. The same on every box (each hotspot is its own network). `Scheduler.py` also sets the saved profile at every boot, so a box with the old profile fixes itself | `webapp/setup_hotspot.sh` |

**Steps, in order** (also step 11 of `zzzz_NewImageChecklist.txt`):

1. **Deploy as usual** (README, "Deploying to a box"). New firmware files: the whole `webapp/` folder (server, page data, `setup_hotspot.sh`, this README, tests) and
   `net_info.py` (shared with the e-ink display, so it stays at the top level). The
   `mothbox_custom` folder gets the two updated `*_editor.html` files and a new row in `mothbox_settings.csv`
   (`web_pin` blank = no PIN). A box already in the field whose settings file lacks those rows
   needs nothing: the defaults are the same (the PIN page adds its row when someone sets a PIN).
2. **On the master, once:** `sudo bash /home/pi/Desktop/Mothbox/webapp/setup_hotspot.sh`, then reboot. It is safe to run
   again, keeps the original as `/usr/bin/accesspopup.orig`, and removes the old captive-portal DNS file if an earlier test build left one.
   **Run it again if AccessPopup is ever reinstalled or upgraded** (the installer overwrites the patched line).
3. **Check:** `bash /home/pi/Desktop/Mothbox/scripts/setup_new_image.sh` (section 6 must show no WARN or FAIL), then a phone
   test (below).
4. **Prepare the image** with `scripts/prepare_image.sh` as before. It now also resets the saved hotspot name to
   `mothboxwifi`, warns if a `web_pin` was left set, and (like all per-box state) wipes `hotspot_ssid.txt`.
5. **Release:** bump the version files (checklist step 2), and turn the README "Unreleased" changelog heading into the
   version number.
6. **After flashing a box:** its hotspot shows the default `mothboxwifi` for the first minute, then renames itself to
   `mothbox-<name on the e-ink display>`. With several boxes powered on, each must show its own.

**If something is wrong**

| Symptom | Likely cause and fix |
|---|---|
| No hotspot at all | A saved wifi network is in range (the box joins it instead; the footer shows which). Go out of range, or `sudo accesspopup -a`. Radio is off in Active mode. |
| Phone says "no internet" and Chrome shows `ERR_NETWORK_CHANGED` | Expected: turn mobile data off on the phone while using the box (see "Hotspot name per box" below). |
| Hotspot appears but phones get no address | Look for a leftover `/etc/NetworkManager/dnsmasq-shared.d/mothbox-portal.conf` from the dropped test build: run `setup_hotspot.sh` (it removes it). |
| Every box has the same hotspot name | `accesspopup` is not patched: run `setup_hotspot.sh`. |
| A browser hangs, then "unable to connect" (Android 17) | Phone permission, see "A browser hangs" below. Not a box fault. |

**Decisions left open for the maintainer** (all can be changed without touching the image):

- The hotspot is **open** (no WPA password): the `accesspopup` script removes the password on purpose. The optional PIN
  protects the web app, not the network. A WPA hotspot would need that script changed and the display/QR code to show a password.
- The PIN is plain text on the boot partition and travels over plain http. It stops casual access only.

## Using it

1. Put the box in **Debug** mode -- or HI POWER, if `WEB_CONFIG` is `DEBUG_HIPOWER` (see "Where the web app
   runs" below). Party mode never runs the web app, and in **Active** mode the wifi radio is off.
2. In **Debug** the e-ink display shows how to connect (`display_render.render_network`):
   on the box's own hotspot, two QR codes -- **1** joins the hotspot, **2** opens the page;
   on a saved network, "Current Wifi:" with that network's name, and QR code **2**. On the hotspot the
   footer says "CURRENT WIFI: mothbox-<name>" and code 1's caption says "Airplane mode on". (HI POWER keeps the
   status screen, with `NetworkName http://192.168.1.5` in its footer.)
3. Open that address. The home page links to the **Mothbox settings**
   and **Camera settings** editors, and everything else below. Save writes straight to the box.
4. Camera settings are read again for the next photo. Mothbox settings are read
   when the box next starts up.
5. Optional: open **Web app PIN** on the home page to protect it (see below).

**On the hotspot:** the network is called **`mothbox-<box name>`** (the box name is the
one on the e-ink display, e.g. `mothbox-nastyMara`, so many boxes at a workshop can be
told apart), it is **open (no password)**, and the box is at **`http://10.0.0.1/`**.
(`AccessPopup` is only the internal profile name.) A box with no name yet, or an image
without the one-time setup below, shows the old shared name `mothboxwifi`.

**No hotspot while a saved network is in range.** The box joins any saved wifi it
can see (the image ships several), and only raises the hotspot when it finds none.
If you do not see `mothboxwifi`, look at the e-ink footer: it shows the network the
box is on and its address. To test the hotspot, go out of range of saved networks,
or on the box run `sudo accesspopup -a` (force the hotspot; `sudo accesspopup`
returns to normal). The hotspot appears at the next 2-minute check, so allow up to 2
minutes after boot. In **Active** mode the radio is off, so there is none.

## Where the web app runs: WEB_CONFIG (6.2.1)

A row in `mothbox_settings.csv` (and a "Web app" choice in the settings editor), read at every start-up:

| `WEB_CONFIG` | The web app runs in |
|---|---|
| `DEBUG` (default) | Debug mode only |
| `DEBUG_HIPOWER` | Debug and HI POWER |
| `OFF` | never |

Party mode never runs it. Why (Scripsi's review, Dec 2026): the web app runs as root, over plain http, protected at
most by a PIN. That is fine in Debug, with a person standing at the box; in HI POWER the box sits on a network for
hours -- often a shared one, for cloud uploads -- so the web app is only on there if you choose it. A value the
firmware does not know is treated as `DEBUG` (and logged); the web app refuses to save one. The Status page shows the
current choice. Switching it to `OFF` from the web app itself warns that the pages go away after the next restart.

## Which network? (decision, Dec 2026)

The Pi has one wifi radio, so it is either a **client** of a wifi network or a
**hotspot** (the `AccessPopup` NetworkManager profile in the image), not both.

**Decision: wifi client first, hotspot as the fallback.** If a known network is
in range the box joins it; only if none is does the hotspot come up. The web app
listens on every interface (`wlan0`, and `eth0` if a cable is plugged in), so it
works whichever way the box is connected. The e-ink footer shows whichever
address the box actually has (wired first, then wifi/hotspot).

Why: the box needs the internet when it can get it (network time, HI POWER cloud
upload), and a box in the field with no known network falls back to the hotspot
anyway, which is where phone editing matters most.

What it costs: a person standing next to a box that is already on a known network
cannot use the hotspot. They reach the box over that network instead, at the
address on the display (or `mothbox.local`, where mDNS works). Some networks
block device-to-device traffic ("client isolation") and then this fails.

**This is meant to be revisited after testing with users.** Nothing in the code
depends on which role `wlan0` has -- `net_info.py` reads what NetworkManager
reports. To change the priority you only change the NetworkManager side:

- *Hotspot first:* give the `AccessPopup` profile a higher
  `connection.autoconnect-priority` than the saved networks, or have
  `configure_wifi_for_mode()` bring the hotspot up explicitly in Debug.
- *By mode* (e.g. hotspot in Debug/Party, client in HI POWER): do the same in
  `configure_wifi_for_mode()`.
- *A `wifi_priority` setting* (`client` / `hotspot` / `auto`) in
  `mothbox_settings.csv`, read in the same place.
- *A time window or button* for the hotspot, or a second USB wifi radio, were also
  considered and not built.

> **Not verified from this repo:** the hotspot itself (AccessPopup and its boot
> service) lives in the OS image. The "client first" behaviour is what AccessPopup
> is designed to do; confirm on a real box with
> `nmcli connection show AccessPopup` and `systemctl list-units | grep -i access`.

## Other decisions

- **Access: an optional PIN, off by default.** The hotspot is an *open* network (the
  `accesspopup` script strips its password) and the box also joins shared wifi, so
  without a PIN anyone who can reach the box can change its settings. Open
  **Web app PIN** on the home page to set one (4-8 digits, so a phone's number pad
  works); change it or turn it off (leave the new PIN blank) on the same page.
  - With a PIN set, every page asks for it first. A sign-in lasts 12 hours, is held in
    the server's memory (a restart signs everyone out), and uses an HttpOnly,
    SameSite=Strict cookie. **5 wrong PINs lock all sign-ins for a minute.**
  - Changing the PIN asks for the current one and signs every other phone out.
  - It is stored as the `web_pin` row of `mothbox_settings.csv` (plain text, like the
    other secrets). **Forgotten PIN: put the SD card in a computer and clear that
    value.** It takes effect immediately, no restart.
  - The settings editor never shows or changes it: saving a settings file always keeps
    the stored PIN (even from "Stock settings").
  - Not protected: the connection itself is plain http. Anyone who can sniff the
    network traffic could read a PIN or settings as they are sent. The PIN stops
    casual access, not a determined attacker on the same network.
- **Secrets are hidden.** The settings file holds plaintext secrets (`wifipass`,
  `cloud_password`, `cloud_api_key`, `cloud_api_secret`, `web_pin`), so GET shows
  `********`, and saving a file that still has `********` keeps the stored value.
- **Started by `Scheduler.py`**, detached, in the modes `WEB_CONFIG` allows (Debug only, by default). No
  systemd unit and no image change. It ends when the box powers off or reboots.
- **Python standard library only** (`web_config.py`): the box is offline in the
  field, so there is nothing to install.
- **E-ink:** in **Debug** the whole screen is the "how to connect" screen
  (`render_network()`), always, while the web app runs: Debug is when a person is at the box
  with a phone, and the Status page shows the rest. Alerts still show in its footer. The
  open-page QR code is the address in capitals (`HTTP://10.0.0.1/`): a QR code holds
  capitals and digits in its compact alphanumeric mode, so the code is the smallest grid
  (21 x 21) and gets 4 px squares on the panel -- the sturdiest scan. The join-wifi QR code
  is only ever for the box's own open hotspot, never a saved network (that would show its
  password). Codes are made by `qrcodegen.py` (Project Nayuki, MIT, one pure-Python file,
  vendored: nothing to install). In HI POWER (with `DEBUG_HIPOWER`) only the footer changes
  (`NetworkName http://192.168.1.5` in place of the GPS). The screen is redrawn by the
  network watcher when the address changes; `UpdateDisplay.py` takes a lock on the panel so
  the watcher, the boot run and the 10-minute refresh never draw at the same time.
- **One reader for the box's state:** `box_info.py` reads what the e-ink screen shows
  (control files, battery, alerts, photo counts). `UpdateDisplay.py` and the Status page both
  use it, so the phone and the e-ink cannot disagree.

## How saving is kept safe

The settings live on the FAT boot partition, where rewriting files during power
cuts corrupted boxes in Oct 2026 (see `mothbox_paths.py`). So the server writes
**only when someone presses Save**, and then:

1. refuses the file if the header is not `SETTING,VALUE,DETAILS`, the file is empty
   or over 256 KB, a camera value that `TakePhoto` casts to a number is not one
   (otherwise `TakePhoto` would "repair" the file by restoring defaults), or the
   timezone is not in `timezone_list.txt`;
2. copies the old file to `/var/lib/mothbox/state/web_backup/<name>.prev` (one deep);
3. writes `<file>.tmp`, `fsync`, `os.replace`, then `os.sync()`.

Only these paths are served: `/`, the two editor pages and the two CSVs.

**Known limitation:** `Scheduler.py` also rewrites `mothbox_settings.csv` itself
(wifi provisioning, `autoSystemTime`). A save at that same moment could lose one of
the two updates. The replace is atomic, so the file is never half-written.

## Files

Everything for the web app is in `Mothbox_Unified/webapp/`, except `net_info.py` (the e-ink display uses it too)
and the small hooks listed below.

| File | Role |
|---|---|
| `webapp/web_config.py` | the web server and its pages (home, PIN, status, photos, logs); the file `Scheduler.py` launches |
| `webapp/box_status.py` | the Status page's data: the e-ink screen's facts (same files, same `display_render` formatting) plus uptime, CPU temperature, last photo; slow reads cached |
| `webapp/photo_browser.py` | the Photos pages' data: nights from `photos/` and `photos_backedup/`, cached thumbnails (200 px) and previews (1600 px) in `/var/lib/mothbox/state/thumbs/` |
| `webapp/log_browser.py` | the Logs pages' data: lists `/home/pi/Desktop/Mothbox/logs/` (whatever files are there) and reads only the end of one (default 100 KB, "show earlier" up to 3.2 MB); whole files are downloaded in chunks. Logs are not scrubbed, so the PIN is what protects them |
| `webapp/take_test_photo.py` | the Test photo page's job: runs the normal `TakePhoto.py` as its own process, **Debug mode only**, one at a time, reading but never writing the photo pipeline's files; see "Test photo" below |
| `webapp/test_camera.py` | the Test photo's other types: its own copy of TakePhoto's camera steps, saving into `photos_test/` and its own `test_calibration.txt` |
| `webapp/power.py` | Restart and Shut down: the guards, the e-ink notice (`UpdateDisplay.py --message`), then the command |
| `webapp/light_test.py` | the Light test page: one light at a time through `mothbox_hw.light_set()`, Debug mode only, everything off 2 minutes after the last press |
| `webapp/clock_sync.py` | the Clock page's job: set the system clock and the RTC from the phone's time, clear CLOCK LOST |
| `webapp/static/` | the moth (from the editors) and the home-screen icons |
| `webapp/setup_hotspot.sh` | one-time image setup: per-box hotspot name |
| `webapp/tests/` | `test_web_config.py`, `test_box_status.py`, `test_photo_browser.py`, `test_log_browser.py`, `test_take_test_photo.py` (run each with `python3 webapp/tests/<name>.py`) |
| `net_info.py` | finds the box's addresses (display, home page); what the Debug network screen shows (`network_screen`); names the hotspot after the box; `--watch` refreshes the display when the address changes, and with `--debug` pauses AccessPopup's rescans. Tested by `tests/test_net_info.py` |
| `box_info.py` | what the box is doing, read once for the e-ink screen and the Status page. Tested by `tests/test_box_info.py` |
| `qrcodegen.py` | QR codes for the e-ink (Project Nayuki, MIT, vendored unchanged from v1.8.0) |
| `Scheduler.py` | `start_web_config()` right after the wifi is switched on; in Debug, `wait_for_address()` before the boot display; starts the watcher |
| `UpdateDisplay.py`, `display_render.py` | the Debug network screen (`render_network`), the footer text, the panel lock |
| `mothbox_hw.py` | `test_lights()`, `light_set()`, `light_is_on()` for the Light test |
| `../mothbox_custom_Unified/*_editor.html` | the editors; saving over http shows the server's reason when it refuses a file |

Logs: `/home/pi/Desktop/Mothbox/logs/web_config_log.txt`. By hand on a dev machine:
`python3 webapp/web_config.py --port 8080 --dir ../mothbox_custom_Unified --state-dir /tmp/mbstate`.

## Test photo (decision, Dec 2026)

The Test photo page takes one photo with the normal `TakePhoto.py` and shows it, with a link to the full size in
the Photos pages. **It stays out of the photo pipeline:** `TakePhoto.py` is not changed and is run exactly as cron
runs it (no flags), and the page never writes the files TakePhoto and the Scheduler keep (`last_photo_time.txt`,
`lastcalibration.txt`, the settings). It only *reads* them, to tell the person beforehand what will happen. So a
test photo is a normal photo, with TakePhoto's normal rules:

- **Debug mode only.** In Debug, cron is off (`DebugMode.py`), so nothing else starts `TakePhoto.py`, and the
  session state `debug` is already accepted by it. Its own single-instance lock is the second safety net. Party
  mode writes the same session state but loops the lights, so the page checks `mode.txt` (must be `DEBUG`).
- **photo_interval applies.** `TakePhoto.py` skips a photo taken too soon after the last one (`photo_interval`
  above 1). The page works that out the same way (`take_test_photo.photo_wait_s`), shows "Try again in N s"
  instead of a button, and reloads itself when the camera is ready.
- **Calibration follows TakePhoto's rule.** It re-focuses and re-measures the light when `AutoCalibration` is on
  and the last calibration is older than `AutoCalibrationPeriod`; the page says beforehand whether this photo will.
- **Lights.** `TakePhoto.py` leaves the Mothbeams (UV) on after a photo (it turns only the flash off). Debug keeps
  the box dark, so `Attract_Off.py` and `Flash_Off.py` run when the job ends, whatever the outcome.
- A photo can take minutes (a calibration restarts the script), so the button starts a job and the page refreshes
  every 3 s (no JavaScript). The job is stopped after 300 s. Its output is kept in `logs/TestPhoto_log.txt`.
- The result is the image files that appeared in `photos/`. `TakePhoto.py` exits quietly when it skips a photo
  (no space, camera busy), so no new file means a failure, shown with the reason or the end of the log.

(An early build switched the Mothbeams on 3 s before the camera and backdated the two state files, to work
around a box that powered off when its lights came on. That turned out to be a bad cable, so both are gone.)

### The other types (6.2.1)

The page offers five more types under the default. They need the camera to do something TakePhoto would not do
right now, and **`TakePhoto.py` stays untouched**, so they run `webapp/test_camera.py`: its own copy of TakePhoto's
steps (the same sensor setup, calibration, flash and watchdogs, the shared `pseudo_global.py` and `mothbox_exif.py`).

| Type | What it does |
|---|---|
| Pseudo-global shutter photo | Forces the pseudo-global shutter (Pro only), even with `PseudoGlobalShutter` 0 or too much ambient light; the page shows how much ambient light there was against the box's limit |
| Regular photo | Mothbeams and flash, the calibrated exposure; never pseudo-global |
| Run the camera calibration | Autofocus and exposure with the Mothbeams and flash on, and what they found (focus distance, exposure, gain, whether autofocus succeeded). No photo |
| Calibrated photo without the flash | A regular photo with the flash left off (Mothbeams on): at night it shows how much of the picture the flash makes |
| Photo without the flash: auto exposure and focus | The camera's own exposure, white balance and focus (Mothbeams on, no flash): a properly exposed view, for aiming the box |

- **"Calibrated" means TakePhoto's rule:** the newest calibration -- the test's own or the box's -- and a new one
  first if it is older than `AutoCalibrationPeriod` (with `AutoCalibration` 0, the CSV's values). A calibration
  closes the camera and starts a fresh process for the photo, as TakePhoto does.
- **Nothing the photo pipeline uses is written.** The box's calibration files and `pgs_state.txt` are only read.
  The test's own calibration goes to `test_calibration.txt`, which nothing else reads, so the box's photos keep
  their own calibration. Photos go to `photos_test/<name>_<night>_tests/` (named `..._TEST-PGS.jpg` and so on),
  never `photos/`, so they never end up in the data or the backups. The Photos pages list them as nights ending
  in `_tests`. `prepare_image.sh` empties `photos_test/`.
- They don't wait for `photo_interval` (only TakePhoto keeps to it), take TakePhoto's single-instance lock, and are
  refused while the Light test's Party Mode runs. Single frames: no HDR.

## Light test (Debug mode)

One big button per light: on a Pro **Attract A1, A2, A3, External attractor, Photo flash**; on a DIY **Attract A,
Attract B, Photo flash** (`mothbox_hw.test_lights()`). A press switches that light the other way; a lit button
is coloured (UV purple, flash yellow). **All off** switches everything off.

- `mothbox_hw.light_set()` switches one light. On a Pro the 12 V rail comes up first and goes down again with the
  last light. Pro mapping, checked on a real Pro (not in number order): CH3 (GPIO 9) = A1, CH1 (GPIO 5) = A2,
  CH2 (GPIO 6) = A3, CHEXT = EXT (plus GPIO 7 on early PCBs).
- What the buttons show is read back from the pins, so it is right even if something else switched a light.
- Debug mode only, and refused while a photo is being taken (TakePhoto running, or the Test photo).
- **Everything switches off by itself 2 minutes after the last press** (`light_test.AUTO_OFF_S`), so a phone
  that wandered off never leaves the UV burning. The page shows the countdown.
- **The flash on its own goes off after 30 s** (`light_test.FLASH_MAX_ON_S`): its LEDs overheat if left on for
  about a minute (TakePhoto arms a 45 s flash watchdog for the same reason). 6.2.0 let it stay on for 2 minutes.

**Party Mode (6.2.1):** the same light show the box runs in Party mode (`mothbox_hw.party()`, now shared with `Party.py`): the flash,
off, the Mothbeams, everything, off -- over and over. Switching every light and the 12 V rail that often is also a
stress test of the lights and the power supply. It runs 60 s, or until stopped with **Run until stopped** on, at
0.25x to 4x Party mode's speed (**Slower** / **Faster**, which work while it runs; 1x is a step every 0.2 s, as in
Party mode). Pressing a light, **All off** or **Stop** ends it with every light off; no test photo while it runs.

## Restart and shut down (6.2.1)

On the home page, **Restart or shut down** (`webapp/power.py`), each with a confirm step. Pulling the power while
the box writes is how SD cards get corrupted, so this is the safe way to turn it off before unplugging. What
happens: the session state becomes `shutting_down` (cron starts no photo), every light goes off (and the party
show stops), the e-ink shows **SHUT DOWN -- safe to unplug** (with when it wakes up again, from the clock chip's
alarm, or how to start it) or **RESTARTING**, then `sync` and `shutdown -h now` / `shutdown -r now`, as the
Scheduler's own power-off. The same guards as the Scheduler: refused while the first-boot disk unpacking runs or a
photo is being taken; a staged bootloader update turns a shut down into a restart, which finishes it.

## Clock (setting the time from a phone)

In the field there is often no internet, so no network time, and a box whose coin cell died shows **CLOCK
LOST** and runs its schedule on a wrong clock. The **Clock** page shows the box's time next to the phone's
(live) and the difference, with one button: **Set the box's clock to this phone's time** (`clock_sync.py`).

- A button, never automatic: a phone with a wrong clock, or several phones at once, must not move the box's
  clock behind anyone's back. The home page shows a red "The box's clock is wrong" card when the box's time
  is 2+ minutes off the phone's (checked in the browser), or when it says CLOCK LOST.
- It does what setting the time by hand (manualTime) does: the system clock (`date -u -s @<UTC>`), the RTC
  (`hwclock -w`, so the next boot and the wake alarms have it), CLOCK LOST cleared, the e-ink redrawn.
- The phone sends UTC milliseconds, so time zones play no part. If the phone's zone differs from the box's, the
  page warns and points at the Time zone setting; it never changes the zone itself.
- A time before this firmware was built, or decades ahead, is refused. With internet, network time stays on and
  in charge. Outside Debug the page suggests a restart, since a running session worked out its times with the old clock.

## Status page

What the e-ink shows, plus what `Diagnostics.py` records each session: the light sensor (noting when the box's
own lights are on), every 1-Wire temperature probe (the board's, and any external ones; the Pro's sensor rail is
raised for the reading and put back, as Diagnostics does), CPU temperature, the Pi's 5 V input and its
under-voltage/throttling flags since boot, the clock chip and coin cell, network time, which board was detected
and its I2C devices, the GPS setting, location and last GPS time. The slow readings are cached for a minute and
are not taken while a photo is being taken (the last ones are shown, marked).

## Logs

Tested with a 200 MB `Diagnostics.log` (its size cap) and 300 other logs: the list and every page stay fast,
because a page only ever reads the end of a file (100 KB, "Show earlier lines" up to 3.2 MB) and downloads are
streamed. A download sends exactly the size it announced, even while the log is still being written.

## The look

Every page has the same bar at the top -- the moth from the settings editors and the box's name (tap it for Home)
-- then a breadcrumb trail (`Home > Photos > 2026-12-16`). Each part has its own colour (settings green, status
blue, photos amber, logs grey, the tests red, PIN violet), the home page groups its cards (Basic Setup, Advanced Setup,
Check, See Activity, The box, Access), and the pages follow the phone's light or dark setting. The two editors show the same breadcrumb
line, only when the box serves them (opened from the SD card they look as before).

**Home screen icon:** `/manifest.webmanifest` and the icons in `static/` let a phone add the app to its home
screen ("Add to Home Screen"). On the hotspot the address never changes, so the icon always works there.

## Hotspot name per box, and the phone's "no internet" warning

**`webapp/setup_hotspot.sh` is run once on the image master** (`sudo bash
/home/pi/Desktop/Mothbox/webapp/setup_hotspot.sh`; safe to repeat;
`scripts/prepare_image.sh` warns if it was never run). It makes the per-box hotspot name work:
`Scheduler.py` writes `mothbox-<box name>` to `/var/lib/mothbox/state/hotspot_ssid.txt` and changes the saved
hotspot profile (`net_info.apply_hotspot_name`; accents and symbols dropped, 32 characters at most), and the
script makes `/usr/bin/accesspopup` read that file, so a profile it has to recreate keeps the name too. Rename the
box and the hotspot is renamed at the next boot (a hotspot that is up restarts once).

**The phone's "no internet" warning is not handled, on purpose.** Android tests each wifi network for internet.
The hotspot has none, so Android says "no internet" and, with mobile data on, may move Chrome to mobile data in
the middle of a page (`ERR_NETWORK_CHANGED`). **Turn mobile data off on the phone while using the box**, or
answer "Stay connected" to the no-internet prompt (Android remembers it per network name, so with a different
name per box the prompt comes once per box).

*History:* a test build answered the phone's internet checks itself (a `web_portal` setting with `redirect` and
`internet` modes, plus a hotspot DNS file pointing every name at the box). It worked on the phones tried, but the
project chose the plain behaviour. If it is ever wanted again, see the git history of `web_config.py`
("captive portal") and `setup_hotspot.sh`.

## Known behaviour to watch on real phones

- **In Debug the hotspot is kept steady.** While the hotspot is up and the box has saved
  networks, AccessPopup scans for them every 2 minutes (`iw ... scan ap-force`), which can
  drop the phone using the web app. In **Debug**, the network watcher (`net_info.py --watch
  --debug`) stops `AccessPopup.timer` the first time it sees the hotspot up, until the next
  boot (logged in `logs/web_config_log.txt`). The hotspot then stays up even if a saved
  network comes into range. In HI POWER the timer keeps running, and the editors
  still say so if a save is cut off ("Lost the connection -- nothing was saved").
- **The hotspot has no internet.** Phones may ask to switch networks or drop the
  connection; keep it, or turn mobile data off (see the section above).
- If a known network comes into range the box leaves the hotspot for it (and the address changes).
  The display footer updates.

## A browser hangs, then "unable to connect" (Android 17)

Android 17 blocks connections to local addresses (like the box's `10.0.0.1`) by default for apps
that target Android 17, until the user grants a **Nearby devices / Local network** permission
(`ACCESS_LOCAL_NETWORK`; [Android docs](https://developer.android.com/privacy-and-security/local-network-permission)).
A blocked connection simply times out, which looks exactly like the box not answering, and the
box's log shows nothing from that browser. Apps that target older Android versions are not affected, so
one browser can work while another on the same phone fails. Firefox for Android added the permission in
version 155 ([Mozilla bug 2044968](https://bugzilla.mozilla.org/show_bug.cgi?id=2044968)); it also has its own
site setting, "Local network devices"
([Mozilla help](https://support.mozilla.org/en-US/kb/control-personal-device-local-network-permissions-firefox-android)).

Check: Android Settings > Apps > the browser > Permissions > **Nearby devices** (Allow), and in Firefox
Settings > Site settings > Local network devices. A control test that does not involve the Mothbox: open the
router's admin page (e.g. `http://192.168.1.1/`) in the same browser on home wifi; if that hangs too, it is the
phone, not the box. (Status: found while testing an Android 17 phone with Firefox 162, where Chrome
worked and Firefox hung; whether this permission is the cause there was still being confirmed.)

## Testing on phones (checklist)

0. Once per image: `sudo bash webapp/setup_hotspot.sh`, reboot.
1. Out of range of saved wifi (or `sudo accesspopup -a`), Debug mode: `mothbox-<name>` appears
   (the name on the e-ink display). With two boxes on at once, each shows its own.
2. Join it with mobile data OFF and open `http://10.0.0.1/` in the browser. (With mobile data on, Android may
   say "no internet" and Chrome may show `ERR_NETWORK_CHANGED`: expected.)
3. Open both editors, change a value, Save: the status line says it saved. Reload to confirm.
4. Set a PIN on the **Web app PIN** page. Open the home page from a second phone: it asks for the PIN.
5. Try a wrong PIN five times: sign-ins pause for a minute.
6. Turn wifi off and on on the phone mid-edit, Save: expect the "lost the connection" message.
7. Open **Box status**: it should match the e-ink screen (mode, next wake, battery, storage, alerts). Unplug the camera and wait for the refresh: a red CAMERA DISCONNECTED bar appears.
8. Open **Photos**: nights are listed newest first; open one, thumbnails appear as you scroll; tap one for the preview, then **Download full size** and check the file arrives on the phone.
9. Open **Logs**: the files are listed, most recently written first; open `Scheduler_log.txt` (newest lines at the bottom), use **Show earlier lines**, and **Download** one to the phone.
10. In **Debug mode** open **Take a test photo**, read the warning and press the button. The photo is taken, everything goes off again, the page shows the photo, and **Open it to see or download the full size** works. Press the button twice quickly: the second press must not start another. Right after a photo, with `photo_interval` above 1, the page must say how long to wait and reload itself when ready. Note `last_photo_time.txt` and `lastcalibration.txt` before and after: only TakePhoto's own updates (a new photo time, a new calibration time if it calibrated) may appear. In Active, HI POWER or Party the page must say it only works in Debug mode.
10b. **Test photo types:** run **Run the camera calibration** with the target in front of the box: the page shows the focus distance and "Focused". Take a **Pseudo-global shutter photo** (Pro) and a **Regular photo** and compare; **Calibrated photo without the flash** should be much darker at night; **auto exposure and focus** should give a normally exposed view. Each lands in Photos under a night ending in `_tests`, never in the normal nights. Afterwards `aflensposition.txt`, `lastcalibration.txt` and `pgs_state.txt` must be unchanged.
11. In **Debug mode** open **Light test**: each button switches only its own light (A1/A2/A3/EXT must light the lights marked so on the board), the lit buttons are coloured, **All off** works, and with no press for 2 minutes everything goes off by itself. The flash on its own goes off after 30 s.
11b. **Party Mode:** start it: the lights cycle as in Party mode and it stops by itself after 60 s. **Faster** / **Slower** change it while it runs; with **Run until stopped** on it keeps going until **Stop**. Watch the battery voltage on the Status page meanwhile: a supply that browns out here would also brown out in the field.
11c. **Restart / shut down:** Restart: the box comes back and the page reloads by itself. Shut down: the lights go off, the screen says SHUT DOWN (with the wake-up time if one is set), and the box is off. With **WEB_CONFIG** set to OFF (Mothbox settings, then restart) the web app must not start at all; with DEBUG_HIPOWER it must also run in HI POWER; it must never run in Party mode.
12. **E-ink in Debug:** away from saved wifi, the screen shows the two QR codes. Scan **1** with the phone camera: it offers to join `mothbox-<name>`. Scan **2**: it opens the page. On a saved network the screen shows that network's name and only QR code **2**. Before an address arrives it shows "WIFI STARTING...", and it redraws by itself once the hotspot is up.
13. In Debug, keep the phone on the hotspot for 5+ minutes near a saved network: it must not be dropped (the log says the AccessPopup rescans were paused).
14. Add the page to the phone's home screen: the moth icon appears, and the icon opens the app.
14b. **Clock:** with no internet, set the box's clock wrong (`sudo date -s "2026-01-01 00:00"`), open the home page: the red clock card appears. On the Clock page the difference shows; press the button: the box's time matches the phone, `sudo hwclock -r` shows it too, and after a reboot it is still right. With CLOCK LOST on the e-ink, setting the clock clears it.
14c. **Status:** the light sensor changes when you cover it, the board temperature is sensible, and the Pi 5 V input and "Power problems since boot" are filled in.
15. Clear `web_pin` on the SD card (or leave the PIN blank on the PIN page) to turn it off again.

## Later

Test photo outside Debug mode (see above), optional `wifi_priority` setting, a unique hostname
per box (`mothbox-<name>.local`), a password on the hotspot itself (the `accesspopup` script removes
it by design).
