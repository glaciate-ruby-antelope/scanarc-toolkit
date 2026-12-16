# ScanArc toolkit (formerly Cloud Viewer, cloud2section)

Turns aligned point clouds (LAS, LAZ, E57) into orthographic X-ray or
surface PNGs of facades, cut sections and floor plans, for architectural
survey on Fedora Linux. Its Panorama View shows the scanner's 360 degree
photos (taken over from panoViewer) and exports them as a website. A generated FreeCAD macro (`.FCMacro`) places every
image at its correct coordinates, ready for tracing. The same layout also
exports as DXF or IFC4.

**The app is Rust** (engine, command line, desktop app). Python was removed in
v0.71.0; the git tag `last-python` is the last state with it. Only the FreeCAD
macros stay Python, because they run inside FreeCAD. All output is plain
text, no symbols (user's wish).

The name shown is "ScanArc toolkit" (user's spelling, lowercase "toolkit");
the repository folder (`scanarc-toolkit`, like the GitHub repository); `~/.config/cloud-viewer/`, the command (`cloud2section`), crate
names, binary names, the Flatpak ID `com.scanarc.Cloud2Section`, `C2SKey`, the
macro's "cloud2section" property group, `~/.config/cloud2section/` and the web
page's `panoviewer_*` browser keys stay: renaming them would lose settings or
break re-running the macro on existing FreeCAD documents. Everything people
read (titles, messages, IFC author, release files) says "ScanArc toolkit".

## Read the matching note before changing something

These files are NOT loaded automatically. Open the matching one before
touching that area: they hold rules that came from real bugs.

| Working on | Read |
|---|---|
| Rust conventions, what the tests prove, numpy-exact maths | docs/rust-migration.md |
| GUI: canvases, tree, dialogs, render queue, preview, log | docs/gui-behavior.md |
| Rendering: X-ray, surface, regions, slabs, ink/paper | docs/xray-algorithm.md |
| Memory, `--jobs`, streaming of big clouds | docs/concurrency-memory.md |
| The FreeCAD macro and bundled `ScanArc*.FCMacro` tools | docs/freecad-macro.md |
| Print pages, title block, drawing numbers, georeference | docs/print-pages.md |
| DXF / IFC / images export, CAD tiling, sticky layout | docs/exports.md |
| Flatpak, pinned libraries, licences | docs/packaging.md |
| Panorama View, E57 photo import, web export | docs/panoramas.md |
| Known gaps and future work | docs/known-issues.md |
| Interface design: tokens, review, open proposals | docs/ui-review.md |

When adding to these notes, keep it short and plain: the rule, and one line
on why. No change history (git has it).

**User documentation (GitHub):** `README.md` stays compact (user's wish):
one paragraph, `docs/screenshotPlanView.png`, the one-line install, how it
works, what you get in FreeCAD, the 200M points / 32 GB figure, the other
`docs/screenshot*.png` lower down (never a client project), the vibe-coding
disclaimer, licence. Everything else goes in `docs/user-guide.md` (install,
first steps, the window, 360 photos, office, files, command line) and
`docs/reference.md` (project file, looks, FreeCAD macro). Update them in the same commit whenever a
feature, menu name, folder or command is added, renamed or removed. Simple
words, short sentences, for non-programmers; no screenshots of client
projects (the repository will be public).

## Environment

- **Rust** via rustup in `~/.cargo`; prefix commands with
  `PATH=$HOME/.cargo/bin:$PATH`. Always `--release` (debug is ~20x slower).
- **Desktop app** (`rust-gui/`):
  `cargo run --release --manifest-path rust-gui/Cargo.toml -- [project.toml]`.
  It starts itself with `--cli` for renders and exports.
- **Command line `c2s`** (`rust-cli/`, installed as `cloud2section` in the
  Flatpak): `cargo build --release --locked --manifest-path rust-cli/Cargo.toml`.
- **Tests**, before every commit and Flatpak build: `cargo test --release
  --locked` in `rust/`, `rust-cli/` and `rust-gui/` (`C2S_SHOTS=<folder>` also
  saves window screenshots). `rust-cli`'s `golden` test replays 903 recorded
  commands (renders need `TestProject/`, else they skip); `C2S_BLESS=1`
  re-records them, only for a deliberate, reviewed change, then check with
  `git diff` that only that change shows. `rust/tests/engine.rs` holds the
  engine's numpy-exact edge cases. Both were recorded while Python confirmed
  every result; there is no Python left to compare with.
- **Tools** in `tools/` are `python3` scripts (standard library only) or
  bash; they are build tooling, not the app.
- The user's everyday install is the **Flatpak**
  (`bash packaging/flatpak/build-flatpak.sh`, which runs the tests first).

## Repository layout

```
rust/                   c2s_core: the render engine (X-ray, surface, dilation)
rust-cli/               c2s: commands, cloud readers, project, layout, macro,
                        DXF, IFC, panoramas (src/pano/), and the desktop
                        app's UI-free core (state.rs, session.rs, preview.rs)
rust-gui/               the desktop app (egui): window, canvases, dialogs
resources/              templates, macro header/footer, ScanArc*.FCMacro,
                        freecad-addon/ (the ScanArc button bar), web/ (the web
                        export page), licence lists
tools/                  check_updates.py, update.sh, gen_licenses.py, licences/
tests/data/             layout fixtures and golden macros (used by the tests)
packaging/              Flatpak manifest, build script, desktop files
docs/                   the notes listed above
TestProject/            real sample clouds (not committed)
```

## Clouds and coordinates

- Origin (0,0,0) is the main door threshold (set in Cyclone Register 360);
  Z up. Picks and outputs in metres; the FreeCAD macro uses millimetres.
- Scans are always pre-merged into one .e57/.las. No per-scan grouping
  feature; very large files are handled by streaming.
- The E57 reader applies each scan's pose (from the XML, in document order):
  never apply it a second time.

## Commands

```bash
cloud2section init  "Name" scan.e57          # new TOML from a template
cloud2section run   project.toml             # render all, one at a time
cloud2section run   project.toml --only nord # one element, merged into sections.json
cloud2section run   project.toml --jobs 0    # parallel, sized from RAM (max 8)
cloud2section run   project.toml --no-macro  # skip the .FCMacro
cloud2section probe project.toml <name>      # why is this slab empty?
cloud2section info  project.toml
cloud2section export dxf|ifc|macro|images project.toml   # no rendering
cloud2section export web project.toml --code 001 [-o DIR] # panorama website
cloud2section pano import scan.e57 [-o DIR]               # photos -> DIR/<stem> (converted)/
```

`probe` prints the cloud's bounds, the plane and a histogram of distances,
marking what is "IN SLAB". Empty slab: usually wrong picks, picks from another
coordinate system, or an unscanned wall.

## Project TOML

```toml
[project]
name           = "My House"
output_dir     = "sections"
cell_size      = 0.005      # GUI presets 2/3/4/5/7/10 mm
slab_depth     = 0.30
n_voxel_layers = 64
# transparent_background / dark_background / tile_big_png   (booleans)
# Print pages (docs/print-pages.md): page_template, paper_size (A3|A1),
#   scale (1:100|1:50), project_code/_title/_street/_town, owner_name,
#   owner_address1/2, owner_label, plan_type, drawn_by, drawn_date
# Georeference (docs/print-pages.md): origin_e, origin_n, origin_elevation;
#   north_deg is set by the GUI's align tool, not by hand
# panoramas = "cloud/scan.e57"   # or a folder of jpg/txt, never with clouds (docs/panoramas.md)
# [office] name/company/contact/address1/address2/phone/email/website/language,
#   [office.web] url/server_path/user, [office.templates] A3/A1 (rust-cli/src/office.rs):
#   who makes the drawings; GUI profiles live in ~/.config/cloud2section/offices
# files = "My House ScanArc toolkit"  # the project's own folder (written by the app)

[[clouds]]                  # every render uses ALL clouds unless it lists some
name = "lidar"              # auto names are the filename incl. extension
path = "cloud/scan.laz"     # (old `las_file` under [project] still accepted)

[[facades]]                 # always rendered from the plane to full depth behind
name   = "nord"
points = [[x1, y1], [x2, y2]]   # left to right when facing the facade
# w_front / w_back are accepted but have no effect on facades
# Optional on facades, sections and plans:
#   cell_size, n_voxel_layers, render_mode, point_size, cloud_point_sizes,
#   clouds = ["lidar"], include_layout = true (own print page),
#   drawing_number = 210, building = "Haus A"

[[sections]]                # default: 2 m in front of the cut, 0 m behind
name   = "schnitt_AA"
points = [[x1, y1], [x2, y2]]
# w_front = 1.0 ; w_back = 0.10 ; cut_point_size (default 1, 0 = no cut line)

[[plans]]
name     = "roof"
z_bottom = 3.00
z_top    = 6.00
render_mode = "surface"
# cut_z = 4.00              # cut line height (bold marks); absent = no cut line
# cut_point_size = 1        # px, 0 hides it; the GUI starts new plans halfway

# [[plans.regions]]         # rectangle with its own Z range; xray only
# name = "wing_a" ; points = [[1.0, 2.0], [5.0, 8.0]]   # opposite corners
# z_bottom = 0.00 ; z_top = 3.50
# angle_deg = 0.0           # degrees CCW from +X about its own centre
# cut_z = 1.20              # this rectangle's cut line; absent = the plan's
```

- `render_mode`: the project default is `xray`; the GUI writes `surface`
  explicitly for new facades. Surface falls back to xray without colour.
- An image over 400M pixels is coarsened automatically, with a `[WARNING]`.
  "Grid too large" still fails on purpose: it means mixed coordinate frames.
- A project mixing a georeferenced (LV95) cloud with a local one is refused,
  and so is a georeferenced cloud without `origin_e`/`origin_n`.

**Project folder**: `MyProject.toml` beside one folder `MyProject ScanArc toolkit/`
holding everything the app makes: `Renders/` (PNGs, sections.json),
`CAD/` (.FCMacro, .dxf, .ifc), `Images/`, `Panoramas/` (converted .e57
photos), `Screenshots/`, `Web/` (rust-cli/src/folders.rs). The TOML key
`files = "MyProject ScanArc toolkit"` switches it on (projects from before
the rename keep "... Cloud Viewer": the key stores the name); the app writes it for new
projects and moves an old project (renders in `sections/`, exports beside
the TOML) into it on its next save, never the clouds or the .FCStd. Without
the key the old layout stays (the recorded tests rely on it). The macro
embeds absolute image paths: regenerate it after moving the folder.

## Element names

Names must be unique across facades, sections and plans, compared on letters
and digits only ("EG 1" = "EG_1"), because they share PNG and FreeCAD names.
Exception: a name used on several buildings is allowed. Then each element with
a `building` gets the identity "<building> <name>" (`project.qualified_names`)
for files, `--only` and FreeCAD, while its print page shows the plain name.
The GUI tree always shows "<building> <name>": that is display only, not the
identity.

**In FreeCAD**: run the macro, work in Top view (numpad 2), double-click an
element's Level to draw into it, double-click the document root when done. Image
planes are click-through (`Selectable = False`); toggle them with Space.

## Rules that are easy to break

- The FreeCAD macro must stay safe to re-run: objects are found by the hidden
  `C2SKey` and updated in place. Never delete a Level (it may hold traced work).
- Sheet positions are pinned in sections.json's `"layout"` key, so traced work
  never moves.
- `ScanArcTrim` must never recompute the whole document (it crashed FreeCAD).
- `_cadview` copies of X-ray renders use BOX plus snapping to the source greys,
  never LANCZOS (larger files); bump `CADVIEW_METHOD` (cadimage.rs) if the method changes.
- Wheel vs trackpad: the compositor's `axis_source`; only without it, the
  scroll unit (lines = wheel, points = trackpad). Never by device.
- Golden macro files and the recorded test cases change only for a
  deliberate, reviewed change.
- **No personal or client data in the repository**, ever (it will be public):
  no client names, addresses, real scans or renders of them (TestProject
  renders included), home or server paths, phone numbers other than the
  office line. `tools/check_private.py` checks every commit (hook:
  `bash tools/install_hooks.sh` once per clone) and the Flatpak build; client
  words go in `~/.config/cloud-viewer/private-words.txt`, never in git.
  Commit as `ScanArc <office@scan-arc.com>` (repository git config); a
  personal e-mail as author is refused.

## Keeping everything up to date (Claude: do this unprompted)

The user is not a programmer and relies on Claude to keep things current, safe
and credited. Explain in plain language.

- **Start of each session, before the first code change**: run
  `python3 tools/check_updates.py` (read-only). On `UPDATES AVAILABLE`,
  say in one or two sentences what is outdated and offer to update; on
  `UP TO DATE`, say nothing.
- **Libraries**: `bash tools/update.sh` updates the three `Cargo.lock`,
  rebuilds, tests, and rolls back by itself on failure. Then: Flatpak build,
  smoke test by the user, patch version bump, commit.
- **Flatpak runtime**: change `runtime-version` in the manifest AND
  `RUNTIME_VERSION` in `build-flatpak.sh` together; full build; user
  smoke-test. Never ship on an end-of-life runtime.
- Only open-source dependencies. Never hand-edit a `Cargo.lock` or
  `resources/THIRD_PARTY_LICENSES*` (generated; the Flatpak build checks
  them with `gen_licenses.py --check`). A font inside a crate needs its own
  entry in `gen_licenses.py`'s `EMBEDDED`.
- **Licence** is AGPL-3.0-or-later: never relicense to something permissive.
- **Version**: `rust-gui/Cargo.toml` and `rust-cli/Cargo.toml`, currently
  **0.81.1**, always equal (then build once without `--locked`).

## Roadmap (decided, not built)

1. Open-source on GitHub.
2. Distribution is decided: GitHub releases carry the AppImage
   (`bash packaging/appimage/build-appimage.sh`) and the `.flatpak` file,
   plus the source. No .deb/.rpm. Flathub is on hold (user's decision): it
   requires AI disclosure and a hand-written manifest (no AI in the
   manifest or the submission PR).

panoViewer (separate repo) is replaced by the Panorama View; keep it until
the user confirms the replacement works, then archive it.
