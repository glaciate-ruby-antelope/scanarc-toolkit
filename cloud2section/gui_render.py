"""MainWindow mixin: Process (generate), the background render queue and exports.

Split out of gui.py (v0.65.0); gui.py re-exports these names.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from PyQt6.QtCore import QProcess
from PyQt6.QtWidgets import QMessageBox

from .gui_common import _kill_process_tree, _last_stream_percent, _spawn_env
from .gui_toml import _write_toml
from .layout import images_needing_tiles

class _RenderMixin:
    """MainWindow mixin: Process (generate), the background render queue and exports.

    Mixed into gui.MainWindow -- every method here runs with `self` being
    the MainWindow, exactly as when this code lived inside that class."""

    # ── generate ──────────────────────────────────────────────────────────────

    def _set_generating(self, generating: bool):
        """Disable starting another render/export while one (foreground
        "Process all/selected") is already running -- NOT the editing
        surface. Rendering is a background system (real user request): the
        canvas/parameters panel/tree stay fully live during a foreground
        generate, exactly like they already do during the background
        auto-render queue (which never calls this at all). This is safe,
        not just cosmetic -- `_on_proc_done`'s `_run_launch_dirty`
        reconciliation already exists specifically to handle "a name edited
        again while this run was still in flight" correctly."""
        self._gen_all_act.setEnabled(not generating)
        self._gen_sel_act.setEnabled(not generating and self._selected_key is not None)
        has_cloud = bool(self._state.get("clouds"))
        self._regen_act.setEnabled(not generating and has_cloud)
        self._align_act.setEnabled(not generating and has_cloud)
        self._set_exporting(generating)

    def _generate_all(self):
        # "Process all" is the natural place for parallel rendering: it's the
        # slow, whole-project run, and jobs=0 (auto, capped at 4 -- see
        # cli.run's --jobs) is the CLI's own conservative default for exactly
        # this. "Process selected" stays sequential -- usually 1-2 items,
        # where parallelism buys little and the background queue (which also
        # stays sequential, being far less time-constrained) already covers
        # the common single-item case.
        self._run_generate(["--jobs", "0"])

    def _generate_selected(self):
        if self._selected_key is None:
            return
        st, idx = self._selected_key
        items = self._state.get(st + "s", [])
        if 0 <= idx < len(items):
            name = self._rid(items[idx])
            if name:
                self._run_generate(["--only", name])

    def _run_generate(self, extra: list[str]):
        if self._toml_path is None:
            QMessageBox.warning(self, "No project", "Save the project first.")
            return
        if self._loader_running():
            QMessageBox.warning(self, "Loading", "Wait for the cloud to finish loading.")
            return
        if self._proc and self._proc.state() != QProcess.ProcessState.NotRunning:
            return
        if not self._ensure_clouds_present():
            return
        # Foreground wins: kill any background batch (its names requeue and are
        # cleared again in _on_proc_done for whatever this run covers).
        self._bg_cancel(requeue=True)
        self._save()
        # Snapshot exactly what's dirty as of the state _save() just wrote --
        # this run's render can only possibly reflect edits up to this point.
        # _on_proc_done uses this to avoid clearing the dirty flag for a name
        # edited again while this run was still in flight (that edit's PNG
        # was never rendered by this run, so it must stay dirty afterward).
        self._run_launch_dirty = set(self._bg_dirty)
        self._log_win.milestone_start(
            "generate", f"▶ cloud2section run {self._toml_path.name} {' '.join(extra)}")
        self._proc = QProcess()
        self._proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._proc.setProcessEnvironment(_spawn_env())   # see _kill_process_tree
        self._proc.readyReadStandardOutput.connect(self._on_proc_output)
        self._proc.finished.connect(self._on_proc_done)
        self._proc.errorOccurred.connect(self._on_proc_error)
        # Run the CLI via the current interpreter (`python -m cloud2section`).
        # sys.executable always exists and can import the package; the console-
        # script path is install-specific (/app/bin in Flatpak, .venv/bin in dev)
        # and starting a missing binary fails *without* a finished() signal,
        # which silently hung the progress dialog forever.
        # --no-macro: Process (all/selected) only renders PNGs now -- the macro
        # is regenerated on demand via Export > Export FreeCAD Macro, same as
        # the background render queue already does.
        self._proc.start(sys.executable,
                         ["-m", "cloud2section", "run", str(self._toml_path),
                          "--no-macro"] + extra)
        self._set_generating(True)

        label = extra[extra.index("--only") + 1] if "--only" in extra else "all sections"
        self._status.showMessage(f"Generating {label}…")
        self._activity_progress_bar.setRange(0, 0)   # indeterminate until a
        self._activity_progress_bar.setVisible(True)  # streaming job reports %
        self._activity_cancel_btn.setVisible(True)

    def _on_activity_cancel_clicked(self):
        """Click target for `_activity_cancel_btn`, shared by the three
        activities that use it (foreground generate, background queue,
        export) -- dispatches to whichever is actually running. Same
        confirm-then-cancel pattern as the loading pair's
        `_on_load_cancel_clicked`."""
        if self._proc and self._proc.state() != QProcess.ProcessState.NotRunning:
            what = "generate"
        elif self._bg_running():
            what = "background render"
        elif self._export_proc and self._export_proc.state() != QProcess.ProcessState.NotRunning:
            what = "export"
        else:
            return
        reply = QMessageBox.question(
            self, "Cancel", f"Cancel the current {what}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        if what == "generate":
            self._cancel_generate()
        elif what == "background render":
            self._bg_cancel(requeue=True)   # hides the activity pair itself
        else:
            self._cancel_export()

    def _hide_activity_bar(self):
        self._activity_progress_bar.setVisible(False)
        self._activity_cancel_btn.setVisible(False)

    def _cancel_generate(self):
        if self._proc and self._proc.state() != QProcess.ProcessState.NotRunning:
            # Disconnect first (same as _bg_cancel) -- otherwise the kill's
            # eventual finished()/errorOccurred() still fires _on_proc_done
            # with a nonzero exit code, misreporting this deliberate cancel
            # as "Exited N" and running its cleanup a second time.
            for sig in (self._proc.finished, self._proc.errorOccurred,
                        self._proc.readyReadStandardOutput):
                try:
                    sig.disconnect()
                except TypeError:
                    pass
            _kill_process_tree(self._proc)
        self._hide_activity_bar()
        self._set_generating(False)
        self._log_win.milestone_end("generate", "✗ Cancelled")

    def _on_proc_output(self):
        raw = bytes(self._proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self._log_win.append(raw)
        pct = _last_stream_percent(raw)
        if pct is not None:
            self._activity_progress_bar.setRange(0, 100)
            self._activity_progress_bar.setValue(pct)

    def _on_proc_done(self, code: int, _):
        self._log_win.milestone_end("generate", '✓ Done' if code == 0 else f'✗ Exited {code}')
        self._set_generating(False)
        self._hide_activity_bar()
        # A successful render brings the rendered names up to date for the
        # background queue: --only names, or everything when none were given.
        # Only clear names that were ALREADY dirty when this run launched
        # (_run_launch_dirty) -- a name edited again (re-enqueued) while the
        # run was still in flight was not reflected in this run's output (the
        # subprocess reads the TOML as of the _save() at launch time), so it
        # must stay dirty for the background queue to pick up afterward.
        # Clearing it unconditionally here was the bug: an edit made during a
        # long "Process all" run used to be silently lost -- marked dirty,
        # then wiped the moment the run finished, with no re-render ever
        # happening for it.
        if code == 0 and self._proc is not None:
            args = self._proc.arguments()
            only_names = {args[i + 1] for i, a in enumerate(args)
                          if a == "--only" and i + 1 < len(args)}
            covered = (only_names & self._run_launch_dirty) if only_names \
                else self._run_launch_dirty
            self._bg_dirty -= covered
            self._bg_failed -= covered
            # Same deferred reconcile as _bg_on_done: a reorder made during
            # this run was skipped by _renumber_metadata_only.
            self._renumber_metadata_only()
        # Chain into the export the user asked for before rendering.
        pending, self._pending_export = self._pending_export, None
        if pending is not None and code == 0:
            self._run_export(pending, precheck_done=True)
        elif code == 0 and self._maybe_offer_tiling():
            # This run already wrote the .FCMacro without tiles -- rewrite
            # it now that tiling is on (pure sections.json transform, fast).
            self._run_export("macro", precheck_done=True)
        # Resume the background queue for anything still dirty.
        if self._bg_dirty:
            self._bg_maybe_start()

    def _on_proc_error(self, err):
        # FailedToStart is the only error not followed by finished(), so it is
        # the one that would otherwise leave the status-bar bar stuck forever.
        # Other errors (crash, etc.) still emit finished() and are cleaned up
        # there.
        if err != QProcess.ProcessError.FailedToStart:
            return
        self._log_win.milestone_end("generate", "✗ Could not start the cloud2section CLI.")
        self._set_generating(False)
        self._hide_activity_bar()
        QMessageBox.critical(
            self, "Generation failed",
            "Could not start the cloud2section CLI subprocess.\n\n"
            f"Command: {sys.executable} -m cloud2section run …",
        )

    # ── background render queue ───────────────────────────────────────────────
    # A few seconds after a facade/section/plan is drawn or edited, its PNG is
    # re-rendered by a background `run --no-macro --only …` subprocess, so the
    # images are (mostly) ready by the time the user exports.  The batch runs
    # from a hidden shadow TOML snapshot (same folder → relative output_dir and
    # cloud paths resolve identically), so the user's project file is only ever
    # written on explicit save, and --no-macro keeps every export artifact
    # untouched by unsaved state.  The UI stays fully live (no _set_generating);
    # a foreground Process run always wins (_bg_cancel with requeue).

    def _bg_enqueue(self, name: str):
        """Mark one element's PNG out of date and (re)arm the debounce timer."""
        if not name:
            return
        self._bg_dirty.add(name)
        self._bg_failed.discard(name)      # an edit re-arms a held name
        self._bg_timer.start()

    def _bg_discard(self, name: str):
        self._bg_dirty.discard(name)
        self._bg_failed.discard(name)

    def _bg_running(self) -> bool:
        return bool(self._bg_proc and
                    self._bg_proc.state() != QProcess.ProcessState.NotRunning)

    def _bg_maybe_start(self):
        """Start a background batch if nothing blocks it. Silent on every
        guard (never a dialog from a timer); the dirty set survives skips.

        Transient guards (loader / foreground / export / batch still running)
        re-arm the debounce timer so the queue retries by itself once the
        blocker ends -- the completion handlers (_on_load_ready,
        _on_proc_done, _bg_on_done, _on_export_done) also kick it directly.
        Before this, a skip while the non-modal preview loader ran was never
        retried at all: elements drawn during a long cloud load just sat
        dirty forever (reported as "auto render not working for new
        elements"). Persistent guards (no TOML / no clouds) do NOT re-arm --
        they only clear via a user action, which retries anyway."""
        if (self._bg_running()
                or self._loader_running()
                or (self._proc and
                    self._proc.state() != QProcess.ProcessState.NotRunning)
                or (self._export_proc and
                    self._export_proc.state() != QProcess.ProcessState.NotRunning)):
            if self._bg_dirty:
                self._bg_timer.start()
            return
        if self._toml_path is None:
            return
        if not self._state.get("clouds") or self._missing_clouds():
            return
        valid = set(self._element_names())
        names = sorted((self._bg_dirty - self._bg_failed) & valid)
        if not names:
            return

        shadow = self._toml_path.parent / f".{self._toml_path.stem}.autogen.toml"
        try:
            _write_toml(self._state, shadow)
        except OSError:
            return
        self._bg_shadow = shadow

        argv = ["-m", "cloud2section", "run", str(shadow), "--no-macro"]
        for n in names:
            argv += ["--only", n]
        self._bg_inflight = set(names)
        self._bg_dirty -= self._bg_inflight
        self._bg_progress = 0          # per-batch "(i/N)" status-bar counter
        self._log_win.milestone_start(
            "background",
            f"▶ (background) cloud2section run --no-macro "
            f"--only {' --only '.join(names)}")
        self._status.showMessage(
            f"Rendering in background: {', '.join(names)}…")
        self._activity_progress_bar.setRange(0, 0)   # indeterminate until a
        self._activity_progress_bar.setVisible(True)  # streaming job reports %
        self._activity_cancel_btn.setVisible(True)
        self._bg_proc = self._bg_spawn(argv)

    def _bg_spawn(self, argv: list[str]) -> QProcess:
        """Create and start the queue's QProcess (overridable for tests)."""
        proc = QProcess()
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.setProcessEnvironment(_spawn_env())   # see _kill_process_tree
        proc.readyReadStandardOutput.connect(self._bg_on_output)
        proc.finished.connect(self._bg_on_done)
        proc.errorOccurred.connect(self._bg_on_error)
        proc.start(sys.executable, argv)
        return proc

    def _bg_on_output(self):
        if self._bg_proc is None:
            return
        raw = bytes(self._bg_proc.readAllStandardOutput()
                    ).decode("utf-8", errors="replace")
        self._log_win.append(raw)
        # The CLI's sequential loop echoes "  ▸ rendering <name> …" as each
        # job starts (flushed per line) -- surface that in the status bar so
        # the user can see what the queue is doing without opening the Log.
        total = len(self._bg_inflight)
        for m in re.finditer(r"▸ rendering (.+?) …", raw):
            self._bg_progress += 1
            self._status.showMessage(
                f"Background render: {m.group(1)} "
                f"({min(self._bg_progress, total)}/{total})…")
            self._activity_progress_bar.setRange(0, 0)   # reset to "busy"
        pct = _last_stream_percent(raw)
        if pct is not None:
            self._activity_progress_bar.setRange(0, 100)
            self._activity_progress_bar.setValue(pct)

    def _bg_on_done(self, code: int, _status=None):
        # Hide unconditionally, not just when nothing is left dirty:
        # _bg_maybe_start() below can no-op (no TOML, missing clouds, or the
        # remaining dirty names no longer valid) without spawning anything,
        # which would otherwise leave the bar stuck visible with nothing
        # running. _bg_maybe_start re-shows it itself the moment it actually
        # spawns a next batch.
        self._hide_activity_bar()
        names, self._bg_inflight = self._bg_inflight, set()
        if code == 0:
            self._log_win.milestone_end("background", "✓ Background render done")
            self._status.showMessage(
                f"Background render done ({len(names)} image(s))", 5000)
            # A reorder/include_layout toggle that landed while this batch
            # ran was skipped by _renumber_metadata_only (unsafe to race the
            # batch's own sections.json write) — reconcile now that it's over.
            self._renumber_metadata_only()
            if self._bg_dirty:
                self._bg_maybe_start()     # next batch (guards re-checked)
        else:
            # Hold the failed names: no auto-retry (avoids render loops) until
            # one of them is edited again (_bg_enqueue clears the hold).
            self._bg_failed |= names
            self._log_win.milestone_end("background", f"✗ Background render exited {code}")
            self._status.showMessage(
                "Background render failed — see Log (Ctrl+L)", 8000)

    def _bg_on_error(self, err):
        if err != QProcess.ProcessError.FailedToStart:
            return                          # others still emit finished()
        # _bg_on_done(-1) below logs its own "exited -1" line right after
        # this one -- redundant but harmless (pre-existing, not this fix's
        # concern); only the first of the two carries the elapsed time,
        # since it's the one that pops the "background" start.
        self._log_win.milestone_end("background", "✗ Background render could not start")
        self._bg_on_done(-1)

    def _bg_cancel(self, requeue: bool = True):
        """Stop the timer and kill any running batch (silently — a deliberate
        cancel must not mark names as failed)."""
        self._bg_timer.stop()
        if self._bg_running():
            for sig in (self._bg_proc.finished,
                        self._bg_proc.errorOccurred,
                        self._bg_proc.readyReadStandardOutput):
                try:
                    sig.disconnect()
                except TypeError:
                    pass
            _kill_process_tree(self._bg_proc)
            self._hide_activity_bar()
            self._log_win.milestone_end("background", "✗ Cancelled")
        self._bg_proc = None
        if requeue:
            self._bg_dirty |= self._bg_inflight
        self._bg_inflight.clear()

    def _bg_shutdown(self):
        """Full reset on project close/open/new and app quit."""
        self._bg_cancel(requeue=False)
        self._bg_dirty.clear()
        self._bg_failed.clear()
        if self._bg_shadow is not None:
            try:
                self._bg_shadow.unlink(missing_ok=True)
            except OSError:
                pass
            self._bg_shadow = None
        # A still-running preview loader is never interrupted by anything
        # else on this path (project close/open/new, or app quit) -- give it
        # a cooperative interruption request plus a short bounded wait so
        # the QThread has a real chance to actually stop before its Python
        # wrapper object is torn down with the rest of this window; letting
        # a QThread outlive its C++/Python object is its own crash risk
        # ("QThread: Destroyed while thread is still running"), independent
        # of the interactive-cancel path in _cancel_load (which doesn't wait
        # at all, since there nothing is being torn down underneath it).
        if self._loader_running():
            self._loader.requestInterruption()
            self._loader.wait(2000)
            self._loader = None
        # Same reasoning for a still-running point-count fetch (see
        # _PointCountWorker) -- much shorter-lived in practice (header reads
        # only), but the same teardown hazard applies in principle.
        if self._count_worker_running():
            self._count_worker.requestInterruption()
            self._count_worker.wait(2000)
            self._count_worker = None

    # ── export (DXF / IFC / macro) ────────────────────────────────────────────

    _EXPORT_KINDS = {
        # kind: (menu label for messages, output suffix)
        "dxf":    ("DXF",             ".dxf"),
        "ifc":    ("IFC",             ".ifc"),
        "macro":  ("FreeCAD macro",   ".FCMacro"),
        "images": ("Images",          "_images"),
    }

    def _element_names(self) -> list[str]:
        # Identities, not bare names: two same-named elements on different
        # buildings are separate renders (see MainWindow._render_ids).
        return [uid for uid in self._render_ids() if uid]

    @staticmethod
    def _geometry_matches(item: dict, sec_type: str, img: dict) -> bool:
        """True if the rendered image's recorded geometry still matches the
        element definition (drag/edit detection across sessions).

        Tolerance 1e-4 m (0.1 mm), NOT tighter: renders read their geometry
        from the TOML, which _write_toml stores at 4 decimals, while a
        freshly drawn/dragged element keeps full precision in memory -- up
        to 5e-5 apart. The old 1e-6 made every canvas-drawn element
        permanently "stale" (re-rendering could never fix it), so each
        export prompted a pointless full re-render. Any deliberate edit is
        orders of magnitude bigger than 0.1 mm."""
        def close(a, b):
            try:
                return abs(float(a) - float(b)) < 1e-4
            except (TypeError, ValueError):
                return False

        if sec_type == "plan":
            return (close(item.get("z_bottom"), img.get("z_bottom"))
                    and close(item.get("z_top"), img.get("z_top")))
        p1, p2 = item.get("p1"), item.get("p2")
        j1, j2 = img.get("p1_xy"), img.get("p2_xy")
        if not (p1 and p2 and j1 and j2):
            return False
        return all(close(a, b) for a, b in
                   zip(list(p1) + list(p2), list(j1) + list(j2)))

    def _stale_export_names(self) -> set[str]:
        """Element names whose PNG is missing or not up to date (absent from
        sections.json, PNG file gone, geometry changed since the render, or
        the numbered filename no longer matching the element's drawing
        number — the reorder case `_renumber_metadata_only` couldn't fix)."""
        names = set(self._element_names())
        stale = set(self._bg_dirty) | set(self._bg_inflight)
        out_dir = self._output_dir()
        meta_path = out_dir / "sections.json" if out_dir else None
        if meta_path is None or not meta_path.is_file():
            return names
        try:
            with open(meta_path, encoding="utf-8") as f:
                images = {i.get("name"): i for i in json.load(f).get("images", [])}
        except (OSError, json.JSONDecodeError):
            return names
        numbers = self._state_numbering()
        for key, sec_type in (("facades", "facade"), ("sections", "section"),
                              ("plans", "plan")):
            for item in self._state.get(key, []):
                n = self._rid(item) if item.get("name") else ""
                if not n:
                    continue
                img = images.get(n)
                if (img is None
                        or not Path(img.get("filepath", "")).is_file()
                        or not self._geometry_matches(item, sec_type, img)):
                    stale.add(n)
                    continue
                if numbers is not None:
                    num = numbers.get(sec_type, {}).get(n)
                    if (num is not None
                            and Path(img.get("filepath", "")).stem != f"{num} {n}"):
                        stale.add(n)
        return stale & names

    def _ensure_ready_for_export(self, kind: str) -> bool:
        """Save the project and make sure every image is rendered.

        Returns True when the export can proceed now. When images need
        rendering first, starts a foreground generate with the export chained
        behind it (via _pending_export) and returns False."""
        if not self._element_names():
            QMessageBox.information(
                self, "Nothing to export",
                "Draw at least one facade, section or plan first.")
            return False
        if self._toml_path is None or self._dirty:
            self._save()
        if self._toml_path is None:      # user cancelled the save dialog
            return False
        stale = self._stale_export_names()
        if not stale:
            return True
        r = QMessageBox.question(
            self, "Render images first?",
            f"{len(stale)} image(s) are missing or out of date.\n"
            "Render them now, then export?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        )
        if r != QMessageBox.StandardButton.Yes:
            return False
        extra: list[str] = []
        if stale != set(self._element_names()):
            for n in sorted(stale):
                extra += ["--only", n]
        self._pending_export = kind
        self._run_generate(extra)
        return False

    def _maybe_offer_tiling(self) -> bool:
        """If any rendered image is too big for CAD while "Create tiles for
        PNG" (`tile_big_png`) is off, explain the problem and ask whether to
        turn tiling on. Without it those images are exported as one LOSSY
        downsampled `_cadview` copy (see layout.py's module note); with it
        they're split into lossless 5x5 m tiles.

        On Yes: sets `tile_big_png`, saves the TOML (the export subprocess
        reads it from disk) and returns True. Returns False when nothing is
        oversized, tiling is already on, or the user declines -- a decline is
        remembered per image (`_tiling_declined`), so only a newly oversized
        image asks again."""
        proj = self._state.get("project", {})
        if proj.get("tile_big_png") or self._toml_path is None:
            return False
        out_dir = self._output_dir()
        meta_path = out_dir / "sections.json" if out_dir else None
        if meta_path is None or not meta_path.is_file():
            return False
        try:
            with open(meta_path, encoding="utf-8") as f:
                images = json.load(f).get("images", [])
        except (OSError, json.JSONDecodeError):
            return False
        key = str(self._toml_path)
        big = [n for n in images_needing_tiles(images)
               if (key, n) not in self._tiling_declined]
        if not big:
            return False
        listed = "\n".join(f"  • {n}" for n in big[:8])
        if len(big) > 8:
            listed += f"\n  … and {len(big) - 8} more"
        r = QMessageBox.question(
            self, "Images too big for CAD",
            f"{len(big)} rendered image(s) are too large for FreeCAD and most "
            f"CAD programs to display reliably:\n\n{listed}\n\n"
            "With \"Create tiles for PNG\" off, each is exported as one "
            "downsampled copy, which loses detail. With it on, they are "
            "split into lossless 5 x 5 m tiles instead.\n\n"
            "Enable \"Create tiles for PNG\" for this project? (You can "
            "change it later in Project settings > Settings.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if r != QMessageBox.StandardButton.Yes:
            self._tiling_declined.update((key, n) for n in big)
            return False
        proj = self._state.setdefault("project", {})
        proj["tile_big_png"] = True
        self._mark_dirty()
        self._save()
        # An open Project settings dialog would otherwise re-save its stale
        # unchecked box over this on its own Save; setChecked also stages it
        # in the dialog's _pending, without discarding any other edit there.
        self._settings_dlg._tile_big_png_cb.setChecked(True)
        self._status.showMessage(
            "\"Create tiles for PNG\" enabled -- oversized images will be "
            "exported as lossless 5 x 5 m tiles.", 6000)
        return True

    def _run_export(self, kind: str, precheck_done: bool = False):
        if self._export_proc and \
                self._export_proc.state() != QProcess.ProcessState.NotRunning:
            return
        if self._proc and self._proc.state() != QProcess.ProcessState.NotRunning:
            return
        if not precheck_done and not self._ensure_ready_for_export(kind):
            return
        if self._toml_path is None:
            return

        # Raw PNG dump copies the originals as-is -- tiling never applies.
        if kind != "images":
            self._maybe_offer_tiling()

        label, suffix = self._EXPORT_KINDS[kind]
        proj_name = (self._state.get("project", {}).get("name")
                     or self._toml_path.stem)
        target = self._toml_path.parent / (proj_name.replace(" ", "_") + suffix)

        # Overwrite confirmation — the DXF/IFC may have downstream edits; the
        # macro is always safe to regenerate (status quo of every run), and
        # an images export only ever adds/overwrites individual files inside
        # the folder, never destructive to anything else already there.
        if kind not in ("macro", "images") and target.exists():
            r = QMessageBox.question(
                self, "Overwrite?", f"{target.name} already exists.\nOverwrite?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            )
            if r != QMessageBox.StandardButton.Yes:
                return

        args = ["-m", "cloud2section", "export", kind, str(self._toml_path)]
        self._log_win.milestone_start(
            "export", f"▶ cloud2section export {kind} {self._toml_path.name}")
        self._export_proc = QProcess()
        self._export_proc.setProcessChannelMode(
            QProcess.ProcessChannelMode.MergedChannels)
        self._export_proc.setProcessEnvironment(_spawn_env())
        self._export_proc.readyReadStandardOutput.connect(self._on_export_output)
        self._export_proc.finished.connect(
            lambda code, _st, k=kind, t=target: self._on_export_done(code, k, t))
        self._export_proc.errorOccurred.connect(self._on_export_error)
        self._export_proc.start(sys.executable, args)
        self._set_exporting(True)
        self._status.showMessage(f"Exporting {label}…")
        # Export never streams progress (a pure sections.json transform) --
        # indeterminate, same non-modal status-bar pair the render queue and
        # foreground generate use.
        self._activity_progress_bar.setRange(0, 0)
        self._activity_progress_bar.setVisible(True)
        self._activity_cancel_btn.setVisible(True)

    def _cancel_export(self):
        if self._export_proc and self._export_proc.state() != QProcess.ProcessState.NotRunning:
            # Disconnect first (same as _bg_cancel/_cancel_generate) -- the
            # kill's eventual finished()/errorOccurred() would otherwise
            # still fire _on_export_done with a nonzero code, misreporting
            # this deliberate cancel as "Export failed".
            for sig in (self._export_proc.finished, self._export_proc.errorOccurred,
                        self._export_proc.readyReadStandardOutput):
                try:
                    sig.disconnect()
                except TypeError:
                    pass
            _kill_process_tree(self._export_proc)
        self._set_exporting(False)
        self._hide_activity_bar()
        self._log_win.milestone_end("export", "✗ Cancelled")

    def _set_exporting(self, exporting: bool):
        for act in (self._export_dxf_act, self._export_ifc_act,
                    self._export_macro_act, self._export_images_act):
            act.setEnabled(not exporting)

    def _on_export_output(self):
        raw = bytes(self._export_proc.readAllStandardOutput()
                    ).decode("utf-8", errors="replace")
        self._log_win.append(raw)

    def _on_export_done(self, code: int, kind: str, target: Path):
        label, _ = self._EXPORT_KINDS[kind]
        self._set_exporting(False)
        self._hide_activity_bar()
        if code == 0:
            self._log_win.milestone_end("export", "✓ Export done")
            self._status.showMessage(f"Exported {label} → {target.name}", 8000)
        else:
            self._log_win.milestone_end("export", f"✗ Export exited {code}")
            self._status.showMessage(
                f"Export failed — see Log (Ctrl+L)", 8000)
        # A running export blocks the background queue -- resume it.
        self._bg_maybe_start()

    def _on_export_error(self, err):
        # Same FailedToStart contract as _on_proc_error: it never emits
        # finished(), so clean up here or the UI stays stuck.
        if err != QProcess.ProcessError.FailedToStart:
            return
        self._log_win.milestone_end("export", "✗ Could not start the cloud2section CLI.")
        self._set_exporting(False)
        self._hide_activity_bar()
        QMessageBox.critical(
            self, "Export failed",
            "Could not start the cloud2section CLI subprocess.\n\n"
            f"Command: {sys.executable} -m cloud2section export …",
        )
