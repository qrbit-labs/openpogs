# -*- coding: utf-8 -*-
"""
Run the OpenPOGS GUI
====================

Run this script (i.e. type python run_openpogsGUI.py in a terminal window) to start the OpenPOGS Graphical User
Interface.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import openpogs

system = openpogs.System()

try:
    openpogs.GUI(system, 500)
finally:
    system.deinitialize()
