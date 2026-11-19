"""_CloudRenderRow (per-cloud Render-from + point-size override), the
xray/surface size-column visibility, and the blank-free render-mode combo
(offscreen QApplication)."""

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication   # noqa: E402

from cloud2section.gui import (             # noqa: E402
    _RENDER_MODES, _CloudRenderRow, _render_from_rows,
    FacadePropsWidget, PlanPropsWidget,
)
from cloud2section.projection import _DEFAULT_SURFACE_POINT_SIZE  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _ungrouped(*names) -> list[tuple[str, str, list[str]]]:
    """(row_key, label, members) rows for a set of clouds -- the shape
    _render_from_rows produces for every project."""
    return [(n, n, [n]) for n in names]


def _facade(name, **over):
    d = {"name": name, "p1": [0.0, 0.0], "p2": [10.0, 0.0],
         "w_front": None, "w_back": None, "slab_depth": None,
         "cell_size": None, "n_voxel_layers": None, "render_mode": None,
         "point_size": None, "cut_point_size": None, "clouds": None,
         "cloud_point_sizes": None}
    d.update(over)
    return d


class TestCloudRenderRow:
    def test_set_clouds_all_checked_by_default(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("a", "b"))
        assert row.get_optional() is None
        assert row.get_point_sizes() is None

    def test_default_point_size_is_the_render_default(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("a"))
        _, spin, _size_label, _name_label, _members = row._rows["a"]
        assert spin.value() == _DEFAULT_SURFACE_POINT_SIZE
        # matches the render default -> no override stored
        assert row.get_point_sizes() is None

    def test_load_restores_selection_and_sizes(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("a", "b"))
        row.load(None, {"a": 3})
        assert row.get_optional() is None
        assert row.get_point_sizes() == {"a": 3}
        _, spin_b, _size_label, _name_label, _members = row._rows["b"]
        assert spin_b.value() == _DEFAULT_SURFACE_POINT_SIZE

    def test_explicit_default_value_is_dropped_on_save(self, app):
        """A stored value that happens to equal the render default is not a
        real override and shouldn't round-trip as one; any other value
        (including 1, true native size -- no longer the sentinel) is."""
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("a", "b", "c"))
        row.load(None, {"a": _DEFAULT_SURFACE_POINT_SIZE, "b": 4, "c": 1})
        assert row.get_point_sizes() == {"b": 4, "c": 1}

    def test_uncheck_disables_spin_but_keeps_value(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("a", "b"))
        row.load(None, {"a": 3})
        cb, spin, _size_label, _name_label, _members = row._rows["a"]
        cb.setChecked(False)
        assert not spin.isEnabled()
        assert row.get_optional() == ["b"]
        assert row.get_point_sizes() == {"a": 3}   # value preserved, not cleared

    def test_single_cloud_shows_disabled_checkbox_and_keeps_spin_enabled(self, app):
        """The cloud's name must stay visible (via its name label below the
        checkbox row) even with only one cloud, so the point-size field
        isn't left unlabelled (real user report) -- but the checkbox itself
        is disabled since there's no real render-from choice to make."""
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("only"))
        cb, spin, size_label, name_label, _members = row._rows["only"]
        assert not cb.isHidden()
        assert not cb.isEnabled()
        assert cb.isChecked()
        assert name_label.text() == "only"
        assert not name_label.isHidden()
        assert not size_label.isHidden()
        assert spin.isEnabled()
        assert not spin.isHidden()

    def test_last_checked_cannot_be_unchecked(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("a", "b"))
        cb_a, _, _, _, _ = row._rows["a"]
        cb_b, _, _, _, _ = row._rows["b"]
        cb_a.setChecked(False)
        cb_b.setChecked(False)   # would leave zero checked -- refused
        assert cb_b.isChecked()

    def test_sizes_hidden_when_not_surface(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("a", "b"))
        row.set_sizes_visible(False)
        assert all(spin.isHidden() for _, spin, _sl, _nl, _m in row._rows.values())
        assert not row.isHidden()   # checkboxes still matter with 2 clouds

    def test_group_hidden_when_xray_and_single_cloud(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("only"))
        row.set_sizes_visible(False)
        assert row.isHidden()       # nothing left to show
        row.set_sizes_visible(True)
        assert not row.isHidden()

    def test_visibility_survives_set_clouds_rebuild(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("a"))
        row.set_sizes_visible(False)
        row.set_clouds(_ungrouped("a", "b"))   # rebuild must re-apply, not reset
        assert all(spin.isHidden() for _, spin, _sl, _nl, _m in row._rows.values())


class TestRenderFromRows:
    def test_one_row_per_cloud_in_project_order(self, app):
        state = {"clouds": [{"name": "lidar"}, {"name": "photo"}]}
        assert _render_from_rows(state) == [
            ("lidar", "lidar", ["lidar"]),
            ("photo", "photo", ["photo"]),
        ]

    def test_no_clouds_gives_no_rows(self, app):
        assert _render_from_rows({"clouds": []}) == []


class TestRenderModeCombo:
    def test_no_blank_row(self, app):
        w = FacadePropsWidget("section")
        items = [w.render_combo.itemText(i) for i in range(w.render_combo.count())]
        assert items == _RENDER_MODES
        assert "" not in items

    def test_load_none_falls_back_to_given_default(self, app):
        w = FacadePropsWidget("facade")
        w.load(_facade("f", render_mode=None), render_default="surface")
        assert w.render_combo.currentText() == "surface"
        w.load(_facade("f", render_mode=None), render_default="xray")
        assert w.render_combo.currentText() == "xray"

    def test_get_state_always_explicit(self, app):
        w = FacadePropsWidget("section")
        w.load(_facade("s", render_mode=None))
        assert w.get_state()["render_mode"] == "xray"
        w.load(_facade("s", render_mode="surface"))
        assert w.get_state()["render_mode"] == "surface"


class TestSizeColumnFollowsRenderMode:
    def test_facade_xray_hides_size_column(self, app):
        w = FacadePropsWidget("facade")
        w.set_clouds(_ungrouped("a", "b"))
        w.load(_facade("f", render_mode="xray"))
        assert all(spin.isHidden() for _, spin, _sl, _nl, _m in w.cloud_row._rows.values())
        w.load(_facade("f", render_mode="surface"))
        assert all(not spin.isHidden() for _, spin, _sl, _nl, _m in w.cloud_row._rows.values())

    def test_plan_xray_hides_size_column(self, app):
        w = PlanPropsWidget()
        w.set_clouds(_ungrouped("a", "b"))
        w.load({"name": "p", "z_bottom": 0.0, "z_top": 1.0,
                "render_mode": "xray", "clouds": None,
                "cloud_point_sizes": None})
        assert all(spin.isHidden() for _, spin, _sl, _nl, _m in w.cloud_row._rows.values())

    def test_switching_combo_toggles_visibility(self, app):
        w = FacadePropsWidget("section")
        w.set_clouds(_ungrouped("a"))
        w.load(_facade("s", render_mode="xray"))
        assert w.cloud_row.isHidden()               # xray + single cloud
        w.render_combo.setCurrentText("surface")
        assert not w.cloud_row.isHidden()
        _, spin, _size_label, _name_label, _members = w.cloud_row._rows["a"]
        assert not spin.isHidden()
