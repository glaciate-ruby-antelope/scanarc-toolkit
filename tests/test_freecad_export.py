"""freecad_export tests: discovery logic, driver script, CLI wiring.

The real freecadcmd run is manual verification only (needs FreeCAD installed);
everything here stubs the subprocess boundary.
"""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from PIL import Image

from cloud2section import freecad_export
from cloud2section.cli import main as cli_main
from cloud2section.freecad_export import (
    find_freecadcmd, export_fcstd, _driver_source,
)

DATA = Path(__file__).parent / "data"


# ── find_freecadcmd ──────────────────────────────────────────────────────────

def test_find_native(monkeypatch):
    monkeypatch.setattr(freecad_export, "_in_flatpak", lambda: False)
    monkeypatch.setattr(freecad_export.shutil, "which",
                        lambda c: "/usr/bin/freecadcmd" if c == "freecadcmd" else None)
    assert find_freecadcmd() == ["freecadcmd"]


def test_find_flatpak_freecad(monkeypatch):
    monkeypatch.setattr(freecad_export, "_in_flatpak", lambda: False)
    monkeypatch.setattr(freecad_export.shutil, "which",
                        lambda c: "/usr/bin/flatpak" if c == "flatpak" else None)
    monkeypatch.setattr(freecad_export, "_probe", lambda cmd: "info" in cmd)
    assert find_freecadcmd() == [
        "flatpak", "run", "--command=freecadcmd", "org.freecad.FreeCAD"]


def test_find_nothing(monkeypatch):
    monkeypatch.setattr(freecad_export, "_in_flatpak", lambda: False)
    monkeypatch.setattr(freecad_export.shutil, "which", lambda c: None)
    assert find_freecadcmd() is None


def test_find_from_inside_our_flatpak(monkeypatch):
    monkeypatch.setattr(freecad_export, "_in_flatpak", lambda: True)
    probed = []

    def fake_probe(cmd):
        probed.append(cmd)
        return "flatpak" in cmd and "info" in cmd   # only the flatpak candidate

    monkeypatch.setattr(freecad_export, "_probe", fake_probe)
    cmd = find_freecadcmd()
    assert cmd == ["flatpak-spawn", "--host", "flatpak", "run",
                   "--command=freecadcmd", "org.freecad.FreeCAD"]
    assert all(c[:2] == ["flatpak-spawn", "--host"] for c in probed)


# ── driver script ────────────────────────────────────────────────────────────

def test_driver_source_paths_are_reprd(tmp_path):
    macro = tmp_path / "My Project's.FCMacro"   # quote in the path
    fcstd = tmp_path / "out.FCStd"
    src = _driver_source(macro, fcstd)
    assert repr(str(macro.resolve())) in src
    assert repr(str(fcstd.resolve())) in src
    assert "doc.saveAs(FCSTD)" in src
    assert "doc.recompute()" in src
    compile(src, "<driver>", "exec")            # must be valid Python


# ── export_fcstd (subprocess stubbed) ────────────────────────────────────────

def _fake_run_factory(tmp_path, returncode=0, write_output=True):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if write_output:
            (tmp_path / "out.FCStd").write_bytes(b"PK")
        return SimpleNamespace(returncode=returncode, stdout="ok", stderr="boom")

    return fake_run, calls


def test_export_fcstd_success(tmp_path, monkeypatch):
    macro = tmp_path / "m.FCMacro"; macro.write_text("pass")
    fake_run, calls = _fake_run_factory(tmp_path)
    monkeypatch.setattr(freecad_export, "find_freecadcmd", lambda: ["freecadcmd"])
    monkeypatch.setattr(freecad_export.subprocess, "run", fake_run)
    export_fcstd(macro, tmp_path / "out.FCStd", echo=lambda *a: None)
    assert calls and calls[0][0] == "freecadcmd"
    # driver cleaned up
    assert not list(tmp_path.glob(".cloud2section_export_*.py"))


def test_export_fcstd_freecad_missing(tmp_path, monkeypatch):
    macro = tmp_path / "m.FCMacro"; macro.write_text("pass")
    monkeypatch.setattr(freecad_export, "find_freecadcmd", lambda: None)
    with pytest.raises(RuntimeError, match="FreeCAD not found"):
        export_fcstd(macro, tmp_path / "out.FCStd")


def test_export_fcstd_nonzero_exit(tmp_path, monkeypatch):
    macro = tmp_path / "m.FCMacro"; macro.write_text("pass")
    fake_run, _ = _fake_run_factory(tmp_path, returncode=1, write_output=False)
    monkeypatch.setattr(freecad_export, "find_freecadcmd", lambda: ["freecadcmd"])
    monkeypatch.setattr(freecad_export.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="code 1"):
        export_fcstd(macro, tmp_path / "out.FCStd", echo=lambda *a: None)
    assert not list(tmp_path.glob(".cloud2section_export_*.py"))


def test_export_fcstd_no_output_written(tmp_path, monkeypatch):
    macro = tmp_path / "m.FCMacro"; macro.write_text("pass")
    fake_run, _ = _fake_run_factory(tmp_path, returncode=0, write_output=False)
    monkeypatch.setattr(freecad_export, "find_freecadcmd", lambda: ["freecadcmd"])
    monkeypatch.setattr(freecad_export.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="was not written"):
        export_fcstd(macro, tmp_path / "out.FCStd", echo=lambda *a: None)


# ── CLI export freecad ───────────────────────────────────────────────────────

@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    sections = tmp_path / "sections"
    sections.mkdir()
    meta = json.loads((DATA / "layout_fixture.json").read_text())
    for img in meta["images"]:
        png = sections / (Path(img["filepath"]).name)
        Image.new("RGB", (4, 3), "white").save(png)
        img["filepath"] = str(png)
    (sections / "sections.json").write_text(json.dumps(meta), encoding="utf-8")
    toml = tmp_path / "Test.toml"
    toml.write_text(
        '[project]\nname = "Test House"\noutput_dir = "sections"\n'
        'las_file = "fake.laz"\n',
        encoding="utf-8",
    )
    (tmp_path / "fake.laz").touch()
    return tmp_path


def test_cli_export_freecad(project_dir, monkeypatch):
    recorded = {}

    def fake_export(macro_path, fcstd_path, echo=print):
        recorded["macro"] = macro_path
        recorded["fcstd"] = fcstd_path
        fcstd_path.write_bytes(b"PK")

    monkeypatch.setattr("cloud2section.freecad_export.export_fcstd", fake_export)
    runner = CliRunner()
    res = runner.invoke(cli_main, ["export", "freecad",
                                   str(project_dir / "Test.toml")])
    assert res.exit_code == 0, res.output
    assert recorded["fcstd"] == project_dir / "Test_House.FCStd"
    # macro regenerated before the FreeCAD run
    assert (project_dir / "Test_House.FCMacro").is_file()


def test_cli_export_freecad_overwrite_guard(project_dir, monkeypatch):
    (project_dir / "Test_House.FCStd").write_bytes(b"user tracings")
    called = []
    monkeypatch.setattr("cloud2section.freecad_export.export_fcstd",
                        lambda *a, **k: called.append(a))
    runner = CliRunner()
    res = runner.invoke(cli_main, ["export", "freecad",
                                   str(project_dir / "Test.toml")])
    assert res.exit_code != 0
    assert "tracing work" in res.output
    assert not called
    # --force overrides
    res = runner.invoke(cli_main, ["export", "freecad", "--force",
                                   str(project_dir / "Test.toml")])
    assert res.exit_code == 0, res.output
    assert called
