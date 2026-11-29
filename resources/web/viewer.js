// PanoViewer three.js scene.
//
// Renders the current BLK360 equirectangular panorama on the inside of a sphere,
// with the camera at its centre, and overlays the OTHER setups as flat circular
// markers positioned in 3D (camera-facing sprites, sized by distance). Clicking a
// marker (or calling nav()/loadPano() from the desktop host) travels to it.

// THREE is a global, set by the classic (non-module) three.js build loaded
// via <script src="three.js"> before this file -- see index.html. Not an ES
// module: real browsers block module script/import loading over file://
// (confirmed: Firefox throws "error loading dynamically imported module"),
// which would break opening an exported bundle by double-clicking index.html.

// ---------------------------------------------------------------------------
// Calibration constants (tune during verification against the sample dataset).
//
// The project coordinate frame is Z-up. The panorama image is captured in the
// scanner's oriented frame, so a marker's screen direction = the offset to that
// setup, rotated into the current scanner's local frame. YAW_OFFSET aligns the
// image's centre column with the scanner's reference azimuth; flip the signs if
// markers appear mirrored or upside down.
const PANO_RADIUS = 500;       // texture sphere radius (scene units)

// Calibration of how the scanner pose maps to the panorama image. These are the
// values to lock in once aligned; the live calibration keys below mutate them.
//   inverse : true  -> quaternion is local->world (use its conjugate)
//   azSign  : -1     -> mirror the azimuth handedness of the equirectangular image
//   yawDeg  : constant heading offset (image-centre vs scanner reference axis)
const calib = { inverse: true, azSign: 1, yawDeg: 90 };
const CALIBRATE = false;       // set true to re-enable the on-screen calibration HUD
const PAN_STEP = 0.05;         // radians per keydown for arrow-key look panning
                                // (relies on native OS key-repeat, no rAF loop)
// Markers are drawn at a constant display distance so they never engulf the
// camera; "farther away -> smaller" is encoded directly in the sphere radius
// (radius shrinks with the real distance to that setup, in metres).
const MARKER_DISPLAY_DIST = 80;
const MARKER_REF_DIST = 4.0;   // metres at which a marker has its base radius
const MARKER_BASE_RADIUS = 2.6;
const MARKER_MIN_RADIUS = 0.8;
const MARKER_MAX_RADIUS = 6.0;
const MARKER_COLOR = 0x33aaff;
const MARKER_HOVER_COLOR = 0xffcc33;
const MARKER_OPACITY = 0.5;
const MARKER_HOVER_OPACITY = 0.9;
// ---------------------------------------------------------------------------

const canvas = document.getElementById("c");
const hud = document.getElementById("hud");
const hint = document.getElementById("hint");
const listEl = document.getElementById("list");
const slider = document.getElementById("distSlider");
const distLabel = document.getElementById("distLabel");
const sidebar = document.getElementById("sidebar");
const resizer = document.getElementById("resizer");
const menuToggle = document.getElementById("menuToggle");
const backdrop = document.getElementById("backdrop");

// --- List / Tools tabs -------------------------------------------------------
const tabPanoramas = document.getElementById("tabPanoramas");
const tabTools = document.getElementById("tabTools");
const panoramasTab = document.getElementById("panoramasTab");
const toolsTab = document.getElementById("toolsTab");

function switchTab(name) {
  const toTools = name === "tools";
  tabTools.classList.toggle("active", toTools);
  tabPanoramas.classList.toggle("active", !toTools);
  toolsTab.classList.toggle("active", toTools);
  panoramasTab.classList.toggle("active", !toTools);
}
tabPanoramas.addEventListener("click", () => switchTab("panoramas"));
tabTools.addEventListener("click", () => switchTab("tools"));

// --- Measurement (point-and-click elevation lookup) --------------------------
// Two possible data sources, tried in order by queryMeasurement below:
//  1. The desktop app (rust/app, Tauri): invoke("measure_pixel") reads the
//     project's `_range/*.range.npy` point-cloud-derived data in Rust.
//  2. A per-station range PNG shipped inside a static web export (see
//     rust/core/src/web_export.rs) -- decoded and looked up entirely
//     client-side (measurePixelLocal below). Not present for a plain jpg/txt
//     export (no point cloud, no range data was ever built for it) or for a
//     station the exporter's project didn't have elevation data for.
// If neither is available, every query cleanly answers "no data" instead of
// throwing.
//
// `window.__TAURI__` exists only in the desktop app (withGlobalTauri), so a
// static export never takes the TAURI branches in this file.
const TAURI = (window.__TAURI__ && window.__TAURI__.core) || null;

// Mirrors rust/core/src/measure.rs's measure_pixel exactly (median window, column wrap,
// no row wrap) -- verified against it directly (2000+ random + edge-case
// (u,v) samples against a real range image, 0 mismatches to floating-point
// precision) before being kept, since a silent divergence here would mean
// a wrong measurement with no way to tell from the UI alone.
function measurePixelLocal(data, w, h, u, v, stationPos) {
  const col = Math.trunc(Math.min(Math.max(u, 0), 0.999999) * w);
  const row = Math.trunc(Math.min(Math.max(v, 0), 0.999999) * h);
  const half = 2; // matches measure.rs's WINDOW = 5
  const rowLo = Math.max(0, row - half);
  const rowHi = Math.min(h, row + half + 1);
  const valid = [];
  for (let r = rowLo; r < rowHi; r++) {
    for (let dc = -half; dc <= half; dc++) {
      const c = ((col + dc) % w + w) % w; // azimuth wraps at the equirect seam
      const val = data[r * w + c];
      if (val > 0) valid.push(val);
    }
  }
  if (valid.length === 0) return null;
  valid.sort((a, b) => a - b); // even count: average the two middle values (as measure.rs does)
  const mid = valid.length >> 1;
  const median = valid.length % 2 ? valid[mid] : (valid[mid - 1] + valid[mid]) / 2;
  const rangeM = median / 1000.0;

  const az = (EQUIRECT_U0 - u) * 2 * Math.PI;
  const el = (0.5 - v) * Math.PI;
  const cosEl = Math.cos(el);
  return {
    x: stationPos[0] + cosEl * Math.cos(az) * rangeM,
    y: stationPos[1] + cosEl * Math.sin(az) * rangeM,
    z: stationPos[2] + Math.sin(el) * rangeM,
  };
}

// Decodes a station's range PNG back into the original uint16 array (R =
// high byte, G = low byte, A = 255, no color management -- see
// web_export.rs's range_png) -- verified byte-exact against the source .npy
// in Chromium before this format was kept.
// drawImage runs at native resolution with imageSmoothingEnabled off, so no
// resampling ever touches the encoded values.
function decodeRangePNG(url, onReady) {
  const img = new Image();
  img.onload = () => {
    const cv = document.createElement("canvas");
    cv.width = img.naturalWidth;
    cv.height = img.naturalHeight;
    const ctx = cv.getContext("2d");
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(img, 0, 0);
    const w = cv.width, h = cv.height;
    const px = ctx.getImageData(0, 0, w, h).data;
    const data = new Uint16Array(w * h);
    for (let i = 0, j = 0; i < data.length; i++, j += 4) {
      data[i] = (px[j] << 8) | px[j + 1];
    }
    onReady({ data, width: w, height: h });
  };
  img.onerror = () => onReady(null);
  img.src = url;
}

// Small LRU of decoded range arrays (Promise-valued, so a second click
// before the first decode finishes reuses the in-flight load instead of
// starting a duplicate one) -- same insertion-order-bump pattern as
// textureCache/trimCache, bounded so a long browsing session across a
// large multi-station export doesn't grow this unboundedly (each decoded
// array is ~1MB at the current RANGE_WIDTH x RANGE_HEIGHT).
const MAX_RANGE_CACHE = 12;
const rangeDataCache = new Map(); // pano name -> Promise<{data,width,height}|null>
function getRangeData(pano) {
  if (!pano.range) return Promise.resolve(null);
  if (rangeDataCache.has(pano.name)) {
    const p = rangeDataCache.get(pano.name);
    rangeDataCache.delete(pano.name);
    rangeDataCache.set(pano.name, p); // bump to most-recently-used
    return p;
  }
  const p = new Promise((resolve) => decodeRangePNG(pano.range, resolve));
  rangeDataCache.set(pano.name, p);
  if (rangeDataCache.size > MAX_RANGE_CACHE) {
    rangeDataCache.delete(rangeDataCache.keys().next().value);
  }
  return p;
}

// Unifies both measurement data sources behind one callback-style call, so
// handleMeasureClick doesn't need to know which one (if either) answered.
function queryMeasurement(u, v, cb) {
  const pano = panos[current];
  if (TAURI) {
    TAURI.invoke("measure_pixel", { stationName: pano.name, u, v }).then(cb, () => cb(null));
    return;
  }
  getRangeData(pano).then((rd) => {
    cb(rd ? measurePixelLocal(rd.data, rd.width, rd.height, u, v, pano.pos) : null);
  });
}

