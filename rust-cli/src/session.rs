//! An open project: state + the render bookkeeping around it, without any UI.
//! (Port of the logic parts of `gui.py` / `gui_render.py`.)
//!
//! * Every element has a render **identity** (`ids`): its name, or
//!   "<building> <name>" when the name is shared. PNGs, sections.json entries,
//!   the queue and `--only` use the identity. Identities are derived, so an
//!   edit to one element can rename another: take `ids_snapshot` before any
//!   name/building edit or delete and call `reconcile_ids` after.
//! * Renames, renumbering and reordering only touch file names and
//!   sections.json where possible, never re-rendering.

use crate::project::{compute_drawing_numbers_from_lists, name_key, qualified_names, Numbers};
use crate::pyjson::dumps_indent2;
use crate::run::unlink_render_artifacts;
use crate::state::{section_letter_name, Element, Kind, State};
use serde_json::{json, Value as J};
use std::collections::{BTreeSet, HashMap};
use std::path::{Path, PathBuf};

pub struct Session {
    pub state: State,
    pub toml_path: Option<PathBuf>,
    /// Identities whose PNG is out of date.
    pub dirty: BTreeSet<String>,
    /// Identities the running background batch is rendering.
    pub inflight: BTreeSet<String>,
    /// Identities whose last render failed; not retried until edited.
    pub failed: BTreeSet<String>,
    /// A render subprocess is running: sections.json must not be touched.
    pub rendering: bool,
    /// Elements (as they were) whose render produced no image: no points there.
    /// Not stale again until they change.
    no_image: HashMap<u64, Element>,
    /// Set whenever something was enqueued (the UI re-arms its timer).
    pub enqueued: bool,
}

pub type Ids = Vec<(Kind, u64, String)>;

/// Another project file in the same folder.
struct Neighbour {
    file: String,
    /// Its images folder (two when it names none: the command line and the
    /// app have different defaults).
    out: Vec<PathBuf>,
    /// What its exports are named after.
    base: String,
}

fn neighbours(toml: &Path) -> Vec<Neighbour> {
    let dir = toml.parent().filter(|d| !d.as_os_str().is_empty()).unwrap_or(Path::new("."));
    let me = crate::project::py_resolve(toml);
    let mut v = Vec::new();
    for e in std::fs::read_dir(dir).into_iter().flatten().flatten() {
        let (p, file) = (e.path(), e.file_name().to_string_lossy().into_owned());
        // hidden: our own temporary files
        if file.starts_with('.') || !file.to_lowercase().ends_with(".toml") || crate::project::py_resolve(&p) == me {
            continue;
        }
        let Some(t) = std::fs::read_to_string(&p).ok().and_then(|s| s.parse::<toml::Table>().ok()) else { continue };
        let Some(proj) = t.get("project").and_then(toml::Value::as_table) else { continue };
        let text = |k: &str| proj.get(k).and_then(toml::Value::as_str).filter(|s| !s.is_empty());
        let out = match text("output_dir") {
            Some(o) => vec![o],
            None => vec!["sections", "output"],
        };
        v.push(Neighbour {
            out: out.into_iter().map(|o| crate::project::py_resolve(&dir.join(o))).collect(),
            base: text("name").map(str::to_string).unwrap_or_else(|| stem(&p)).replace(' ', "_"),
            file,
        });
    }
    v.sort_by(|a, b| a.file.cmp(&b.file));
    v
}

/// "x", else "x_2", "x_3", ...
fn first_free(x: &str, free: impl Fn(&str) -> bool) -> String {
    let mut name = x.to_string();
    let mut i = 2;
    while !free(&name) {
        name = format!("{x}_{i}");
        i += 1;
    }
    name
}

impl Session {
    pub fn new(state: State, toml_path: Option<PathBuf>) -> Self {
        Session {
            state, toml_path, dirty: BTreeSet::new(), inflight: BTreeSet::new(), failed: BTreeSet::new(), rendering: false,
            no_image: HashMap::new(), enqueued: false,
        }
    }

    // ── paths ───────────────────────────────────────────────────────────

    fn base(&self) -> Option<&Path> {
        self.toml_path.as_deref().and_then(Path::parent)
    }

    /// The sections folder, or None for an unsaved project.
    pub fn output_dir(&self) -> Option<PathBuf> {
        let base = self.base()?;
        let out = if self.state.project.output_dir.is_empty() { "sections" } else { &self.state.project.output_dir };
        Some(base.join(out)) // join() keeps an absolute `out` as it is
    }

