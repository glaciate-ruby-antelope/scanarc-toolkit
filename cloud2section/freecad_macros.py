"""Bundled standalone FreeCAD utility macros and installing them into
FreeCAD's own user Macro directory.

These are NOT generated per-project (unlike freecad_macro.py's per-project
.FCMacro) -- they're fixed utility scripts a user runs from FreeCAD's own
Macro menu against an already-built document: ScanArcExportPDF (combine every
TechDraw page into one ordered PDF), ScanArcExportDXF (one DXF per element),
ScanArcLightDark (toggle transparent x-ray renders between white/black ink
for dark/light CAD viewing -- see projection.generate_xray's `transparent`
param). Version-locked to this app the same way the bundled SVG title-block
template is (see project.bundled_template_path) -- shipped once as package
data and installed on demand, rather than requiring a manual copy-into-
FreeCAD's-Macro-folder step.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from importlib import resources
from pathlib import Path

BUNDLED_MACROS = (
    "ScanArcExportPDF.FCMacro",
    "ScanArcExportDXF.FCMacro",
    "ScanArcLightDark.FCMacro",
)


def bundled_macro_path(name: str) -> Path:
    """Absolute path to one of the bundled utility macros shipped inside
    the installed cloud2section package."""
    return Path(str(resources.files("cloud2section") / "resources" / name))


def _in_flatpak() -> bool:
    return Path("/.flatpak-info").exists() or bool(os.environ.get("FLATPAK_ID"))


def _probe(cmd: list[str]) -> bool:
    """True if cmd runs successfully (short probe, output discarded)."""
    try:
        return subprocess.run(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=30,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _query_freecad_macro_dir(freecad_cmd: list[str]) -> Path | None:
    """Ask a FreeCAD install (native or Flatpak) for its own user Macro
    directory via `FreeCAD.getUserMacroDir()` -- more robust than guessing
    the version-specific path ourselves (e.g. Flatpak's
    `~/.var/app/org.freecad.FreeCAD/data/FreeCAD/v1-1/Macro` -- the "v1-1"
    segment changes across FreeCAD releases, so a hardcoded path would break
    on the next upgrade). Runs `freecadcmd` in console mode (no Gui), which
    is fast and doesn't need a display -- unlike the full Gui app."""
    try:
        proc = subprocess.run(
            [*freecad_cmd, "-c",
             "import FreeCAD; print('C2S_MACRO_DIR:' + FreeCAD.getUserMacroDir(True))"],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in proc.stdout.splitlines():
        if line.startswith("C2S_MACRO_DIR:"):
            p = Path(line[len("C2S_MACRO_DIR:"):].strip())
            return p if p.is_dir() or p.parent.is_dir() else None
    return None


def find_freecad_macro_dir() -> Path | None:
    """Locate FreeCAD's user Macro directory: try a native `freecadcmd` on
    PATH first, then the Flatpak (`org.freecad.FreeCAD`) install. Returns
    None if neither responds -- the caller should tell the user to locate it
    manually rather than guess and silently write to the wrong place.

    When cloud2section itself is running inside a Flatpak sandbox (it is --
    see packaging/flatpak/), neither `freecadcmd` nor the `flatpak` CLI is
    reachable directly: the runtime image doesn't ship them, and even if it
    did, spawning a nested flatpak from inside a sandbox is blocked without
    escaping to the host first. `flatpak-spawn --host` (needs the manifest's
    `--talk-name=org.freedesktop.Flatpak`) runs the same probes/queries on
    the host instead -- same escape used by the removed .FCStd export
    feature's freecad_export.py. `shutil.which` is useless for either
    candidate in the sandboxed branch (it only sees the sandbox's own PATH),
    so both are probed by actually running them on the host."""
    if _in_flatpak():
        host = ["flatpak-spawn", "--host"]
        if _probe(host + ["sh", "-c", "command -v freecadcmd"]):
            found = _query_freecad_macro_dir(host + ["freecadcmd"])
            if found is not None:
                return found
        if _probe(host + ["flatpak", "info", "org.freecad.FreeCAD"]):
            found = _query_freecad_macro_dir(
                host + ["flatpak", "run", "--command=freecadcmd", "org.freecad.FreeCAD"]
            )
            if found is not None:
                return found
        return None

    if shutil.which("freecadcmd"):
        found = _query_freecad_macro_dir(["freecadcmd"])
        if found is not None:
            return found
    if shutil.which("flatpak"):
        found = _query_freecad_macro_dir(
            ["flatpak", "run", "--command=freecadcmd", "org.freecad.FreeCAD"]
        )
        if found is not None:
            return found
    return None


def install_macros(macro_dir: Path) -> list[str]:
    """Copy every bundled macro into `macro_dir` (created if missing),
    overwriting any existing copy so re-running always syncs the version
    that shipped with the currently installed cloud2section. Returns the
    list of installed filenames."""
    macro_dir.mkdir(parents=True, exist_ok=True)
    installed = []
    for name in BUNDLED_MACROS:
        shutil.copyfile(bundled_macro_path(name), macro_dir / name)
        installed.append(name)
    return installed
