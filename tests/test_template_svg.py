"""Per-page-kind SVG template variants (north sign / scale bar) — derived
against the real repo template, which is the reference for the NorthSign /
Block_Scale_bar_* ids the derivation matches on."""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from cloud2section.template_svg import derive_page_templates

TEMPLATE = (Path(__file__).parent.parent
            / "Templates" / "ScanArc Template-Layout_A3.svg")


@pytest.fixture
def variants(tmp_path):
    paths, warnings = derive_page_templates(TEMPLATE, tmp_path, "1:100", 33.5)
    assert warnings == []
    return paths


def test_output_paths_and_names(variants, tmp_path):
    assert variants["plan"] == tmp_path / "ScanArc Template-Layout_A3_plan.svg"
    assert variants["other"] == tmp_path / "ScanArc Template-Layout_A3_elev.svg"
    assert variants["plan"].is_file() and variants["other"].is_file()


def test_plan_variant_keeps_rotated_north_sign(variants):
    txt = variants["plan"].read_text()
    assert 'id="NorthSign"' in txt
    m = re.search(r'id="NorthSign"[^>]*transform="([^"]*)"', txt, re.S)
    assert m is not None
    # Original translate preserved, rotation appended about the needle center.
    assert m.group(1).startswith("translate(")
    assert re.search(r"rotate\(33\.5,[-\d.]+,[-\d.]+\)", m.group(1))


def test_other_variant_drops_north_sign(variants):
    assert "NorthSign" not in variants["other"].read_text()


def test_only_matching_scale_bar_survives(variants, tmp_path):
    for kind in ("plan", "other"):
        txt = variants[kind].read_text()
        assert "Block_Scale_bar_100" in txt
        assert "Block_Scale_bar_50" not in txt
    paths_50, warnings = derive_page_templates(TEMPLATE, tmp_path / "s50", "1:50", 0.0)
    assert warnings == []
    txt = paths_50["plan"].read_text()
    assert "Block_Scale_bar_50" in txt
    assert "Block_Scale_bar_100" not in txt


def test_zero_north_keeps_sign_unrotated(tmp_path):
    paths, warnings = derive_page_templates(TEMPLATE, tmp_path, "1:100", 0.0)
    assert warnings == []
    txt = paths["plan"].read_text()
    assert 'id="NorthSign"' in txt
    assert "rotate(" not in re.search(
        r'id="NorthSign"[^>]*transform="([^"]*)"', txt, re.S).group(1)


def test_editable_fields_survive(variants):
    """FreeCAD matches title-block fields by the freecad:editable attribute —
    all 12 must survive re-serialization, in the freecad namespace."""
    for kind in ("plan", "other"):
        txt = variants[kind].read_text()
        assert txt.count("freecad:editable") == 12
        assert "xmlns:freecad" in txt
        root = ET.parse(str(variants[kind])).getroot()  # still valid XML
        assert root.tag.endswith("svg")


def test_missing_template_passes_through(tmp_path):
    missing = tmp_path / "nope.svg"
    paths, warnings = derive_page_templates(missing, tmp_path / "out", "1:100", 10.0)
    assert paths == {"plan": missing, "other": missing}
    assert len(warnings) == 1 and "not found" in warnings[0]


def test_template_without_ids_degrades_gracefully(tmp_path):
    bare = tmp_path / "bare.svg"
    bare.write_text(
        '<?xml version="1.0"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        '<text x="1" y="1">hi</text></svg>', encoding="utf-8")
    paths, warnings = derive_page_templates(bare, tmp_path / "out", "1:100", 10.0)
    assert paths["plan"].is_file() and paths["other"].is_file()
    # Warned about the missing north sign and the missing matching scale bar.
    assert any("NorthSign" in w for w in warnings)
    assert any("Block_Scale_bar_100" in w for w in warnings)