const measurePointBtn = document.getElementById("measurePointBtn");
const measureHeightBtn = document.getElementById("measureHeightBtn");
const measureHorizontalBtn = document.getElementById("measureHorizontalBtn");
const measureClearBtn = document.getElementById("measureClearBtn");
const exportViewBtn = document.getElementById("exportViewBtn");
const measureReadout = document.getElementById("measureReadout");
const toolsProcessingMsg = document.getElementById("toolsProcessingMsg");

// Called from the desktop host (rust/app) -- true once an e57
// project is fully navigable (native tiles always are, immediately) *and*
// its elevation data has finished building in the background; false while
// that background scan is still running, since every measurement query
// would otherwise just come back "no data" rather than a real answer.
// Not used at all for a plain jpg/txt project or an already-fully-cached
// e57 one -- the host enables unconditionally there.
function setToolsEnabled(enabled) {
  for (const btn of [measurePointBtn, measureHeightBtn, measureHorizontalBtn, measureClearBtn]) {
    btn.disabled = !enabled;
  }
  toolsProcessingMsg.hidden = enabled;
  if (enabled) return;
  // Disabling mid-session (switching between projects while a previous
  // one's scan is still running) shouldn't leave stale armed-tool state
  // or overlays behind.
  measureMode = null;
  measureFirstPoint = null;
  clearMeasureVisuals();
  clearResultBoxes();
  measurePointBtn.classList.remove("active");
  measureHeightBtn.classList.remove("active");
  measureHorizontalBtn.classList.remove("active");
  canvas.classList.remove("measuring");
  showMeasureReadout("Pick a tool, then click the panorama.");
}
window.setToolsEnabled = setToolsEnabled;

// Desktop app: the WebKit page menu (Back/Forward/Reload/View source...) is
// meaningless here, and Reload would wipe the pushed panorama list. Keep it
// only where editing actions are useful (text inputs).
if (TAURI) {
  document.addEventListener("contextmenu", (e) => {
    const t = e.target;
    const editable = t && (t.isContentEditable || /^(INPUT|TEXTAREA)$/.test(t.tagName));
    if (!editable) e.preventDefault();
  });
}

let measureMode = null;       // null | "point" | "height" | "horizontal"
let measureFirstPoint = null; // {x,y,z} from the height/horizontal tool's
                               // first click -- kept in the absolute project
                               // frame, so it survives navigating to a
                               // different pano before the second click
                               // (see CLAUDE.md).

// --- Local zero (LV95/CH1903+ E,N,altitude) -----------------------------
// Optional reference point; when set, measurement readouts also show local
// coordinates (absolute - zero) alongside the absolute ones.
//
// Desktop app: user-entered, persisted per-machine in localStorage -- this
// is the desktop app's own webview, not a published page.
//
// Static web export: there's no desktop app/localStorage session behind a
// page a random visitor opens, and letting them type in arbitrary LV95
// coordinates would just produce meaningless "local" numbers -- so a static
// export never exposes editable local-zero controls at all. Instead
// the export bakes in whatever local zero was set on the exporting machine
// at export time (window.__LOCAL_ZERO__, read by the desktop app's
// Export > Web via window.__getLocalZero below), fixed and read-only, or
// omits the whole box if none was set.
const IS_STATIC_EXPORT = typeof window.__PANOS__ !== "undefined";

// ScanArc branding: only meaningful on a hosted/shared static export -- the
// desktop app has no reason to advertise scan-arc.com to whoever's using it.
if (IS_STATIC_EXPORT) {
  const brand = document.getElementById("brand");
  if (brand) brand.hidden = false;
}

const LOCAL_ZERO_KEY = "panoviewer_local_zero";
let localZero = null; // {e, n, alt} in the same LV95-style frame as the data
const zeroBox = document.getElementById("zeroBox");
const zeroEditControls = document.getElementById("zeroEditControls");

if (IS_STATIC_EXPORT) {
  if (window.__LOCAL_ZERO__) {
    localZero = window.__LOCAL_ZERO__;
  } else {
    zeroBox.hidden = true;
  }
  zeroEditControls.hidden = true;
} else {
  try {
    const saved = localStorage.getItem(LOCAL_ZERO_KEY);
    if (saved) localZero = JSON.parse(saved);
  } catch (err) { /* localStorage unavailable (e.g. private mode) -- fine, just no persistence */ }
}

// Exposes the desktop app's current local zero to Export > Web so an
// export can bake it in fixed -- see above.
window.__getLocalZero = () => localZero;

const zeroE = document.getElementById("zeroE");
const zeroN = document.getElementById("zeroN");
const zeroAlt = document.getElementById("zeroAlt");
const zeroSetBtn = document.getElementById("zeroSetBtn");
const zeroClearBtn = document.getElementById("zeroClearBtn");
const zeroStatus = document.getElementById("zeroStatus");

function updateZeroStatus() {
  if (!localZero) {
    zeroStatus.textContent = "No local zero set -- readouts show absolute coordinates only.";
  } else if (IS_STATIC_EXPORT) {
    zeroStatus.textContent = `Local zero (fixed for this export): E ${localZero.e}, N ${localZero.n}, Alt ${localZero.alt}`;
  } else {
    zeroStatus.textContent = `Local zero set: E ${localZero.e}, N ${localZero.n}, Alt ${localZero.alt}`;
  }
}
if (localZero && !IS_STATIC_EXPORT) {
  zeroE.value = localZero.e;
  zeroN.value = localZero.n;
  zeroAlt.value = localZero.alt;
}
updateZeroStatus();

