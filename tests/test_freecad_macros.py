"""Bundled utility macros: resource resolution + install-to-FreeCAD-dir."""

from pathlib import Path

from cloud2section.freecad_macros import (
    BUNDLED_MACROS, bundled_macro_path, install_macros,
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