    pub fn resolve_cloud(&self, path: &str) -> PathBuf {
        match self.base() {
            Some(b) => b.join(path),
            None => PathBuf::from(path),
        }
    }

    /// How a cloud path is stored: relative to the TOML, so a project synced to
    /// another place still finds its clouds.
    pub fn store_cloud_path(&self, abs: &Path) -> String {
        match self.base() {
            Some(b) => crate::dxf::py_relpath(abs, b).to_string_lossy().into_owned(),
            None => abs.to_string_lossy().into_owned(),
        }
    }

    /// The project's own folder ("<stem> ScanArc toolkit"), when it has one.
    /// Use `office` for this project, copying its title blocks into the
    /// project's folder (or beside the TOML) so the project carries them.
    pub fn apply_office(&mut self, office: &crate::office::Office) -> Result<(), String> {
        let mut o = office.clone();
        if let Some(base) = self.base().map(Path::to_path_buf) {
            let folder = self.files_dir().unwrap_or_else(|| base.clone());
            crate::office::localize_templates(&mut o, &base, &folder)?;
        }
        self.state.project.office = o;
        Ok(())
    }

    pub fn files_dir(&self) -> Option<PathBuf> {
        let f = &self.state.project.files;
        (!f.is_empty()).then(|| self.resolve_cloud(f)).filter(|_| self.base().is_some())
    }

    /// One of its subfolders (`folders::RENDERS`, ...).
    pub fn files_sub(&self, sub: &str) -> Option<PathBuf> {
        self.files_dir().map(|f| f.join(sub))
    }

    /// The `panoramas` key, resolved like a cloud path (see
    /// `pano::source::project_panoramas` for what the project shows).
    pub fn panorama_path(&self) -> Option<PathBuf> {
        let p = &self.state.project.panoramas;
        (!p.is_empty()).then(|| self.resolve_cloud(p))
    }

    pub fn cloud_paths(&self) -> Vec<PathBuf> {
        self.state.clouds.iter().map(|c| self.resolve_cloud(&c.path)).collect()
    }

    pub fn missing_clouds(&self) -> Vec<usize> {
        (0..self.state.clouds.len()).filter(|&i| !self.resolve_cloud(&self.state.clouds[i].path).exists()).collect()
    }

    // ── several projects in one folder ──────────────────────────────────

    /// Another project file in this folder that uses the same images folder,
    /// with images already in it.
    pub fn shares_images_with(&self) -> Option<String> {
        let out = crate::project::py_resolve(&self.output_dir()?);
        if !out.join("sections.json").is_file() {
            return None;
        }
        neighbours(self.toml_path.as_deref()?).into_iter().find(|n| n.out.contains(&out)).map(|n| n.file)
    }

    /// Give the project its own folder (renders and exports) and a name
    /// (macro, DXF, IFC and image exports are named after it) that no other
    /// project in its folder uses.
    /// `avoid`: an images folder that must not be used either.
    pub fn claim_own_files(&mut self, avoid: Option<&Path>) {
        let Some(toml) = self.toml_path.clone() else { return };
        let base = toml.parent().unwrap_or(Path::new(""));
        let others = neighbours(&toml);
        let avoid = avoid.map(crate::project::py_resolve);
        let free_dir = |rel: &str| {
            let d = crate::project::py_resolve(&base.join(rel));
            Some(&d) != avoid.as_ref() && !d.join("sections.json").exists() && !others.iter().any(|o| o.out.contains(&d))
        };
        let free_name = |n: &str| !n.is_empty() && !others.iter().any(|o| o.base == n.replace(' ', "_"));
        let stem = stem(&toml);
        // its own folder "<stem> ScanArc toolkit" next to the TOML (`folders`)
        crate::folders::adopt(&mut self.state, &toml);
        let p = &mut self.state.project;
        if !free_dir(&p.output_dir) {
            p.output_dir = first_free(&p.output_dir.clone(), free_dir);
        }
        if !free_name(&p.name) {
            p.name = first_free(&stem, free_name);
        }
    }