// Swiss coordinates are conventionally written with apostrophe thousands
// separators (e.g. "2'801'682.16") -- strip those (and stray spaces) before
// parsing, or a pasted realistic-looking value would silently parse as just
// its first digit group.
function parseCoord(text) {
  return parseFloat(text.replace(/['\s]/g, ""));
}

// Pasting a whole coordinate triple ("2730560.017,1182470.555,811.154", as
// copied from CloudCompare/Cyclone) into any of the three fields fills E, N
// and Alt. Separators: comma, semicolon, tab or newline; plain spaces only
// when there is none of those (spaces can't be thousands separators then).
// Exactly three values are required, so a single value with a decimal comma
// ("2730560,017") still pastes normally.
function splitCoordTriple(text) {
  const t = text.trim();
  let parts = t.split(/[,;\t\r\n]+/).map((x) => x.trim()).filter(Boolean);
  if (parts.length === 1) {
    // "2 730 560.017" is one number with space thousands separators, not three.
    if (/^[-+]?\d{1,3}( \d{3})+(\.\d*)?$/.test(t)) return null;
    parts = t.split(/\s+/).filter(Boolean);
  }
  if (parts.length !== 3 || !parts.every((x) => Number.isFinite(parseCoord(x)))) return null;
  return parts;
}
for (const input of [zeroE, zeroN, zeroAlt]) {
  input.addEventListener("paste", (e) => {
    const parts = splitCoordTriple((e.clipboardData || window.clipboardData).getData("text") || "");
    if (!parts) return; // ordinary single-value paste
    e.preventDefault();
    [zeroE.value, zeroN.value, zeroAlt.value] = parts;
    zeroStatus.textContent = "Pasted E, N and Alt -- click Set to use them.";
  });
}
window.__splitCoordTriple = splitCoordTriple; // for the self-test

zeroSetBtn.addEventListener("click", () => {
  const e = parseCoord(zeroE.value), n = parseCoord(zeroN.value), alt = parseCoord(zeroAlt.value);
  if (!Number.isFinite(e) || !Number.isFinite(n) || !Number.isFinite(alt)) {
    zeroStatus.textContent = "Enter numeric E, N and Altitude values.";
    return;
  }
  localZero = { e, n, alt };
  try { localStorage.setItem(LOCAL_ZERO_KEY, JSON.stringify(localZero)); } catch (err) { /* ignore */ }
  updateZeroStatus();
});
zeroClearBtn.addEventListener("click", () => {
  localZero = null;
  try { localStorage.removeItem(LOCAL_ZERO_KEY); } catch (err) { /* ignore */ }
  zeroE.value = zeroN.value = zeroAlt.value = "";
  updateZeroStatus();
});

// The measured distance shows first (measureExtra); project and LV95
// coordinates follow in two separate folded boxes (<details>), each
// coordinate on its own line, so the two systems are never one mixed list.
const localResultBox = document.getElementById("localResultBox");
const globalResultBox = document.getElementById("globalResultBox");
const localRows = document.getElementById("localRows");
const globalRows = document.getElementById("globalRows");
const measureExtra = document.getElementById("measureExtra");

function addRow(container, text) {
  const div = document.createElement("div");
  div.className = "coordRow";
  div.textContent = text;
  container.appendChild(div);
}

function addPointLabel(container, text) {
  const div = document.createElement("div");
  div.className = "pointLabel";
  div.textContent = text;
  container.appendChild(div);
}

function clearResultBoxes() {
  localRows.replaceChildren();
  globalRows.replaceChildren();
  measureExtra.textContent = "";
  localResultBox.hidden = true;
  globalResultBox.hidden = true;
}

// points: [{label: string|null, abs: {x,y,z}}] -- label distinguishes
// Point A / Point B for the height tool; null for the single-point tool.
function showResultBoxes(points) {
  clearResultBoxes();
  // Positions are LV95 only when the export knew the georeference (it then
  // fixes a local zero away from 0/0); otherwise they are already project
  // coordinates and there is no LV95 box.
  const zero = localZero || { e: 0, n: 0, alt: 0, north: 0 };
  const hasLv95 = !!localZero && (localZero.e !== 0 || localZero.n !== 0);
  localResultBox.hidden = false;
  globalResultBox.hidden = !hasLv95;
  for (const { label, abs } of points) {
    if (label) addPointLabel(localRows, label);
    // Project coordinates: Cloud Viewer's export adds `north` (degrees
    // clockwise from project +Y), the drawings' rotation.
    const r = -(zero.north || 0) * Math.PI / 180;
    const dx = abs.x - zero.e, dy = abs.y - zero.n;
    addRow(localRows, `E: ${(Math.cos(r) * dx - Math.sin(r) * dy).toFixed(3)}`);
    addRow(localRows, `N: ${(Math.sin(r) * dx + Math.cos(r) * dy).toFixed(3)}`);
    addRow(localRows, `Z: ${(abs.z - zero.alt).toFixed(3)}`);
    if (!hasLv95) continue;
    if (label) addPointLabel(globalRows, label);
    addRow(globalRows, `E: ${abs.x.toFixed(3)}`);
    addRow(globalRows, `N: ${abs.y.toFixed(3)}`);
    addRow(globalRows, `Z: ${abs.z.toFixed(3)}`);
  }
}

// The headline: what was measured, then the distance in large type.
function showDistance(what, metres) {
  measureExtra.replaceChildren();
  measureExtra.append(what);
  const v = document.createElement("span");
  v.className = "value";
  v.textContent = `${metres.toFixed(2)} m`;
  measureExtra.appendChild(v);
}

function showMeasureReadout(text) {
  measureReadout.textContent = text;
}

function setMeasureMode(mode) {
  measureMode = measureMode === mode ? null : mode;
  measureFirstPoint = null;
  measurePointBtn.classList.toggle("active", measureMode === "point");
  measureHeightBtn.classList.toggle("active", measureMode === "height");
  measureHorizontalBtn.classList.toggle("active", measureMode === "horizontal");
  canvas.classList.toggle("measuring", !!measureMode);
  clearMeasureVisuals();
  clearResultBoxes();
  if (measureMode === "point") {
    showMeasureReadout("Click the panorama to measure a point.");
  } else if (measureMode === "height") {
    showMeasureReadout("Click one point, then a second (e.g. floor, then ceiling).");
  } else if (measureMode === "horizontal") {
    showMeasureReadout("Click one point, then a second (e.g. two wall corners).");
  } else {
    showMeasureReadout("Pick a tool, then click the panorama.");
  }
}
measurePointBtn.addEventListener("click", () => setMeasureMode("point"));
measureHeightBtn.addEventListener("click", () => setMeasureMode("height"));
measureHorizontalBtn.addEventListener("click", () => setMeasureMode("horizontal"));
measureClearBtn.addEventListener("click", () => {
  measureFirstPoint = null;
  clearMeasureVisuals();
  clearResultBoxes();
  showMeasureReadout(measureMode ? "Click the panorama…" : "Pick a tool, then click the panorama.");
});

// Best-effort client-side "YYYY-MM-DD NNN.jpg" name -- only ever the name
// actually used for a plain-browser/static-export download (and even then
// only within one browser's own localStorage). The desktop app never uses
// it: exportCurrentView hands the bytes to the host (save_view_image), which
// picks the number from what's actually on disk -- the only way to keep the
// sequence collision-free across separate app sessions.
function suggestedExportFilename() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const dateStr = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  let seq = 1;
  try {
    const key = "panoviewer_export_seq_" + dateStr;
    seq = parseInt(localStorage.getItem(key) || "0", 10) + 1;
    localStorage.setItem(key, String(seq));
  } catch (e) {
    // Private window / blocked storage -- fall back to always "001".
  }
  return `${dateStr} ${String(seq).padStart(3, "0")}.jpg`;
}

// Exports exactly what's on screen -- the current camera framing (zoom via
// camera.fov, aspect via the canvas's own current size) is already baked
// into the rendered frame, so no separate "capture" render path/resolution
// is needed. renderer.render() + canvas.toBlob() in direct succession reads
// back the just-drawn framebuffer before anything else can touch it (the
// standard three.js screenshot technique -- no preserveDrawingBuffer
// needed, since the read happens synchronously at the toBlob() call, not
// on some later frame).
function exportCurrentView() {
  if (current < 0) return;
  // Nav markers (the blue other-station circles) are real scene sprites,
  // not a DOM overlay like the HUD/compass, so a plain render would bake
  // them into the exported photo -- by request, hide them for this one
  // capture only. Each sprite's own current .visible (set elsewhere by the
  // distance slider/hover state) is saved and restored right after, since
  // the pixel readback below happens synchronously at the toBlob() call
  // (see the comment above), not on some later frame.
  const prevVisible = markers.map((m) => m.visible);
  markers.forEach((m) => { m.visible = false; });
  renderer.render(scene, camera);
  canvas.toBlob((blob) => {
    if (!blob) return;
    if (TAURI) {
      // WebKitGTK has no download handling to intercept, so hand the bytes
      // straight to the host, which picks the folder and the sequence number.
      blob.arrayBuffer()
        .then((buf) => TAURI.invoke("save_view_image", new Uint8Array(buf)))
        .then((path) => showMeasureReadout("Saved view image to " + path))
        .catch((err) => showMeasureReadout("Failed to save view image: " + err));
      return;
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = suggestedExportFilename();
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }, "image/jpeg", 0.92);
  markers.forEach((m, i) => { m.visible = prevVisible[i]; });
  requestRender();
}
exportViewBtn.addEventListener("click", exportCurrentView);

function handleMeasureClick(e) {
  if (current < 0) return;
  const isNative = !!panos[current].tiles;
  if (!isNative && !panoMesh) return;
  if (isNative && panoTileMeshes.length === 0) return;
  setPointerFromEvent(e);
  raycaster.setFromCamera(pointer, camera);

  let u, v;
  if (isNative) {
    const hit = raycaster.intersectObjects(panoTileMeshes, false)[0];
    if (!hit) return;
    // Range images are still indexed by the same world-frame az/el (u,v) as
    // the equirect path (build_range_images never looks at tile
    // geometry at all -- see rust/core/src/e57_import.rs) -- so rather than reading a
    // per-tile pixel, just convert the raycaster's own ray direction
    // (already in the same absolute world frame the tiles/markers use,
    // via the same worldToThree with no wrapper rotation) straight to
    // (u,v) with the same formula as e57_import.rs's equirect_uv.
    const d = raycaster.ray.direction;
    const wx = d.x, wy = -d.z, wz = d.y;  // inverse of worldToThree(x,y,z)=(x,z,-y)
    const az = Math.atan2(wy, wx);
    const el = Math.asin(THREE.MathUtils.clamp(wz, -1, 1));
    u = (((EQUIRECT_U0 - az / (2 * Math.PI)) % 1) + 1) % 1;
    v = 0.5 - el / Math.PI;
  } else {
    const hit = raycaster.intersectObject(panoMesh, false)[0];
    if (!hit || !hit.uv) return;
    // hit.uv is the sphere geometry's own UV, which does NOT go through the
    // texture's flipY -- three.js's default (flipY=true, never overridden
    // here) flips the *displayed* image vertically relative to the raw file,
    // so hit.uv.y and the v the range image uses are
    // exact opposites (confirmed empirically: pitching up by a known angle
    // and reading hit.uv.y at screen centre gives 1-v to 3 decimal places).
    // U has no such flip -- flipY only reverses rows, never columns.
    u = hit.uv.x;
    v = 1 - hit.uv.y;
  }
  if (!TAURI && !panos[current].range) {
    showMeasureReadout("This export doesn't include elevation data for this station.");
    return;
  }
  queryMeasurement(u, v, (result) => {
    if (!result) {
      clearResultBoxes();
      showMeasureReadout("No elevation data at that point.");
      return;
    }
    if (measureMode === "point") {
      clearMeasureVisuals();
      addMeasurePoint(result);
      showMeasureReadout("");
      showResultBoxes([{ label: null, abs: result }]);
    } else if (measureMode === "height" || measureMode === "horizontal") {
      if (!measureFirstPoint) {
        clearMeasureVisuals();
        measureFirstPoint = result;
        addMeasurePoint(result);
        showMeasureReadout("Click a second point…");
        showResultBoxes([{ label: "Point A", abs: result }]);
      } else {
        addMeasurePoint(result);
        addMeasureLine(measureFirstPoint, result);
        showMeasureReadout("");
        showResultBoxes([
          { label: "Point A", abs: measureFirstPoint },
          { label: "Point B", abs: result },
        ]);
        if (measureMode === "height") {
          const dz = Math.abs(result.z - measureFirstPoint.z);
          showDistance("Height difference", dz);
        } else {
          // Same L-shaped line as the height tool (addMeasureLine's
          // horizontal leg already runs at Point A's elevation from A over
          // to B's (X,Y) position -- its length is exactly the horizontal
          // distance), just reporting that leg's length as the headline
          // number instead of the vertical leg's.
          const dh = Math.hypot(result.x - measureFirstPoint.x, result.y - measureFirstPoint.y);
          showDistance("Horizontal distance", dh);
        }
        measureFirstPoint = null; // ready for a new pair
      }
    }
  });
}

// A soft-edged white disc texture, tinted per-marker via material.color.
const circleTexture = (() => {
  const size = 128;
  const cv = document.createElement("canvas");
  cv.width = cv.height = size;
  const ctx = cv.getContext("2d");
  const r = size / 2;
  ctx.beginPath();
  ctx.arc(r, r, r - 4, 0, Math.PI * 2);
  ctx.fillStyle = "#fff";
  ctx.fill();
  const tex = new THREE.CanvasTexture(cv);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
})();

// A fine ring + crosshair ticks + a tiny centre dot, tinted per-marker via
// material.color -- the same visual language survey/CAD tools use for a
// picked point (as opposed to circleTexture's solid disc, which reads as
// an area). The ticks stop short of the ring and resume past it, leaving
// the centre dot -- the actual coordinate -- unambiguous and uncluttered.
//
// Drawn twice: a near-black halo pass first (wider stroke/dot), then the
// real (white, later tinted) crosshair on top, thinner -- by request, a
// single thin white line all but disappeared against light or
// similarly-toned photo content. material.color multiplies this texture,
// and near-black stays near-black under any tint (0 * x ~= 0), so the halo
// reads as a neutral dark outline regardless of the marker's tint colour,
// while the inner line still picks up that colour as before.
const measureMarkerTexture = (() => {
  const size = 128;
  const cv = document.createElement("canvas");
  cv.width = cv.height = size;
  const ctx = cv.getContext("2d");
  const cx = size / 2, cy = size / 2;
  const ringR = size * 0.28;
  const tickIn = ringR + size * 0.08;
  const tickOut = size * 0.46;
  const dotR = size * 0.045;

  function drawCrosshair(strokeStyle, fillStyle, lineWidth, dotRadius) {
    ctx.strokeStyle = strokeStyle;
    ctx.fillStyle = fillStyle;
    ctx.lineWidth = lineWidth;
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.arc(cx, cy, ringR, 0, Math.PI * 2);
    ctx.stroke();
    for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      ctx.beginPath();
      ctx.moveTo(cx + dx * tickIn, cy + dy * tickIn);
      ctx.lineTo(cx + dx * tickOut, cy + dy * tickOut);
      ctx.stroke();
    }
    ctx.beginPath();
    ctx.arc(cx, cy, dotRadius, 0, Math.PI * 2);
    ctx.fill();
  }

  drawCrosshair("rgba(0,0,0,0.85)", "rgba(0,0,0,0.85)", size * 0.09, dotR + size * 0.018);
  drawCrosshair("#fff", "#fff", size * 0.045, dotR);
  const tex = new THREE.CanvasTexture(cv);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
})();

// WebGL context creation can throw or return null on devices/browsers with no
// (or blocklisted) WebGL support -- without this, that exception aborted the
// rest of this script silently, leaving window.setPanos/loadPano undefined
// and index.html's bootstrap stuck forever with no visible error (reported on
// Android Firefox: password prompt succeeds, then the page just hangs).
let renderer;
try {
  renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
} catch (err) {
  // showFatalError (defined in index.html's inline bootstrap script, which
  // runs before this file loads) is a plain global at this point -- and
  // "first message wins", so this specific message pre-empts the generic
  // ones index.html's own onerror/onload-guard would otherwise show.
  showFatalError("This browser/device can't create a WebGL context (" +
    ((err && err.message) || err) + ").\nTry a different browser or enable " +
    "hardware acceleration.");
  throw err;
}
// Cap the backing-store resolution: an uncapped devicePixelRatio (commonly
// 2-3.5 on phones) multiplies framebuffer memory well past what mobile GPUs
// comfortably allocate for a full-screen canvas.
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));

