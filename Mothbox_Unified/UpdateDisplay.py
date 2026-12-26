#!/usr/bin/python
# -*- coding:utf-8 -*-

"""
This script works with the Waveshare epaper 2.13in display
it will collect information about the pi
refresh the display
and then power off the display
leaving a 0 power high contrast display to view in the field.

--------------------------------------------------------------------------
FIRST-BOOT FILESYSTEM EXPANSION NOTICE
--------------------------------------------------------------------------
On a freshly-flashed, shrunk image, the root filesystem is expanded to fill
the SD card on first boot. That can take a little while, and if this script
runs during that window the disk-usage numbers it would normally show are
meaningless (they reflect the shrunk size, not the real card size). Rather
than show wrong numbers -- or worse, do a bunch of slow/irrelevant work
(USB mount wait, voltage sensor reads, photo counting) while the resize is
still happening -- this script checks filesystem_needs_expansion() from
firstboot_guard.py (installed alongside the scheduler) FIRST. If expansion
looks incomplete, it shows a simple "please wait" screen and exits early.
--------------------------------------------------------------------------
"""
import sys
import os
from pathlib import Path
import subprocess
import re


picdir = "/home/pi/Desktop/Mothbox/scripts/RaspberryPi_JetsonNano_Epaper/pic"
#picdir = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'pic')
libdir = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'lib')
sys.path.append("/home/pi/Desktop/Mothbox/scripts/RaspberryPi_JetsonNano_Epaper/lib")


import logging

# Pin gpiozero's backend BEFORE importing waveshare_epd (which imports gpiozero
# and instantiates the pins at import time).
#
# A 2025 Raspberry Pi OS kernel update renumbered the gpiochip devices -- the
# header GPIO now shows up as /dev/gpiochip11..15 instead of 0..4. gpiozero
# 2.0.1's LGPIOFactory only probes the low numbers, so it fails with
# "can not open gpiochip" and falls back down its factory chain. The rpigpio
# factory (the rpi-lgpio shim) handles the new numbering fine and is what the
# rest of the Mothbox scripts already use via `import RPi.GPIO`.
#
# Naming it explicitly does two things: silences the PinFactoryFallback warning,
# and stops gpiozero from ever sliding further down the chain to the `native`
# factory, which pokes /dev/mem directly and is not reliable on a Pi 5.
# setdefault() so it can still be overridden from the environment when debugging.
os.environ.setdefault("GPIOZERO_PIN_FACTORY", "rpigpio")

from waveshare_epd import epd2in13_V4
import time
import traceback

# Every screen is drawn by display_render.py (pure PIL, no hardware), so the
# layout can be iterated on a computer with tools/display_mock.py.
import display_render


# --- First-boot filesystem-expansion check (see firstboot_guard.py) ---
# Lives alongside scheduler.py at /home/pi/Desktop/Mothbox/. Import failures
# are handled gracefully -- this display script should never crash just
# because the guard module is missing or older.
try:
    from firstboot_guard import filesystem_needs_expansion
except Exception as _e:
    print(f"[UpdateDisplay] Could not import firstboot_guard ({_e}) -- "
          f"skipping first-boot expansion check.")
    filesystem_needs_expansion = None
# --- End first-boot import ---

# Everything the screen shows is read by box_info.py, which the web app's Status page
# shares, so the phone and the e-ink always agree.
import box_info

# --------------------------------------------------------------------
# One drawer at a time. The boot run, the Scheduler's 10-minute --refresh
# and the network watcher (net_info.py --watch) can all want the panel at
# once, and two processes talking SPI to it at the same time garble it.
# A later run waits for the earlier one to finish, then draws the newer
# state; if the panel is still busy after PANEL_WAIT_S it skips this
# update (the next one comes along soon enough).
# --------------------------------------------------------------------
PANEL_LOCK = "/run/mothbox_display.lock"
PANEL_WAIT_S = 120

def panel_lock():
    """An open, locked file (keep it until the panel is asleep), or None if the panel stayed busy."""
    import fcntl
    try:
        f = open(PANEL_LOCK, "w")
    except OSError as e:
        print(f"[UpdateDisplay] cannot open {PANEL_LOCK} ({e}) -- drawing without the lock")
        return True
    deadline = time.time() + PANEL_WAIT_S
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            if time.time() > deadline:
                f.close()
                return None
            time.sleep(1)


