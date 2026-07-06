"""
Direct .FCStd export: run the generated .FCMacro inside a headless FreeCAD
(``freecadcmd``) and save the resulting document.

The macro template is headless-safe (FreeCADGui import guarded, ViewObject
access skipped when there is no GUI), so the exported document contains the
same Arch hierarchy + image planes + datums + lines the macro builds in GUI
FreeCAD; view properties (image click-through, line colours) are applied when
the file is first opened in the GUI.

FreeCAD discovery order:
  1. ``freecadcmd`` on PATH (native install)
  2. the org.freecad.FreeCAD Flatpak (``flatpak run --command=freecadcmd``)
When cloud2section itself runs inside a Flatpak, both candidates are driven on
the host via ``flatpak-spawn --host`` (needs --talk-name=org.freedesktop.Flatpak
in our manifest).

The FreeCAD Flatpak sandbox cannot see /tmp, so the small driver script is
written next to the output file (inside the project folder) and removed after.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

_FREECAD_FLATPAK = "org.freecad.FreeCAD"
_TIMEOUT_S = 600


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


def find_freecadcmd() -> list[str] | None:
    """Command prefix that runs freecadcmd, or None if FreeCAD isn't found."""
    if _in_flatpak():
        # We are sandboxed: escape to the host for both candidates.
        host = ["flatpak-spawn", "--host"]
        if _probe(host + ["sh", "-c", "command -v freecadcmd"]):
            return host + ["freecadcmd"]
        if _probe(host + ["flatpak", "info", _FREECAD_FLATPAK]):
            return host + ["flatpak", "run",
                           f"--command=freecadcmd", _FREECAD_FLATPAK]
        return None

    if shutil.which("freecadcmd"):
        return ["freecadcmd"]
    if shutil.which("flatpak") and _probe(["flatpak", "info", _FREECAD_FLATPAK]):
        return ["flatpak", "run", "--command=freecadcmd", _FREECAD_FLATPAK]
    return None


def _driver_source(macro_path: Path, fcstd_path: Path) -> str:
    """Python driver executed by freecadcmd: run the macro, save the doc."""
    return (
        "import FreeCAD\n"
        f"MACRO = {str(macro_path.resolve())!r}\n"
        f"FCSTD = {str(fcstd_path.resolve())!r}\n"
        "ns = {}\n"
        "with open(MACRO, encoding='utf-8') as f:\n"
        "    exec(compile(f.read(), MACRO, 'exec'), ns)\n"
        "doc = ns.get('doc') or FreeCAD.ActiveDocument\n"
        "if doc is None:\n"
        "    raise SystemExit('[cloud2section] macro produced no document')\n"
        "doc.recompute()\n"
        "doc.saveAs(FCSTD)\n"
        "print('[cloud2section] saved', FCSTD)\n"
    )


def export_fcstd(macro_path: Path, fcstd_path: Path, echo=print) -> None:
    """Run macro_path in headless FreeCAD and save the document to fcstd_path.

    Raises RuntimeError with a user-readable message on any failure.
    """
    cmd = find_freecadcmd()
    if cmd is None:
        raise RuntimeError(
            "FreeCAD not found — install FreeCAD (freecadcmd on PATH) or the "
            f"{_FREECAD_FLATPAK} Flatpak."
        )

    # Driver lives next to the output (project folder): the FreeCAD Flatpak
    # sandbox cannot see /tmp, but --filesystem=host covers the project.
    driver = fcstd_path.parent / f".cloud2section_export_{os.getpid()}.py"
    driver.write_text(_driver_source(macro_path, fcstd_path), encoding="utf-8")
    try:
        try:
            result = subprocess.run(
                cmd + [str(driver.resolve())],
                capture_output=True, text=True, timeout=_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                f"FreeCAD export timed out after {_TIMEOUT_S} s"
            ) from None
        except OSError as e:
            raise RuntimeError(f"could not start FreeCAD: {e}") from None
        if result.stdout.strip():
            echo(result.stdout.strip())
        if result.returncode != 0:
            tail = "\n".join(result.stderr.strip().splitlines()[-8:])
            raise RuntimeError(
                f"FreeCAD exited with code {result.returncode}:\n{tail}"
            )
    finally:
        try:
            driver.unlink()
        except OSError:
            pass

    if not fcstd_path.is_file():
        raise RuntimeError(
            f"FreeCAD reported success but {fcstd_path.name} was not written"
        )
