# Mothbox_Firmware
This is where the firmware (software running on the device) is developed for the Mothbox. It's copied originally over from https://github.com/Digital-Naturalism-Laboratories/Mothbox/tree/main/Firmware so you can check that out if you want to see the full history

# Firmware trees in this repo

| Folder | What it is |
|---|---|
| `Mothbox_Unified/` + `mothbox_custom_Unified/` | **6.x -- one firmware for both the Pro and the DIY.** Detects the board at boot. Start here. |
| `Mothbox_Pro/` + `mothbox_custom_Pro/` | 5.x Pro-only firmware (frozen at 5.3.2) |
| `Mothbox_DIY/` + `mothbox_custom_DIY/` | 4.x DIY-only firmware (frozen at 4.18.3) |

Deploy `Mothbox_Unified/*` to `/home/pi/Desktop/Mothbox/` and `mothbox_custom_Unified/*` to `/boot/firmware/mothbox_custom/`.

`mothbox_custom_Unified/system/controls/` deliberately contains only `softwareversion.txt`, `safetygb.txt`, `onlyflash.txt` and `defaults/`. Every other control file (name, mode, schedule, nextwake, switches, hardware, GPS, calibration, timestamps) is per-box state that the box regenerates at boot, so copying the folder over a live box is safe. Never commit those generated files; a committed `name.txt` once renamed a box to `strongAbanto` until its next reboot.

## Deploying to a box

> **New in the phone settings web app:** the image needs a one-time step (`webapp/setup_hotspot.sh`) that is not part of an
> ordinary rsync. Image maintainers: read `Mothbox_Unified/webapp/README.md`, section "For the image maintainer", and step 11
> of `Mothbox_Unified/zzzz_NewImageChecklist.txt`.

Run both from the **Mac**, not from an SSH session on the Pi:

```bash
# firmware -> ext4 root partition (-a is correct here)
rsync -av --exclude '__pycache__' \
  ~/Documents/GitHub/Mothbox_Firmware/Mothbox_Unified/ \
  pi@mothbox.local:/home/pi/Desktop/Mothbox/

# settings -> FAT boot partition. FAT has no Unix ownership, so -a's chown
# always fails there with "Operation not permitted" and exit 23 even though the
# files transfer fine; --no-perms/owner/group keeps the run clean.
rsync -rltv --no-perms --no-owner --no-group --rsync-path="sudo rsync" \
  ~/Documents/GitHub/Mothbox_Firmware/mothbox_custom_Unified/ \
  pi@mothbox.local:/boot/firmware/mothbox_custom/
```

Neither uses `--delete`: the first path also holds `photos/` and `logs/`, the second holds each box's own control files.

Then on the Pi, check the box and install the reference `config.txt`:

```bash
bash /home/pi/Desktop/Mothbox/scripts/setup_new_image.sh          # report only
bash /home/pi/Desktop/Mothbox/scripts/setup_new_image.sh --apply  # also fix config.txt, then reboot
```

It verifies config.txt, the bootloader EEPROM keys that RTC wake depends on, i2c/spi/1-Wire/camera, Pillow's FreeType support and the Python modules, that every firmware file arrived, and which board the firmware detected. It exits non-zero if anything fails, so it can be run across a fleet.

## How the unified firmware tells a Pro from a DIY

Both builds are a Pi 5 with the Arducam 64MP OwlSight. Everything else on the GPIO differs, so `mothbox_hw.py` (the hardware abstraction layer) decides once per boot:

1. `Scheduler.py` calls `mothbox_hw.detect_hardware()` right after the Pi model check.
2. It raises the Pro's switched 3.3 V sensor rail (GPIO 27, active low; unconnected on a DIY), then probes I2C bus 1 for the three **PCA9555 switch expanders at 0x20 / 0x21 / 0x22**. Those chips exist only on the Pro PCB, so finding any of them means **Pro**; finding none means **DIY**. It also identifies the light sensor (LTR-F216A at 0x53 on new PCBs, LTR-303 at 0x29 on old ones, each verified by part id) and identifies the voltage sensor at 0x40 (an INA260 answers with the TI manufacturer id 0x5449; otherwise it is the Pro's INA219).
3. The result is cached in `system/controls/hardware.txt`. Every other script reads the cache, so nothing probes I2C per photo.
4. `hardware,auto|pro|diy` in `mothbox_settings.csv` (also in the settings editor) overrides detection if a box is ever misidentified. If detection cannot run at all, the firmware assumes Pro.