    /// Save As: the project now lives in `toml`, apart from the old one. Cloud
    /// links keep pointing at the same files.
    pub fn move_to(&mut self, toml: &Path) {
        let (clouds, old_out) = (self.cloud_paths(), self.output_dir());
        let panos = self.panorama_path();
        let old_stem = self.toml_path.as_deref().map(stem);
        self.toml_path = Some(toml.to_path_buf());
        for (i, p) in clouds.iter().enumerate() {
            self.state.clouds[i].path = self.store_cloud_path(p);
        }
        if let Some(p) = panos {
            self.state.project.panoramas = self.store_cloud_path(&p);
        }
        if old_stem.as_ref() == Some(&self.state.project.name) {
            self.state.project.name = stem(toml);
        }
        self.claim_own_files(old_out.as_deref());
    }

    // ── queue ───────────────────────────────────────────────────────────

    pub fn enqueue(&mut self, id: &str) {
        if id.is_empty() {
            return;
        }
        self.dirty.insert(id.into());
        self.failed.remove(id);
        self.enqueued = true;
    }

    pub fn enqueue_all(&mut self) {
        for id in self.element_ids() {
            self.enqueue(&id);
        }
    }

    pub fn discard(&mut self, id: &str) {
        self.dirty.remove(id);
        self.failed.remove(id);
    }

    /// What the next background batch should render.
    pub fn batch(&self) -> Vec<String> {
        let valid: BTreeSet<String> = self.element_ids().into_iter().collect();
        self.dirty.iter().filter(|n| !self.failed.contains(*n) && valid.contains(*n)).cloned().collect()
    }

    /// After a successful run over `names`: those still without an up-to-date
    /// image have no points in their slab. Their outdated image, if any, is
    /// removed, so no export can show it. Returns the names.
    pub fn note_rendered(&mut self, names: &BTreeSet<String>) -> Vec<String> {
        let stale = self.stale_names();
        let mut out = Vec::new();
        for (k, uid, id) in self.ids_snapshot() {
            if !names.contains(&id) || !stale.contains(&id) || self.dirty.contains(&id) {
                continue;
            }
            if let Some(e) = self.state.items(k).iter().find(|e| e.uid == uid).cloned() {
                self.drop_render(k, &id);
                self.no_image.insert(uid, e);
                out.push(id);
            }
        }
        out
    }

    /// This element, as it is now, has no points to show.
    pub fn is_empty_element(&self, e: &Element) -> bool {
        self.no_image.get(&e.uid) == Some(e)
    }

    /// The clouds or their position changed: every element deserves a new try.
    pub fn forget_empty(&mut self) {
        self.no_image.clear();
    }

    // ── identities ──────────────────────────────────────────────────────

    pub fn ids(&self) -> Vec<String> {
        qualified_names(&self.state.elements().map(|(_, e)| (e.name.clone(), e.building.clone())).collect::<Vec<_>>())
    }

    pub fn element_ids(&self) -> Vec<String> {
        self.ids().into_iter().filter(|s| !s.is_empty()).collect()
    }

    pub fn id_of(&self, kind: Kind, index: usize) -> String {
        self.state.items(kind).get(index).map(|e| self.id_of_uid(e.uid)).unwrap_or_default()
    }

    fn id_of_uid(&self, uid: u64) -> String {
        self.state.elements().zip(self.ids()).find(|((_, e), _)| e.uid == uid).map(|(_, id)| id).unwrap_or_default()
    }

    pub fn ids_snapshot(&self) -> Ids {
        self.state.elements().zip(self.ids()).map(|((k, e), id)| (k, e.uid, id)).collect()
    }

    /// Bring PNGs, sections.json and the queue in line after identities
    /// changed. `skip`: an element whose own change the caller handles.
    pub fn reconcile_ids(&mut self, before: &Ids, skip: Option<u64>) {
        let now = self.ids_snapshot();
        let owned: Vec<String> = now.iter().map(|(_, _, id)| id.clone()).collect();
        let count = |id: &str| owned.iter().filter(|o| *o == id).count();
        for (kind, uid, old) in before {
            let Some(new) = now.iter().find(|n| n.1 == *uid).map(|n| n.2.clone()) else { continue };
            if Some(*uid) == skip || new == *old {
                continue;
            }
            let new_ok = !new.is_empty() && count(&new) == 1;
            if count(old) > 0 {
                // another element owns the old identity now
                if new_ok {
                    self.enqueue(&new);
                }
                if self.stale_names().contains(old) {
                    self.enqueue(old);
                }
                continue;
            }
            if !new_ok {
                self.discard(old);
                continue;
            }
            let was_dirty = self.dirty.contains(old);
            if !old.is_empty() && self.try_rename(*kind, old, &new) {
                self.discard(old);
                if was_dirty {
                    self.enqueue(&new);
                }
            } else {
                self.drop_render(*kind, old);
                self.discard(old);
                self.enqueue(&new);
            }
        }
    }

