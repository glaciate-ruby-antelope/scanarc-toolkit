//! IFC4 export of the flat section layout (replaces `ifc_export.py`).
//!
//! IfcProject > IfcSite "Site" > IfcBuilding > one IfcBuildingStorey per
//! element, holding textured image quads, two datum crosses and (verticals)
//! the section line; the Z0 line sits in the building. Geometry is flat at
//! z = 0 in millimetres, same coordinates as the DXF sheet. IFC has no raster
//! entity, so an image is a two-triangle face set with an `IfcImageTexture`,
//! plus an `IfcDocumentReference` to the original full-resolution PNG (never
//! a tile). A rendering style must accompany the texture style or viewers
//! show a bare untextured quad.
//!
//! The STEP text is written here directly; `tests/test_rust_cli_ifc.py` (tag `last-python`) reads
//! it back with ifcopenshell, compares the content and runs its validator.

use crate::cadimage::compute_image_tiles;
use crate::dxf::py_relpath;
use crate::project::{lv95_to_wgs84, Project};
use crate::pyval::py_float_repr;
use serde_json::Value as J;
use std::io::Read;
use std::path::Path;

/// A STEP real: always a decimal point, upper-case exponent (`1.E-05`).
fn real(v: f64) -> String {
    let s = py_float_repr(v);
    let (mant, exp) = match s.split_once('e') {
        Some((m, e)) => (m.to_string(), Some(e.to_string())),
        None => (s, None),
    };
    let mant = match mant.split_once('.') {
        Some((i, "0")) => format!("{i}."),
        Some(_) => mant,
        None => format!("{mant}."),
    };
    match exp {
        Some(e) => format!("{mant}E{e}"),
        None => mant,
    }
}

/// A STEP string literal: quotes and backslashes doubled, everything outside
/// printable ASCII as `\X2\....\X0\` (UTF-16 code units; `\X4\` beyond the BMP).
fn text(s: &str) -> String {
    let mut o = String::from("'");
    for c in s.chars() {
        match c {
            '\'' => o += "''",
            '\\' => o += "\\\\",
            ' '..='~' => o.push(c),
            c if (c as u32) <= 0xFFFF => o += &format!("\\X2\\{:04X}\\X0\\", c as u32),
            c => o += &format!("\\X4\\{:08X}\\X0\\", c as u32),
        }
    }
    o.push('\'');
    o
}

/// A new IFC GlobalId: a random (v4) UUID in IFC's 22-character base 64.
fn guid() -> Result<String, String> {
    const CHARS: &[u8; 64] = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$";
    let mut b = [0u8; 16];
    std::fs::File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut b))
        .map_err(|e| format!("no random source for IFC ids: {e}"))?;
    b[6] = (b[6] & 0x0F) | 0x40;
    b[8] = (b[8] & 0x3F) | 0x80;
    let n = u128::from_be_bytes(b);
    Ok((0..22).map(|i| CHARS[((n >> (6 * (21 - i))) & 63) as usize] as char).collect())
}

/// Decimal degrees -> IfcCompoundPlaneAngleMeasure, every part carrying the sign.
fn compound_angle(dd: f64) -> String {
    let sign = if dd < 0.0 { -1 } else { 1 };
    let dd = dd.abs();
    let deg = dd.trunc();
    let rem = (dd - deg) * 60.0;
    let min = rem.trunc();
    let rem = (rem - min) * 60.0;
    let sec = rem.trunc();
    let millionth = ((rem - sec) * 1_000_000.0).round_ties_even();
    let p = |v: f64| sign * v as i64;
    format!("({},{},{},{})", p(deg), p(min), p(sec), p(millionth))
}

struct Step {
    lines: Vec<String>,
}

impl Step {
    /// Add one entity; returns its "#n".
    fn add(&mut self, body: String) -> String {
        self.lines.push(body);
        format!("#{}", self.lines.len())
    }

    /// Reserve a line to be filled in later (forward references).
    fn set(&mut self, id: &str, body: String) {
        let i: usize = id[1..].parse().expect("step id");
        self.lines[i - 1] = body;
    }

    fn point(&mut self, x: f64, y: f64) -> String {
        self.add(format!("IFCCARTESIANPOINT(({},{},0.))", real(x), real(y)))
    }