Everything that touches a pin lives in `mothbox_hw.py`; the entry-point scripts (`Attract_On.py`, `Flash_Off.py`, `GetConfigSwitches.py`, ...) are one-line wrappers, so the two boards cannot drift apart again. `python3 tests/test_mothbox_hw.py` exercises both boards' code paths on any machine with fake GPIO and I2C.

What differs per board, all handled inside `mothbox_hw.py`:

| | Mothbox Pro | Mothbox DIY |
|---|---|---|
| Attract lights | GPIO 5/6/9/22 MOSFET channels (+ GPIO 7 pinctrl hack), active high, behind the 12 V rail on GPIO 23 | relay HAT ch1/ch3 on GPIO 26/21, active low |
| Flash | GPIO 19 MOSFET, active high, same 12 V rail | relay ch2 on GPIO 20, active low |
| Config switches | 40 DIP switches via 3 PCA9555 expanders (schedule, days, mode) | OFF jumper GPIO 16, DEBUG jumper GPIO 12; schedule always from the CSV |
| Voltage | INA219 @0x40 behind the 3.3 V sensor rail (GPIO 27) | optional INA260 @0x40, else "UNKNOWN" on the display |
| Other sensors | light sensor: LTR-F216A @0x53 (new PCBs) or LTR-303 @0x29 (old PCBs); DS18B20 on 1-Wire GPIO 4 | none |
| Sensor rail (GPIO 27) | new PCB: switches all five I2C chips. Old PCB: switches only the light sensor and INA219; the expanders are always powered | not present |
| Camera orientation | `VerticalFlip=auto` -> 0 | `VerticalFlip=auto` -> 1 (mounted upside-down) |
| e-paper display | always | optional, tolerated if absent |

# Changelog

## 6.2.2 -- low battery shutoff, open hotspot, web app layout tweaks

- **Low battery shutoff** (`bat_shutoff`, **off by default**): for a box wired straight to a battery with no protection of its own, like a car battery. Below `bat_shutoffVolts` (default 9.0) the box ends its session the normal way (lights off, final backup, wake alarm) and powers off. It wakes at each scheduled window, and goes straight back to sleep until the battery is up to `bat_restartVolts` (default 10.5); the display says LOW BATTERY: OFF UNTIL 10.5V. **9.0 suits a 12 V lithium-ion pack; a 12 V lead-acid battery needs about 11.8 / 12.4.** Three low readings in a row, a minute apart and never during a photo, are needed. It works in Active and HI POWER, never in Debug or Party. With no voltage sensor it does nothing and the display says NO VOLTAGE SENSOR. All of it is in `low_battery.py`.
- **The hotspot is open again.** Images up to 6.2.1 shipped it with AccessPopup's built-in password. Every boot now takes that password off the saved hotspot, `webapp/setup_hotspot.sh` stops AccessPopup from putting it back (**run it again on the image master**), and `prepare_image.sh` checks both.
- **Home page** regrouped: **Basic Setup** (Mothbox settings, Clock -- the two things almost every deployment changes), **Advanced Setup** (Camera settings), **Check** (Light test, Take a test photo, Status), **See Activity** (was "Look back": Photos, Logs).
- **Mothbox settings editor**: sections now run Time & place, Schedule, Identity (just the name), Device, WiFi, HI POWER, Cloud upload, Web app and any other settings. The hardware, clock battery and GPS settings moved to the top of Device.
- **Those three are now part of the device written into every photo** (`device.customFields`: `mothboxHardware`, `clockBattery`, `gpsModule`), with the board the firmware really found in place of "auto". Forcing the hardware to Pro or DIY also switches a standard device type to match.
- **Light test**: the light show is called **Party Mode** (button **Start Party Mode**).

## 6.2.1 -- web app: on/off setting, restart and shut down, test photo types, Party Mode