    /// Other elements that would collide if element `index` were called `name`.
    pub fn name_conflicts(&self, kind: Kind, index: usize, name: &str) -> Vec<String> {
        let Some(me) = self.state.items(kind).get(index).map(|e| e.uid).filter(|_| !name.is_empty()) else { return vec![] };
        let elems: Vec<(Kind, &Element)> = self.state.elements().collect();
        let pairs: Vec<(String, String)> = elems.iter()
            .map(|(_, e)| (if e.uid == me { name.to_string() } else { e.name.clone() }, e.building.clone())).collect();
        let uids = qualified_names(&pairs);
        let Some(j) = elems.iter().position(|(_, e)| e.uid == me) else { return vec![] };
        let key = name_key(&uids[j]);
        (0..elems.len()).filter(|&i| i != j && !pairs[i].0.is_empty() && name_key(&uids[i]) == key)
            .map(|i| format!("{} '{}'", elems[i].0.key(), uids[i])).collect()
    }

    // ── element edits ───────────────────────────────────────────────────

    /// Rename from the tree. The caller has already checked for conflicts.
    pub fn rename(&mut self, kind: Kind, index: usize, name: &str) {
        let before = self.ids_snapshot();
        self.state.items_mut(kind)[index].name = name.into();
        self.reconcile_ids(&before, None);
    }

    pub fn set_building(&mut self, kind: Kind, index: usize, building: &str) {
        let before = self.ids_snapshot();
        self.state.items_mut(kind)[index].building = building.trim().into();
        self.reconcile_ids(&before, None);
    }

    /// An edit from the Parameters panel (or a canvas drag): apply it, then
    /// queue what it affects. While the name collides nothing is rendered: it
    /// would overwrite the other element's image.
    /// Returns whether anything changed.
    pub fn edit(&mut self, kind: Kind, index: usize, f: impl FnOnce(&mut Element)) -> bool {
        let Some(e) = self.state.items(kind).get(index) else { return false };
        let (uid, old_include) = (e.uid, e.include_layout);
        let before = self.ids_snapshot();
        let e = &mut self.state.items_mut(kind)[index];
        let unchanged = e.clone();
        f(e);
        if *e == unchanged {
            return false;
        }
        let (name, include) = (e.name.clone(), e.include_layout);
        let old_id = before.iter().find(|b| b.1 == uid).map(|b| b.2.clone()).unwrap_or_default();
        let new_id = self.id_of(kind, index);
        self.reconcile_ids(&before, Some(uid));
        if !old_id.is_empty() && old_id != new_id && !self.ids().contains(&old_id) {
            self.discard(&old_id);
        }
        // "Include layout" alone changes only the image's file number, which
        // renumber() renames in place: no new render.
        let mut same_render = self.state.items(kind)[index].clone();
        same_render.include_layout = old_include;
        if self.name_conflicts(kind, index, &name).is_empty() && (same_render != unchanged || old_id != new_id) {
            self.enqueue(&new_id);
        }
        if include != old_include {
            self.renumber();
        }
        true
    }

    pub fn add(&mut self, kind: Kind, e: Element) -> usize {
        self.state.items_mut(kind).push(e);
        let index = self.state.items(kind).len() - 1;
        let id = self.id_of(kind, index);
        self.enqueue(&id);
        index
    }

    /// A copy of an element (with its regions) at the end of its list, so no
    /// other element is renumbered or renamed; returns its index. Sections
    /// take the next letter, others "<name> copy" (then "copy 2"...), a name
    /// no element uses. A fixed drawing number is not copied.
    pub fn duplicate(&mut self, kind: Kind, index: usize) -> Option<usize> {
        let src = self.state.items(kind).get(index)?.clone();
        Some(self.paste(kind, &src))
    }

    /// Add a copy of `src` (copied earlier, maybe since changed or deleted)
    /// exactly as [`Session::duplicate`] does; returns its index.
    pub fn paste(&mut self, kind: Kind, src: &Element) -> usize {
        let base = format!("{} copy", src.name.trim());
        let mut e = src.copy();
        (e.name, e.drawing_number) = (String::new(), None);
        self.state.items_mut(kind).push(e);
        let i = self.state.items(kind).len() - 1;
        let name = if kind == Kind::Section {
            section_letter_name(i)
        } else {
            // unused even as a plain name, so no other element's identity changes
            let taken: BTreeSet<String> = self.state.elements().map(|(_, e)| name_key(&e.name)).collect();
            (1..).map(|n| if n == 1 { base.clone() } else { format!("{base} {n}") })
                .find(|c| !taken.contains(&name_key(c))).unwrap()
        };
        self.state.items_mut(kind)[i].name = name;
        let id = self.id_of(kind, i);
        self.enqueue(&id);
        i
    }

