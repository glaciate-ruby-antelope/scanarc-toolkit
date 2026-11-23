"""Shared GUI helpers: settings, paths, subprocess spawning, text parsing.

Split out of gui.py (v0.65.0); gui.py re-exports these names.
"""

from __future__ import annotations

import os
import sys
import re
import signal
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QProcess, QProcessEnvironment, QSettings

from .theme import ThemeManager

# ── settings / path helpers ─────────────────────────────────────────────────

_THEME: Optional[ThemeManager] = None


def _theme_manager() -> Optional[ThemeManager]:
    """The app-wide light/dark ThemeManager, or None when MainWindow runs
    without gui.main() (tests)."""
    return _THEME


def _set_theme_manager(tm: Optional[ThemeManager]) -> None:
    global _THEME
    _THEME = tm


def _settings() -> QSettings:
    return QSettings("cloud2section", "cloud2section")


def _last_dir() -> str:
    """The folder last used in a file dialog (persists between sessions)."""
    return _settings().value("last_dir", str(Path.home()))


def _remember_dir(path: Path) -> None:
    """Store the folder of ``path`` as the last-used directory."""
    _settings().setValue("last_dir", str(Path(path).resolve().parent))


def _ensure_toml_suffix(path: str) -> Path:
    """Append .toml if the user (or the portal save dialog) didn't add it."""
    p = Path(path)
    if p.suffix.lower() != ".toml":
        p = p.with_name(p.name + ".toml")
    return p


def _same_cloud_files(cached: list[str], current: list[str],
                      base: Optional[Path]) -> bool:
    """True when two stored cloud-path lists reference the same files.

    Paths are compared *resolved against the TOML folder* (``base``), not as
    raw strings. Raw-string comparison invalidated the preview cache whenever
    the representation changed even though the files were identical — e.g. an
    absolute path re-saved as relative by v0.9, or the same relative path in a
    project opened from a different sync root (NAS mount vs Syncthing copy) —
    which forced a needless multi-GB cloud re-read to regenerate the preview.
    """
    def _norm(raw: str) -> str:
        p = Path(raw)
        if not p.is_absolute() and base is not None:
            p = base / p
        try:
            return str(p.resolve())
        except OSError:
            return str(p)

    return [_norm(r) for r in cached] == [_norm(r) for r in current]


def _section_letter_name(index: int) -> str:
    """0-based position -> "A - A", "B - B", ..., "Z - Z", "AA - AA", ...
    (spreadsheet-style column letters, so the sequence never runs out).

    Sections are auto-named this way by their position in the project's
    sections list (see MainWindow._relabel_sections_metadata_only) -- the
    literal "X - X" form is what freecad_macro._SECTION_LETTER_RE already
    matches to tag a section's letter on every floor plan, so this is the
    same convention users used to have to type by hand."""
    letters = ""
    n = index
    while True:
        n, rem = divmod(n, 26)
        letters = chr(65 + rem) + letters
        if n == 0:
            break
        n -= 1
    return f"{letters} - {letters}"


def _effective_slab(sec: dict, sec_type: str) -> tuple[float, float]:
    """Effective (w_front, w_back) for drawing a facade/section on the canvas.

    Facades: fixed display-only values matching the new (w=0 .. -inf) render
    model (v0.18.0) -- w_front/w_back/slab_depth on a facade are inert for
    rendering (see cli._vertical_bounds) and this function no longer reads
    them. Canvas.py's FacadeItem never actually draws a depth rectangle for
    sec_type=="facade" (only sections get one), so this return value has no
    visible effect today either way.
    Sections: unchanged -- 2 m front / 0 m behind by default, explicit
    values (including 0.0) honoured.
    """
    if sec_type == "facade":
        return 0.0, 0.0
    w_front = sec.get("w_front")
    if w_front is None:
        w_front = 2.0
    w_back = sec.get("w_back")
    if w_back is None:
        w_back = sec.get("slab_depth")
        w_back = w_back if w_back is not None else 0.0
    return float(w_front), float(w_back)


