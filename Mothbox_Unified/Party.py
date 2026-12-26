#!/usr/bin/python3
"""Party.py -- PARTY mode: cycle all the lights until killed.

Entry point kept for cron / Scheduler.py / TakePhoto.py, which call this
script by path. All pin logic lives in mothbox_hw.py and dispatches on the
detected hardware (Mothbox Pro PCB or DIY relay build). The show itself is
mothbox_hw.party() -- the same one the web app's Light test runs.
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [_HERE, os.path.dirname(_HERE)]
import mothbox_hw

print("----------------- PARTY -------------------")
try:
    mothbox_hw.party()               # flash, off, Mothbeams, all, off -- 0.2 s each, until killed
except KeyboardInterrupt:
    pass                             # party() switches every light off on the way out
