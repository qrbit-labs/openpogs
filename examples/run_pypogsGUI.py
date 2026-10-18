# -*- coding: utf-8 -*-
"""
Run the pypogs GUI
==================

Run this script (i.e. type python run_pypogsGUI.py in a termnial window) to start the pypogs Graphical User Interface.
"""
import sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent.parent))

import pypogs

system = pypogs.System()

try:
    pypogs.GUI(system, 500)
except Exception:
    raise
finally:
    system.deinitialize()