# ── subprocess spawning: killable process GROUPS, not just the direct child ────
#
# `cloud2section run --jobs 0` forks a ProcessPoolExecutor of worker processes
# (see cli.py) -- real OS children of the "python -m cloud2section run" process
# the GUI spawns via QProcess, NOT of the GUI itself. A plain QProcess.kill()
# only SIGKILLs that one direct child; any worker already mid-render at that
# moment is orphaned and keeps running to completion, writing its PNG to disk
# well after the user clicked Cancel (real report: "cancel doesn't really
# cancel, more images appear afterward"). By default a QProcess child shares
# the GUI's own process group (verified empirically -- it does NOT get a new
# one for free), so os.killpg() on that group would kill the GUI too.
#
# Fix: `_spawn_env()` sets an env var only GUI-launched subprocesses carry;
# `__main__.py` sees it and calls `os.setsid()` before running -- making that
# subprocess (and everything it later forks, since children inherit their
# parent's process group unless they change it themselves) the leader of a
# NEW process group, distinct from the GUI's own. `_kill_process_tree()` then
# targets that whole group. A plain terminal `python -m cloud2section run` is
# unaffected (env var unset -> no setsid), so interactive Ctrl+C still works
# exactly as before for direct CLI use.
_GUI_SUBPROCESS_ENV = "CLOUD2SECTION_GUI_SUBPROCESS"


def _spawn_env() -> QProcessEnvironment:
    env = QProcessEnvironment.systemEnvironment()
    env.insert(_GUI_SUBPROCESS_ENV, "1")
    # The Rust CLI (c2s) reads the bundled resources (macro header/footer,
    # title-block SVGs, templates) from the SAME folder this package uses, so
    # its macros reference the same template paths Python's do.
    env.insert("C2S_RESOURCES", str(Path(__file__).resolve().parent / "resources"))
    return env


# ── Which CLI runs a command: the Rust `c2s` or `python -m cloud2section` ──
#
# Stage 2 of docs/rust-migration.md: `c2s` (rust-cli/) reproduces `run`,
# `export macro|dxf|ifc|images` (oracle tests tests/test_rust_cli_*.py) and is
# faster; anything else stays Python. Kill switch:
# CLOUD2SECTION_NO_RUST_CLI=1 -> always Python.
_RUST_CLI_COMMANDS = {("run",), ("export", "macro"), ("export", "dxf"), ("export", "images"),
                      ("export", "ifc")}


def _rust_cli_path() -> Path | None:
    """The `c2s` binary to use, or None: next to the interpreter (Flatpak:
    /app/bin), on PATH, or the dev build in the repo."""
    if os.environ.get("CLOUD2SECTION_NO_RUST_CLI"):
        return None
    import shutil
    candidates = [Path(sys.executable).parent / "c2s"]
    found = shutil.which("c2s")
    if found:
        candidates.append(Path(found))
    candidates.append(Path(__file__).resolve().parent.parent / "rust-cli" / "target" / "release" / "c2s")
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return c
    return None


def _cli_command(args: list[str]) -> tuple[str, list[str]]:
    """(program, arguments) for one CLI call such as `["run", toml, ...]`."""
    key = tuple(args[:2]) if args[:1] == ["export"] else tuple(args[:1])
    rust = _rust_cli_path() if key in _RUST_CLI_COMMANDS else None
    if rust is not None:
        return str(rust), list(args)
    return sys.executable, ["-m", "cloud2section", *args]


def _describe_command(args: list[str]) -> str:
    prog, argv = _cli_command(args)
    return " ".join([prog, *argv[:4]]) + (" …" if len(argv) > 4 else "")


def _kill_process_tree(proc: QProcess) -> None:
    """Kill `proc` and, on POSIX, its whole process group (see above) --
    catches already-forked ProcessPoolExecutor workers a plain proc.kill()
    would orphan. Best-effort: a group that's already gone, or a platform
    without process groups, just falls back to the plain kill."""
    pid = proc.processId()
    if pid and hasattr(os, "killpg"):
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    proc.kill()
    # kill() only SENDS the signal. Wait (briefly -- SIGKILL can't be
    # ignored) for the process to actually end, so a caller that drops its
    # reference right after doesn't destroy a still-"running" QProcess
    # (Qt's "QProcess: Destroyed while process is still running" warning).
    proc.waitForFinished(2000)