- **`WEB_CONFIG`** (Mothbox settings, "Web app"): `DEBUG` (default) runs the web app in Debug mode only, `DEBUG_HIPOWER` in Debug and HI POWER, `OFF` never. Party mode never runs it (6.2.0 ran it in Debug, Party and HI POWER). From Scripsi's review: a root web app on plain http with at most a PIN is too open for a box sitting on a shared network for hours.
- **Restart or shut down** from the web app, with a confirm step: lights off, the e-ink says SHUT DOWN (safe to unplug, and when it wakes) or RESTARTING, then the Scheduler's own power-off command. Refused while the disk is still unpacking or a photo is being taken; a staged bootloader update turns a shut down into a restart.
- **Test photo types**: besides the default (TakePhoto.py, unchanged), a forced pseudo-global or regular photo, the camera calibration on its own, a calibrated photo without the flash, and a photo without the flash with auto exposure and focus. They run `webapp/test_camera.py`, which has TakePhoto's steps but never writes the box's calibration or pseudo-global state, keeps its own calibration, and saves into `photos_test/` (nights ending in `_tests`), never `photos/`.
- **Light test**: Party Mode -- the box's Party mode light show, also a stress test of the lights and power supply -- for 60 s or until stopped, at 0.25x-4x speed. `Party.py` now runs the same `mothbox_hw.party()`. **The flash on its own now goes off after 30 s** (6.2.0 allowed 2 minutes; its LEDs overheat after about one).

## 6.2.0 -- settings from a phone (web app)

In Debug, Party and HI POWER the box serves a small web app: join its network (known wifi first, hotspot as the fallback), open its address, and use it from a phone or laptop. No SD card needed. Design, decisions and the phone test checklist: `Mothbox_Unified/webapp/README.md`. **Run `webapp/setup_hotspot.sh` once on the image master** (per-box hotspot name).

- **Pages:** the Mothbox and camera settings editors (save straight to the box), Status (what the e-ink shows, plus more), Photos (nights, thumbnails, full-size download), Logs (read or download), and in Debug mode a **Test photo** and a **Light test** (one big button per light: A1, A2, A3, EXT and the flash on a Pro; everything goes off 2 minutes after the last press). One look throughout: a header with the moth and the box name, breadcrumbs, a colour per section, light/dark, and a home-screen icon.
- **Connecting:** the hotspot is open and named after the box (`mothbox-<name>`), at `http://10.0.0.1/`. In **Debug the e-ink shows two QR codes**: 1 joins the hotspot, 2 opens the page (the address in capitals, the smallest and sturdiest code). On a saved network it shows that network's name and the page's code. In Party and HI POWER the status footer shows the address. In Debug, AccessPopup's 2-minute rescans are paused while the hotspot is up, so the phone is not dropped. Phones: airplane mode on, then wifi on.
- **Safety:** secrets in the settings file are hidden in the browser; an optional PIN (off by default; clear `web_pin` on the SD card if forgotten). Saves are validated and written atomically, only when Save is pressed. A failed wifi join no longer writes the wifi password into the Scheduler log.
- **The Test photo stays out of the photo pipeline:** `TakePhoto.py` is unchanged and run as cron runs it; the web app never writes its state files (photo time, calibration time), it only reads them to say how long to wait and whether the camera will re-focus first.
- **E-ink and Status share one reader** (`box_info.py`), so they always agree. `UpdateDisplay.py` locks the panel, so the boot run, the 10-minute refresh and the network watcher never draw at once.
- **Startup:** the web app starts as soon as the wifi is on; only Debug waits (up to 20 s) for an address before the first screen. Running `Scheduler.py` again by hand does not start a second web app.
- **Clock from the phone:** a Clock page shows the box's time next to the phone's and sets the box (system clock and RTC) from the phone with one button, clearing CLOCK LOST; the home page warns when the box is 2+ minutes off. For the field, where there is no network time.
- **Status page** also shows what Diagnostics records: light sensor, temperature probes, the Pi's 5 V input and under-voltage flags, the clock chip and coin cell, the detected hardware and the GPS.
- **Debug screen** says "CURRENT WIFI: <name>"; on a saved network, "Current Wifi:" and the name. The Light test's A1/A2/A3 match the board's markings (checked on a Pro: CH3 = A1, CH1 = A2, CH2 = A3).
- **Logs:** tested with a 200 MB log; downloads send exactly the announced size while a log is still being written.
- **Photos page on a 1 GB Pi:** one full-size preview is made at a time (two thumbnails), and each night's file list is read once rather than once per thumbnail.

## 6.0.2 -- storage safety and bounded shutdown

Both changes target the same field failure: Oct 2026, 3 of 6 deployed boxes ran one session, never woke again, and would not boot (solid green LED, no SD activity) -- a corrupted FAT boot partition.

**Runtime state moved off the FAT boot partition.** `/boot/firmware` is FAT32 with no journal, and it also holds `config.txt`, `start*.elf`, `kernel*.img` and `overlays/` -- read by the bootloader before any Python runs. A power cut while rewriting a control file there can orphan clusters belonging to the kernel, and then the box will not boot at all; no Python fallback can help because no Python ever runs. The firmware was writing ~725 fsync'd files a night to it, ~590 from TakePhoto alone (`last_photo_time.txt` and `camera.txt`, once per photo).

