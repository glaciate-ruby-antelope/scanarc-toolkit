"""_CloudRenderRow (per-cloud/per-scan-group Render-from + point-size
override), the xray/surface size-column visibility, the blank-free
render-mode combo, and _render_from_rows' cloud->group collapsing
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
    """(row_key, label, members) rows for a set of plain, ungrouped clouds --
    the shape _render_from_rows produces when no [[cloud_groups]] exist."""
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
        _, spin, _members = row._rows["a"]
        assert spin.value() == _DEFAULT_SURFACE_POINT_SIZE
        # matches the render default -> no override stored
        assert row.get_point_sizes() is None

    def test_load_restores_selection_and_sizes(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("a", "b"))
        row.load(None, {"a": 3})
        assert row.get_optional() is None
        assert row.get_point_sizes() == {"a": 3}
        _, spin_b, _members = row._rows["b"]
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
        cb, spin, _members = row._rows["a"]
        cb.setChecked(False)
        assert not spin.isEnabled()
        assert row.get_optional() == ["b"]
        assert row.get_point_sizes() == {"a": 3}   # value preserved, not cleared

    def test_single_cloud_hides_checkbox_but_keeps_spin_enabled(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("only"))
        cb, spin, _members = row._rows["only"]
        assert cb.isHidden()
        assert spin.isEnabled()
        assert not spin.isHidden()

    def test_last_checked_cannot_be_unchecked(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("a", "b"))
        cb_a, _, _ = row._rows["a"]
        cb_b, _, _ = row._rows["b"]
        cb_a.setChecked(False)
        cb_b.setChecked(False)   # would leave zero checked -- refused
        assert cb_b.isChecked()

    def test_sizes_hidden_when_not_surface(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_ungrouped("a", "b"))
        row.set_sizes_visible(False)
        assert all(spin.isHidden() for _, spin, _m in row._rows.values())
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
        assert all(spin.isHidden() for _, spin, _m in row._rows.values())


class TestScanGroupCollapsesToOneRow:
    """A scan group with several members shows as ONE row (labelled with
    just the group name) instead of one row per scan -- so its checkbox/
    point-size applies to every member in one click (real user request:
    resizing a ~300-station group one scan at a time was impractical)."""

    def _state(self):
        return {
            "clouds": [
                {"name": "s0.e57", "group": "station"},
                {"name": "s1.e57", "group": "station"},
                {"name": "s2.e57", "group": "station"},
                {"name": "photo.e57", "group": None},
            ],
        }

    def test_render_from_rows_collapses_group_members(self, app):
        rows = _render_from_rows(self._state())
        assert rows == [
            ("station", "station", ["s0.e57", "s1.e57", "s2.e57"]),
            ("photo.e57", "photo.e57", ["photo.e57"]),
        ]

    def test_single_cloud_group_still_shown_as_the_group(self, app):
        state = {"clouds": [{"name": "s0.e57", "group": "station"}]}
        assert _render_from_rows(state) == [("station", "station", ["s0.e57"])]

    def test_group_row_toggle_excludes_every_member(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_render_from_rows(self._state()))
        cb, _spin, members = row._rows["station"]
        assert members == ["s0.e57", "s1.e57", "s2.e57"]
        cb.setChecked(False)
        assert row.get_optional() == ["photo.e57"]

    def test_group_row_size_applies_to_every_member(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_render_from_rows(self._state()))
        _cb, spin, _members = row._rows["station"]
        spin.setValue(5)
        assert row.get_point_sizes() == {"s0.e57": 5, "s1.e57": 5, "s2.e57": 5}

    def test_group_row_load_uses_first_members_size(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_render_from_rows(self._state()))
        row.load(None, {"s0.e57": 4})   # only one member has a stored override
        _cb, spin, _members = row._rows["station"]
        assert spin.value() == 4

    def test_group_row_checked_only_if_every_member_selected(self, app):
        row = _CloudRenderRow(lambda: None)
        row.set_clouds(_render_from_rows(self._state()))
        # A hand-edited TOML that only lists some of the group's members --
        # the row reads as "not fully included" rather than fully checked.
        row.load(["s0.e57", "s1.e57", "photo.e57"])
        cb, _spin, _members = row._rows["station"]
        assert not cb.isChecked()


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
        assert all(spin.isHidden() for _, spin, _m in w.cloud_row._rows.values())
        w.load(_facade("f", render_mode="surface"))
        assert all(not spin.isHidden() for _, spin, _m in w.cloud_row._rows.values())

    def test_plan_xray_hides_size_column(self, app):
        w = PlanPropsWidget()
        w.set_clouds(_ungrouped("a", "b"))
        w.load({"name": "p", "z_bottom": 0.0, "z_top": 1.0,
                "render_mode": "xray", "clouds": None,
                "cloud_point_sizes": None})
        assert all(spin.isHidden() for _, spin, _m in w.cloud_row._rows.values())

    def test_switching_combo_toggles_visibility(self, app):
        w = FacadePropsWidget("section")
        w.set_clouds(_ungrouped("a"))
        w.load(_facade("s", render_mode="xray"))
        assert w.cloud_row.isHidden()               # xray + single cloud
        w.render_combo.setCurrentText("surface")
        assert not w.cloud_row.isHidden()
        _, spin, _members = w.cloud_row._rows["a"]
        assert not spin.isHidden()
