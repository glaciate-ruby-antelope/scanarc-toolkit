"""Plan regions (gui.py): rectangular XY sub-areas of a plan with their own
Z range, drawn in the top view and edited from the side view -- tree
nesting, selection, canvas item sync, props editing, and deletion
(offscreen QApplication -- functional, not just TOML round-trip)."""

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt                              # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox     # noqa: E402

from cloud2section.gui import MainWindow                  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _plan(name="EG", **over):
    d = {
        "name": name, "z_bottom": 0.0, "z_top": 3.0,
        "cell_size": None, "n_voxel_layers": None, "render_mode": "xray",
        "point_size": None, "clouds": None, "cloud_point_sizes": None,
        "include_layout": False, "drawing_number": None, "regions": [],
    }
    d.update(over)
    return d


@pytest.fixture
def win(app, tmp_path, monkeypatch):
    w = MainWindow()
    w._toml_path = tmp_path / "MyProj.toml"
    w._state["project"]["name"] = "My House"
    w._state["plans"] = [_plan("EG"), _plan("OG")]
    monkeypatch.setattr(MainWindow, "_regenerate_preview", lambda self: None)
    monkeypatch.setattr(MainWindow, "_bg_enqueue", lambda self, name: None)
    w._rebuild_canvas_items()
    w._populate_tree()
    yield w
    w._bg_shutdown()
    w._dirty = False
    w.close()


def _plan_tree_item(win, index: int):
    root = win._tree_roots["plan"]
    return root.child(index)