// Mobile GPUs commonly cap MAX_TEXTURE_SIZE at 4096 (sometimes lower); the
// panorama JPEGs are 8192 wide. Uploading past the cap doesn't throw -- it
// silently produces a corrupt/blank texture -- so oversized images are
// downscaled to fit (see getTexture) rather than uploaded as-is.
const gl = renderer.getContext();
const maxTextureSize = gl.getParameter(gl.MAX_TEXTURE_SIZE);

canvas.addEventListener("webglcontextlost", (e) => {
  e.preventDefault();
  hint.textContent = "Graphics context was lost (often low GPU memory on " +
    "this device).\nReload the page to try again.";
  hint.style.display = "";
}, false);
canvas.addEventListener("webglcontextrestored", () => {
  hint.style.display = "none";
  if (current >= 0) requestRender();
});

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(75, 1, 0.1, PANO_RADIUS * 4);

// State.
let panos = [];          // [{name, url, pos:[x,y,z], quat:[w,x,y,z], tiles}]
let current = -1;
let panoMesh = null;         // current texture sphere (equirect jpg panos only)
let panoTileMeshes = [];     // current station's 6 plane meshes (native cubemap panos only)
const markers = [];      // marker sprites for other setups
let maxMarkerDist = 1;   // farthest marker in the current view (for the slider)
const listItems = [];    // sidebar <div> per panorama
const loader = new THREE.TextureLoader();
let renderScheduled = false;  // on-demand render flag (see requestRender)

// Decoded panorama textures kept around so revisits are instant. Insertion order
// is the LRU order; the current pano's texture(s) are never evicted while in use.
// Sized for native cubemap panos (6 tiles/station -- equirect jpg panos only
// ever need 1 slot each) plus both preloaded neighbours: 6*3 = 18, rounded up.
const MAX_TEXTURE_CACHE = 24;
const textureCache = new Map();  // url -> THREE.Texture

// Native cubemap tiles (see e57_import.rs / panorama.rs's TileRef):
// each tile's pose is already fully corrected and expressed directly in the
// project's absolute (Z-up) world frame -- no per-source calibration, no
// equirect (u,v) convention, no `calib`/yawDeg wrapper. Both the tile planes
// (buildTileMesh) and markers (buildMarkers) for a native pano use plain
// `worldToThree` with nothing else, which is what makes this simpler than
// the equirect path: there is no synthetic canonical orientation to
// keep in sync between the photo and the markers, because both read the
// same real, known geometry directly.
const EQUIRECT_U0 = 0.75;  // must match measure.rs's U0 exactly
const TILE_RENDER_DIST = 200;  // scene units from camera to each tile plane

function tileWorldAxes(tile) {
  const q = tile.rotation;  // [w, x, y, z], local->world
  const worldQuat = new THREE.Quaternion(q[1], q[2], q[3], q[0]);
  return {
    x: new THREE.Vector3(1, 0, 0).applyQuaternion(worldQuat),
    y: new THREE.Vector3(0, 1, 0).applyQuaternion(worldQuat),
    z: new THREE.Vector3(0, 0, 1).applyQuaternion(worldQuat),
  };
}

// Builds one tile as a flat plane at TILE_RENDER_DIST, sized and oriented
// directly from its pinhole intrinsics/pose -- since the camera always sits
// at the shared optical centre, this is an exact reconstruction, not an
// approximation (see rust/core/src/e57_import.rs). Confirmed empirically
// against a real tile (station 1's "Via Principale" sign) that:
//  - orienting the plane via `makeBasis(threeX, threeY, threeZ)` (no further
//    adjustment) puts it in the right place, right way up;
//  - the texture still comes out horizontally mirrored unless flipped
//    (repeat.x=-1/offset.x=1) -- local +X, per the validated pixel formula
//    in the e57 importer (`u = ppx - (local.x/local.z)*...`), points toward the
//    *left* of the image, opposite PlaneGeometry's default "+X = high U".
//    Flipping the texture (not the plane's basis) keeps the basis a proper
//    rotation (required for `setFromRotationMatrix`); negating a basis axis
//    instead would make it improper and silently give a wrong quaternion.
function buildTileMesh(tile, texture) {
  const axes = tileWorldAxes(tile);
  const threeX = worldToThree(axes.x.x, axes.x.y, axes.x.z);
  const threeY = worldToThree(axes.y.x, axes.y.y, axes.y.z);
  const threeZ = worldToThree(axes.z.x, axes.z.y, axes.z.z);

  const d = TILE_RENDER_DIST;
  const halfW = (tile.imageWidth / 2) * tile.pixelWidth / tile.focalLength * d;
  const halfH = (tile.imageHeight / 2) * tile.pixelHeight / tile.focalLength * d;

  texture.wrapS = THREE.RepeatWrapping;
  texture.repeat.x = -1;
  texture.offset.x = 1;

  const geo = new THREE.PlaneGeometry(halfW * 2, halfH * 2);
  const mat = new THREE.MeshBasicMaterial({ map: texture, side: THREE.DoubleSide });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.position.copy(threeZ).multiplyScalar(d);
  mesh.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(threeX, threeY, threeZ));
  return mesh;
}