# --------------------------------------------------------------------
# A notice instead of the status (the web app's Restart / Shut down):
#   python3 UpdateDisplay.py --message "SHUT DOWN" "Safe to unplug." ...
# Drawn and left up; nothing is gathered.
# --------------------------------------------------------------------
if "--message" in sys.argv[1:]:
    _args = sys.argv[sys.argv.index("--message") + 1:]
    try:
        image = display_render.render_message(_args[0] if _args else "", _args[1:])
        lock = panel_lock()
        if lock is None:
            print("[UpdateDisplay] the panel stayed busy -- notice not shown")
            sys.exit(0)
        epd = epd2in13_V4.EPD()
        epd.init()
        epd.display(epd.getbuffer(image))
        epd.sleep()
        print(f"[UpdateDisplay] notice shown: {_args}")
    except Exception as e:
        print(f"[UpdateDisplay] could not show the notice: {e}")
        traceback.print_exc()
    sys.exit(0)

mode = box_info.read_control(box_info.STATE_DIR, "mode.txt", "mode", "ERRORMODE")
print("Current Mothbox MODE: ", mode)


# --------------------------------------------------------------------
# First-boot filesystem expansion check -- show "please wait" and bail
# out BEFORE any of the slower/less-meaningful info gathering below
# (USB mount wait, voltage sensor reads, disk usage, photo counting).
# --------------------------------------------------------------------
if filesystem_needs_expansion is not None:
    try:
        still_expanding = filesystem_needs_expansion()
    except Exception as e:
        print(f"[UpdateDisplay] Error checking filesystem expansion state: {e}")
        still_expanding = False

    if still_expanding:
        print("[UpdateDisplay] Root filesystem not yet expanded -- showing wait screen.")
        try:
            image = display_render.render_wait()     # logo + "unpacking" notice
            lock = panel_lock()
            if lock is None:
                print("[UpdateDisplay] the panel is busy -- skipping this update")
                sys.exit(0)
            epd = epd2in13_V4.EPD()
            logging.info("init (first-boot wait screen)")
            epd.init()
            epd.display(epd.getbuffer(image))
            logging.info("Display Go to Sleep... (first-boot wait screen)")
            epd.sleep()

        except IOError as e:
            logging.info(e)
        except Exception as e:
            print(f"[UpdateDisplay] Error rendering first-boot wait screen: {e}")

        # Skip the rest of the normal display update this run -- the
        # scheduler / shutdown guard will call this again on a later
        # attempt once the filesystem has finished expanding.
        sys.exit(0)
# --- End first-boot expansion check ---


# ------------- Gathering Information to Display --------------------#

# USB drives take a few seconds to mount after boot. The Scheduler's
# mid-session refreshes (--refresh, every 10 minutes) come long after that.
if "--refresh" not in sys.argv[1:]:
    time.sleep(6)

info = box_info.display_info()
print(f"Mothbox Name: {info['name']}   hardware: {str(info['hw']).upper()}   "
      f"battery: {'?' if info['battery_pct'] is None else round(info['battery_pct'])} %   alerts: {info['alerts']}")

# Debug mode: the screen tells a person how to reach the web app (two QR codes:
# join the hotspot, open the page). Only while the web app is running; if it is
# not, the normal status screen is more use.
network = None
if str(mode).strip().upper() == "DEBUG":
    try:
        import net_info
        network = net_info.display_network()
        if network.get("state") == "off":
            network = None
    except Exception as e:
        print(f"[UpdateDisplay] could not read the network ({e}) -- showing the status screen")
        network = None

# The Mothbox logo is shown on the first update after each boot. It takes the
# place of the clear-to-white refresh this script always did before drawing,
# so it costs no extra refresh -- only LOGO_HOLD_S of looking at it. /run is
# a tmpfs, so the flag is gone again after the next reboot.
LOGO_FLAG = "/run/mothbox_display_logo_shown"
LOGO_HOLD_S = 2

# ------------- Drawing --------------------#
# Render BEFORE touching the panel: if drawing fails, the panel is never
# cleared and the previous (stale but useful) screen stays up.
try:
    if network is not None:
        print(f"[UpdateDisplay] Debug network screen: {network}")
        image = display_render.render_network(info, network)
    else:
        image = display_render.render_status(info)
    logo = None
    if not os.path.exists(LOGO_FLAG):
        logo = display_render.render_logo(info["hw"], info["version"])

    lock = panel_lock()
    if lock is None:
        print(f"[UpdateDisplay] the panel was busy for {PANEL_WAIT_S} s -- skipping this update")
        sys.exit(0)
    logging.info("Mothbox Epaper Display")
    epd = epd2in13_V4.EPD()
    logging.info("init and Clear")
    epd.init()
    if logo is not None:
        epd.display(epd.getbuffer(logo))
        try:
            with open(LOGO_FLAG, "w") as f:
                f.write("shown\n")
        except OSError as e:
            print(f"[UpdateDisplay] could not write {LOGO_FLAG} ({e}) -- logo will show again next time")
        time.sleep(LOGO_HOLD_S)
    else:
        epd.Clear(0xFF)

    logging.info("E-paper refresh")
    epd.init()
    epd.display(epd.getbuffer(image))

    logging.info("Display Go to Sleep...")
    epd.sleep()