    /// Move an element within its list; returns its new position.
    pub fn reorder(&mut self, kind: Kind, from: usize, to: usize) -> Option<usize> {
        let items = self.state.items_mut(kind);
        if from >= items.len() {
            return None;
        }
        let e = items.remove(from);
        let mut to = to.min(items.len() + 1);
        if to > from {
            to -= 1;
        }
        let to = to.min(items.len());
        items.insert(to, e);
        self.renumber();
        Some(to)
    }

    pub fn delete(&mut self, items: &[(Kind, usize)], regions: &[(usize, usize)]) {
        let mut regions = regions.to_vec();
        regions.sort_unstable();
        regions.dedup();
        for &(p, r) in regions.iter().rev() {
            if let Some(plan) = self.state.plans.get_mut(p).filter(|pl| r < pl.regions.len()) {
                plan.regions.remove(r);
                let id = self.id_of(Kind::Plan, p);
                self.enqueue(&id);
            }
        }
        let before = self.ids_snapshot();
        let mut items = items.to_vec();
        items.sort_unstable();
        items.dedup();
        for &(kind, i) in items.iter().rev() {
            let Some(e) = self.state.items(kind).get(i) else { continue };
            let id = before.iter().find(|b| b.1 == e.uid).map(|b| b.2.clone()).unwrap_or_default();
            self.discard(&id);
            self.drop_render(kind, &id);
            self.state.items_mut(kind).remove(i);
        }
        self.reconcile_ids(&before, None);
        self.renumber();
    }

    // ── sections.json ───────────────────────────────────────────────────

    fn meta_path(&self) -> Option<PathBuf> {
        self.output_dir().map(|d| d.join("sections.json")).filter(|p| p.is_file())
    }

    fn read_meta(&self) -> Option<(PathBuf, J)> {
        let p = self.meta_path()?;
        let mut v: J = serde_json::from_str(&std::fs::read_to_string(&p).ok()?).ok()?;
        crate::run::relocate_images(&mut v, &p);
        v.is_object().then_some((p, v))
    }

    pub fn images(&self) -> Vec<J> {
        self.read_meta().and_then(|(_, m)| m["images"].as_array().cloned()).unwrap_or_default()
    }

    fn is(img: &J, kind: &str, name: &str) -> bool {
        img["type"] == kind && img["name"] == name
    }

    /// Rename one render in place (PNG + entry + sheet column). False if it
    /// can't be done safely; the caller then re-renders.
    pub fn try_rename(&mut self, kind: Kind, old: &str, new: &str) -> bool {
        let Some(out) = self.output_dir() else { return false };
        let Some((path, mut data)) = self.read_meta() else { return false };
        if self.inflight.contains(old) || self.inflight.contains(new) {
            return false;
        }
        let Some(images) = data["images"].as_array_mut() else { return false };
        let Some(idx) = images.iter().position(|i| Self::is(i, kind.key(), old)) else { return false };
        if images.iter().enumerate().any(|(i, img)| i != idx && img["name"] == new) {
            return false;
        }
        let old_png = PathBuf::from(images[idx]["filepath"].as_str().unwrap_or(""));
        if !old_png.is_file() {
            return false;
        }
        let stem = stem(&old_png);
        let new_stem = if stem == old {
            new.to_string()
        } else if let Some(prefix) = stem.strip_suffix(old).filter(|p| p.ends_with(' ')) {
            format!("{prefix}{new}") // keeps the drawing number
        } else {
            return false;
        };
        let new_png = out.join(format!("{new_stem}.png"));
        if new_png.exists() || std::fs::rename(&old_png, &new_png).is_err() {
            return false;
        }
        unlink_render_artifacts(&old_png);
        images[idx]["name"] = json!(new);
        images[idx]["filepath"] = json!(crate::project::py_resolve(&new_png).to_string_lossy());
        if let Some(cols) = data.get_mut("layout").and_then(|l| l.get_mut("columns")).and_then(J::as_object_mut) {
            if let Some(v) = cols.shift_remove(&format!("{}:{old}", kind.key())) {
                cols.insert(format!("{}:{new}", kind.key()), v);
            }
        }
        std::fs::write(path, dumps_indent2(&data)).is_ok()
    }

