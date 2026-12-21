//! A project's panorama source (`[project] panoramas = "..."`): opening it,
//! importing an .e57, and the coordinate frames (scan, project, LV95).

use std::path::{Path, PathBuf};

use crate::pano::e57_import;
use crate::pano::panorama::{self, Panorama, Vec3, CUBEMAP_SUFFIX};
use crate::pano::project::{e57_cache_dir, e57_cache_is_fresh};

/// An opened source: the panoramas and where their elevation data lives.
#[derive(Debug, Clone)]
pub struct Opened {
    pub panos: Vec<Panorama>,
    /// The project folder (a jpg/txt folder or the `(converted)` folder).
    pub dir: PathBuf,
    /// `_range` folder, if there is one (measuring needs it).
    pub range_dir: Option<PathBuf>,
}

pub fn is_e57(p: &Path) -> bool {
    p.extension().is_some_and(|e| e.eq_ignore_ascii_case("e57"))
}

/// The folder holding the panoramas: an .e57's `<stem> (converted)` folder
/// (inside `root`, the project's Panoramas folder, else next to the .e57),
/// or the jpg folder itself.
pub fn folder_of(source: &Path, root: Option<&Path>) -> PathBuf {
    if !is_e57(source) {
        return source.to_path_buf();
    }
    let beside = e57_cache_dir(source);
    match root {
        Some(r) => r.join(beside.file_name().unwrap_or_default()),
        None => beside,
    }
}

/// Does an .e57 still need importing (no complete, current conversion)?
pub fn needs_import(source: &Path, root: Option<&Path>) -> bool {
    is_e57(source) && !e57_cache_is_fresh(source, &folder_of(source, root))
}

/// Does an .e57 hold photos? Reads only its header and XML, never the points.
pub fn e57_has_photos(p: &Path) -> bool {
    is_e57(p) && e57::E57Reader::from_file(p).is_ok_and(|r| !r.images().is_empty())
}

/// The panoramas a project shows. 360 jpgs are a project of their own: with
/// point clouds they are ignored. An .e57 may come with clouds (often the
/// scanner's own file next to CloudCompare exports). Without `panoramas`, the
/// first .e57 cloud that holds photos. `has_photos` is `e57_has_photos`
/// (the GUI passes a cached one).
pub fn project_panoramas(key: Option<PathBuf>, clouds: &[PathBuf], has_photos: &mut dyn FnMut(&Path) -> bool) -> Option<PathBuf> {
    match key {
        Some(k) if is_e57(&k) => Some(k),
        Some(k) => clouds.is_empty().then_some(k),
        None => clouds.iter().find(|c| has_photos(c)).cloned(),
    }
}

/// Does the folder already hold viewable panoramas (true after import phase 1)?
pub fn has_panoramas(dir: &Path) -> bool {
    std::fs::read_dir(dir).into_iter().flatten().flatten().any(|e| {
        let f = e.file_name().to_string_lossy().to_lowercase();
        f.ends_with(CUBEMAP_SUFFIX) || f.ends_with(".jpg") || f.ends_with(".jpeg")
    })
}

/// Open a folder (jpg/txt, or a converted .e57) or an already imported .e57.
pub fn open(source: &Path, root: Option<&Path>) -> Result<Opened, String> {
    if !source.exists() {
        return Err(format!("{}: not found", source.display()));
    }
    let dir = folder_of(source, root);
    if is_e57(source) && !has_panoramas(&dir) {
        return Err(format!("{}: not imported yet (cloud2section pano import)", source.display()));
    }
    let panos = panorama::load_folder(&dir)?;
    if panos.is_empty() {
        return Err(format!("{}: no panoramas found", dir.display()));
    }
    let range_dir = Some(dir.join("_range")).filter(|d| d.is_dir());
    Ok(Opened { panos, dir, range_dir })
}

/// Import an .e57 in two phases: tiles (`on_tiles` is called once they can
/// be viewed), then elevation data. Plain-text progress goes to `progress`.
pub fn import(
    source: &Path,
    root: Option<&Path>,
    progress: e57_import::Progress,
    on_tiles: &dyn Fn(&Path),
) -> Result<PathBuf, String> {
    let dest = folder_of(source, root);
    if let Some(r) = root {
        std::fs::create_dir_all(r).map_err(|e| format!("{}: {e}", r.display()))?;
    }
    let never = || false;
    let tiles = e57_import::import_tiles(source, &dest, progress, &never)?.ok_or("cancelled")?;
    if !has_panoramas(&dest) {
        return Err("The import produced no panoramas (the .e57 holds no photos).".into());
    }
    on_tiles(&dest);
    e57_import::import_range(source, &dest, &tiles, progress, &never)?;
    Ok(dest)
}

/// Raw bounds (min x, min y, max x, max y) of the station positions.
pub fn station_bounds(panos: &[Panorama]) -> Option<[f64; 4]> {
    let mut it = panos.iter().filter_map(|p| p.position);
    let first = it.next()?;
    Some(it.fold([first[0], first[1], first[0], first[1]], |b, p| {
        [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])]
    }))
}

/// The coordinate frames, from the project's georeference.
///
/// - scan: the panoramas' own coordinates (the same frame as the clouds);
/// - project: what the drawings use, `R(-north) * (scan - t)` with `t` the
///   origin for a georeferenced scan, else 0 (`project::world_transform`);
/// - LV95: scan for a georeferenced scan, else scan + origin (only when an
///   origin is set).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Frame {
    pub georeferenced: bool,
    pub origin: [Option<f64>; 3],
    pub north_deg: f64,
}