function loadCubemapTiles(p) {
  return Promise.all(p.tiles.map((t) => getTexture(t.url).then((texture) => buildTileMesh(t, texture))));
}

// View orientation (look direction), driven by pointer drag.
let yaw = 0, pitch = 0;

// --- basis change: project frame (Z-up) -> three.js frame (Y-up) ------------
function worldToThree(x, y, z) {
  return new THREE.Vector3(x, z, -y);
}

// Express a world-frame offset v=[x,y,z] in the scanner's local frame using
// quaternion q=[w,x,y,z]. When calib.inverse, q is local->world so we apply its
// conjugate; otherwise q is world->local and is applied directly.
function toLocalFrame(v, q) {
  const [w, x, y, z] = q;
  const quat = calib.inverse
    ? new THREE.Quaternion(-x, -y, -z, w)  // conjugate of a unit quaternion
    : new THREE.Quaternion(x, y, z, w);
  return new THREE.Vector3(v[0], v[1], v[2]).applyQuaternion(quat);
}

// --- scene building ---------------------------------------------------------
function clearMarkers() {
  for (const m of markers) {
    scene.remove(m);
    m.material.dispose();  // sprites share one geometry — don't dispose it
  }
  markers.length = 0;
}

function buildMarkers() {
  clearMarkers();
  if (current < 0) return;
  const me = panos[current];
  if (!me.pos) return;  // current panorama has no pose -> no overlay
  const isNative = !!me.tiles;
  const qi = me.quat;
  if (!isNative && !qi) return;  // equirect with no pose -> no overlay
  const yawQ = new THREE.Quaternion().setFromAxisAngle(
    new THREE.Vector3(0, 1, 0), THREE.MathUtils.degToRad(calib.yawDeg)
  );

  for (let j = 0; j < panos.length; j++) {
    if (j === current) continue;
    const other = panos[j];
    if (!other.pos) continue;  // no pose -> not placeable as a marker
    const rel = [
      other.pos[0] - me.pos[0],
      other.pos[1] - me.pos[1],
      other.pos[2] - me.pos[2],
    ];
    const dist = Math.hypot(rel[0], rel[1], rel[2]);
    if (dist < 1e-3) continue;

    let dir;
    if (isNative) {
      // Native cubemap tiles are placed with plain worldToThree and no
      // wrapper rotation (see buildTileMesh) -- markers must land in the
      // exact same frame, so no calib/toLocalFrame/yawQ here either.
      dir = worldToThree(rel[0], rel[1], rel[2]);
    } else {
      // offset in the current scanner's local (Z-up) frame; azSign mirrors the
      // azimuth handedness; then map to three (Y-up) and apply the yaw offset.
      const local = toLocalFrame(rel, qi);
      dir = worldToThree(local.x, calib.azSign * local.y, local.z).applyQuaternion(yawQ);
    }
    dir.normalize().multiplyScalar(MARKER_DISPLAY_DIST);

    const radius = Math.max(
      MARKER_MIN_RADIUS,
      Math.min(MARKER_MAX_RADIUS, MARKER_BASE_RADIUS * MARKER_REF_DIST / dist)
    );
    const mat = new THREE.SpriteMaterial({
      map: circleTexture,
      color: MARKER_COLOR,
      transparent: true,
      opacity: MARKER_OPACITY,
      depthWrite: false,
    });
    const sprite = new THREE.Sprite(mat);
    sprite.position.copy(dir);
    sprite.scale.setScalar(radius * 2);  // diameter in scene units
    sprite.userData.index = j;
    sprite.userData.name = other.name;
    sprite.userData.dist = dist;
    scene.add(sprite);
    markers.push(sprite);
  }
  maxMarkerDist = markers.reduce((m, s) => Math.max(m, s.userData.dist), 1);
  applyDistanceFilter();
}

// Slider is an absolute distance in metres (default 10m -- see CLAUDE.md),
// not a percentage of the current pano's farthest marker: a fixed "show
// markers within 10m" reads the same regardless of which pano you're on,
// unlike a relative slider whose meaning silently changes with
// `maxMarkerDist`. The top of the range means "no limit" (show every
// marker) rather than "hide everything" -- dragging right reveals more,
// which matches the slider's own left-to-right reading better than the
// original hide-distant-first design did.
const DIST_SLIDER_MAX = 100; // slider value at/above this = unlimited
function applyDistanceFilter() {
  const val = slider.valueAsNumber;
  const unlimited = val >= DIST_SLIDER_MAX;
  const threshold = val;
  let shown = 0;
  for (const s of markers) {
    s.visible = unlimited || s.userData.dist <= threshold + 1e-6;
    if (s.visible) shown++;
  }
  distLabel.textContent =
    val <= 0
      ? "Stations hidden"
      : unlimited
        ? `All stations shown (${shown}/${markers.length})`
        : `Stations ≤ ${threshold.toFixed(0)} m  (${shown}/${markers.length})`;
  requestRender();
}

// --- Measurement 3D visuals ---------------------------------------------
// Real scene objects (not DOM overlays): a point stored as absolute XYZ is
// reprojected into the current pano's view direction using the exact same
// transform buildMarkers uses for nav markers, so a measurement mark stays
// correctly placed as you drag/orbit (a plain positioned <div> can't -- its
// screen position is only valid for the camera orientation at the moment it
// was placed) and can be correctly re-projected after navigating to a
// different pano, since it's a real absolute point, not a screen position.
const MEASURE_MARKER_COLOR = 0xffcc33;
// Smaller than the nav-marker circles by design, and a dedicated reticle
// texture rather than the solid filled disc those use (see
// measureMarkerTexture below) -- a big solid dot reads as an area, not a
// point, which felt imprecise for a tool whose whole purpose is a single
// clicked coordinate.
const MEASURE_MARKER_RADIUS = 1.3;
let measurePoints = [];   // [{point:{x,y,z}, sprite}]
let measureLineObj = null;  // {horizontal, vertical, pointA, pointB, corner}

function worldPointToSceneDir(absPoint) {
  if (current < 0) return null;
  const me = panos[current];
  if (!me.pos) return null;
  const rel = [absPoint.x - me.pos[0], absPoint.y - me.pos[1], absPoint.z - me.pos[2]];
  let dir;
  if (me.tiles) {
    // Same direct mapping as the tile planes/markers for a native pano --
    // no calib/toLocalFrame/yawQ (see buildTileMesh/buildMarkers).
    dir = worldToThree(rel[0], rel[1], rel[2]);
  } else {
    const qi = me.quat || [1, 0, 0, 0];
    const local = toLocalFrame(rel, qi);
    const yawQ = new THREE.Quaternion().setFromAxisAngle(
      new THREE.Vector3(0, 1, 0), THREE.MathUtils.degToRad(calib.yawDeg)
    );
    dir = worldToThree(local.x, calib.azSign * local.y, local.z).applyQuaternion(yawQ);
  }
  return dir.lengthSq() > 1e-12 ? dir.normalize() : null;
}

function makeMeasureSprite() {
  const mat = new THREE.SpriteMaterial({
    map: measureMarkerTexture, color: MEASURE_MARKER_COLOR, transparent: true,
    opacity: 1.0, depthWrite: false,
  });
  const sprite = new THREE.Sprite(mat);
  sprite.scale.setScalar(MEASURE_MARKER_RADIUS * 2);
  scene.add(sprite);
  return sprite;
}

function addMeasurePoint(point) {
  const sprite = makeMeasureSprite();
  measurePoints.push({ point, sprite });
  refreshMeasureVisuals();
}

// A thin cylinder, not a THREE.Line: most platforms/drivers ignore
// LineBasicMaterial's `linewidth` entirely (a long-standing WebGL/ANGLE
// restriction), silently rendering a 1px line no matter what it's set to.
// A cylinder mesh gives reliable, visible thickness everywhere. Scaled down
// to match the smaller MEASURE_MARKER_RADIUS above (same ratio as before).
const MEASURE_LINE_RADIUS = 0.26;

// One dash+gap cycle, tiled along a dashed leg's length via
// texture.repeat.y (see makeMeasureCylinder/fitCylinderBetween below) --
// a single shared texture, since only one leg of the L is ever dashed at a
// time (see addMeasureLine). Solid-filled top portion = dash, transparent
// bottom = gap; alphaTest (not just transparent blending) on the material
// keeps the cut crisp instead of soft/antialiased-looking at typical sizes.
// Dash/gap lengths are each in world units, not a proportion of a fixed
// cycle -- by request (the original ~0.28/0.22 split read as too fine to
// register as "dashed" at a glance): ~5x longer dashes, ~3x longer gaps.
const MEASURE_DASH_LEN = 1.4;  // world units of "on" per cycle
const MEASURE_DASH_GAP = 0.7;  // world units of "off" per cycle
const MEASURE_DASH_PERIOD = MEASURE_DASH_LEN + MEASURE_DASH_GAP;
const measureDashTexture = (() => {
  const w = 8, h = 64;
  const cv = document.createElement("canvas");
  cv.width = w;
  cv.height = h;
  const ctx = cv.getContext("2d");
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, 0, w, Math.round(h * (MEASURE_DASH_LEN / MEASURE_DASH_PERIOD)));
  const tex = new THREE.CanvasTexture(cv);
  tex.wrapS = THREE.ClampToEdgeWrapping;
  tex.wrapT = THREE.RepeatWrapping;
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
})();

