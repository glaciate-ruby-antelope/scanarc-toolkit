# Panoramas (Panorama tab, import, web export)

Taken over from panoViewer (separate repo, Tauri + three.js) in v0.73.0 and
relicensed AGPL. Code: `rust-cli/src/pano/` (no GUI), `rust-gui/src/pano.rs`
and `pano_app.rs` (the tab), `resources/web/` (the exported web page).
panoViewer's own CLAUDE.md holds the long history behind the rules below.

## Source and coordinates

- One source per project (`source::project_panoramas`): `[project]
  panoramas = "..."`, stored like a cloud path, or else the first .e57 cloud
  that holds photos (checked from the file's XML only). Without either the
  Panorama tab is empty.
- 360 jpgs (a folder of BLK360 `.jpg` + `.txt` + `SetupInfo.csv`) are a
  project of their own, never loaded with point clouds (user's rule): the
  app asks and opens them as a new project; adding a cloud to a jpg project
  asks and drops the jpgs. An `.e57` may sit with clouds (RUE: CloudCompare
  clouds + the Cyclone .e57).
- `SetupInfo.csv` is the trusted pose; the `.txt` orientation order changed
  between Cyclone versions without a marker. Never "fix" the `.txt` order.
- Station positions are in the scan's frame. `source::Frame` gives project
  coordinates (`R(-north) * (scan - origin if georeferenced)`, same as the
  renders) and LV95 (scan if georeferenced, else scan + origin). The
  georeference is decided from the stations' bounds (1 km rule).
- North (compass) is scan +Y, not the drawings' rotated +Y.

## E57 import (`cloud2section pano import`)

- Writes `<stem> (converted)/` into the project's `Panoramas/` folder (`-o`;
  without it next to the .e57, the old place): one `.cubemap.json` per
  station, `_tiles/`, `_range/*.range.npy`, then `e57_source.json` last.
  The format, `IMPORTER_VERSION` and the mtime formula must stay identical
  to panoViewer's: existing converted folders are reused, not redone.
- Bump `IMPORTER_VERSION` only when a fix makes old caches wrong.
- Tile rotation fixes (`correct_tile_rotation`: global 180 deg yaw, top and
  bottom tiles turned) came from real bugs; re-verify against real files,
  never by reasoning alone. A rotation must stay proper (det +1).
- The app converts an .e57 by itself right after the preview and before
  any render (no need to open the Panorama tab); a background render gives
  way and is queued again.
- Prints `Tiles ready: <folder>` after phase 1 (the window opens the
  panoramas, measuring waits), `Done: <folder>` at the end.

## Drawing (desktop)

- The camera is in the scan frame (yaw 0 = +Y, level), so stepping between
  stations keeps the real view direction. `pano::view` maps a world
  direction to the image: cube tiles by the pinhole formula, equirect by the
  locked viewer.js calibration. The test `matches_viewer_js` rebuilds
  three.js's chain step by step: change neither side without the other.
- One shader draws the whole view (`pano.rs`); markers, measurements and
  compass are egui shapes. A straight 3D segment is straight on screen.
- Images are decoded off the UI thread, halved if over `GL_MAX_TEXTURE_SIZE`;
  at most 4 stations stay on the graphics card.
- Wheel zooms, trackpad two-finger drag looks around, pinch zooms (same
  wheel/trackpad rule as the canvases). Drag down looks up. Space / Ctrl+Space
  step stations.
- Measuring reads `_range` (5x5 median, `measure_pixel`, identical to
  viewer.js's `measurePixelLocal`). Results: Project and LV95 boxes.
- File > Export > Export View as JPG (Ctrl+J): an egui screenshot of the view
  without the station circles, into the project's `Screenshots/YYYY-MM-DD
  NNN.jpg`. Taken one frame after the click, so the menu is not in it.
- Station > Visibility slider: 0 to 30 m, the top end means all.
- The panel has no Export buttons, station arrows, station name (shown on the photo) or Change button (in the menu): menus and Space only. "Open panoramas ..." shows only while there are none.
- The Plan tab does not show the stations (user's wish: they cluttered the plan).
- Measure results: the distance first; for a point its altitude (only when
  known: `Frame::altitude`, web `__LOCAL_ZERO__.altKnown`) and always its
  signed height from the local zero. Then Project and LV95 folded
  (desktop: CollapsingHeader; web: `<details>`). The web page shows LV95
  only when the export knew the georeference (local zero away from 0/0).
- Window self-test: `bash tools/headless_selftest.sh project.toml out.png
  [yaw,pitch,fov[,station]]` (hidden mutter; also works with a locked
  screen). Never a plain `dbus-run-session`: its own document portal
  unmounts `/run/user/<uid>/doc` on exit and every Flatpak app then fails
  to start. Saves the window after ~10 s even if the panoramas never open.
- The window always uses OpenGL (`renderer: Glow` in main.rs): a `cargo test`
  build also compiles wgpu in (kittest), which eframe would prefer, and the
  view would then draw nothing. kittest tests use wgpu: no view there.

## Web export (`cloud2section export web project.toml --code 001`)

- Writes `<files>/Web/YYYY-MM-DD_<code>/` (or `-o DIR`; old layout: beside
  the TOML), uploaded as is, and the client's login PDF beside it, never
  inside (it holds the password, chmod 600).
- The page looks like the app's Panorama tab: one panel (Station with < >,
  Measure, Export), no list of scans, the station name at the top left.
  The local-zero box is hidden in exports (the zero is fixed).
- The measure tools are icons without words, tooltips only (crosshair,
  vertical and horizontal dimension line, bin for Clear): inline SVG here,
  the same lines in pano.rs `icon_button`. Change both together.
- The north sign (dark disc, red and white needle, no letter) is the same on
  the Plan, the Panorama and the web page: `style::north_sign` and
  `#compass`. The print pages keep their own.
- Languages: English, German, French, Italian, from the browser's language
  (`navigator.languages`, English otherwise); `?lang=de` in the address
  forces one. All words are in `I18N` in index.html (elements carry
  `data-i18n`, `data-i18n-title`, `data-i18n-aria`); viewer.js uses its
  `t()`. Add a word to all four languages at once.
- The login PDF has the client (project owner name and address lines) at
  the top left and the office's letterhead at the top right, same font, in
  the office's `language` (en/de/fr/it, `login_pdf::texts`).
- Always password-protected: `.htpasswd` (`{SHA}`) + `.htaccess` with the
  office's absolute `[office.web] server_path`; URL from `url`, login from
  `user`. Missing hosting refuses the export before anything is written.
  The page's corner link is the office's `website` (none: no link).
- The code may only hold letters, digits, - and _ (it ends up in paths and
  a URL).
- Positions are shifted to LV95 when known, and `window.__LOCAL_ZERO__`
  gets the project origin plus `north`, so the page's "Local" box shows
  project coordinates.
- The page (`resources/web`) is plain scripts, no ES modules: browsers block
  modules over `file://`. three.js r160 is the last version with a classic
  build. The bundle must be served over HTTP(S).
- The export removes all comments from index.html and viewer.js
  (`pano::strip_comments`); the sources keep theirs. three.js is copied
  unchanged: its MIT licence needs the notice at the top.
- Range data travels as 8-bit RGBA PNGs (R high byte, G low byte): a browser
  canvas only reads 8 bits per channel.
