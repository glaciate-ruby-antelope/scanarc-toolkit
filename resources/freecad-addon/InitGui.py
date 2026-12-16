# ScanArc tools: a button bar in every FreeCAD workbench.
#
# Installed by ScanArc toolkit (File > Update FreeCAD Tools...) into FreeCAD's
# Mod folder as Mod/ScanArc. Each button runs one of the ScanArc macros kept
# in this folder's macros/ subfolder. ScanArc toolkit replaces the whole folder
# on every update: do not edit it here.
#
# The code lives in ScanArcTools.py: FreeCAD runs this file in a way that
# hides its own top-level names from its functions.
#
# Licence: AGPL-3.0-or-later (part of ScanArc toolkit).

import ScanArcTools

ScanArcTools.setup()