function makeMeasureCylinder(dashed) {
  const geo = new THREE.CylinderGeometry(MEASURE_LINE_RADIUS, MEASURE_LINE_RADIUS, 1, 8, 1, true);
  const mat = dashed
    ? new THREE.MeshBasicMaterial({
        map: measureDashTexture, color: MEASURE_MARKER_COLOR, transparent: true,
        alphaTest: 0.5, depthWrite: false, side: THREE.DoubleSide,
      })
    : new THREE.MeshBasicMaterial({
        color: MEASURE_MARKER_COLOR, transparent: true, opacity: 0.85, depthWrite: false,
      });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.userData.dashed = dashed;
  scene.add(mesh);
  return mesh;
}

// A direct line between the two clicked points visually reads as "the
// distance between these two points", which is wrong for a height tool --
// it's the straight-line distance, not the vertical (Z) component that's
// actually being measured, and the two points are rarely exactly above one
// another. Drawn as an L instead (horizontal leg from the lower point over
// to the higher point's horizontal position, then a vertical leg up to the
// higher point), matching how dedicated survey tools show a height
// difference.
//
// The elbow (corner) is anchored using whichever of the two points is
// physically lower (by Z), not whichever was clicked first -- an earlier
// version used `{x: B.x, y: B.y, z: A.z}` (A = first click), which made
// the L's shape mirror depending on click order: the same real-world pair
// of points, clicked in reverse order, produced a differently-shaped L
// (the elbow jumping from one point's height to the other's). That read as
// the dashed/solid legs "flipping" between two otherwise-identical
// measurements. Anchoring by lower/higher instead of first/second click
// makes the same two points always produce the same L, regardless of
// click order.
//
// Only the leg that actually represents the current tool's measured
// quantity is drawn solid; the other leg (present only to show how the two
// points relate spatially, e.g. their horizontal offset during a height
// measurement) is dashed -- by request, a plain double-solid L made it
// hard to tell at a glance which of the two numbers on screen the line was
// even showing. measureMode is read directly (addMeasureLine is only ever
// called from handleMeasureClick while it's "height" or "horizontal").
function addMeasureLine(pointA, pointB) {
  const lo = pointA.z <= pointB.z ? pointA : pointB;
  const hi = lo === pointA ? pointB : pointA;
  const corner = { x: hi.x, y: hi.y, z: lo.z };
  const verticalIsMeasured = measureMode === "height";
  measureLineObj = {
    horizontal: makeMeasureCylinder(verticalIsMeasured),
    vertical: makeMeasureCylinder(!verticalIsMeasured),
    pointA, pointB, lo, hi, corner,
  };
  refreshMeasureVisuals();
}

// Orients/scales a unit cylinder (default: height 1 along local +Y) so it
// spans from posA to posB, stopping `gapA`/`gapB` short of each endpoint --
// used to keep a leg from visually overlapping the crosshair sprite at
// whichever end sits on an actual measured point (the corner/elbow end has
// no marker, so it gets gap 0 and the two legs still meet there exactly).
// For a dashed leg, also re-tiles the shared dash texture so dash/gap size
// stays roughly constant in world units regardless of the segment's actual
// (post-gap) length, rounded to a whole number of cycles so the pattern
// doesn't end mid-dash at either end.
const MEASURE_LINE_GAP = 2.2; // scene units to stop short of a crosshair sprite
function fitCylinderBetween(mesh, posA, posB, gapA = 0, gapB = 0) {
  const delta = new THREE.Vector3().subVectors(posB, posA);
  const fullLen = delta.length();
  const len = fullLen - gapA - gapB;
  if (len < 1e-6) {
    mesh.visible = false;
    return;
  }
  mesh.visible = true;
  const dir = delta.normalize(); // safe: fullLen >= len + gaps > 1e-6 here
  mesh.position.copy(posA).addScaledVector(dir, gapA + len / 2);
  mesh.scale.set(1, len, 1);
  mesh.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir);
  if (mesh.userData.dashed) {
    mesh.material.map.repeat.y = Math.max(1, Math.round(len / MEASURE_DASH_PERIOD));
  }
}

function clearMeasureVisuals() {
  for (const m of measurePoints) {
    scene.remove(m.sprite);
    m.sprite.material.dispose();
  }
  measurePoints = [];
  if (measureLineObj) {
    for (const mesh of [measureLineObj.horizontal, measureLineObj.vertical]) {
      scene.remove(mesh);
      mesh.geometry.dispose();
      mesh.material.dispose();
    }
    measureLineObj = null;
  }
  requestRender();
}

// Re-projects every measurement mark/line for whichever pano is now current
// -- called after buildMarkers() in loadPano, so measurement visuals track
// navigation exactly like nav markers do, and after any pointer drag isn't
// needed at all since these are real scene objects (the render loop's own
// camera.lookAt already accounts for them).
function refreshMeasureVisuals() {
  for (const m of measurePoints) {
    const dir = worldPointToSceneDir(m.point);
    m.sprite.visible = !!dir;
    if (dir) m.sprite.position.copy(dir.multiplyScalar(MARKER_DISPLAY_DIST));
  }
  if (measureLineObj) {
    const dLo = worldPointToSceneDir(measureLineObj.lo);
    const dC = worldPointToSceneDir(measureLineObj.corner);
    const dHi = worldPointToSceneDir(measureLineObj.hi);
    if (dLo && dC && dHi) {
      const pLo = dLo.multiplyScalar(MARKER_DISPLAY_DIST);
      const pC = dC.multiplyScalar(MARKER_DISPLAY_DIST);
      const pHi = dHi.multiplyScalar(MARKER_DISPLAY_DIST);
      // Gap only at the end that sits on an actual crosshair (lo/hi); the
      // shared corner/elbow end has no marker, so the two legs still meet
      // there exactly.
      fitCylinderBetween(measureLineObj.horizontal, pLo, pC, MEASURE_LINE_GAP, 0);
      fitCylinderBetween(measureLineObj.vertical, pC, pHi, 0, MEASURE_LINE_GAP);
    } else {
      measureLineObj.horizontal.visible = false;
      measureLineObj.vertical.visible = false;
    }
  }
  requestRender();
}

// --- Compass (north arrow) --------------------------------------------------
// A small always-visible HUD widget, not a 3D scene object -- rotates to
// keep its needle pointing at true north as the camera's yaw changes.
// Reuses worldPointToSceneDir (see "Measurement 3D visuals" above) rather
// than deriving a new direction transform: "world north" is the project's
// +Y axis in its Z-up frame (see CLAUDE.md's Local Zero section, where a
// point's local E/N map to its absolute X/Y), so a virtual point one metre
// north of the current station, run through the exact same calibrated
// transform already validated for markers/measurement marks (equirect:
// toLocalFrame + calib; native cubemap: plain worldToThree), gives the
// needle the same correctness those already have rather than a fresh,
// unverified calibration.
const compassEl = document.getElementById("compass");
const compassNeedle = document.getElementById("compassNeedle");

function updateCompass() {
  if (!compassEl) return;
  const me = current >= 0 ? panos[current] : null;
  if (!me || !me.pos) {
    compassEl.hidden = true;
    return;
  }
  const north = worldPointToSceneDir({ x: me.pos[0], y: me.pos[1] + 1, z: me.pos[2] });
  if (!north) {
    compassEl.hidden = true;
    return;
  }
  compassEl.hidden = false;
  // Camera forward, ignoring pitch (a compass is a top-down bearing), is
  // (sin(yaw), -cos(yaw)) in three's (x,z) plane -- i.e. it's "north" (at
  // yaw=0) rotated by yaw. So the needle's on-screen rotation is the exact
  // inverse of how far the camera has turned away from actually facing
  // north: atan2(north.x, -north.z) recovers north's own "yaw" (using the
  // same convention camera.lookAt's yaw uses), and subtracting the current
  // yaw gives north's bearing relative to the current view.
  const angleOfNorth = Math.atan2(north.x, -north.z);
  const deg = THREE.MathUtils.radToDeg(angleOfNorth - yaw);
  compassNeedle.setAttribute("transform", `rotate(${deg} 20 20)`);
}

// --- HUD --------------------------------------------------------------------
let hoverName = "";

function updateHud() {
  if (current < 0) return;
  const p = panos[current];
  let text = `${p.name}   (${current + 1}/${panos.length})`;
  if (CALIBRATE) {
    if (hoverName) text += `\n→ ${hoverName}`;
    text += `\n[calib] inverse=${calib.inverse} azSign=${calib.azSign} ` +
            `yaw=${calib.yawDeg}°   (Q / M / ← → to adjust)`;
  }
  hud.textContent = text;
}