- New `mothbox_paths.py` defines the split. The boot partition now keeps only what humans edit (`mothbox_settings.csv`, `camera_settings.csv`, the HTML editors, `timezone_list.txt`, `reference_boot_config.txt`) plus the shipped read-only files (`softwareversion.txt`, `safetygb.txt`, `onlyflash.txt`, `defaults/`).
- Everything the firmware generates now lives in `/var/lib/mothbox/state/` on journaled ext4.
- No migration step, deliberately: writes always go to ext4, reads prefer ext4 and fall back to the legacy boot copy. A box upgrading in place keeps its name, schedule and calibration, and a firmware update to a shipped file is still picked up immediately.

**Nothing in the shutdown path can hang any more.** A box that never powers off keeps its lights on, flattens the battery and then loses power mid-write, which is how the card got corrupted in the first place.

- `epd2in13_V4.ReadBusy()` was an unbounded `while busy: sleep(10ms)`. A wedged panel hung `UpdateDisplay.py`, which the scheduler runs *during shutdown*. Now capped at 30 s.
- Every `Popen(...).communicate()` (7 of them) replaced with `run_helper()`, which kills the child after 120 s.
- `run_script()` (used for Diagnostics, including at shutdown) now has a 180 s timeout.
- New `arm_shutdown_deadman()`: a detached shell timer armed after the abort guard that force-powers-off at 20 minutes, surviving this process hanging, being killed or crashing. It never fires on a correctly cancelled shutdown.

## 6.0.1 -- field-readiness fixes

- Camera check asks the kernel whether the sensor bound to its driver before waiting. A bad ribbon now reports in under a second instead of after a timeout, a healthy camera never waits, and the retry only runs while the driver is genuinely mid-probe. This removes the false "camera missing" 8-blink that appeared on good boxes when the check ran ~16 s into boot, before the probe had finished.
- Standby blink patterns differ in rhythm, not just count: 2 quick blinks for OK, 8 at half speed for the camera warning.
- The blink now comes before the startup diagnostics, so someone standing at the box gets their answer seconds sooner (~20 s to blink, ~28 s to display).
- GPS is skipped entirely unless gpsd reports an attached device, saving ~10 s on the ~99% of boxes with no GPS.
- `UpdateDisplay.py` draws an "ERROR: CAMERA DISCONNECTED" banner over the normal layout, driven by `system/controls/camera.txt`, which the Scheduler and TakePhoto keep current. E-ink holds the message with no power, so it is still there when someone walks up.
- Autofocus safeguards in `TakePhoto.py`: a failed scan (covered lens, or a moth sitting on it) no longer overwrites the saved lens position, and an optional `LensPositionMin`/`LensPositionMax` range (stock 6 cm to 2.5 m) rejects a focus outside what the box should ever see.
- New `camera_settings_editor.html` for `camera_settings.csv`, with focus distances entered in centimetres.
- Hardware detection accepts any Pro-only I2C chip as proof, scans the full PCA9555 address range, and retries while the sensor rail settles, so older Pro PCBs are no longer misread as DIY.
- Fixed: `Scheduler.py` used `shutil` and `glob` without importing them, which killed the boot at the camera check before the boot lock was released. Added `tests/check_names.py`, which catches used-but-never-imported names that `py_compile` accepts.
- Fixed: `scripts/read5V.py` carried a dead `log_voltage()` referencing an undefined `LOG_FILE`.

## 6.0.0 -- unified firmware (Pro + DIY)

