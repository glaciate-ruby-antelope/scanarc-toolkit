"""The GUI's choice of CLI (gui_common._cli_command): the Rust `c2s` for run
and export macro|dxf|images when it is found, `python -m cloud2section`
otherwise (and always for IFC, and with CLOUD2SECTION_NO_RUST_CLI=1); c2s
started by the GUI leads its own process group like the Python CLI, so
Cancel's killpg reaches it; resources come from the package folder."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cloud2section import gui_common as G

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"


def test_python_fallback_and_kill_switch(monkeypatch):
    monkeypatch.setenv("CLOUD2SECTION_NO_RUST_CLI", "1")
    assert G._rust_cli_path() is None
    assert G._cli_command(["run", "p.toml"]) == (sys.executable, ["-m", "cloud2section", "run", "p.toml"])


@pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")
def test_routing(monkeypatch):
    monkeypatch.delenv("CLOUD2SECTION_NO_RUST_CLI", raising=False)
    monkeypatch.setattr(G, "_rust_cli_path", lambda: BIN)
    for args in (["run", "p.toml", "--no-macro"], ["export", "macro", "p.toml"],
                 ["export", "dxf", "p.toml"], ["export", "images", "p.toml"]):
        assert G._cli_command(args) == (str(BIN), args)
    assert G._cli_command(["export", "ifc", "p.toml"])[0] == sys.executable
    assert G._cli_command(["probe", "p.toml", "x"])[0] == sys.executable


def test_missing_binary_falls_back(monkeypatch, tmp_path):
    monkeypatch.delenv("CLOUD2SECTION_NO_RUST_CLI", raising=False)
    monkeypatch.setattr(G.Path, "is_file", lambda self: False)
    assert G._rust_cli_path() is None
    assert G._cli_command(["run", "p.toml"])[0] == sys.executable


def test_spawn_env_points_c2s_at_package_resources():
    env = G._spawn_env()
    res = Path(env.value("C2S_RESOURCES"))
    assert (res / "freecad_macro_header.txt").is_file()
    assert res == Path(G.__file__).resolve().parent / "resources"


@pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")
def test_c2s_leads_own_process_group_when_gui_spawned(tmp_path):
    env = dict(os.environ, CLOUD2SECTION_GUI_SUBPROCESS="1")
    # `_write-e57` blocks reading stdin -- a convenient long-running c2s
    p = subprocess.Popen([str(BIN), "_write-e57", str(tmp_path / "x.e57")], stdin=subprocess.PIPE, env=env)
    try:
        for _ in range(50):
            if os.getpgid(p.pid) == p.pid:
                break
            time.sleep(0.02)
        assert os.getpgid(p.pid) == p.pid != os.getpgid(0)
        os.killpg(p.pid, 9)                      # what the GUI's Cancel does
        assert p.wait(5) == -9
    finally:
        if p.poll() is None:
            p.kill()


@pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")
def test_c2s_without_gui_env_stays_in_terminal_group(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "CLOUD2SECTION_GUI_SUBPROCESS"}
    p = subprocess.Popen([str(BIN), "_write-e57", str(tmp_path / "x.e57")], stdin=subprocess.PIPE, env=env)
    try:
        time.sleep(0.1)
        assert os.getpgid(p.pid) == os.getpgid(0)
    finally:
        p.kill()
        p.wait(5)