    /// Remove one render (entry, PNG, sidecars). Never while a render runs.
    pub fn drop_render(&mut self, kind: Kind, id: &str) -> bool {
        if id.is_empty() || self.inflight.contains(id) || self.rendering {
            return false;
        }
        let Some((path, mut data)) = self.read_meta() else { return false };
        let Some(images) = data["images"].as_array_mut() else { return false };
        let Some(idx) = images.iter().position(|i| Self::is(i, kind.key(), id)) else { return false };
        let entry = images.remove(idx);
        if let Some(fp) = entry["filepath"].as_str().filter(|s| !s.is_empty()) {
            unlink_render_artifacts(Path::new(fp));
        }
        std::fs::write(path, dumps_indent2(&data)).is_ok()
    }

    /// Drawing numbers by kind and identity; None when print pages are off.
    pub fn numbering(&self) -> Option<Numbers> {
        if self.state.project.page_template.is_empty() {
            return None;
        }
        let ids = self.ids_snapshot();
        let list = |k: Kind| -> Vec<(String, bool, Option<i64>)> {
            ids.iter().filter(|i| i.0 == k).zip(self.state.items(k))
                .map(|((_, _, id), e)| (id.clone(), e.include_layout, e.drawing_number)).collect()
        };
        Some(compute_drawing_numbers_from_lists(&list(Kind::Plan), &list(Kind::Facade), &list(Kind::Section)))
    }

    /// Sections are always named "A - A", "B - B"… by their position.
    fn relabel_sections(&mut self) -> bool {
        let desired: Vec<String> = (0..self.state.sections.len()).map(section_letter_name).collect();
        let changes: Vec<(usize, String)> = self.state.sections.iter().enumerate()
            .filter(|(i, s)| s.name != desired[*i]).map(|(i, s)| (i, s.name.clone())).collect();
        if changes.is_empty() {
            return false;
        }
        for (i, _) in &changes {
            self.state.sections[*i].name = desired[*i].clone();
        }
        // Files are renamed one by one; a name still taken by another file
        // in this set is freed first by parking that file under a temp name.
        let mut on_disk: Vec<(usize, String)> = changes.clone();
        let mut pending: Vec<usize> = changes.iter().map(|c| c.0).collect();
        while let Some(i) = pending.pop() {
            let old = on_disk.iter().find(|d| d.0 == i).unwrap().1.clone();
            let want = desired[i].clone();
            if old == want {
                continue;
            }
            let blocked = on_disk.iter().any(|(j, n)| *j != i && *n == want);
            if blocked && !old.starts_with("__c2s_relabel_") {
                let temp = format!("__c2s_relabel_{i}__");
                if self.try_rename(Kind::Section, &old, &temp) {
                    on_disk.iter_mut().find(|d| d.0 == i).unwrap().1 = temp;
                    pending.insert(0, i);
                    continue;
                }
            }
            if !self.try_rename(Kind::Section, &old, &want) {
                self.drop_render(Kind::Section, &old);
                self.discard(&old);
                self.enqueue(&want);
            }
            on_disk.iter_mut().find(|d| d.0 == i).unwrap().1 = want;
        }
        true
    }

