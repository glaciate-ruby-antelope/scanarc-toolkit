# ScanArc tools: the commands behind the ScanArc button bar (see InitGui.py).
#
# Licence: AGPL-3.0-or-later (part of ScanArc toolkit).

import os

import FreeCAD
import FreeCADGui


_FOLDER = os.path.dirname(os.path.abspath(__file__))


# (command, default shortcut, macro file, icon, button text, tooltip, needs an
# open document). Shortcuts: Q for Trim (the user's choice), the rest "X, ..."
# (FreeCAD 26.3 uses no shortcut starting with X). Each can be changed in
# Tools > Customize > Keyboard.
_TOOLS = [
    ("ScanArc_Trim", "Q", "ScanArcTrim.FCMacro", "Trim.svg", "Trim",
     "Click a piece of a Draft line to cut it back to the nearest crossings.\n"
     "Click the button again, Esc or a right-click ends it.", True),
    ("ScanArc_ToDraftLines", "X, L", "ScanArcToDraftLines.FCMacro", "ToDraftLines.svg", "To Draft Lines",
     "Turn the selected shapes (rectangles, polygons, wires) into separate Draft lines,\n"
     "on the same layer and Level. Idea by ChrisCrusoK (FreeCAD forum).", True),
    ("ScanArc_SurfaceToSpace", "X, S", "ScanArcSurfaceToSpace.FCMacro", "SurfaceToSpace.svg", "Surface to Space",
     "Make a room (BIM Space) from the selected closed Draft line,\n"
     "with its number, name and area.", True),
    ("ScanArc_LightDark", "X, D", "ScanArcLightDark.FCMacro", "LightDark.svg", "Light / Dark",
     "Switch the scan images and drawing layers between light and dark background.", True),
    ("ScanArc_ExportPDF", "X, P", "ScanArcExportPDF.FCMacro", "ExportPDF.svg", "Export PDF",
     "Save every print page as one PDF, in drawing number order.", True),
    ("ScanArc_ExportDXF", "X, X", "ScanArcExportDXF.FCMacro", "ExportDXF.svg", "Export DXF",
     "Save what you drew on each plan, facade and section as its own DXF file.", True),
]


class _Tool:
    def __init__(self, folder, key, macro, icon, text, tip, needs_doc):
        self.key = key
        self.macro = os.path.join(folder, "macros", macro)
        self.icon = os.path.join(folder, "icons", icon)
        self.text, self.tip, self.needs_doc = text, tip, needs_doc

    def GetResources(self):
        return {"Pixmap": self.icon, "MenuText": self.text, "ToolTip": self.tip,
                "Accel": self.key}

    def IsActive(self):
        return not self.needs_doc or FreeCAD.ActiveDocument is not None

    def Activated(self):
        # like Macro > Macros... > Execute: a fresh namespace each run
        with open(self.macro, encoding="utf-8") as f:
            code = compile(f.read(), self.macro, "exec")
        exec(code, {"__name__": "__main__", "__file__": self.macro})


# FreeCAD's own global toolbars (the ones Tools > Customize > Toolbars makes
# under "Global") show in every workbench. The ScanArc one is written fresh
# at each start, so it always lists the current tools; a user who switches it
# off there keeps it off.
_BAR = "User parameter:BaseApp/Workbench/Global/Toolbar/ScanArc"


def _write_bar():
    p = FreeCAD.ParamGet(_BAR)
    for name in p.GetStrings():
        if name != "Name":
            p.RemString(name)
    p.SetString("Name", "ScanArc")
    if "Active" not in p.GetBools():
        p.SetBool("Active", True)
    for c in _TOOLS:
        p.SetString(c[0], "ScanArcTools")


def setup():
    folder = _FOLDER
    for name, *rest in _TOOLS:
        FreeCADGui.addCommand(name, _Tool(folder, *rest))
    _write_bar()