class TestDrawingARegion:
    def test_button_disabled_with_nothing_selected(self, win):
        assert not win._btn_add_region.isEnabled()

    def test_button_enabled_when_plan_selected(self, win):
        win._select_item("plan", 0)
        assert win._btn_add_region.isEnabled()

    def test_on_region_drawn_adds_region_to_selected_plan(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        regions = win._state["plans"][0]["regions"]
        assert len(regions) == 1
        r = regions[0]
        assert r["points"] == [[1.0, 2.0], [5.0, 8.0]]
        # New region defaults to the parent plan's own Z range.
        assert (r["z_bottom"], r["z_top"]) == (0.0, 3.0)

    def test_on_region_drawn_without_a_plan_selected_is_a_noop(self, win):
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        assert win._state["plans"][0]["regions"] == []
        assert win._state["plans"][1]["regions"] == []

    def test_on_region_drawn_uses_selected_regions_own_plan(self, win):
        win._select_item("plan", 1)
        win._on_region_drawn([0.0, 0.0], [2.0, 2.0])
        win._select_region(1, 0)
        win._on_region_drawn([3.0, 3.0], [4.0, 4.0])   # a 2nd region, still on plan 1
        assert len(win._state["plans"][1]["regions"]) == 2
        assert win._state["plans"][0]["regions"] == []


class TestTreeNesting:
    def test_region_appears_as_child_of_its_plan(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        plan_item = _plan_tree_item(win, 0)
        assert plan_item.childCount() == 1
        data = plan_item.child(0).data(0, Qt.ItemDataRole.UserRole)
        assert data == ("region", (0, 0))

    def test_region_row_not_drag_enabled(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        region_item = _plan_tree_item(win, 0).child(0)
        assert not (region_item.flags() & Qt.ItemFlag.ItemIsDragEnabled)


class TestSelection:
    def test_selecting_region_keeps_plan_as_selected_key(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._select_region(0, 0)
        assert win._selected_key == ("plan", 0)
        assert win._selected_region == (0, 0)
        assert win._props_stack.currentIndex() == 4   # region props page

    def test_region_props_prefilled_on_selection(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._select_region(0, 0)
        assert win._region_props.name_edit.text() == "new_region"
        assert win._region_props.z_bottom.value() == pytest.approx(0.0)
        assert win._region_props.z_top.value() == pytest.approx(3.0)

    def test_selecting_a_different_plan_hides_first_plans_regions(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        assert len(win._region_canvas_items) == 1
        win._select_item("plan", 1)
        assert win._region_canvas_items == {}
        assert win._regions_shown_for_plan == 1

    def test_selecting_facade_hides_all_regions(self, win):
        win._state["facades"] = [{
            "name": "f", "p1": [0.0, 0.0], "p2": [1.0, 0.0],
            "w_front": None, "w_back": None, "slab_depth": None,
            "cell_size": None, "n_voxel_layers": None, "render_mode": None,
            "point_size": None, "cut_point_size": None, "clouds": None,
            "cloud_point_sizes": None, "include_layout": False,
        }]
        win._rebuild_canvas_items()
        win._populate_tree()
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._select_item("facade", 0)
        assert win._region_canvas_items == {}
        assert not win._btn_add_region.isEnabled()


class TestCanvasEdits:
    def test_rect_change_updates_state_and_band_x_range(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._canvas_region_rect_changed((0, 0), [2.0, 2.0], [9.0, 8.0])
        region = win._state["plans"][0]["regions"][0]
        assert region["points"] == [[2.0, 2.0], [9.0, 8.0]]
        _top_item, band_item = win._region_canvas_items[(0, 0)]
        assert band_item._x_range == (2.0, 9.0)

    def test_band_change_updates_state(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._canvas_region_band_changed((0, 0), 1.5, 4.2)
        region = win._state["plans"][0]["regions"][0]
        assert (region["z_bottom"], region["z_top"]) == (1.5, 4.2)

    def test_band_change_refreshes_props_when_selected(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._select_region(0, 0)
        win._canvas_region_band_changed((0, 0), 1.5, 4.2)
        assert win._region_props.z_bottom.value() == pytest.approx(1.5)
        assert win._region_props.z_top.value() == pytest.approx(4.2)


class TestRotation:
    def test_new_region_defaults_to_angle_zero(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        assert win._state["plans"][0]["regions"][0]["angle_deg"] == 0.0
        top_item, _band_item = win._region_canvas_items[(0, 0)]
        assert top_item.angle_deg == 0.0

    def test_rect_change_with_angle_updates_state(self, win):
        """_canvas_region_rect_changed is called BY the top-view canvas
        item after its own internal angle already changed (real drag) --
        it only needs to propagate to state + the side-view band, not
        write back into the item that originated the call."""
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._canvas_region_rect_changed((0, 0), [2.0, 2.0], [9.0, 8.0], 30.0)
        region = win._state["plans"][0]["regions"][0]
        assert region["points"] == [[2.0, 2.0], [9.0, 8.0]]
        assert region["angle_deg"] == pytest.approx(30.0)

    def test_rect_change_with_angle_refreshes_props_when_selected(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._select_region(0, 0)
        win._canvas_region_rect_changed((0, 0), [1.0, 2.0], [5.0, 8.0], 15.0)
        assert win._region_props.angle_deg.value() == pytest.approx(15.0)

    def test_dragging_rotate_handle_keeps_state_points_in_sync(self, win):
        """Driving the real rotate-handle callback (not
        _canvas_region_rect_changed directly) end-to-end: the callback
        fires AFTER PlanRegionItem rebuilds size-preserving p1/p2, so
        state's "points" must match exactly what the item settled on --
        the same class of desync the props-panel path was fixed for."""
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        top_item, _band_item = win._region_canvas_items[(0, 0)]
        p = top_item._tf.world_to_scene(*top_item._rotate_handle_world())
        top_item._move_rotate(p.x() + 15.0, p.y() + 8.0)

        region = win._state["plans"][0]["regions"][0]
        assert region["points"] == [top_item.p1, top_item.p2]
        assert region["angle_deg"] == pytest.approx(top_item.angle_deg)

    def test_editing_angle_prop_rotates_canvas_item_and_band_x_range(self, win):
        from cloud2section.geometry import rotated_rect_center_half_extents

        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._select_region(0, 0)
        top_item, band_item = win._region_canvas_items[(0, 0)]
        _, _, hw0, hh0 = rotated_rect_center_half_extents(
            top_item.p1, top_item.p2, top_item.angle_deg)

        win._region_props.angle_deg.setValue(45.0)
        win._on_region_props_changed()

        region = win._state["plans"][0]["regions"][0]
        assert region["angle_deg"] == pytest.approx(45.0)
        assert top_item.angle_deg == pytest.approx(45.0)
        # Rotating must preserve the rectangle's SIZE, not shear it -- and
        # state's "points" must stay in sync with whatever size-preserving
        # p1/p2 the canvas item actually settled on.
        _, _, hw1, hh1 = rotated_rect_center_half_extents(
            top_item.p1, top_item.p2, top_item.angle_deg)
        assert (hw1 * hh1) == pytest.approx(hw0 * hh0, rel=1e-6)
        assert region["points"] == [top_item.p1, top_item.p2]
        # Rotating changes the true world-X extent -- the band must track it.
        assert band_item._x_range == pytest.approx(top_item.world_x_range)

    def test_region_props_prefilled_with_angle_on_selection(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._canvas_region_rect_changed((0, 0), [1.0, 2.0], [5.0, 8.0], 12.5)
        win._select_region(0, 0)
        assert win._region_props.angle_deg.value() == pytest.approx(12.5)


class TestPropsEditing:
    def test_editing_props_updates_state_and_canvas(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._select_region(0, 0)
        win._region_props.name_edit.setText("wing_a")
        win._region_props.z_bottom.setValue(0.5)
        win._region_props.z_top.setValue(3.8)
        win._on_region_props_changed()
        region = win._state["plans"][0]["regions"][0]
        assert region["name"] == "wing_a"
        assert (region["z_bottom"], region["z_top"]) == (0.5, 3.8)
        top_item, band_item = win._region_canvas_items[(0, 0)]
        assert top_item.name == "wing_a"
        assert (band_item.z_bottom, band_item.z_top) == (0.5, 3.8)

    def test_editing_props_updates_tree_label(self, win):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._select_region(0, 0)
        win._region_props.name_edit.setText("wing_a")
        win._on_region_props_changed()
        region_item = _plan_tree_item(win, 0).child(0)
        assert region_item.text(0) == "wing_a"


class TestRename:
    def test_double_click_renames_region(self, win, monkeypatch):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        monkeypatch.setattr("cloud2section.gui.QInputDialog.getText",
                            lambda *a, **k: ("renamed", True))
        region_item = _plan_tree_item(win, 0).child(0)
        win._on_tree_double_click(region_item, 0)
        assert win._state["plans"][0]["regions"][0]["name"] == "renamed"


class TestDeletion:
    def test_delete_region_removes_it(self, win, monkeypatch):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._select_region(0, 0)
        monkeypatch.setattr(QMessageBox, "question",
                            lambda *a, **k: QMessageBox.StandardButton.Yes)
        win._delete_selected_items()
        assert win._state["plans"][0]["regions"] == []

    def test_delete_region_leaves_plan_and_other_regions_intact(self, win, monkeypatch):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._select_region(0, 0)
        win._on_region_drawn([3.0, 3.0], [4.0, 4.0])
        win._select_region(0, 0)
        monkeypatch.setattr(QMessageBox, "question",
                            lambda *a, **k: QMessageBox.StandardButton.Yes)
        win._delete_selected_items()
        regions = win._state["plans"][0]["regions"]
        assert len(regions) == 1
        assert win._state["plans"][1] is not None   # sibling plan untouched

    def test_deleting_plan_deletes_its_regions_too(self, win, monkeypatch):
        win._select_item("plan", 0)
        win._on_region_drawn([1.0, 2.0], [5.0, 8.0])
        win._tree_select_item("plan", 0)
        monkeypatch.setattr(QMessageBox, "question",
                            lambda *a, **k: QMessageBox.StandardButton.Yes)
        win._delete_selected_items()
        assert len(win._state["plans"]) == 1
        assert win._state["plans"][0]["name"] == "OG"
