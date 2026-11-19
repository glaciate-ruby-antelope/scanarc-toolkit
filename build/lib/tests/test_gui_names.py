"""Duplicate-name warning + per-element Building field (offscreen GUI)."""

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QMessageBox      # noqa: E402

from tests.test_gui_queue import _facade, app, win  # noqa: E402,F401


def _plan(name):
    return {"name": name, "z_bottom": 0.0, "z_top": 3.0, "cell_size": None,
            "n_voxel_layers": None, "render_mode": "xray", "point_size": None,
            "clouds": None, "cloud_point_sizes": None, "include_layout": True,
            "drawing_number": None, "building": "", "regions": []}


@pytest.fixture
def warnings(monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *a, **k: shown.append(a[2])))
    return shown


def _select(win, sec_type, index):
    win._populate_tree()
    win._select_item(sec_type, index, from_tree=True)


def test_props_rename_onto_existing_name_warns_and_skips_render(win, warnings):
    win._state["plans"] = [_plan("EG")]
    _select(win, "facade", 0)
    win._bg_dirty.clear()
    props = win._facade_props
    props.name_edit.setText("EG")            # same name as the plan
    assert not props.name_warn.isHidden()
    assert "plan 'EG'" in props.name_warn.text()
    assert "EG" not in win._bg_dirty         # never render over the plan's PNG
    props.name_edit.editingFinished.emit()
    props.name_edit.editingFinished.emit()   # Enter + focus-out: warn once
    assert len(warnings) == 1 and "plan 'EG'" in warnings[0]

    props.name_edit.setText("EG Nord")       # unique again
    assert props.name_warn.isHidden()
    assert "EG Nord" in win._bg_dirty


def test_sanitised_names_collide(win, warnings):
    win._state["facades"][1]["name"] = "Nord_1"
    _select(win, "facade", 0)
    win._facade_props.name_edit.setText("Nord 1")   # same FreeCAD ident
    assert not win._facade_props.name_warn.isHidden()


def test_tree_rename_dialog_refuses_duplicate(win, warnings, monkeypatch):
    from PyQt6.QtWidgets import QInputDialog
    win._populate_tree()
    monkeypatch.setattr(QInputDialog, "getText",
                        staticmethod(lambda *a, **k: ("sud", True)))
    renamed = []
    monkeypatch.setattr(win, "_rename_item", lambda *a: renamed.append(a))
    root = win._tree_roots["facade"]
    win._on_tree_double_click(root.child(0), 0)
    assert renamed == []
    assert "facade 'sud'" in warnings[0]


def test_building_field_roundtrips_without_rerender(win):
    _select(win, "facade", 0)
    win._bg_dirty.clear()
    win._facade_props.building_edit.setText("Haus A")
    assert win._state["facades"][0]["building"] == "Haus A"
    assert win._bg_dirty == set()            # annotation only, no re-render
    _select(win, "facade", 1)
    assert win._facade_props.building_edit.text() == ""
    _select(win, "facade", 0)
    assert win._facade_props.building_edit.text() == "Haus A"
