"""Regenerate cloud2section/resources/dxf_template_r2010.dxf -- the empty
R2010 drawing skeleton (header, tables, blocks, root objects) the Rust CLI's
DXF writer (rust-cli/src/dxf.rs) fills with layers, entities and image
definitions. Written once by ezdxf, the same library the Python exporter
uses, so both start from the same boilerplate. Re-run after an ezdxf update
only if a CAD program starts rejecting the Rust output."""

from pathlib import Path

import ezdxf

OUT = Path(__file__).resolve().parent.parent / "cloud2section" / "resources" / "dxf_template_r2010.dxf"

doc = ezdxf.new("R2010")
doc.header["$INSUNITS"] = 4          # millimetres, like dxf_export._new_doc
doc.saveas(OUT)
print(f"wrote {OUT}")
