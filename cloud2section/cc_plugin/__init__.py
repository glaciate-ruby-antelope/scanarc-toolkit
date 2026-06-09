"""
cloud2section CloudCompare plugin.

Implements pycc.PythonPluginInterface so CloudCompare loads this at
startup and adds a "cloud2section" action to the Python plugin submenu.

Installation (Flatpak CloudCompare):
    cloud2section install-cc-plugin

Then restart CloudCompare. Plugins → Python → cloud2section opens the panel.
"""

try:
    import pycc
    _HAVE_PYCC = True
except ImportError:
    _HAVE_PYCC = False

_dock_ref = None  # module-level reference prevents GC


def _show_panel():
    global _dock_ref

    from .panel import C2SPanel
    from PyQt5.QtCore import Qt

    if _dock_ref is not None:
        _dock_ref.show()
        _dock_ref.raise_()
        return

    _dock_ref = C2SPanel()

    if _HAVE_PYCC:
        try:
            main_win = pycc.GetInstance().getMainWindow()
            main_win.addDockWidget(Qt.RightDockWidgetArea, _dock_ref)
            return
        except Exception:
            pass

    # Fallback: free-floating window
    _dock_ref.setFloating(True)
    _dock_ref.resize(360, 700)
    _dock_ref.show()


if _HAVE_PYCC:
    class C2SPlugin(pycc.PythonPluginInterface):
        def __init__(self):
            super().__init__()

        def getActions(self):
            return [
                pycc.Action(
                    name="cloud2section",
                    target=_show_panel,
                )
            ]

    # CloudCompare scans the module for PythonPluginInterface subclasses
    Plugin = C2SPlugin
