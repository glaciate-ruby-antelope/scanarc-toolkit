"""Bundled utility macros: resource resolution + install-to-FreeCAD-dir."""

from pathlib import Path

from cloud2section import freecad_macros
from cloud2section.freecad_macros import (
    BUNDLED_MACROS, bundled_macro_path, find_freecad_macro_dir, install_macros,
)


def test_all_bundled_macros_exist_on_disk():
    for name in BUNDLED_MACROS:
        p = bundled_macro_path(name)
        assert p.is_file(), f"{name} missing at {p}"
        assert p.name == name


def test_install_macros_copies_all_into_target_dir(tmp_path):
    target = tmp_path / "Macro"
    installed = install_macros(target)
    assert set(installed) == set(BUNDLED_MACROS)
    for name in BUNDLED_MACROS:
        dst = target / name
        assert dst.is_file()
        assert dst.read_bytes() == bundled_macro_path(name).read_bytes()


def test_install_macros_creates_missing_directory(tmp_path):
    target = tmp_path / "does" / "not" / "exist" / "Macro"
    assert not target.exists()
    install_macros(target)
    assert target.is_dir()
    assert (target / BUNDLED_MACROS[0]).is_file()


def test_install_macros_overwrites_existing_copy(tmp_path):
    target = tmp_path / "Macro"
    target.mkdir()
    stale = target / BUNDLED_MACROS[0]
    stale.write_text("stale content from an older cloud2section version")
    install_macros(target)
    assert stale.read_bytes() == bundled_macro_path(BUNDLED_MACROS[0]).read_bytes()


# ── find_freecad_macro_dir: native (not sandboxed) ──────────────────────────

def test_find_native_freecadcmd(monkeypatch):
    monkeypatch.setattr(freecad_macros, "_in_flatpak", lambda: False)
    monkeypatch.setattr(freecad_macros.shutil, "which",
                        lambda c: "/usr/bin/freecadcmd" if c == "freecadcmd" else None)
    monkeypatch.setattr(freecad_macros, "_query_freecad_macro_dir",
                        lambda cmd: Path("/found") if cmd == ["freecadcmd"] else None)
    assert find_freecad_macro_dir() == Path("/found")


def test_find_native_flatpak_fallback(monkeypatch):
    monkeypatch.setattr(freecad_macros, "_in_flatpak", lambda: False)
    monkeypatch.setattr(freecad_macros.shutil, "which",
                        lambda c: "/usr/bin/flatpak" if c == "flatpak" else None)
    monkeypatch.setattr(freecad_macros, "_query_freecad_macro_dir",
                        lambda cmd: Path("/found") if cmd[:2] == ["flatpak", "run"] else None)
    assert find_freecad_macro_dir() == Path("/found")


def test_find_native_nothing(monkeypatch):
    monkeypatch.setattr(freecad_macros, "_in_flatpak", lambda: False)
    monkeypatch.setattr(freecad_macros.shutil, "which", lambda c: None)
    assert find_freecad_macro_dir() is None


# ── find_freecad_macro_dir: cloud2section itself sandboxed (real-world bug) ─
# When cloud2section runs as a Flatpak (packaging/flatpak/), `shutil.which`
# only sees the sandbox's own PATH -- neither freecadcmd nor flatpak is on
# it, so the old code always fell through to "FreeCAD not found" even with
# FreeCAD installed on the host. The fix escapes via `flatpak-spawn --host`
# and probes by actually running, not `shutil.which`.

def test_find_from_inside_our_flatpak_via_flatpak_run(monkeypatch):
    monkeypatch.setattr(freecad_macros, "_in_flatpak", lambda: True)
    probed = []

    def fake_probe(cmd):
        probed.append(cmd)
        return cmd[-3:] == ["flatpak", "info", "org.freecad.FreeCAD"]

    monkeypatch.setattr(freecad_macros, "_probe", fake_probe)
    monkeypatch.setattr(
        freecad_macros, "_query_freecad_macro_dir",
        lambda cmd: Path("/host/macro") if cmd == [
            "flatpak-spawn", "--host", "flatpak", "run",
            "--command=freecadcmd", "org.freecad.FreeCAD",
        ] else None,
    )
    assert find_freecad_macro_dir() == Path("/host/macro")
    assert all(c[:2] == ["flatpak-spawn", "--host"] for c in probed)


def test_find_from_inside_our_flatpak_via_native_freecadcmd(monkeypatch):
    monkeypatch.setattr(freecad_macros, "_in_flatpak", lambda: True)
    monkeypatch.setattr(
        freecad_macros, "_probe",
        lambda cmd: cmd == ["flatpak-spawn", "--host", "sh", "-c", "command -v freecadcmd"],
    )
    monkeypatch.setattr(
        freecad_macros, "_query_freecad_macro_dir",
        lambda cmd: Path("/host/macro") if cmd == ["flatpak-spawn", "--host", "freecadcmd"] else None,
    )
    assert find_freecad_macro_dir() == Path("/host/macro")


def test_find_from_inside_our_flatpak_nothing(monkeypatch):
    monkeypatch.setattr(freecad_macros, "_in_flatpak", lambda: True)
    monkeypatch.setattr(freecad_macros, "_probe", lambda cmd: False)
    assert find_freecad_macro_dir() is None
