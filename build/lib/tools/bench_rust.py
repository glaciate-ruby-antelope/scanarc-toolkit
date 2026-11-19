"""Time the X-ray voxel accumulation: numpy reference vs. the Rust core.

    .venv/bin/python tools/bench_rust.py                 # synthetic slab
    .venv/bin/python tools/bench_rust.py cloud.laz       # a real LAS/LAZ file

Real files are treated as a plan (world XY, full Z range), so every point
is in the slab. Also checks the two results are identical. Needs the Rust
core built in release mode (see docs/rust-migration.md); a debug build's
timings are meaningless.
"""

import resource
import sys
import time

import numpy as np

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
from cloud2section import projection  # noqa: E402


def _slab(path: str | None):
    if path is None:
        n = 60_000_000
        rng = np.random.default_rng(0)
        u = rng.uniform(0, 30, n).astype(np.float32)
        v = rng.uniform(0, 12, n).astype(np.float32)
        w = rng.uniform(-0.3, 0.3, n).astype(np.float32)
        return u, v, w, f"synthetic, {n:,} points"
    import laspy
    las = laspy.read(path)
    pts = np.column_stack([las.x, las.y, las.z])
    pts -= pts.min(axis=0)
    return (pts[:, 0].astype(np.float32), pts[:, 1].astype(np.float32),
            pts[:, 2].astype(np.float32), f"{path}, {len(pts):,} points")


def _run_one(which: str, path: str | None, out: str) -> None:
    """Child process: run ONE implementation, so ru_maxrss (a per-process
    high-water mark) measures only that one."""
    u, v, w, label = _slab(path)
    cell = 0.005
    u_min, u_max, v_min, v_max, n_cols, n_rows, cell = projection._finalize_grid_bounds(
        float(u.min()), float(u.max()), float(v.min()), float(v.max()), cell, 0.0)
    w_min, depth = float(w.min()), float(w.max() - w.min())
    rss0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    fn = projection._xray_accumulate_rust if which == "rust" else projection._xray_accumulate_numpy
    t = time.perf_counter()
    acc = fn(u, v, w, u_min, v_min, cell, n_cols, n_rows, 64, w_min, depth)
    dt = time.perf_counter() - t
    rss1 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # KiB on Linux
    np.save(out, acc)
    print(f"{label}; grid {n_cols} x {n_rows} at {cell * 1000:.1f} mm" if which == "rust" else "", end="")
    print(f"\n  {which:5s}: {dt:7.2f} s   extra peak memory {(rss1 - rss0) / 1024**2:5.2f} GB")


def main() -> None:
    import subprocess
    import tempfile
    from pathlib import Path

    args = sys.argv[1:]
    if args and args[0] == "--only":
        _run_one(args[1], args[3] if len(args) > 3 else None, args[2])
        return
    if projection._rust is None:
        sys.exit("c2s_core not importable -- build it first (docs/rust-migration.md)")
    path = args[0] if args else None
    with tempfile.TemporaryDirectory() as tmp:
        outs = {}
        for which in ("rust", "numpy"):
            outs[which] = str(Path(tmp) / f"{which}.npy")
            cmd = [sys.executable, __file__, "--only", which, outs[which]] + ([path] if path else [])
            subprocess.run(cmd, check=True)
        same = np.array_equal(np.load(outs["rust"]), np.load(outs["numpy"]))
    print("\n  identical:", same)
    sys.exit(0 if same else 1)


if __name__ == "__main__":
    main()
