"""MainWindow mixin: cloud files, clouds panel, preview cache and cloud loading.

Split out of gui.py (v0.65.0); gui.py re-exports these names.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QFileDialog, QMenu, QMessageBox, QTreeWidgetItem

from .canvas import WorldTransform
from .gui_common import _ensure_toml_suffix, _last_dir, _remember_dir, _same_cloud_files
from .gui_loader import CloudLoader, _PointCountWorker
from .gui_props import _render_from_rows
from .gui_toml import _default_state

class _CloudsMixin:
    """MainWindow mixin: cloud files, clouds panel, preview cache and cloud loading.

    Mixed into gui.MainWindow -- every method here runs with `self` being
    the MainWindow, exactly as when this code lived inside that class."""

    # ── cloud loading ──────────────────────────────────────────────────────────

    # ── preview cache (top/side X-ray PNGs in the sections folder) ──────────────

    def _output_dir(self) -> Optional[Path]:
        """Resolve the project's output (sections) folder, or None if unsaved."""
        if self._toml_path is None:
            return None
        out = self._state.get("project", {}).get("output_dir", "sections") or "sections"
        d = Path(out)
        if not d.is_absolute():
            d = self._toml_path.parent / d
        return d

    def _preview_cache_paths(self):
        """(top_png, side_png, meta_json) inside the sections folder, or None."""
        d = self._output_dir()
        if d is None:
            return None
        return d / "preview_top.png", d / "preview_side.png", d / "preview_meta.json"

    def _resolve_cloud_path(self, cloud: dict) -> Path:
        """Absolute path of one cloud, resolving a TOML-relative path."""
        base = self._toml_path.parent if self._toml_path else None
        p = Path(cloud.get("path", ""))
        if not p.is_absolute() and base is not None:
            p = base / p
        return p

    def _store_cloud_path(self, abs_path: Path) -> str:
        """Path string to persist for a cloud, relative to the TOML's folder.

        Uses ``..`` segments to reach clouds that live outside the TOML folder
        (the real layout keeps clouds in a sibling of the Cloud2Section folder,
        e.g. ``ProjectFolder/LidarAndDrawings/cloud/scan.laz`` while the TOML is
        under ``…/LidarAndDrawings/Cloud2SectionFolder/``). A *relative* path
        keeps the project portable: the same ProjectFolder synced to a different
        absolute root (NAS vs Syncthing on the laptop) still resolves its clouds
        as long as the internal folder structure is unchanged. Falls back to an
        absolute path only when no relative path exists (no TOML yet, or a
        different Windows drive).
        """
        if self._toml_path is None:
            return str(abs_path)
        try:
            return os.path.relpath(abs_path, self._toml_path.parent)
        except (ValueError, OSError):
            return str(abs_path)

    def _cloud_paths(self) -> list[Path]:
        """Resolved paths of every project cloud (relative to the TOML)."""
        return [self._resolve_cloud_path(c) for c in self._state.get("clouds", [])]

    def _missing_clouds(self) -> list[dict]:
        """Cloud entries whose resolved file does not exist on disk."""
        return [c for c in self._state.get("clouds", [])
                if not self._resolve_cloud_path(c).exists()]

    def _cloud_key(self) -> list[str]:
        """Ordered list of cloud path strings used to key the preview cache."""
        return [c.get("path", "") for c in self._state.get("clouds", [])]

    def _origin_key(self) -> list:
        """origin_e/n/elevation/north_deg, in one comparable list -- the
        other half of the preview cache's staleness key (see _cloud_key):
        a cloud set unchanged but a changed local origin/alignment rotation
        still means every cached preview pixel is wrong (see
        project.resolve_world_transform)."""
        proj = self._state.get("project", {})
        return [proj.get("origin_e"), proj.get("origin_n"),
                proj.get("origin_elevation"), float(proj.get("north_deg", 0.0))]

    def _save_preview_cache(self, top_img, top_bounds, side_img, side_bounds):
        paths = self._preview_cache_paths()
        if paths is None:
            return
        top_p, side_p, meta_p = paths
        try:
            meta_p.parent.mkdir(parents=True, exist_ok=True)
            top_img.save(top_p)
            side_img.save(side_p)
            meta = {
                "clouds":      self._cloud_key(),
                "origin":      self._origin_key(),
                "top_bounds":  [float(b) for b in top_bounds],
                "side_bounds": [float(b) for b in side_bounds],
            }
            meta_p.write_text(json.dumps(meta, indent=2))
            self._status.showMessage(f"Preview cached in {top_p.parent.name}/", 3000)
        except Exception as e:
            self._status.showMessage(f"Could not cache preview: {e}", 5000)

    def _load_preview_cache(self) -> bool:
        """Load the cached top/side preview into the canvases. True on success."""
        paths = self._preview_cache_paths()
        if paths is None:
            return False
        top_p, side_p, meta_p = paths
        if not (top_p.exists() and side_p.exists() and meta_p.exists()):
            return False
        try:
            from PIL import Image
            meta = json.loads(meta_p.read_text())
            # Stale cache (cloud set/order changed) → force a regenerate instead.
            # Compared as files resolved against the TOML folder, not as raw
            # strings, so opening the project from a different root (NAS vs
            # Syncthing) or migrating absolute → relative paths keeps the cache.
            cur = self._cloud_key()
            cached = meta.get("clouds")
            if cached is None and meta.get("las_file"):     # legacy single-cloud meta
                cached = [meta["las_file"]]
            base = self._toml_path.parent if self._toml_path else None
            if cached is not None and cur and not _same_cloud_files(cached, cur, base):
                return False
            # "origin" is absent in a cache written before this feature --
            # treat that as matching (no origin/rotation was ever in play),
            # same backward-compat stance as the cloud-key check above.
            cached_origin = meta.get("origin")
            if cached_origin is not None and cached_origin != self._origin_key():
                return False
            top_img = Image.open(top_p);  top_img.load()
            side_img = Image.open(side_p); side_img.load()
            tb, sb = meta["top_bounds"], meta["side_bounds"]
            top_tf  = WorldTransform(tb[0], tb[1], tb[2], tb[3], top_img.width,  top_img.height)
            side_tf = WorldTransform(sb[0], sb[1], sb[2], sb[3], side_img.width, side_img.height)
            self._top_canvas.set_image(top_img,  top_tf)
            self._side_canvas.set_image(side_img, side_tf)
            self._rebuild_canvas_items()
            return True
        except Exception as e:
            self._status.showMessage(f"Could not load cached preview: {e}", 5000)
            return False

    def _ensure_saved_location(self) -> bool:
        """Make sure the project has a TOML path, prompting for one if needed.

        Returns False if the user cancels.  Needed before generating a preview so
        the cache can be written into the project's sections folder.
        """
        if self._toml_path is not None:
            return True
        path, _ = QFileDialog.getSaveFileName(
            self, "Save project as…", _last_dir(), "TOML files (*.toml)"
        )
        if not path:
            return False
        self._toml_path = _ensure_toml_suffix(path)
        _remember_dir(self._toml_path)
        proj = self._state.setdefault("project", _default_state()["project"])
        if not proj.get("name"):
            proj["name"] = self._toml_path.stem
        self._update_title()
        return True

    # ── clouds panel ────────────────────────────────────────────────────────────

    def _point_count_label(self, cloud: dict) -> str:
        """'2.5 Mio.' point count from the file header (cached); '…' while a
        background fetch for it is pending/in-flight (see
        _maybe_start_count_fetch); '' if unknown (header read failed on an
        existing file). NEVER reads the file header itself on this (GUI)
        thread -- a cache miss is queued and returns a placeholder instead."""
        p = self._resolve_cloud_path(cloud)
        if not p.exists():
            return "missing"
        key = str(p)
        if key not in self._point_count_cache:
            self._point_count_pending.add(key)
            self._maybe_start_count_fetch()
            return "…"
        n = self._point_count_cache[key]
        if n is None:
            return ""
        return f"{n / 1e6:.1f} Mio.".replace(".0 ", " ")

    def _maybe_start_count_fetch(self):
        """Kick off a background header-read batch for whatever's queued in
        _point_count_pending, unless one is already running (its completion
        handler re-checks the pending set and starts another round if
        needed -- see _on_point_counts_ready)."""
        if not self._point_count_pending:
            return
        if self._count_worker_running():
            return
        paths = [Path(k) for k in self._point_count_pending]
        self._point_count_pending.clear()
        worker = _PointCountWorker(paths)
        self._count_worker = worker
        worker.done.connect(lambda counts, _w=worker: self._on_point_counts_ready(counts, _w))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_point_counts_ready(self, counts: dict, worker):
        if worker is not self._count_worker:
            return   # stale batch (shouldn't happen -- only one runs at a time)
        self._count_worker = None
        self._point_count_cache.update(counts)
        self._refresh_cloud_point_count_labels(counts.keys())
        self._maybe_start_count_fetch()   # more may have queued while this batch ran

    def _refresh_cloud_point_count_labels(self, keys):
        """Update column 1 (point count) text in place for tree rows whose
        resolved path is in `keys`, WITHOUT a full _rebuild_cloud_panel() --
        a rebuild wipes the current selection, which would yank a cloud out
        from under a user mid right-click on it the moment a background
        count batch happens to land."""
        keys = set(keys)
        tree = self._cloud_tree
        for i in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(i)
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if not data or data[0] != "cloud":
                continue
            cloud = next((c for c in self._state.get("clouds", [])
                          if c.get("name") == data[1]), None)
            if cloud is not None and str(self._resolve_cloud_path(cloud)) in keys:
                item.setText(1, self._point_count_label(cloud))

    def _make_cloud_item(self, cloud: dict) -> QTreeWidgetItem:
        missing = not self._resolve_cloud_path(cloud).exists()
        it = QTreeWidgetItem([cloud.get("name", ""), self._point_count_label(cloud)])
        it.setData(0, Qt.ItemDataRole.UserRole, ("cloud", cloud.get("name")))
        it.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        color = QColor("#c0392b") if missing else QColor("#888888")
        it.setForeground(1, color)
        if missing:
            it.setForeground(0, color)
            it.setToolTip(0, f"File not found:\n{self._resolve_cloud_path(cloud)}")
        return it

    def _rebuild_cloud_panel(self):
        """Repopulate the clouds tree from state: one flat top-level leaf
        per project cloud."""
        tree = self._cloud_tree
        tree.blockSignals(True)
        tree.clear()
        for cloud in self._state.get("clouds", []):
            tree.addTopLevelItem(self._make_cloud_item(cloud))
        tree.blockSignals(False)
        self._refresh_props_clouds()
        # Cell size / transparent-background / tile-big-PNG sync now lives
        # in ProjectSettingsDialog.refresh() (v0.34.0) -- nothing to do here,
        # those controls no longer live in this panel.

    # ── clouds context menu (right-click: Re-link / Remove) ────────────────
    # Single individual cloud, a whole group (applies to every member), or
    # any multi-selection of either -- see _on_cloud_tree_context_menu.

    def _rows_to_clouds(self, rows: list[tuple[str, str]]) -> list[dict]:
        """Expand a (kind, name) tree selection to the underlying cloud
        dicts, de-duplicated, in project order."""
        out, seen = [], set()
        for _kind, name in rows:
            c = next((c for c in self._state.get("clouds", [])
                      if c.get("name") == name), None)
            if c is not None and id(c) not in seen:
                seen.add(id(c)); out.append(c)
        return out

    def _on_cloud_tree_context_menu(self, pos):
        tree = self._cloud_tree
        item = tree.itemAt(pos)
        if item is None:
            return
        if item not in tree.selectedItems():
            tree.clearSelection()
            item.setSelected(True)
            tree.setCurrentItem(item)
        rows = [it.data(0, Qt.ItemDataRole.UserRole) for it in tree.selectedItems()]
        rows = [r for r in rows if r]
        if not rows:
            return
        menu = QMenu(self)
        relink_act = menu.addAction("Re-link…")
        menu.addSeparator()
        remove_act = menu.addAction("Remove")
        chosen = menu.exec(tree.viewport().mapToGlobal(pos))
        if chosen is relink_act:
            self._relink_selection(rows)
        elif chosen is remove_act:
            self._remove_selection(rows)

    def _remove_selection(self, rows: list[tuple[str, str]]):
        affected_names = {name for _kind, name in rows}
        if not affected_names:
            return
        resp = QMessageBox.question(
            self, "Remove",
            f"Remove {len(affected_names)} cloud(s)?\n\n"
            "This only removes them from the project — the source files "
            "themselves are untouched.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        self._bg_cancel(requeue=True)   # in-flight renders used the old cloud set
        clouds = self._state.get("clouds", [])
        self._state["clouds"] = [c for c in clouds if c.get("name") not in affected_names]
        for grp in ("facades", "sections", "plans"):
            for item in self._state.get(grp, []):
                sel = item.get("clouds")
                if sel:
                    sel = [n for n in sel if n not in affected_names]
                    item["clouds"] = sel or None
        self._rebuild_cloud_panel()
        self._mark_dirty()
        if self._state.get("clouds"):
            self._save()
            # The cached preview may still show a removed cloud's data — refresh it.
            self._regenerate_preview()
        else:
            self._top_canvas.clear_image()
            self._side_canvas.clear_image()
            self._status.showMessage("No clouds", 3000)

    def _relink_selection(self, rows: list[tuple[str, str]]):
        """Re-link a single cloud (one-to-one file picker), or a multi-
        selection: pick the new location of the FIRST cloud, then re-link
        every other selected cloud to `<that folder>/<its own filename>`
        where a matching file exists -- so several relocated clouds can be
        re-pointed in one dialog instead of one at a time."""
        if len(rows) == 1 and rows[0][0] == "cloud":
            self._relink_cloud_dialog(rows[0][1])
            return
        clouds = self._rows_to_clouds(rows)
        if not clouds:
            return
        first = clouds[0]
        cur = self._resolve_cloud_path(first)
        start_dir = (str(cur.parent) if cur.parent.exists()
                     else (str(self._toml_path.parent) if self._toml_path else _last_dir()))
        path, _ = QFileDialog.getOpenFileName(
            self, f"Re-link '{first.get('name')}' — the chosen folder is reused for the rest",
            start_dir, "Point clouds (*.laz *.las *.e57);;All files (*)",
        )
        if not path:
            return
        chosen_path = Path(path)
        new_dir = chosen_path.parent
        _remember_dir(chosen_path)
        self._bg_cancel(requeue=True)   # in-flight renders used the old paths
        relinked, missing = 0, []
        for c in clouds:
            candidate = chosen_path if c is first else new_dir / self._resolve_cloud_path(c).name
            if candidate.exists():
                self._point_count_cache.pop(str(self._resolve_cloud_path(c)), None)
                c["path"] = self._store_cloud_path(candidate)
                self._point_count_cache.pop(str(candidate), None)
                relinked += 1
            else:
                missing.append(c.get("name", ""))
        self._rebuild_cloud_panel()
        self._mark_dirty()
        self._save()
        self._status.showMessage(f"Re-linked {relinked}/{len(clouds)} scan(s) to {new_dir}", 5000)
        if missing:
            shown = missing[:20]
            more = f"\n… and {len(missing) - 20} more" if len(missing) > 20 else ""
            QMessageBox.warning(
                self, "Some files not found",
                f"Re-linked {relinked}/{len(clouds)} scan(s).\n\n"
                "No matching file found in that folder for:\n"
                + "\n".join(f"• {n}" for n in shown) + more,
            )
        self._regenerate_preview()

    def _refresh_props_clouds(self):
        """Sync each props widget's 'Render from' rows to the cloud list --
        one row per project cloud (see _render_from_rows)."""
        rows = _render_from_rows(self._state)
        for w in (self._facade_props, self._section_props, self._plan_props):
            w.set_clouds(rows)
        self._reload_current_props()

    def _reload_current_props(self):
        """Re-load the selected item into its props form (restores checkbox state)."""
        if self._selected_key is None:
            return
        sec_type, index = self._selected_key
        items = self._state.get(sec_type + "s", [])
        if 0 <= index < len(items):
            self._load_props(sec_type, items[index])

    def _relink_cloud(self, name: str) -> bool:
        """Point the cloud called `name` at a new file (keeping its name).

        Opens a file picker; updates the cloud's stored path (relative to the TOML
        when possible) and invalidates the cached point count. Returns True if a new
        file was chosen, False if the picker was cancelled. Does not save or rebuild
        the panel — the caller does that once for a batch of re-links.
        """
        cloud = next((c for c in self._state.get("clouds", [])
                      if c.get("name") == name), None)
        if cloud is None:
            return False
        cur = self._resolve_cloud_path(cloud)
        start_dir = (str(cur.parent) if cur.parent.exists()
                     else (str(self._toml_path.parent) if self._toml_path
                           else _last_dir()))
        path, _ = QFileDialog.getOpenFileName(
            self, f"Re-link cloud '{name}'", start_dir,
            "Point clouds (*.laz *.las *.e57);;All files (*)",
        )
        if not path:
            return False
        new_path = Path(path)
        _remember_dir(new_path)
        self._bg_cancel(requeue=True)   # in-flight renders used the old path
        # Drop the stale point-count cache entry for the old location.
        self._point_count_cache.pop(str(cur), None)
        cloud["path"] = self._store_cloud_path(new_path)
        self._point_count_cache.pop(str(self._resolve_cloud_path(cloud)), None)
        return True

    def _relink_cloud_dialog(self, name: str):
        """Cogwheel-button handler: re-link a single cloud, then save."""
        if not self._relink_cloud(name):
            return
        self._rebuild_cloud_panel()
        self._mark_dirty()
        self._save()
        self._status.showMessage(f"Re-linked cloud '{name}' — rendering preview…")
        # The re-linked file's data may differ from what the cache shows.
        self._regenerate_preview()

    def _ensure_clouds_present(self) -> bool:
        """Verify every cloud file exists, offering to re-link any that are missing.

        Returns True if all clouds are present (possibly after re-linking), or
        False if the user declined or some remained missing — the caller should
        abort preview/image generation in that case.
        """
        missing = self._missing_clouds()
        if not missing:
            return True
        detail = "\n".join(f"• {c.get('name')}: {self._resolve_cloud_path(c)}"
                           for c in missing)
        resp = QMessageBox.question(
            self, "Point cloud(s) not found",
            "These point cloud files could not be found:\n\n" + detail +
            "\n\nWould you like to re-link them now?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return False
        relinked_any = False
        for cloud in missing:
            if self._relink_cloud(cloud.get("name", "")):
                relinked_any = True
        if relinked_any:
            self._rebuild_cloud_panel()
            self._mark_dirty()
            self._save()
        still = self._missing_clouds()
        if still:
            QMessageBox.warning(
                self, "Still missing",
                "These clouds are still missing and cannot be processed:\n\n"
                + "\n".join(f"• {c.get('name')}" for c in still),
            )
            return False
        return True

    def _regenerate_preview(self):
        """Re-read all clouds and rebuild + re-cache the merged top/side preview."""
        if not self._state.get("clouds"):
            QMessageBox.information(
                self, "No cloud", "Add a point cloud first (the + button)."
            )
            return
        if not self._ensure_saved_location():
            return
        if not self._ensure_clouds_present():
            return
        self._save()
        self._start_cloud_load(self._cloud_paths())

    def _open_cloud_file(self):
        """Add cloud(s) to the project (the panel's 'Add point cloud' action)."""
        start_dir = str(self._toml_path.parent) if self._toml_path else _last_dir()
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add point cloud", start_dir,
            "Point clouds (*.laz *.las *.e57);;All files (*)",
        )
        if not paths:
            return
        self._add_cloud_paths([Path(p) for p in paths])

    def _add_cloud_paths(self, las_paths: list[Path]):
        """Add cloud files to the project (file-picker or window file drop)."""
        if not las_paths:
            return
        _remember_dir(las_paths[0])

        # First add with no project yet: ask where to save the TOML so the preview
        # can be cached in its sections folder and paths can be made relative.
        if not self._ensure_saved_location():
            return

        # Check the mismatch BEFORE anything is appended/saved: catching it
        # only later, inside _regenerate_preview's _start_cloud_load call,
        # would still have written the offending cloud to the TOML by then
        # (self._save() below runs unconditionally) -- reopening the
        # project would hit the same wall again before the user ever reads
        # the warning. Declining the add here instead keeps the project in
        # its last-good state.
        from .cli import _cloud_frame_mismatch
        mismatch, _bboxes = _cloud_frame_mismatch(self._cloud_paths() + las_paths)
        if mismatch:
            QMessageBox.warning(
                self, "Cloud coordinate mismatch",
                f"{mismatch}. This cloud was NOT added.")
            return

        clouds = self._state.setdefault("clouds", [])
        added: list[str] = []
        for las_path in las_paths:
            stored = self._store_cloud_path(las_path)
            if any(Path(c.get("path", "")).name == las_path.name
                   and c.get("path") == stored for c in clouds):
                continue  # already present
            clouds.append({"name": self._unique_item_name("clouds", las_path.name),
                           "path": stored})
            added.append(clouds[-1]["name"])
        if not added:
            return
        self._bg_cancel(requeue=True)   # renders should now include the new clouds
        self._rebuild_cloud_panel()
        self._mark_dirty()
        self._save()
        label = f"'{added[0]}'" if len(added) == 1 else f"{len(added)} clouds"
        self._status.showMessage(f"Added cloud {label} — rendering preview…")
        # Adding a cloud makes the cached preview stale; there is no more manual
        # "Generate preview" button, so re-render it now.
        self._regenerate_preview()

    def _loader_running(self) -> bool:
        """True if self._loader is a live, running CloudLoader.

        Self-heals a stale reference: `_on_load_ready`/`_on_load_error`/
        `_cancel_load` all clear `self._loader` on their own paths, but this
        is deliberate defense in depth for this specific attribute -- an
        uncaught RuntimeError here ("wrapped C/C++ object of type
        CloudLoader has been deleted", raised when the underlying QThread
        was already destroyed via its own `finished -> deleteLater`) was a
        real reported crash: it surfaced inside `_bg_maybe_start`'s
        independent debounce-timer callback, unrelated to whatever the user
        was doing at the time, and took the whole app down with it (a
        Qt-level segfault immediately followed the Python exception)."""
        if self._loader is None:
            return False
        try:
            return self._loader.isRunning()
        except RuntimeError:
            self._loader = None
            return False

    def _count_worker_running(self) -> bool:
        """Same self-healing shape as `_loader_running`, for `_count_worker`
        (_PointCountWorker). Its own done-handler (`_on_point_counts_ready`)
        already clears the reference before `finished -> deleteLater` runs,
        so this shouldn't currently be reachable in the deleted state -- kept
        as defense in depth so a future edit to that handler doesn't
        reintroduce the exact crash class fixed for `_loader_running`."""
        if self._count_worker is None:
            return False
        try:
            return self._count_worker.isRunning()
        except RuntimeError:
            self._count_worker = None
            return False

    def _resolve_cloud_transform(self, las_paths: list[Path], bboxes=None):
        """(georeferenced, transform) for the current project + cloud
        paths -- mirrors cli.run()'s own georeference detection
        (project.is_georeferenced/resolve_world_transform) so the live
        preview renders in the same local frame the real render will use.
        `transform` is still returned (as the identity/rotation-only
        transform) even when `georeferenced` and no local zero is set yet
        -- callers must check `georeferenced` themselves and refuse to
        render in that case (see _start_cloud_load). `bboxes`, if given, is
        the `{str(path): bbox}` map `_start_cloud_load`'s own
        `_cloud_frame_mismatch` call already read -- reused here instead of
        re-reading every cloud header a second time (E57 header XML
        parsing is not free)."""
        from types import SimpleNamespace
        from .cli import _merge_cloud_bboxes
        from .project import is_georeferenced, resolve_world_transform
        bbox = _merge_cloud_bboxes(las_paths, bboxes)
        georeferenced = is_georeferenced(bbox)
        proj = self._state.get("project", {})
        ns = SimpleNamespace(
            origin_e=proj.get("origin_e"), origin_n=proj.get("origin_n"),
            origin_elevation=proj.get("origin_elevation"),
            north_deg=float(proj.get("north_deg", 0.0)),
        )
        return georeferenced, resolve_world_transform(ns, georeferenced)

    def _start_cloud_load(self, las_paths):
        # Non-modal (unlike Process all/selected): preview generation runs in
        # the background, same as the section-render queue -- the rest of the
        # GUI (drawing, editing, the tree) stays fully usable while it loads.
        # Progress shows ONLY in the status bar (_load_progress_bar/
        # _load_cancel_btn), never a popup dialog -- unlike a modal-ish
        # window sitting in front of everything, this can never get in the
        # way of editing Project settings mid-load (real user request).
        # A running loader is still a valid guard elsewhere (_run_generate,
        # _bg_maybe_start), so this can't race a foreground/queued render; the
        # check below just stops a second preview load from stacking.
        if self._loader_running():
            self._status.showMessage("A preview is already loading…", 3000)
            return
        if isinstance(las_paths, Path):
            las_paths = [las_paths]
        missing = [p for p in las_paths if not p.exists()]
        if missing:
            QMessageBox.warning(self, "File not found",
                                "\n".join(str(p) for p in missing))
            # No fresh render is coming -- see the identical comment on the
            # mismatch bail below, and _commit_align's own pre-existing
            # instance of this same drop.
            self._top_canvas.reset_preview_rotation()
            return
        from .cli import _cloud_frame_mismatch
        mismatch, bboxes = _cloud_frame_mismatch(las_paths)
        if mismatch:
            # Catches a mismatched-frame import (e.g. one georeferenced +
            # one local cloud) BEFORE it reaches _resolve_cloud_transform:
            # is_georeferenced() reads the UNION of a georeferenced and a
            # local cloud's bbox as "not georeferenced" (the union always
            # contains the origin), so translation silently no-ops and the
            # georeferenced cloud's raw millions-of-metres coordinates hit
            # the renderer unchanged -- a real user report, previously
            # surfaced only much later, and confusingly, as
            # projection.py's "Grid too large" once the merged extent
            # spanned the LV95-to-local gap.
            QMessageBox.warning(
                self, "Cloud coordinate mismatch",
                f"{mismatch}. In the Clouds panel, right-click whichever of "
                "the two doesn't belong in this project and choose Remove.")
            # A caller that just committed a rotation (_commit_align) left
            # the pixmap live-rotated as a stand-in for the fresh render
            # this bail just prevented -- dropping it here (rather than
            # only in _commit_align's own "no clouds" branch) means EVERY
            # caller of _start_cloud_load is covered, not just that one.
            self._top_canvas.reset_preview_rotation()
            return
        georeferenced, transform = self._resolve_cloud_transform(las_paths, bboxes)
        proj = self._state.get("project", {})
        if georeferenced and (proj.get("origin_e") is None or proj.get("origin_n") is None):
            # Refuse to render rather than preview garbage: a georeferenced
            # (CH1903+/LV95) cloud's raw coordinates are millions of metres
            # from the origin -- see project.is_georeferenced and
            # cli._apply_transform's float32-precision note.
            self._status.showMessage(
                "Georeferenced point cloud detected (CH1903+/LV95) -- enter "
                "a local zero in Project settings → Site before this cloud "
                "can be previewed.", 8000)
            return
        label = (las_paths[0].name if len(las_paths) == 1
                 else f"{len(las_paths)} clouds")
        # A background render batch still running (e.g. one the queue
        # started right after the user cancelled a previous load) would show
        # its own progress bar next to this load's -- two bars + two Cancel
        # buttons (real report, on entering Align). A preview load means the
        # cloud/orientation just changed, so that batch is rendering stale
        # state anyway: stop it and requeue its names; _on_load_ready/_error
        # restart the queue when the load is done.
        if self._bg_running():
            self._bg_cancel(requeue=True)
        self._status.showMessage(f"Loading {label}…")
        loader = CloudLoader(las_paths, transform=transform)
        self._loader = loader
        # Every slot below takes the emitting `loader` and checks it's still
        # `self._loader` before touching anything -- a cancelled/interrupted
        # loader (see _cancel_load) keeps running until its next per-file
        # checkpoint and can still emit one more signal after being detached;
        # without this guard a stale signal from it could stomp state a
        # newer load (or "Loading cancelled") already established.
        loader.progress.connect(lambda pct, msg, _ldr=loader:
                                 self._on_load_progress(pct, msg, _ldr))
        loader.ready.connect(lambda ti, tb, si, sb, _lbl=label, _ldr=loader:
                              self._on_load_ready(ti, tb, si, sb, _lbl, _ldr))
        loader.error.connect(lambda msg, _lbl=label, _ldr=loader:
                              self._on_load_error(msg, _lbl, _ldr))
        loader.finished.connect(loader.deleteLater)
        loader.start()

        # Progress shows only in the status bar (no popup dialog) -- unlike
        # Process (generate), a preview load must never get in the way of
        # editing Project settings or anything else while a large scan
        # group loads (real user request).
        self._load_progress_bar.setValue(0)
        self._load_progress_bar.setVisible(True)
        self._load_cancel_btn.setVisible(True)

    def _on_load_cancel_clicked(self):
        reply = QMessageBox.question(
            self, "Cancel", "Cancel the current load?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._cancel_load()

    def _cancel_load(self):
        if self._loader_running():
            # Cooperative cancel ONLY -- do NOT QThread.terminate()+wait()
            # here. Forcibly killing a thread mid numpy/pye57 C call is
            # unsafe: the interpreter can lose track of a lock (the GIL
            # itself, or a heap allocator lock) that thread happened to be
            # holding, hanging the WHOLE process forever (not just this
            # thread) until force-quit -- a real reported bug ("interrupting
            # an in-flight 350-scan load freezes the app and it never
            # recovers") -- and in a harsher case can instead corrupt
            # interpreter state and crash later on an unrelated repaint.
            # requestInterruption() is checked once per file in both of
            # CloudLoader's passes (see its _progress callback), so this
            # thread stops on its own within roughly one file's read+process
            # time. We don't block waiting for that: detach immediately so
            # the GUI stays responsive, and its `ready`/`error`/`progress`
            # signals are ignored once detached (see the loader-identity
            # check in each handler below) since a few more per-file
            # checkpoints can still elapse before it actually exits.
            self._loader.requestInterruption()
            self._loader = None
        self._load_progress_bar.setVisible(False)
        self._load_cancel_btn.setVisible(False)
        self._status.showMessage("Loading cancelled", 3000)

    def _on_load_progress(self, pct: int, msg: str, loader: "CloudLoader" = None):
        if loader is not None and loader is not self._loader:
            return   # stale tick from a cancelled/replaced loader
        self._load_progress_bar.setValue(pct)
        # The bar itself already shows the percentage (Qt's default "%p%"
        # overlay) -- the status text only needs the stage description, or
        # the two ends of the bar were showing the same number twice.
        self._status.showMessage(msg)

    def _on_load_ready(self, top_img, top_bounds, side_img, side_bounds,
                        label: str, loader: "CloudLoader" = None):
        if loader is not None and loader is not self._loader:
            return   # stale result from a cancelled/replaced loader
        # This loader is about to finish (ready/error are its last signals --
        # see CloudLoader.run()), which fires its own `finished ->
        # deleteLater` connection (_start_cloud_load) and schedules the
        # underlying C++ QThread for destruction. `self._loader` must be
        # cleared here too, or a later _bg_maybe_start() (the background
        # render queue's debounce timer, run independently of any user
        # action) touches `self._loader.isRunning()` on an already-deleted
        # object -- a real reported crash: "RuntimeError: wrapped C/C++
        # object of type CloudLoader has been deleted" raised from inside a
        # Qt timer callback, immediately followed by a hard segfault in Qt
        # itself. _cancel_load already clears it on the cancel path; this is
        # the missing normal-completion path.
        self._loader = None
        self._load_progress_bar.setVisible(False)
        self._load_cancel_btn.setVisible(False)
        xu_min, xu_max, xv_min, xv_max = top_bounds
        su_min, su_max, sv_min, sv_max = side_bounds
        top_tf  = WorldTransform(xu_min, xu_max, xv_min, xv_max, top_img.width,  top_img.height)
        side_tf = WorldTransform(su_min, su_max, sv_min, sv_max, side_img.width, side_img.height)
        self._top_canvas.set_image(top_img,  top_tf)
        self._side_canvas.set_image(side_img, side_tf)
        self._rebuild_canvas_items()
        self._regen_act.setEnabled(True)
        self._align_act.setEnabled(True)
        self._status.showMessage(f"Preview ready: {label}", 4000)
        # Cache the rendered preview into the sections folder for fast reopen.
        self._save_preview_cache(top_img, top_bounds, side_img, side_bounds)
        # A running loader blocks the background render queue -- elements
        # drawn/edited during the (possibly minutes-long, non-modal) preview
        # load sat in _bg_dirty with nothing retrying once the loader was
        # done. Kick the queue now that it's unblocked.
        self._bg_maybe_start()

    def _on_load_error(self, msg: str, label: str, loader: "CloudLoader" = None):
        if loader is not None and loader is not self._loader:
            return   # stale error from a cancelled/replaced loader
        # See _on_load_ready's comment: this loader is finishing too (its
        # last signal), so clear the reference here as well.
        self._loader = None
        self._load_progress_bar.setVisible(False)
        self._load_cancel_btn.setVisible(False)
        self._status.showMessage(f"Error loading {label}", 5000)
        QMessageBox.critical(self, "Cloud load error", msg)
        self._bg_maybe_start()      # same unblock as _on_load_ready