except IOError as e:
    # SPI/GPIO failures land here (spidev.open raises OSError/IOError when
    # /dev/spidev0.0 is missing, e.g. SPI turned off in config.txt after an
    # OS update). logging.info() is invisible at the default WARNING level,
    # so print the real error and traceback instead of failing silently.
    print(f"[UpdateDisplay] E-paper I/O error: {e}")
    traceback.print_exc()

except Exception as e:
    print(f"[UpdateDisplay] Unexpected error while updating display: {e}")
    traceback.print_exc()
    
except KeyboardInterrupt:    
    logging.info("ctrl + c:")
    epd2in13_V4.epdconfig.module_exit(cleanup=True)
    exit()


'''
    logging.info("1.Drawing on the image...")
    image = Image.new('1', (epd.height, epd.width), 255)  # 255: clear the frame    
    draw = ImageDraw.Draw(image)
    draw.rectangle([(0,0),(50,50)],outline = 0)
    draw.rectangle([(55,0),(100,50)],fill = 0)
    draw.line([(0,0),(50,50)], fill = 0,width = 1)
    draw.line([(0,50),(50,0)], fill = 0,width = 1)
    draw.chord((10, 60, 50, 100), 0, 360, fill = 0)
    draw.ellipse((55, 60, 95, 100), outline = 0)
    draw.pieslice((55, 60, 95, 100), 90, 180, outline = 0)
    draw.pieslice((55, 60, 95, 100), 270, 360, fill = 0)
    draw.polygon([(110,0),(110,50),(150,25)],outline = 0)
    draw.polygon([(190,0),(190,50),(150,25)],fill = 0)
    draw.text((120, 60), 'e-Paper demo', font = font15, fill = 0)
    draw.text((110, 90), u'微雪电子', font = font24, fill = 0)
    # image = image.rotate(180) # rotate
    epd.display(epd.getbuffer(image))
    time.sleep(2)
    
    # read bmp file 
    logging.info("2.read bmp file...")
    image = Image.open(os.path.join(picdir, 'MBlogoBWnoversion.bmp'))
    draw = ImageDraw.Draw(image)
    draw.text((120, 100), 'version 5.0.0', font = font15, fill = 255)

    epd.display(epd.getbuffer(image))
    time.sleep(1)
    
    
        time.sleep(15)

    
    
    # read bmp file 
    logging.info("More info .read bmp file...")
    #image = Image.open(os.path.join(picdir, 'MBlogoBWsmall.bmp'))
    image = Image.open(os.path.join(picdir, 'MBlogoBWsmall.bmp')).rotate(90, expand=True)
    draw = ImageDraw.Draw(image)
    draw.text((120, 20), 'version 5.0.0', font = font15, fill = 255)
    draw.text((60, 0), "Name: "+mbname, font = fontHeaders, fill = 255)

    draw.text((30, 60), "mothbox is ACTIVE", font = font15, fill = 255)

    
    draw.text((30, 80), "current time: "+time.strftime('%H:%M:%S') +" UTC:-5", font = font15, fill = 255)
    draw.text((30, 100), 'next op:'+nexttime, font = font15, fill = 255)
    #image=image.rotate(90)

    epd.display(epd.getbuffer(image))
    #time.sleep(15)
    
    
    
    
    # read bmp file on window
    logging.info("3.read bmp file on window...")
    # epd.Clear(0xFF)
    image1 = Image.new('1', (epd.height, epd.width), 255)  # 255: clear the frame
    bmp = Image.open(os.path.join(picdir, 'MBlogoBW.bmp'))
    image1.paste(bmp, (2,2))
    image1.rotate(90)
    
    epd.display(epd.getbuffer(image1))
    time.sleep(2)
    
    
    # # partial update
    logging.info("4.show time...")
    time_image = Image.new('1', (epd.height, epd.width), 255)
    time_draw = ImageDraw.Draw(time_image)
    epd.displayPartBaseImage(epd.getbuffer(time_image))
    num = 0
    while (True):
        time_draw.rectangle((120, 80, 220, 105), fill = 255)
        time_draw.text((120, 80), time.strftime('%H:%M:%S'), font = font24, fill = 0)
        epd.displayPartial(epd.getbuffer(time_image))
        num = num + 1
        if(num == 10):
            break
    
    #logging.info("Clear...")
    #epd.init()
    #epd.Clear(0xFF)
'''