- One set of scripts and one image for both boards; the board is detected at boot (see above).
- `mothbox_hw.py` hardware abstraction layer; all light / rail / switch / voltage pin logic moved there. `Attract_On/Off`, `Flash_On/Off`, `Party`, `DebugMode`, `blink_standby`, `12vOn/Off`, `3v3SensorsOn/Off`, `GetConfigSwitches`, `Diagnostics`, `UpdateDisplay`, `TakePhoto` all dispatch through it.
- New `hardware` setting (auto / pro / diy) in `mothbox_settings.csv` and the editor. New `system/controls/hardware.txt` cache with the detection details.
- `VerticalFlip` in `camera_settings.csv` accepts `auto`.
- New `camera_settings_editor.html` next to the settings editor: edits `camera_settings.csv` with the same drag-and-drop / save-in-place flow. Shows focus distances in centimetres and converts to the diopters the camera wants; refuses the wrong CSV.
- Autofocus safeguards in TakePhoto.py: a failed scan (covered lens) no longer overwrites the saved lens position, and an optional `LensPositionMin`/`LensPositionMax` range (stock 6 cm to 2.5 m) rejects a focus outside what the box should ever see.
- Diagnostics log gains a `Hardware:` line; voltage is logged in one format on both boards (`scripts/read_power.py`), so photo EXIF carries it on both.
- The e-paper footer shows `MOTHBOX PRO` / `MOTHBOX DIY`; photo EXIF `Model` says which body took it.
- Old DIY-only experiments moved to `scripts/legacy_DIY/`; two old Pro pin helpers to `scripts/legacy_Pro/`.
- Includes everything from 5.3.2 (final backup at session end, night-ordered hours on the display, correct EXIF, config.txt reference, 456 MHz camera link).

# Older changelog (Pro 5.x and DIY 4.x versions)

## 5.2.1 + 4.18.1 minor bugfix  WITH LARGE NAMING CHANGES

It turns out the way i was kind of hashing the raspberry pi serial numbers to create unique names for the mothboxes had a flaw that made them not as random as we thought (out of 100 mothboxes we had 4 sets with the same name!)
The names were still pretty random, so it's not that big of a problem, but at some point we need to fix this.

It was a minor correction to the Scheduler.py script, BUT IMPORTANTLY, this means if you upgrade to this firmware, your auto-generated name for your mothbox will change! You can always give it a custom name, but the autoname will very likely change.
So just heads up!


## 5.2.0 + 4.18.0 added minor bugfix 

added a rule via

sudo nano /etc/udev/rules.d/99-usb-mount.rules
ACTION=="add", SUBSYSTEMS=="usb", SUBSYSTEM=="block", ENV{ID_FS_USAGE}=="filesystem", RUN{program}+="/usr/bin/systemd-mount --no-block --collect $devnode /media/%k"
sudo udevadm control --reload-rules
sudo udevadm trigger

to make sure it reads the USB during non GUI modes

and then updated BACKUP and DISPLAY scripts




## 5.2.0

-power and memory saving features like
- Wifi only turns on in DEBUG or PARTY modes, otherwise off
- GUI only loads for DEBUG mode
 ---  This means a RPI 5 2GB can work with this! (image was tested on 2GB)
-Can program the pro with SWITCHES, flip U1 and switches will override internal schedule

-Photo interval - you can set how often photos get taken (default every 1 min). Min 1 minute, in 1 min intervals.


## 4.18.0

-power and memory saving features like
- Wifi only turns on in DEBUG or PARTY modes, otherwise off
- GUI only loads for DEBUG mode
 ---  This means a RPI 5 2GB can work with this! (image was tested on 2GB)

-Photo interval - you can set how often photos get taken (default every 1 min). Min 1 minute, in 1 min intervals.
- Safer writes
- safer segregated files for user input vs system control


## 4.16.4

This image is the latest and greatest for DIY v4 boxes.

Just released a new version of the 4.16 firmware. It has a lot of features I have been waiting to add. Namely:

    Automatically naming the backup folder on the USB after the mothbox’s name
    fixing the battery percent indicator to be a bit more accurate
    blocking mothbox cron functions at boot until the main scheduler.py has fully run (so we can do other sensing more accurately)
    moved “mode” to the controls.txt so other things can read the current mode

Big change: STANDBY mode- doesn’t just turn on when you turn on the mothbox during the day

The big improvement was probably in the UI though. We chunked the information on the epaper a lot better and are working on better fonts that are hinted for low resolution displays (thanks to some person on bluesky who was roasting me over my fonts)



## 5.0.3

This image is the latest and greatest for the new v5 boards.

- UPDATED sudo raspi-update and all that
- Takephoto stores photos in folders with device name now!
- Diagnostics.py can record the sensors
- Diagnostics also allows labels so startup diagnostics are separate than shutdown diagnostics and such
- does v5 board stuff like
-- log light (actually made improvements on arduino script that had lux calculation wrong!)
-- log power
-- log ALL SWITCH STATES at startup!
-There's a dedicated party button now
-Debug switch works
-Active Switch works
-flip camera correctly
- backup remainder changed to 8gb
- update display to refined landscape mode
- scripts for turning attractors and flashes on and off refined


TODO - Board temperature reading has problems because 1-wire service is weird for pi5 apparently. might be a thing in pi kernel to update
