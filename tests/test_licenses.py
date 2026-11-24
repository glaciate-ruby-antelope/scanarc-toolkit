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


# ── Rust crates of the native core (rust/Cargo.lock) ─────────────────────

CARGO_LOCKS = [ROOT / d / "Cargo.lock" for d in ("rust", "rust-cli", "rust-gui")]
RUST_TEXTS = ROOT / "cloud2section" / "resources" / "THIRD_PARTY_LICENSES_RUST.txt"


def _rust_rows():
    section = NOTICE.split("## Native core (Rust crates)", 1)
    assert len(section) == 2, "run tools/gen_licenses.py -- Rust crates not credited"
    body = section[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| ([A-Za-z0-9_\-]+) \| ([0-9][^|]*?) \|", body, re.M))


def test_credited_rust_crates_match_cargo_lock():
    import tomllib
    locked = {(p["name"], p["version"]) for lock in CARGO_LOCKS
              for p in tomllib.loads(lock.read_text())["package"]}
    rows = _rust_rows()
    assert rows, "no Rust crates credited"
    stale = rows - locked
    assert not stale, f"run tools/gen_licenses.py -- credited but not in Cargo.lock: {stale}"
    assert not any(n in ("c2s", "c2s_core", "cloud2section-gui") for n, _ in rows), "our own crates must not be credited"
    for core in ("pyo3", "numpy", "rayon", "e57", "las", "png", "toml", "egui"):
        assert any(n == core for n, _ in rows)
    text = RUST_TEXTS.read_text()
    for name, version in rows:
        assert f"{name} {version} (" in text, f"licence text missing for {name} {version}"
    assert "Hack font (" in text
    # left out: its Ubuntu font's licence is disputed as free
    assert not any(n == "epaint_default_fonts" for n, _ in rows)


def test_rust_credits_fully_up_to_date_when_cargo_available():
    """Exact drift check (needs cargo + its registry, i.e. the dev machine)."""
    import importlib.util
    import shutil
    import os
    if not (shutil.which("cargo") or os.path.exists(os.path.expanduser("~/.cargo/bin/cargo"))):
        import pytest
        pytest.skip("cargo not installed")
    spec = importlib.util.spec_from_file_location("gen_licenses", ROOT / "tools" / "gen_licenses.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    crates = gen.rust_crates()
    assert gen.render_rust_texts(crates) == RUST_TEXTS.read_text()
    assert _rust_rows() == {(c["name"], c["version"]) for c in crates}
    assert not gen.all_open("(MIT OR Apache-2.0) AND OFL-1.1 AND Ubuntu-font-1.0")