    fn placement(&mut self) -> String {
        let p = self.point(0.0, 0.0);
        let a = self.add(format!("IFCAXIS2PLACEMENT3D({p},$,$)"));
        self.add(format!("IFCLOCALPLACEMENT($,{a})"))
    }

    fn annotation(&mut self, ctx: &str, name: &str, polylines: &[Vec<(f64, f64)>]) -> Result<String, String> {
        let mut reps = Vec::new();
        for pl in polylines {
            let pts: Vec<String> = pl.iter().map(|&(x, y)| self.point(x, y)).collect();
            let poly = self.add(format!("IFCPOLYLINE(({}))", pts.join(",")));
            reps.push(self.add(format!("IFCSHAPEREPRESENTATION({ctx},'Annotation','Curve3D',({poly}))")));
        }
        let shape = self.add(format!("IFCPRODUCTDEFINITIONSHAPE($,$,({}))", reps.join(",")));
        let place = self.placement();
        Ok(self.add(format!("IFCANNOTATION('{}',$,{},$,$,{place},{shape})", guid()?, text(name))))
    }

    fn contain(&mut self, products: &[String], structure: &str) -> Result<(), String> {
        self.add(format!("IFCRELCONTAINEDINSPATIALSTRUCTURE('{}',$,$,$,({}),{structure})", guid()?, products.join(",")));
        Ok(())
    }

    fn aggregate(&mut self, whole: &str, parts: &[String]) -> Result<(), String> {
        self.add(format!("IFCRELAGGREGATES('{}',$,$,$,{whole},({}))", guid()?, parts.join(",")));
        Ok(())
    }
}

fn num(v: &J) -> f64 {
    v.as_f64().unwrap_or(0.0)
}

fn rel_url(path: &str, dir: &Path) -> String {
    py_relpath(Path::new(path), dir).to_string_lossy().replace('\\', "/")
}

/// One textured quad (IfcBuildingElementProxy) per CAD tile of the image.
fn image_quads(s: &mut Step, ctx: &str, el: &J, dir: &Path, warnings: &mut Vec<String>, tile: bool) -> Result<Vec<String>, String> {
    let name = el["name"].as_str().unwrap_or("");
    let mut out = Vec::new();
    for t in compute_image_tiles(&el["image"], warnings, tile)? {
        let (cx, cy, xs, ys) = (num(&t["cx"]), num(&t["cy"]), num(&t["xsize"]), num(&t["ysize"]));
        let (x1, y1, x2, y2) = (real(cx - xs / 2.0), real(cy - ys / 2.0), real(cx + xs / 2.0), real(cy + ys / 2.0));
        let pts = s.add(format!(
            "IFCCARTESIANPOINTLIST3D((({x1},{y1},0.),({x2},{y1},0.),({x2},{y2},0.),({x1},{y2},0.)))"
        ));
        let face = s.add(format!("IFCTRIANGULATEDFACESET({pts},$,.F.,((1,2,3),(1,3,4)),$)"));
        let fp = t["filepath"].as_str().unwrap_or("");
        if !Path::new(fp).is_file() {
            warnings.push(format!("{name}: image not found: {fp} (texture reference written anyway)"));
        }
        let tex = s.add(format!("IFCIMAGETEXTURE(.F.,.F.,'MODULATE',$,$,{})", text(&rel_url(fp, dir))));
        // PNG row 0 is the top; (0,0) in IFC texture space is the lower left.
        let verts = s.add("IFCTEXTUREVERTEXLIST(((0.,0.),(1.,0.),(1.,1.),(0.,1.)))".into());
        s.add(format!("IFCINDEXEDTRIANGLETEXTUREMAP(({tex}),{face},{verts},((1,2,3),(1,3,4)))"));
        let tex_style = s.add(format!("IFCSURFACESTYLEWITHTEXTURES(({tex}))"));
        let white = s.add("IFCCOLOURRGB($,1.,1.,1.)".into());
        let rendering = s.add(format!("IFCSURFACESTYLERENDERING({white},0.,$,$,$,$,$,$,.FLAT.)"));
        let style = s.add(format!("IFCSURFACESTYLE($,.BOTH.,({rendering},{tex_style}))"));
        s.add(format!("IFCSTYLEDITEM({face},({style}),$)"));
        let rep = s.add(format!("IFCSHAPEREPRESENTATION({ctx},'Body','Tessellation',({face}))"));
        let shape = s.add(format!("IFCPRODUCTDEFINITIONSHAPE($,$,({rep}))"));
        let place = s.placement();
        let label = t["label"].as_str().unwrap_or("");
        out.push(s.add(format!("IFCBUILDINGELEMENTPROXY('{}',$,{},$,$,{place},{shape},$,$)", guid()?, text(label))));
    }
    Ok(out)
}