    /// Re-letter sections, rename PNGs to their current drawing numbers and
    /// sort sections.json, without rendering. Returns true if a section was
    /// re-lettered. Does nothing while a render runs (call again after it).
    pub fn renumber(&mut self) -> bool {
        if !self.inflight.is_empty() || self.rendering {
            return false;
        }
        let relabeled = self.relabel_sections();
        let Some(numbers) = self.numbering() else { return relabeled };
        let (Some(out), Some((path, mut data))) = (self.output_dir(), self.read_meta()) else { return relabeled };
        let mut images = data["images"].as_array().cloned().unwrap_or_default();
        let mut changed = false;
        for img in images.iter_mut() {
            let (kind, name) = (img["type"].as_str().unwrap_or(""), img["name"].as_str().unwrap_or("").to_string());
            let Some(n) = numbers.get(kind).and_then(|m| m.get(&name)).and_then(J::as_i64) else { continue };
            let Some(old_png) = img["filepath"].as_str().filter(|s| !s.is_empty()).map(PathBuf::from) else { continue };
            let expected = format!("{n} {name}");
            if stem(&old_png) == expected {
                continue;
            }
            let ext = old_png.extension().map(|e| e.to_string_lossy().into_owned()).unwrap_or_else(|| "png".into());
            let new_png = out.join(format!("{expected}.{ext}"));
            if !old_png.is_file() || new_png.exists() || std::fs::rename(&old_png, &new_png).is_err() {
                self.enqueue(&name);
                continue;
            }
            unlink_render_artifacts(&old_png);
            img["filepath"] = json!(crate::project::py_resolve(&new_png).to_string_lossy());
            changed = true;
        }
        let keys: Vec<(Kind, String)> = self.ids_snapshot().into_iter().map(|(k, _, id)| (k, id)).collect();
        let mut sorted: Vec<J> = Vec::new();
        for (k, id) in &keys {
            // a repeated key keeps its last entry, like Python's dict
            sorted.extend(images.iter().rev().find(|i| Self::is(i, k.key(), id)).cloned());
        }
        sorted.extend(images.iter().filter(|i| !keys.iter().any(|(k, id)| Self::is(i, k.key(), id))).cloned());
        if sorted != images || changed {
            data["images"] = J::Array(sorted);
            let _ = std::fs::write(path, dumps_indent2(&data));
        }
        relabeled
    }

    /// Does the render's recorded geometry match the element? Tolerance
    /// 0.1 mm, not tighter: the TOML stores four decimals.
    fn geometry_matches(e: &Element, k: Kind, img: &J) -> bool {
        let close = |a: f64, b: &J| b.as_f64().is_some_and(|b| (a - b).abs() < 1e-4);
        if k == Kind::Plan {
            // sections.json has "cut_z" only when the plan has a cut line
            let cut = e.cut_z.filter(|_| e.cut_point_size != Some(0));
            let cut_ok = match (cut, img.get("cut_z")) {
                (None, None) => true,
                (Some(z), Some(j)) => close(z, j),
                _ => false,
            };
            return close(e.z_bottom, &img["z_bottom"]) && close(e.z_top, &img["z_top"]) && cut_ok;
        }
        (0..2).all(|i| close(e.p1[i], &img["p1_xy"][i]) && close(e.p2[i], &img["p2_xy"][i]))
    }

    /// Identities whose PNG is missing or out of date.
    pub fn stale_names(&self) -> BTreeSet<String> {
        let names: BTreeSet<String> = self.element_ids().into_iter().collect();
        let Some((_, data)) = self.read_meta() else {
            return names.into_iter().filter(|n| !self.ids_snapshot().iter().any(|(k, uid, id)| {
                id == n && !self.dirty.contains(id) && self.state.items(*k).iter().any(|e| e.uid == *uid && self.is_empty_element(e))
            })).collect();
        };
        let images = data["images"].as_array().cloned().unwrap_or_default();
        let numbers = self.numbering();
        let mut stale: BTreeSet<String> = self.dirty.union(&self.inflight).cloned().collect();
        for ((k, e), id) in self.state.elements().zip(self.ids()) {
            if id.is_empty() {
                continue;
            }
            let Some(img) = images.iter().rev().find(|i| i["name"] == id.as_str()) else {
                if !self.is_empty_element(e) {
                    stale.insert(id);
                }
                continue;
            };
            let fp = PathBuf::from(img["filepath"].as_str().unwrap_or(""));
            if !fp.is_file() || !Self::geometry_matches(e, k, img) {
                stale.insert(id);
                continue;
            }
            let num = numbers.as_ref().and_then(|n| n.get(k.key())).and_then(|m| m.get(&id)).and_then(J::as_i64);
            if num.is_some_and(|n| stem(&fp) != format!("{n} {id}")) {
                stale.insert(id);
            }
        }
        stale.intersection(&names).cloned().collect()
    }

    /// Rendered images that would be exported as a lossy shrunken copy.
    pub fn images_needing_tiles(&self) -> Vec<String> {
        let mut out = Vec::new();
        for i in self.images() {
            let Some(fp) = i["filepath"].as_str().filter(|s| !s.is_empty()) else { continue };
            let Some((w, h, mode)) = crate::cadimage::png_size(Path::new(fp)) else { continue };
            let small = |k: &str| i[k].as_f64().unwrap_or(0.0) <= crate::layout::CAD_TILE_SIZE_MM;
            if crate::layout::fits_cad_budget(w, h, mode) || (small("xsize_mm") && small("ysize_mm")) {
                continue;
            }
            out.push(i["name"].as_str().map(str::to_string).unwrap_or_else(|| stem(Path::new(fp))));
        }
        out
    }
}