_STREAM_PCT_RE = re.compile(r": streaming (\d+)%")


def _last_stream_percent(raw: str) -> int | None:
    """Extract the last `NAME: streaming NN%` line's percentage from one
    chunk of subprocess output (see `cli._stream_progress_echo`) -- shared
    by `_on_proc_output` (foreground generate) and `_bg_on_output`
    (background queue) to drive the status-bar activity bar determinately
    while a streaming render reports real progress. `None` if this chunk
    carries no such line (a fast in-memory job, or one that hasn't emitted
    a line yet)."""
    matches = _STREAM_PCT_RE.findall(raw)
    return int(matches[-1]) if matches else None


# ── TOML I/O ──────────────────────────────────────────────────────────────────

def _fmt_float(v: float, decimals: int = 4) -> str:
    return f"{v:.{decimals}f}"


# Point-cloud file types accepted by "Add point cloud" and window file drops.
_CLOUD_SUFFIXES = (".las", ".laz", ".e57")


def _unlink_render_artifacts(png_path: Path) -> None:
    """Best-effort delete of one render PNG plus its CAD-decode sidecars:
    `<stem>_cadtile_r*_c*.png` (see layout.compute_image_tiles, the lossless
    tile crops), plus the pre-tiling legacy `_cadview`/`_fcview`/`_dxfview`
    names so old sidecars don't become permanent orphans — deliberately
    duplicated from cli.py's copy (same policy as compute_image_tiles'
    budget constants)."""
    for victim in (png_path,
                   png_path.with_name(png_path.stem + "_cadview.png"),
                   png_path.with_name(png_path.stem + "_fcview.png"),
                   png_path.with_name(png_path.stem + "_dxfview.png")):
        try:
            victim.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        for tile in png_path.parent.glob(f"{png_path.stem}_cadtile_r*_c*.png"):
            tile.unlink(missing_ok=True)
    except OSError:
        pass

# Apostrophe-style thousands separators seen in Swiss coordinate strings
# (map.geo.admin.ch uses U+2019, plain keyboards produce U+0027).
_THOUSANDS_SEP_RE = re.compile(r"['’`]")
_FLOAT_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")


def _parse_lv95_coords(text: str):
    """Coordinates pasted/typed into one of the Site origin fields.

    Accepts one number, an "E N" pair, or an "E N altitude" triple in the
    common paste formats -- "2802006.9 1132282.5",
    "2'759'473.91, 1'190'848.12", "2753295.017,1179893.654,797.223" -- and
    returns (e, n, altitude) with None for anything it can't determine.
    Numbers are assigned by LV95 magnitude when unambiguous (E ≈ 2.4-2.9 M,
    N ≈ 1.0-1.4 M, any order; a leftover small number is the altitude), else
    positionally (E, N, altitude -- the conventional order)."""
    nums = [float(t) for t in _FLOAT_RE.findall(_THOUSANDS_SEP_RE.sub("", text))]
    if not nums:
        return None, None, None
    if len(nums) == 1:
        return nums[0], None, None

    def is_e(v):
        return 2_400_000.0 <= v <= 2_900_000.0

    def is_n(v):
        return 1_000_000.0 <= v <= 1_400_000.0

    e = n = alt = None
    rest = []
    for v in nums[:3]:
        if e is None and is_e(v):
            e = v
        elif n is None and is_n(v):
            n = v
        else:
            rest.append(v)
    if e is None and n is None:
        # Nothing LV95-shaped: fall back to positional assignment.
        e, n = nums[0], nums[1]
        alt = nums[2] if len(nums) > 2 else None
    elif rest:
        alt = rest[0]
    return e, n, alt


def _parse_meters(text: str):
    """A metres value with an optional unit suffix -- "593.4", "593.4m",
    "593.4 m ü. M." -- as float, or None when no number is present."""
    m = _FLOAT_RE.search(_THOUSANDS_SEP_RE.sub("", text))
    return float(m.group(0)) if m else None