// Yaw (rotation about world up) baked into a scanner's orientation quaternion.
function headingOf(q) {
  const [w, x, y, z] = q;
  return Math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z));
}

let loadToken = 0;

// Resolve a configured texture for `url`, from the LRU cache or by loading it.
function getTexture(url) {
  return new Promise((resolve, reject) => {
    const cached = textureCache.get(url);
    if (cached) {
      textureCache.delete(url);      // bump to most-recently-used
      textureCache.set(url, cached);
      resolve(cached);
      return;
    }
    loader.load(url, (texture) => {
      // Downscale to the device's actual limit: uploading a wider-than-max
      // texture doesn't throw, it silently uploads corrupt/blank data, which
      // on mobile GPUs (MAX_TEXTURE_SIZE often 4096, sometimes less) looks
      // exactly like the panorama never finished loading.
      const img = texture.image;
      if (img && img.width > maxTextureSize) {
        const scale = maxTextureSize / img.width;
        const cv = document.createElement("canvas");
        cv.width = Math.round(img.width * scale);
        cv.height = Math.round(img.height * scale);
        cv.getContext("2d").drawImage(img, 0, 0, cv.width, cv.height);
        texture = new THREE.CanvasTexture(cv);
      }
      texture.colorSpace = THREE.SRGBColorSpace;
      texture.generateMipmaps = false;       // skip building a mipmap chain for a
      texture.minFilter = THREE.LinearFilter; // 134 MP texture -> much faster upload
      textureCache.set(url, texture);
      trimCache();
      resolve(texture);
    }, undefined, reject);
  });
}

function trimCache() {
  const liveMaps = new Set();
  if (panoMesh) liveMaps.add(panoMesh.material.map);
  for (const m of panoTileMeshes) liveMaps.add(m.material.map);
  for (const [url, tex] of textureCache) {
    if (textureCache.size <= MAX_TEXTURE_CACHE) break;
    if (liveMaps.has(tex)) continue;  // keep whatever's actually on screen
    textureCache.delete(url);
    tex.dispose();
  }
}

function preloadNeighbours(i) {
  const n = panos.length;
  if (n <= 1) return;
  for (const j of [(i + 1) % n, (i - 1 + n) % n]) {
    const p = panos[j];
    if (p.tiles) {
      for (const t of p.tiles) getTexture(t.url).catch(() => {});
    } else {
      getTexture(p.url).catch(() => {});
    }
  }
}

// Disposes whichever of panoMesh/panoTileMeshes is currently in the scene.
// Never disposes a texture (`.material.map`) -- that's the shared LRU
// cache's job (see getTexture/trimCache), same as the pre-cubemap code.
function clearPanoMeshes() {
  if (panoMesh) {
    scene.remove(panoMesh);
    panoMesh.geometry.dispose();
    panoMesh.material.dispose();
    panoMesh = null;
  }
  for (const m of panoTileMeshes) {
    scene.remove(m);
    m.geometry.dispose();
    m.material.dispose();
  }
  panoTileMeshes = [];
}

function loadPano(i) {
  if (i < 0 || i >= panos.length || i === current) return;
  const prev = current;
  const p = panos[i];
  // Keep visible feedback up until the texture(s) actually show: a large
  // equirectangular JPEG can take a few seconds to decode (especially the
  // first load), and a silently black canvas is indistinguishable from a
  // genuine failure.
  hint.textContent = `Loading ${p.name}…`;
  hint.style.display = "";

  // Swap everything only once loading is done, so the current view never
  // rotates/jumps on the old image before the new one appears.
  const token = ++loadToken;
  const buildPromise = p.tiles
    ? loadCubemapTiles(p)
    : getTexture(p.url).then((texture) => {
        const geo = new THREE.SphereGeometry(PANO_RADIUS, 64, 48);
        geo.scale(-1, 1, 1);  // view from inside, un-mirrored (canonical photosphere)
        return new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ map: texture }));
      });

  buildPromise.then((built) => {
    if (token !== loadToken) return;  // a newer nav won; texture(s) stay cached

    // Keep looking in the same real-world direction: each equirect
    // panorama is captured in its scanner's own heading, so compensate the
    // view yaw by the change. Native cubemap panos are always identity
    // (headingOf gives 0 either side), so this is a harmless no-op for them.
    if (prev >= 0 && panos[i].quat && panos[prev].quat) {
      yaw += headingOf(panos[i].quat) - headingOf(panos[prev].quat);
    }

    clearPanoMeshes();
    if (p.tiles) {
      panoTileMeshes = built;
      for (const m of panoTileMeshes) scene.add(m);
    } else {
      panoMesh = built;
      scene.add(panoMesh);
    }
    current = i;
    hint.style.display = "none";
    highlightList();   // authoritative: reflects the pano actually shown
    updateHud();
    buildMarkers();
    refreshMeasureVisuals();  // reproject any measurement marks for the new pano
    requestRender();
    preloadNeighbours(i);
  }).catch((err) => {
    if (token !== loadToken) return;
    hint.textContent = `Failed to load ${p.name}: ${(err && err.message) || err || "unknown error"}`;
    hint.style.display = "";
  });
}

function nav(delta) {
  if (panos.length === 0) return;
  const n = panos.length;
  loadPano(((current + delta) % n + n) % n);
}

function setPanos(data) {
  panos = data || [];
  current = -1;
  buildList();
  // A static export with no range data anywhere (a plain jpg/txt project --
  // no point cloud, so no elevation data was ever built) would otherwise
  // leave Measure Point/Measure Height clickable but permanently answering
  // "no data" for every station. Grey them out up front instead, with a
  // message explaining why, rather than leaving that to be discovered one
  // failed click at a time. The desktop app never hits this: its
  // measure_pixel command answers every query (cleanly "no data" for a
  // project without a _range folder), and its buttons are gated by
  // setToolsEnabled from the host.
  if (IS_STATIC_EXPORT && !panos.some((p) => p.range)) {
    measurePointBtn.disabled = true;
    measureHeightBtn.disabled = true;
    measureHorizontalBtn.disabled = true;
    measureClearBtn.disabled = true;
    showMeasureReadout("This export doesn't include elevation/measurement data.");
  }
}

// --- sidebar list -----------------------------------------------------------
function buildList() {
  listEl.replaceChildren();
  listItems.length = 0;
  panos.forEach((p, i) => {
    const div = document.createElement("div");
    div.className = "item";
    div.textContent = p.name;
    div.title = p.name;
    div.addEventListener("click", () => { loadPano(i); closeSidebar(); });
    listEl.appendChild(div);
    listItems.push(div);
  });
}

function highlightList(idx = current) {
  listItems.forEach((el, i) => el.classList.toggle("active", i === idx));
  if (listItems[idx]) {
    listItems[idx].scrollIntoView({ block: "nearest" });
  }
}

// Expose for the desktop host.
window.setPanos = setPanos;
window.loadPano = loadPano;
window.nav = nav;

// --- interaction ------------------------------------------------------------
const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();
const activePointers = new Map();  // pointerId -> {x, y}, one entry per finger/mouse down
let moved = false;                 // true once the single active pointer has dragged
let lastX = 0, lastY = 0;          // drag anchor for the single tracked pointer
let pinchActive = false;           // true from the moment a 2nd pointer joins until all lift
let pinchStartDist = 0;
let pinchStartFov = 75;
const PINCH_ZOOM_SPEED = 0.15;     // fov degrees per px of pinch-distance change

function setPointerFromEvent(e) {
  const r = canvas.getBoundingClientRect();
  pointer.x = ((e.clientX - r.left) / r.width) * 2 - 1;
  pointer.y = -((e.clientY - r.top) / r.height) * 2 + 1;
}

canvas.addEventListener("pointerdown", (e) => {
  activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
  if (activePointers.size === 1) {
    moved = false;
    lastX = e.clientX;
    lastY = e.clientY;
    canvas.classList.add("grabbing");
  } else if (activePointers.size === 2) {
    canvas.classList.remove("grabbing");
    pinchActive = true;
    const [a, b] = [...activePointers.values()];
    pinchStartDist = Math.hypot(a.x - b.x, a.y - b.y);
    pinchStartFov = camera.fov;
  }
  // 3rd+ pointer: tracked but ignored (pinch keeps using the first two values).
});