fn stem(p: &Path) -> String {
    p.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default()
}

/// Test hook: apply a list of edits to a project and report the result
/// (`c2s _session <toml>`, ops as JSON on stdin).
pub fn run_script(toml: &Path, ops: &J) -> Result<J, String> {
    let mut s = Session::new(crate::state::load(toml, "01/01/2026")?, Some(toml.to_path_buf()));
    let n = |v: &J| v.as_u64().unwrap_or(0) as usize;
    for op in ops.as_array().into_iter().flatten() {
        let kind = op["kind"].as_str().and_then(Kind::from_key).unwrap_or(Kind::Facade);
        let (i, text) = (n(&op["index"]), op["text"].as_str().unwrap_or("").to_string());
        match op["op"].as_str().unwrap_or("") {
            "load" => {
                s.renumber();
                for id in s.stale_names() {
                    s.enqueue(&id);
                }
            }
            "rename" => s.rename(kind, i, &text),
            "building" => s.set_building(kind, i, &text),
            "name_field" => {
                s.edit(kind, i, |e| e.name = text);
            }
            "include" => {
                s.edit(kind, i, |e| e.include_layout = op["value"] == true);
            }
            "move" => {
                s.edit(kind, i, |e| {
                    e.p1[0] += 1.0;
                    e.z_top += 1.0;
                });
            }
            "reorder" => {
                s.reorder(kind, i, n(&op["to"]));
            }
            "delete" => {
                let items: Vec<(Kind, usize)> = op["items"].as_array().into_iter().flatten()
                    .filter_map(|x| Some((Kind::from_key(x[0].as_str()?)?, n(&x[1])))).collect();
                s.delete(&items, &[]);
            }
            other => return Err(format!("unknown op {other}")),
        }
    }
    Ok(json!({
        "dirty": s.dirty, "stale": s.stale_names(), "ids": s.ids(), "toml": crate::state::to_toml(&s.state),
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::state::Region;

    #[test]
    fn duplicate_appends_a_free_copy() {
        let mut st = State::new("01/01/2026");
        let mut plan = Element::new("EG");
        (plan.drawing_number, plan.building) = (Some(210), "Haus A".into());
        plan.regions.push(Region { name: "r".into(), p1: [0.0, 0.0], p2: [1.0, 1.0], z_bottom: 0.0, z_top: 2.0, angle_deg: 0.0, cut_z: None });
        st.plans = vec![plan, Element::new("EG copy")];
        st.facades = vec![Element::new("Nord")];
        st.sections = vec![Element::new("A - A")];
        let mut s = Session::new(st, None);
        let i = s.duplicate(Kind::Plan, 0).unwrap();
        let (orig, copy) = (&s.state.plans[0], &s.state.plans[i]);
        assert_eq!((i, copy.name.as_str(), copy.drawing_number), (2, "EG copy 2", None));
        assert_eq!((copy.building.as_str(), copy.regions.len()), ("Haus A", 1));
        assert_ne!(orig.uid, copy.uid);
        assert_eq!(s.state.plans[1].name, "EG copy", "others untouched");
        let (f, c) = (s.duplicate(Kind::Facade, 0).unwrap(), s.duplicate(Kind::Section, 0).unwrap());
        assert_eq!((s.state.facades[f].name.as_str(), s.state.sections[c].name.as_str()), ("Nord copy", "B - B"));
        assert!(s.duplicate(Kind::Facade, 9).is_none());
    }

    #[test]
    fn renders_found_after_the_folder_moved() {
        let dir = std::env::temp_dir().join(format!("c2s_relocate_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("200 Nord.png"), b"x").unwrap();
        let meta_path = dir.join("sections.json");
        let mut meta = json!({"images": [
            {"filepath": "/other/computer/Renders/200 Nord.png"},
            {"filepath": "/other/computer/Renders/300 A - A.png"},
        ]});
        crate::run::relocate_images(&mut meta, &meta_path);
        assert_eq!(meta["images"][0]["filepath"], json!(dir.join("200 Nord.png").to_string_lossy()));
        assert_eq!(meta["images"][1]["filepath"], json!("/other/computer/Renders/300 A - A.png"), "missing here too: left alone");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
