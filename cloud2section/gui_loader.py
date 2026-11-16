"""Background threads: cloud preview loader and point-count worker.

Split out of gui.py (v0.65.0); gui.py re-exports these names.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from .canvas import preview_light_ink

# ── Cloud loader thread ────────────────────────────────────────────────────────

class _LoadInterrupted(Exception):
    """Cooperative-cancel sentinel for CloudLoader.run() -- deliberately NOT
    a subclass of InterruptedError (an OSError subclass): a real file-read
    failure inside the loop must still surface as an error, not be silently
    swallowed as "the user cancelled"."""


class CloudLoader(QThread):
    progress = pyqtSignal(int, str)
    ready    = pyqtSignal(object, tuple, object, tuple)
    error    = pyqtSignal(str)

    def __init__(self, las_files: list[Path], transform=None):
        super().__init__()
        # Accept a single Path for back-compat, but normally a list of clouds.
        self._las_files = [las_files] if isinstance(las_files, Path) else list(las_files)
        # project.Transform (or None) -- the world->local translate+rotate
        # resolved by MainWindow._resolve_cloud_transform, applied to every
        # streamed unit exactly like cli.run()'s render path (see
        # cli.CloudUnitReader).
        self._transform = transform

    def run(self):
        chunk_reader = None
        try:
            from .cli import _stream_units, CloudUnitReader
            from .projection import render_top_and_side_streaming

            chunk_reader = CloudUnitReader(transform=self._transform)

            # Streaming render: reads each unit once per pass (2 reads/unit
            # total for BOTH views together) and never holds more than one
            # unit's points resident at a time, so a very large project
            # doesn't need the whole cloud concatenated in memory (see
            # projection.render_top_and_side_streaming). More I/O than the
            # old whole-cloud-resident version, but bounded memory instead
            # of an OOM crash on a huge single cloud.
            #
            # A "unit" is usually one whole file, but `_stream_units`
            # splits a single huge E57 scan (a pre-merged/"unified" export --
            # one FILE, but hundreds of millions of points) into several
            # bounded chunks first: file-level streaming alone is a no-op
            # bound when the whole project IS one huge scan, which is what
            # OOM-killed the process on a real 944M-point single-scan file
            # (see CLAUDE.md known issues).
            #
            # This callback also doubles as the cooperative-cancel
            # checkpoint (see _cancel_load): render_top_and_side_streaming
            # calls it once per unit in both passes, so raising here bounds
            # the delay before this thread actually stops to roughly one
            # unit's read+process time -- NOT QThread.terminate(), which was
            # the real bug (forcibly killing a thread mid numpy/pye57 C call
            # can leave the GIL or an allocator lock held forever, hanging
            # the whole process -- not just this thread -- until it's force-
            # quit; this was reported as "interrupting an in-flight 350-scan
            # load freezes the app and it never recovers").
            def _progress(done, total):
                if self.isInterruptionRequested():
                    raise _LoadInterrupted()
                self.progress.emit(5 + int(90 * done / max(1, total)), "Rendering preview…")
            units = _stream_units(self._las_files)
            top_img, top_bounds, side_img, side_bounds = render_top_and_side_streaming(
                chunk_reader.load_xyz, units, cell_size=0.02, n_voxel_layers=64,
                progress_cb=_progress,
            )
            xu_min, xu_max, xv_min, xv_max = top_bounds
            su_min, su_max, sv_min, sv_max = side_bounds
            # Canonical "light" preview (white ink, density in alpha -- for a
            # dark background); that's also what gets cached. The canvas
            # tints it dark for the light theme (canvas.pil_to_pixmap).
            top_img = preview_light_ink(top_img)
            side_img = preview_light_ink(side_img)

            self.progress.emit(100, "Done.")
            self.ready.emit(
                top_img,  (xu_min, xu_max, xv_min, xv_max),
                side_img, (su_min, su_max, sv_min, sv_max),
            )
        except _LoadInterrupted:
            return   # cancelled cooperatively -- no ready/error, nothing to report
        except Exception as exc:
            self.error.emit(str(exc))
        finally:
            # A cancelled/errored load can leave one E57 reader open mid-scan.
            if chunk_reader is not None:
                chunk_reader.close()


class _PointCountWorker(QThread):
    """Background header-only point-count fetch for the Clouds panel (see
    MainWindow._point_count_label / _maybe_start_count_fetch). Reading a
    file header (E57 header XML parsing is not free) synchronously on the
    GUI thread for every cloud in the project would otherwise freeze the
    app for a moment each time the panel refreshes. This offloads that
    work; the panel shows '…' for a pending count until it resolves.

    Writes an entry (possibly None, for a header that failed to read) for
    EVERY path it's given -- a path left absent from the result dict would
    look identical to "never queried" and get silently re-queued forever."""
    done = pyqtSignal(dict)

    def __init__(self, paths: list[Path]):
        super().__init__()
        self._paths = list(paths)

    def run(self):
        from .cli import _cloud_point_count
        result: dict[str, Optional[int]] = {}
        for p in self._paths:
            if self.isInterruptionRequested():
                break
            result[str(p)] = _cloud_point_count(p) if p.exists() else None
        self.done.emit(result)