window.addEventListener("pointermove", (e) => {
  if (!activePointers.has(e.pointerId)) {
    // No button/finger down for this pointer -> hover feedback (mouse only in
    // practice; touch never emits pointermove without a preceding pointerdown).
    // Suppressed while a measure tool is armed -- marker hover/travel and
    // measuring are mutually exclusive (see handleMeasureClick).
    if (measureMode) return;
    setPointerFromEvent(e);
    raycaster.setFromCamera(pointer, camera);
    const hit = raycaster.intersectObjects(visibleMarkers(), false)[0];
    for (const m of markers) {
      m.material.color.setHex(MARKER_COLOR);
      m.material.opacity = MARKER_OPACITY;
    }
    const newName = hit ? hit.object.userData.name : "";
    if (hit) {
      hit.object.material.color.setHex(MARKER_HOVER_COLOR);
      hit.object.material.opacity = MARKER_HOVER_OPACITY;
      canvas.classList.add("pointer");
    } else {
      canvas.classList.remove("pointer");
    }
    if (newName !== hoverName) {
      hoverName = newName;
      updateHud();
    }
    requestRender();  // marker colour/opacity may have changed
    return;
  }

  activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });

  if (activePointers.size >= 2 || pinchActive) {
    // Two-finger pinch -> zoom; suspend single-pointer drag/tap until every
    // pointer lifts (avoids a stale-anchor jump when one finger lifts first).
    const pts = [...activePointers.values()];
    if (pts.length >= 2) {
      const dist = Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y);
      const fov = pinchStartFov - (dist - pinchStartDist) * PINCH_ZOOM_SPEED;
      camera.fov = Math.max(25, Math.min(100, fov));
      camera.updateProjectionMatrix();
      requestRender();
    }
    return;
  }

  // Single-pointer drag-to-look.
  const dx = e.clientX - lastX;
  const dy = e.clientY - lastY;
  if (Math.abs(dx) + Math.abs(dy) > 2) moved = true;
  lastX = e.clientX;
  lastY = e.clientY;
  const speed = 0.0025 * (camera.fov / 75);
  yaw -= dx * speed;
  pitch += dy * speed;   // inverted: drag down -> look up
  const lim = Math.PI / 2 - 0.01;
  pitch = Math.max(-lim, Math.min(lim, pitch));
  requestRender();
});

function visibleMarkers() {
  return markers.filter((m) => m.visible);
}

function endPointer(e) {
  const wasTracked = activePointers.delete(e.pointerId);
  if (!wasTracked) return;  // e.g. it started off-canvas -> never a tap candidate
  if (activePointers.size === 0) {
    canvas.classList.remove("grabbing");
    if (!pinchActive && !moved) {
      if (measureMode) {
        handleMeasureClick(e);
      } else {
        setPointerFromEvent(e);
        raycaster.setFromCamera(pointer, camera);
        const hit = raycaster.intersectObjects(visibleMarkers(), false)[0];
        if (hit) loadPano(hit.object.userData.index);
      }
    }
    pinchActive = false;  // fully reset once every finger/button is up
  }
}
window.addEventListener("pointerup", endPointer);
window.addEventListener("pointercancel", endPointer);

slider.addEventListener("input", applyDistanceFilter);

// --- mobile sidebar overlay ---------------------------------------------------
// Below the CSS breakpoint, #sidebar becomes a fixed-position overlay (see
// index.html) hidden off-screen by default; the hamburger button and backdrop
// only do anything visually once that media query is active, so no matching
// on window width is needed here.
function openSidebar() {
  sidebar.classList.add("open");
  backdrop.classList.add("show");
  menuToggle.style.display = "none";  // avoid overlapping the sidebar header; backdrop tap closes it
  menuToggle.setAttribute("aria-expanded", "true");
}
function closeSidebar() {
  sidebar.classList.remove("open");
  backdrop.classList.remove("show");
  menuToggle.style.display = "";
  menuToggle.setAttribute("aria-expanded", "false");
}
menuToggle.addEventListener("click", () => {
  if (sidebar.classList.contains("open")) closeSidebar();
  else openSidebar();
});
backdrop.addEventListener("click", closeSidebar);

// --- resizable sidebar ------------------------------------------------------
let resizing = false;
resizer.addEventListener("pointerdown", (e) => {
  resizing = true;
  resizer.setPointerCapture(e.pointerId);
  e.preventDefault();
});
window.addEventListener("pointermove", (e) => {
  if (!resizing) return;
  const w = Math.max(140, Math.min(560, e.clientX));  // sidebar hugs the left edge
  sidebar.style.flexBasis = `${w}px`;
  sidebar.style.width = `${w}px`;
});
window.addEventListener("pointerup", () => { resizing = false; });

// Mouse wheel, touchpad two-finger scroll, and touchpad pinch (ctrlKey) all
// zoom identically -- there is no orbit-via-scroll; orbiting is drag-only, or
// via the arrow keys below.
canvas.addEventListener("wheel", (e) => {
  e.preventDefault();
  camera.fov = Math.max(25, Math.min(100, camera.fov + Math.sign(e.deltaY) * 3));
  camera.updateProjectionMatrix();
  requestRender();
}, { passive: false });

// Touchpad pinch in the desktop app. WebKitGTK never delivers a pinch to the
// page (Chromium sent it as a ctrl+wheel event, handled above); left alone it
// magnifies the whole window, sidebar included. The host claims the GTK
// pinch gesture before WebKit sees it and forwards it here: phase "begin",
// then "update" with the cumulative scale since the pinch started (>1 =
// fingers apart = zoom in). Same [25, 100] fov clamp as wheel/touch zoom.
// Touchpad two-finger drag in the desktop app = look around, like a mouse
// drag. In the page a touchpad scroll is indistinguishable from a mouse
// wheel (both are `wheel` events, which zoom), so the host classifies GDK
// scroll events by source device and sends only touchpad ones over the
// canvas here, as smooth-scroll deltas (positive = scroll right/down,
// already flipped by the system's natural-scrolling setting). Under natural
// scrolling the content follows the fingers, i.e. finger motion = -delta,
// which is then applied exactly like a drag of that many pixels.
const TOUCHPAD_PAN_PX_PER_UNIT = 10; // GDK smooth-scroll unit ~ 10 px
window.hostPan = (dx, dy) => {
  const speed = 0.0025 * (camera.fov / 75) * TOUCHPAD_PAN_PX_PER_UNIT;
  yaw += dx * speed;
  pitch -= dy * speed;
  const lim = Math.PI / 2 - 0.01;
  pitch = Math.max(-lim, Math.min(lim, pitch));
  requestRender();
};

let hostPinchStartFov = 75;
window.hostPinch = (phase, scale) => {
  if (phase === "begin") {
    hostPinchStartFov = camera.fov;
    return;
  }
  if (!(scale > 0)) return;
  camera.fov = Math.max(25, Math.min(100, hostPinchStartFov / scale));
  camera.updateProjectionMatrix();
  requestRender();
};

// Keyboard navigation. Handled only here: the host must not also forward
// keys, or nav() fires twice.
window.addEventListener("keydown", (e) => {
  if (e.code === "Space") {
    e.preventDefault();
    nav(e.ctrlKey ? -1 : 1);  // Space = next, Ctrl+Space = previous
    return;
  }

  if (e.code === "Escape" && measureMode) {
    e.preventDefault();
    setMeasureMode(measureMode);  // toggling the active mode off
    return;
  }

  if (!CALIBRATE) {
    if (document.activeElement === slider) return;  // preserve its native arrow-key handling
    const lim = Math.PI / 2 - 0.01;
    let panned = true;
    switch (e.code) {
      case "ArrowLeft":  yaw -= PAN_STEP; break;
      case "ArrowRight": yaw += PAN_STEP; break;
      case "ArrowUp":    pitch = Math.min(lim, pitch + PAN_STEP); break;
      case "ArrowDown":  pitch = Math.max(-lim, pitch - PAN_STEP); break;
      default: panned = false;
    }
    if (panned) {
      e.preventDefault();
      requestRender();
    }
    return;
  }

  let changed = true;
  switch (e.code) {
    case "KeyQ": calib.inverse = !calib.inverse; break;
    case "KeyM": calib.azSign = -calib.azSign; break;
    case "ArrowLeft": calib.yawDeg = (calib.yawDeg - (e.shiftKey ? 1 : 5)); break;
    case "ArrowRight": calib.yawDeg = (calib.yawDeg + (e.shiftKey ? 1 : 5)); break;
    default: changed = false;
  }
  if (changed) {
    e.preventDefault();
    calib.yawDeg = ((calib.yawDeg % 360) + 360) % 360;
    buildMarkers();
    updateHud();
  }
});

// --- render loop ------------------------------------------------------------
function resize() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (w === 0 || h === 0) return;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
  requestRender();
  // The desktop host only turns touchpad scrolling into panning over the
  // panorama itself (see hostPan); elsewhere (the sidebar list) it scrolls.
  if (TAURI) {
    const r = canvas.getBoundingClientRect();
    TAURI.invoke("set_canvas_rect", { x: r.left, y: r.top, w: r.width, h: r.height }).catch(() => {});
  }
}
window.addEventListener("resize", resize);
new ResizeObserver(resize).observe(canvas);
resize();

// On-demand rendering: draw only when something changes, so an idle viewer uses
// no GPU/CPU (a perpetual rAF loop re-rendering the 134 MP sphere lagged the
// whole desktop, especially under the software/Vulkan GL fallback).
function requestRender() {
  if (renderScheduled) return;
  renderScheduled = true;
  requestAnimationFrame(() => {
    renderScheduled = false;
    const cp = Math.cos(pitch);
    camera.lookAt(
      Math.sin(yaw) * cp,
      Math.sin(pitch),
      -Math.cos(yaw) * cp
    );
    updateCompass();
    renderer.render(scene, camera);
  });
}
