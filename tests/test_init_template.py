"""`cloud2section init`'s template: the project-wide defaults must sit under
[project] (they used to follow [[clouds]], so TOML attached them to the cloud
entry and the project silently ignored them)."""

import tomllib
from pathlib import Path

from click.testing import CliRunner

from cloud2section import cli
from cloud2section.project import load_project


def test_init_defaults_belong_to_project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    r = CliRunner().invoke(cli.main, ["init", "T", "x.laz"])
    assert r.exit_code == 0, r.output
    data = tomllib.loads(Path("T.toml").read_text())
    for key in ("cell_size", "slab_depth", "n_voxel_layers"):
        assert key in data["project"]
        assert key not in data["clouds"][0]
    text = Path("T.toml").read_text().replace("cell_size   = 0.005", "cell_size   = 0.007")
    Path("T.toml").write_text(text)
    assert load_project(Path("T.toml")).cell_size == 0.007