/// Write the layout as an IFC4 file; returns the warnings.
pub fn write_ifc(layout: &J, ifc_path: &Path, proj: Option<&Project>) -> Result<Vec<String>, String> {
    let mut warnings = Vec::new();
    let mut s = Step { lines: Vec::new() };
    let dir = ifc_path.parent().unwrap_or(Path::new(""));
    let project_name = text(layout["project"].as_str().unwrap_or(""));

    let (oe, on, oz, north) = match proj {
        Some(p) => (p.origin_e, p.origin_n, p.origin_elevation, p.north_deg),
        None => (None, None, None, 0.0),
    };
    let tile = proj.is_some_and(|p| p.tile_big_png);
    let geo = oe.is_some() || on.is_some() || oz.is_some() || north % 360.0 != 0.0;
    // north_deg is clockwise from project +Y: true north in local axes is
    // (sin, cos); the local X axis in map axes is (cos, sin).
    let (sin, cos) = north.to_radians().sin_cos();

    let project = s.add(String::new());
    let mm = s.add("IFCSIUNIT(*,.LENGTHUNIT.,.MILLI.,.METRE.)".into());
    let units = s.add(format!("IFCUNITASSIGNMENT(({mm}))"));
    let origin = s.point(0.0, 0.0);
    let z = s.add("IFCDIRECTION((0.,0.,1.))".into());
    let x = s.add("IFCDIRECTION((1.,0.,0.))".into());
    let axes = s.add(format!("IFCAXIS2PLACEMENT3D({origin},{z},{x})"));
    let true_north = if geo {
        s.add(format!("IFCDIRECTION(({},{}))", real(sin), real(cos)))
    } else {
        "$".into()
    };
    let model = s.add(format!("IFCGEOMETRICREPRESENTATIONCONTEXT($,'Model',3,1.E-05,{axes},{true_north})"));
    let body = s.add(format!("IFCGEOMETRICREPRESENTATIONSUBCONTEXT('Body','Model',*,*,*,*,{model},$,.MODEL_VIEW.,$)"));
    s.set(&project, format!("IFCPROJECT('{}',$,{project_name},$,$,$,$,({model}),{units})", guid()?));

    let (mut lat, mut lon, mut elev) = ("$".to_string(), "$".to_string(), "$".to_string());
    if geo {
        // map-side values are in the CRS's metres; Scale converts our mm
        let metre = s.add("IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.)".into());
        let crs = s.add(format!("IFCPROJECTEDCRS('EPSG:2056','CH1903+ / LV95','CH1903+',$,$,$,{metre})"));
        s.add(format!(
            "IFCMAPCONVERSION({model},{crs},{},{},{},{},{},0.001)",
            real(oe.unwrap_or(0.0)), real(on.unwrap_or(0.0)), real(oz.unwrap_or(0.0)), real(cos), real(sin)
        ));
        if let Some(h) = oz {
            elev = real(h * 1000.0);
        }
        if let (Some(e), Some(n)) = (oe, on) {
            let (la, lo) = lv95_to_wgs84(e, n);
            (lat, lon) = (compound_angle(la), compound_angle(lo));
        }
    }
    let site = s.add(format!("IFCSITE('{}',$,'Site',$,$,$,$,$,$,{lat},{lon},{elev},$,$)", guid()?));
    let building = s.add(format!("IFCBUILDING('{}',$,{project_name},$,$,$,$,$,$,$,$,$)", guid()?));
    s.aggregate(&project, std::slice::from_ref(&site))?;
    s.aggregate(&site, std::slice::from_ref(&building))?;

    let arm = num(&layout["arm"]);
    let mut storeys = Vec::new();
    for el in layout["elements"].as_array().into_iter().flatten() {
        let name = el["name"].as_str().unwrap_or("");
        let storey = s.add(format!(
            "IFCBUILDINGSTOREY('{}',$,{},{},$,$,$,$,$,$)",
            guid()?, text(name), text(el["kind"].as_str().unwrap_or(""))
        ));
        let mut products = image_quads(&mut s, &body, el, dir, &mut warnings, tile)?;
        for (d, letter) in [(&el["datum_a"], "A"), (&el["datum_b"], "B")] {
            let (cx, cy) = (num(&d["cx"]), num(&d["cy"]));
            let cross = [vec![(cx - arm, cy), (cx + arm, cy)], vec![(cx, cy - arm), (cx, cy + arm)]];
            products.push(s.annotation(&body, &format!("{name} Datum {letter}"), &cross)?);
        }
        let sl = &el["section_line"];
        if !sl.is_null() {
            let line = [vec![(num(&sl["x1"]), num(&sl["y1"])), (num(&sl["x2"]), num(&sl["y2"]))]];
            products.push(s.annotation(&body, &format!("{name} Section Line"), &line)?);
        }
        s.contain(&products, &storey)?;
        let url = rel_url(el["image"]["filepath"].as_str().unwrap_or(""), dir);
        let doc = s.add(format!("IFCDOCUMENTREFERENCE({},$,{},$,$)", text(&url), text(&format!("{name} render"))));
        s.add(format!("IFCRELASSOCIATESDOCUMENT('{}',$,$,$,({storey}),{doc})", guid()?));
        storeys.push(storey);
    }
    if !storeys.is_empty() {
        s.aggregate(&building, &storeys)?;
    }
    let z0 = &layout["z0_line"];
    if !z0.is_null() {
        let line = [vec![(num(&z0["x1"]), num(&z0["y1"])), (num(&z0["x2"]), num(&z0["y2"]))]];
        let ann = s.annotation(&body, "Z0 Level", &line)?;
        s.contain(&[ann], &building)?;
    }

    let app = text(&format!("ScanArc toolkit {}", env!("CARGO_PKG_VERSION")));
    let fname = ifc_path.file_name().map(|f| f.to_string_lossy().into_owned()).unwrap_or_default();
    let mut o = String::from("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('ViewDefinition[DesignTransferView]'),'2;1');\n");
    o += &format!("FILE_NAME({},'{}',(''),(''),{app},{app},'');\n", text(&fname), timestamp());
    o += "FILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n";
    for (i, l) in s.lines.iter().enumerate() {
        o += &format!("#{}={l};\n", i + 1);
    }
    o += "ENDSEC;\nEND-ISO-10303-21;\n";
    std::fs::write(ifc_path, o).map_err(|e| format!("{}: {e}", ifc_path.display()))?;
    Ok(warnings)
}

/// Now, UTC, as ISO 8601 (civil-from-days, Howard Hinnant's algorithm).
fn timestamp() -> String {
    let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0);
    let (days, t) = (secs.div_euclid(86_400), secs.rem_euclid(86_400));
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + i64::from(m <= 2);
    format!("{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}+00:00", t / 3600, t / 60 % 60, t % 60)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn step_reals() {
        for (v, want) in [(0.0, "0."), (500500.0, "500500."), (1e-5, "1.E-05"), (-2.5, "-2.5"), (1.5e16, "1.5E+16")] {
            assert_eq!(real(v), want);
        }
    }

    #[test]
    fn step_strings() {
        assert_eq!(text("a'b\\c"), "'a''b\\\\c'");
        assert_eq!(text("Süd"), "'S\\X2\\00FC\\X0\\d'");
    }

    #[test]
    fn guids_are_valid_and_distinct() {
        let (a, b) = (guid().unwrap(), guid().unwrap());
        assert!(a != b && a.len() == 22 && matches!(a.as_bytes()[0], b'0'..=b'3'));
    }

    #[test]
    fn compound_angles_keep_the_sign() {
        assert_eq!(compound_angle(-1.5), "(-1,-30,0,0)");
    }
}