impl Frame {
    pub fn new(origin: [Option<f64>; 3], north_deg: f64, station_bounds: Option<[f64; 4]>) -> Frame {
        let georeferenced = crate::project::is_georeferenced(station_bounds, crate::project::GEO_TOL_M);
        Frame { georeferenced, origin, north_deg }
    }

    fn has_origin(&self) -> bool {
        self.origin[0].is_some() && self.origin[1].is_some()
    }

    /// Scan -> project coordinates (same operations as `run::apply_transform`).
    pub fn to_project(&self, p: Vec3) -> Vec3 {
        let t = crate::project::world_transform(self.origin, self.north_deg, self.georeferenced);
        let mut v = [p[0] + t.translate[0], p[1] + t.translate[1], p[2] + t.translate[2]];
        if t.rotate_ccw_deg != 0.0 {
            let rad = t.rotate_ccw_deg * (std::f64::consts::PI / 180.0);
            let (c, s) = (rad.cos(), rad.sin());
            v = [c * v[0] - s * v[1], s * v[0] + c * v[1], v[2]];
        }
        v
    }

    /// Project -> scan coordinates (inverse of `to_project`).
    pub fn from_project(&self, p: Vec3) -> Vec3 {
        let t = crate::project::world_transform(self.origin, self.north_deg, self.georeferenced);
        let mut v = p;
        if t.rotate_ccw_deg != 0.0 {
            let rad = -t.rotate_ccw_deg * (std::f64::consts::PI / 180.0);
            let (c, s) = (rad.cos(), rad.sin());
            v = [c * v[0] - s * v[1], s * v[0] + c * v[1], v[2]];
        }
        [v[0] - t.translate[0], v[1] - t.translate[1], v[2] - t.translate[2]]
    }

    /// What to add to scan coordinates to get LV95, or None when unknown.
    pub fn to_lv95_shift(&self) -> Option<Vec3> {
        if self.georeferenced {
            Some([0.0; 3])
        } else if self.has_origin() {
            Some([self.origin[0].unwrap(), self.origin[1].unwrap(), self.origin[2].unwrap_or(0.0)])
        } else {
            None
        }
    }

    /// Scan -> LV95, or None when the project has no georeference.
    pub fn to_lv95(&self, p: Vec3) -> Option<Vec3> {
        self.to_lv95_shift().map(|s| [p[0] + s[0], p[1] + s[1], p[2] + s[2]])
    }

    /// The altitude of a point already in LV95, or None when the project does
    /// not know it: a local scan whose origin has E and N but no elevation
    /// would otherwise show its local height as an altitude.
    pub fn altitude(&self, lv95: Vec3) -> Option<f64> {
        (self.georeferenced || (self.has_origin() && self.origin[2].is_some())).then_some(lv95[2])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn jpgs_never_come_with_clouds() {
        let jpgs = Some(PathBuf::from("/p/photos"));
        let e57 = Some(PathBuf::from("/p/scan.e57"));
        let clouds = [PathBuf::from("/p/a.laz"), PathBuf::from("/p/b.e57")];
        let mut none = |_: &Path| false;
        assert_eq!(project_panoramas(jpgs.clone(), &[], &mut none), jpgs);
        assert_eq!(project_panoramas(jpgs, &clouds, &mut none), None);
        // an .e57 may sit with clouds (CloudCompare exports + the scanner's file)
        assert_eq!(project_panoramas(e57.clone(), &clouds, &mut none), e57);
        // without a key: the first cloud with photos, else nothing
        let mut b_has = |p: &Path| p.ends_with("b.e57");
        assert_eq!(project_panoramas(None, &clouds, &mut b_has), Some(clouds[1].clone()));
        assert_eq!(project_panoramas(None, &clouds, &mut none), None);
    }

    #[test]
    fn frames_round_trip() {
        let local = Frame::new([Some(2_600_000.0), Some(1_200_000.0), Some(500.0)], 12.5, Some([-5.0, -5.0, 5.0, 5.0]));
        assert!(!local.georeferenced);
        let p = [1.0, 2.0, 3.0];
        let back = local.from_project(local.to_project(p));
        assert!((0..3).all(|i| (back[i] - p[i]).abs() < 1e-9));
        assert_eq!(local.to_lv95(p), Some([2_600_001.0, 1_200_002.0, 503.0]));

        let geo = Frame::new([Some(2_600_000.0), Some(1_200_000.0), Some(500.0)], 0.0,
                             Some([2_600_001.0, 1_200_001.0, 2_600_010.0, 1_200_010.0]));
        assert!(geo.georeferenced);
        let q = [2_600_003.0, 1_200_004.0, 505.0];
        assert_eq!(geo.to_project(q), [3.0, 4.0, 5.0]);
        assert_eq!(geo.to_lv95(q), Some(q));

        // an altitude only when the height of the local zero is known
        assert_eq!(geo.altitude(q), Some(505.0));
        assert_eq!(local.altitude([2_600_001.0, 1_200_002.0, 503.0]), Some(503.0));
        let flat = Frame::new([Some(2_600_000.0), Some(1_200_000.0), None], 0.0, Some([-5.0, -5.0, 5.0, 5.0]));
        assert_eq!(flat.altitude(flat.to_lv95(p).unwrap()), None);

        let none = Frame::new([None; 3], 0.0, Some([-1.0, -1.0, 1.0, 1.0]));
        assert_eq!(none.to_lv95(p), None);
        assert_eq!(none.to_project(p), p);
    }
}
