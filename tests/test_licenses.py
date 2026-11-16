"""requirements.lock <-> THIRD_PARTY_LICENSES.md stay in sync, and every
shipped dependency is pinned with a hash."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = (ROOT / "requirements.lock").read_text()
NOTICE = (ROOT / "cloud2section" / "resources" / "THIRD_PARTY_LICENSES.md").read_text()


def _pins():
    return re.findall(r"^([A-Za-z0-9_.\-]+)==([^\s\;]+)", LOCK, re.M)


def _norm(name):
    return name.lower().replace("_", "-")


def test_every_locked_package_is_credited_at_its_pinned_version():
    rows = {(_norm(n), v) for n, v in re.findall(r"^\| ([^|]+?) \| ([^|]+?) \|", NOTICE, re.M)}
    missing = [f"{n}=={v}" for n, v in _pins() if (_norm(n), v) not in rows]
    assert not missing, f"run tools/gen_licenses.py -- not credited: {missing}"


def test_every_pin_has_a_hash():
    blocks = re.split(r"\n(?=[A-Za-z0-9_.\-]+==)", LOCK)
    assert len(_pins()) > 5
    assert all("--hash=sha256:" in b for b in blocks if re.match(r"[A-Za-z0-9_.\-]+==", b))


def test_direct_dependencies_are_all_locked():
    import tomllib
    proj = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    wanted = proj["dependencies"] + proj["optional-dependencies"]["gui"]
    names = {_norm(re.match(r"[A-Za-z0-9_.\-]+", d).group(0)) for d in wanted}
    assert names <= {_norm(n) for n, _ in _pins()}
