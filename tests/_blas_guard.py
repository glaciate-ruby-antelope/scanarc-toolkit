"""Does this machine's numpy/BLAS round the way the Rust CLI reproduces?

The Rust port (rust-cli/src/render.rs, clouds.rs) mirrors the fused-
multiply-add order numpy's BLAS used on the dev laptop's OpenBLAS kernel.
Another CPU can pick a different kernel and round 1 ulp differently -- which
shifts a grid bound and every pixel after it. The exact-pixel oracle tests
(render / run / probe) call `require_dev_blas_order()` and SKIP, naming the
cause, instead of failing the Flatpak build gate on such a machine."""

import functools
import math

import numpy as np

F = math.fma


def _gemv_rows(P, h, single):
    if single:
        return [F(h[2], p[2], F(h[1], p[1], h[0] * p[0])) for p in P]
    return [F(h[2], p[2], F(h[0], p[0], h[1] * p[1])) for p in P]


@functools.cache
def blas_order_mismatch() -> str | None:
    rng = np.random.default_rng(1234)
    for n in (1, 2, 7, 200):
        for _ in range(60 if n < 200 else 5):
            P = rng.uniform(-60, 60, (n, 3))
            P[:, 0] += 2.6e6 * (rng.random() < 0.3)
            h = rng.normal(size=3)
            h /= np.linalg.norm(h)
            if list(P @ h) != _gemv_rows(P, h, n == 1):
                return f"(N,3)@(3,) matmul rounds differently here (N={n})"
    for _ in range(300):
        a, h = rng.uniform(-100, 100, 3), rng.normal(size=3)
        if float(a @ h) != F(h[2], a[2], F(h[1], a[1], h[0] * a[0])):
            return "1-D dot rounds differently here"
    from pyquaternion import Quaternion
    import pye57
    for _ in range(200):
        Q = Quaternion(rng.normal(size=4))
        R = Q.rotation_matrix
        a, b, c, d = Q.q
        qm = [[a, -b, -c, -d], [b, a, -d, c], [c, d, a, -b], [d, -c, b, a]]
        qb = [[a, -b, -c, -d], [b, a, d, -c], [c, -d, a, b], [d, c, -b, a]]
        mine = [[F(qm[i][3], qb[j][3], F(qm[i][2], qb[j][2], F(qm[i][1], qb[j][1], qm[i][0] * qb[j][0])))
                 for j in range(1, 4)] for i in range(1, 4)]
        if R.tolist() != mine:
            return "the quaternion 4x4 product rounds differently here"
        t = rng.uniform(-200, 200, 3)
        for n in (1, 5):
            P = rng.uniform(-50, 50, (n, 3))
            G = pye57.E57.to_global(P, Q.q, t)
            for p, g in zip(P, G):
                for i in range(3):
                    r = R[i]
                    want = (F(r[2], p[2], F(r[0], p[0], r[1] * p[1])) if n == 1
                            else F(r[2], p[2], F(r[1], p[1], r[0] * p[0]))) + t[i]
                    if g[i] != want:
                        return f"pye57's pose transform rounds differently here (N={n})"
    return None


def require_dev_blas_order():
    import pytest
    why = blas_order_mismatch()
    if why:
        pytest.skip(f"exact-pixel oracle skipped: {why} -- the Rust CLI's BLAS-order "
                    "emulation was measured on another CPU (renders may differ by 1 px)")
