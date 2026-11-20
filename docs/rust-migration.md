# Rust migration — plan & tracker

Decided 2026-11-19: rewrite cloud2section in Rust in **three stages**, each
leaving a working, shippable app. The Python version is the **reference
oracle** throughout: every Rust piece must reproduce its output (PNGs,
sections.json, .FCMacro) exactly, proven by tests that run both paths.

Tick boxes as steps land; add a dated line to "Log" at the end of each
session that touches this.

## Decisions (don't re-litigate without the user)

- **GUI toolkit: egui/eframe** (canvas-heavy app: two zoomable canvases with
  drag handles; follows system light/dark; native file dialogs via `rfd` +
  xdg portal). Qt-from-Rust rejected (cxx-qt is QML-centric, no
  QGraphicsView); GTK4 kept as the fallback option.
- **No FreeCAD workbench.** The `.FCMacro` + `path_remap.json` handoff stays
  the FreeCAD bridge; the bundled `ScanArc*.FCMacro` utilities stay Python
  (they run inside FreeCAD).
- **IFC export ported last**, staying in Python until then (no Rust
  equivalent of ifcopenshell; a hand-written STEP emitter loses
  `ifcopenshell.validate`).
- **Stage 1 Rust code is optional**: separate maturin crate `rust/`
  (module `c2s_core`), imported with a numpy fallback, kill switch
  `CLOUD2SECTION_NO_RUST=1`. Shipped in the Flatpak since v0.68.0
  (compiled in-sandbox); the numpy path stays as fallback + oracle.
- Licence stays AGPL-3.0-or-later; only open-source crates.
- **Equivalence bars** (user, 2026-11-20): DXF -- same drawing content
  when read back; E57 reading -- identical
  renders is enough (bit-identical XYZ not required, though achieved);
  `template_svg` -- same parsed SVG content, not byte-identical XML.

## Stage 1 — Rust engine inside the Python app (PyO3 + maturin)

- [x] Toolchain (rustup stable + maturin in the venv, installed by the user)
- [x] `rust/` crate skeleton, `c2s_core` module (abi3, Python >= 3.11),
      optional import + kill switch `CLOUD2SECTION_NO_RUST=1`
- [x] X-ray voxel accumulator (`XrayAccumulator`: per-cell layer bitmasks,
      chunk-mergeable, local rayon pool) wired into `projection.generate_xray`
      via `_xray_accumulate_rust`; numpy reference split out as
      `_xray_accumulate_numpy` (full suite still passes on numpy)
- [x] Dual-path bit-identity tests written (`tests/test_rust_core.py`,
      skipped until `c2s_core` is built) + `tools/bench_rust.py`
- [x] **First compile** + `tests/test_rust_core.py` (13 pass), full suite
      both ways (654 with Rust / 641 numpy-only), `tools/bench_rust.py`
      (timings in the Log)
- [x] Commit `rust/Cargo.lock` after the first successful build
- [x] Thread count: `cli.run()` sets `projection._rust_threads =
      cpu_count // N` before forking `--jobs N` workers (reset after)
- [x] Wire the accumulator into `generate_xray_plan_regions`
      (`add_chunk_ranges`: per-point depth range)
- [x] Wire it into `generate_xray_streaming` (full-res streaming render;
      one accumulator for the whole stream, cut overlay stays numpy)
- [x] Wire it into the preview streaming path (`_generate_xray_streaming`,
      `render_top_and_side_streaming`) via the shared `_StreamVoxels` helper
- [ ] Port `_project_filter` (projection + slab filter) — check float64
      dot-product bit-identity vs numpy's matmul before trusting it
      (measured: only ~0.8 s of a 1.5 s 40M-point X-ray render now, so
      low priority vs. its bit-identity risk)
- [x] Surface mode `_rasterize_depth_rgb` (`c2s_core.rasterize_depth_rgb`:
      atomic max of packed (depth key, inverted index) per pixel, same tie /
      NaN / ±0 winner as the numpy lexsort; used by in-memory + streaming)
- [x] Surface streaming: persistent native `DepthAccumulator` per group
      (2 parallel passes per chunk: atomic-max key, then the winner writes
      depth+rgb; same rules as the numpy merge — tie -> earlier point,
      NaN/-inf never win; 32-bit index rebase tested via a test hook)
- [x] Surface mode `_dilate_points` (`c2s_core.dilate_points`: per-pixel
      ordered fold over the SAME offset order with strict `>`, so still
      depth-aware and bit-identical). Note: the numpy reference mis-slices
      when the grid is smaller than the footprint (never for a real
      render); the native one is correct there — tests use a padded ref.
- [ ] Section cut overlay (`overlay_section_cut` / `_accumulate_cut_pixels`)
- [x] Engine split for sharing with stage 2: the arithmetic moved to
      `rust/src/engine.rs` (no Python); `lib.rs` is only the PyO3 layer
      behind the default `python` feature; crate-type `cdylib` + `rlib`.
      `rust-cli` links it with `default-features = false`. Cargo.lock
      unchanged, suite identical both ways, scratch Flatpak build OK.
- [ ] Recalibrate `cli._job_render_gb` / `_RAM_BYTES_PER_PT_*` and the
      streaming threshold against the new (lower) memory profile, measured
      on a real 200M+ point project
- [x] Ship it (v0.68.0): manifest adds `org.freedesktop.Sdk.Extension.rust-stable`
      and runs `cargo build --release --locked` with the module's existing
      build-time network (same model as the pinned pip wheels: Cargo.lock
      pins versions + checksums, so no vendoring needed); installs
      `libc2s_core.so` as `c2s_core.abi3.so` and asserts it imports.
      `build-flatpak.sh` installs the extension and now runs the tests both
      ways. Verified in a scratch build: Roof LAZ surface+xray identical
      hash rust / numpy / dev venv, 0.31 s vs 1.08 s in the sandbox.
- [x] Licences: `tools/gen_licenses.py` credits every crate reachable via
      normal deps (`cargo metadata --locked`) in THIRD_PARTY_LICENSES.md and
      writes their full texts to `THIRD_PARTY_LICENSES_RUST.txt`;
      `tests/test_licenses.py` checks both against Cargo.lock
- [x] Updates: `check_updates.py` reports `cargo update --dry-run` +
      `rustup check`; `update.sh` also runs `cargo update`, rebuilds the core,
      tests with AND without it, and rolls back Cargo.lock + both licence
      files on failure (first run: ndarray 0.16.1 -> 0.17.2, all green)

## Stage 2 — CLI in Rust (single native binary)

Lives in its own crate `rust-cli/` (binary `c2s`, own Cargo.lock).
**Shipped since v0.69.0**: the Flatpak builds it into `/app/bin/c2s`; the
Python GUI runs `run` + `export macro|dxf|images` through it
(`gui_common._cli_command`, Python fallback, kill switch
`CLOUD2SECTION_NO_RUST_CLI=1`); its crates are credited and updated with
the core's. Build: `cargo build --release --manifest-path rust-cli/Cargo.toml`;
the `tests/test_rust_cli_*.py` oracle tests skip when it isn't built.

- [x] LAS/LAZ reader (`rust-cli/src/clouds.rs`, `las` crate + `laz`, the
      same Rust LAZ code lazrs wraps): bit-identical f64 XYZ + u8 RGB incl.
      the "all-zero colour -> None" rule (`tests/test_rust_cli_clouds.py`,
      synthetic files + real roof LAZ). Parallel LAZ decode (`laz-parallel`):
      0.29 s vs laspy 0.23 s on 2.9M pts (was 0.69 s single-threaded).
- [x] E57 reader (`rust-cli/src/clouds.rs`, `e57` crate, raw records):
      bit-identical f64 XYZ + u8 RGB to `cli._load_e57` on both TestProject
      E57s and 12 synthetic files (`tests/test_rust_cli_e57.py`; written by
      the crate via `c2s _write-e57` so they can hold scaled-integer / float
      colours pye57 can't write). What it took: pose read from the XML in
      document order (as pye57), pyquaternion's matrix and pye57's
      `np.dot(R, P.T)` reproduced as BLAS's forward FMA chains -- and a
      1-point chunk goes through dgemv, a different order; libE57's buffer
      conversions (float colour truncated, scaled colour rounded, out of
      range = error); colour rules per 8M-record chunk / per cloud exactly
      as Python. Caveats: the FMA orders were measured on this laptop's
      OpenBLAS kernel (another CPU may differ by 1 ulp), so the test holds
      posed/spherical data to <= 1 ulp + identical X-ray and surface
      renders of the real files, and only unposed files to exact bits --
      the Flatpak build gate must not fail on a CPU whose BLAS rounds
      differently; spherical scans use glibc sin/cos (match
      here, test allows 1 ulp); float invalid states (some PDAL files)
      untested -- the crate can't write them. Speed: 0.40 s vs pye57 0.26 s
      on 2.1M pts (per-point Vec in the raw iterator) -- optimise later.
- [x] `template_svg.py` (`rust-cli/src/template_svg.rs`, `c2s
      derive-templates`): bar is "same parsed SVG content", not byte
      identity (user decision 2026-11-20). Edits the source text in place
      (cut removed elements' byte ranges, rewrite the north sign's
      `transform`) instead of re-serialising, so the output is the template
      byte-for-byte apart from those edits. `tests/test_rust_cli_template_svg.py`:
      both bundled templates x 3 scales x 7 angles + 10 synthetic templates
      (missing ids, nested bar, untransformed sign, relative path commands)
      give the same ElementTree tree and the same warnings.
- [x] TOML schema + `project.py` rules (`rust-cli/src/project.rs`, `toml`
      crate): loader, qualified names, duplicates, drawing numbers,
      georeference transform, LV95->WGS84, origin/Z0 texts. Python builtin
      semantics (`bool/int/float/str/repr`) in `pyval.rs`; raw passthrough
      values keep their TOML type. `tests/test_rust_cli_project.py`
      compares `c2s dump-project` with `load_project` type-strictly on
      init/GUI-written files and ~30 generated cases incl. the exact first
      error of broken files. (Known tiny gaps: `char::is_alphanumeric` vs
      `str.isalnum` on some combining marks; TOML 1.1 accepts a bit more
      than tomllib.)
- [x] `layout.py` geometry (`rust-cli/src/layout.rs`): `compute_layout`
      incl. sticky anchors + the CAD tile-grid maths of
      `compute_image_tiles` (`c2s dump-layout` / `tile-geometry`; 150 random
      layouts + 120 tile grids type-strict identical in
      `tests/test_rust_cli_layout.py`). Two numeric traps found: Rust's
      libm `hypot` != Python's `math.hypot` in ~0.4% of cases (custom
      correctly-rounded `py_hypot`, 0/300k mismatches), and serde_json needs
      `float_roundtrip` to parse floats exactly.
- [x] `layout.py` file side (`rust-cli/src/cadimage.rs`, `png` crate):
      tile crops + `_cadview` downsample with the same mtime cache,
      `c2s-cadview` stamp and stale-sidecar sweeps. The resize is a port of
      Pillow 13's `Resample.c` (fixed-point BOX/LANCZOS coefficients, the
      vertical-first pass order, `LA->La`/`RGBA->RGBa` premultiply round
      trip) + `_snap_to_levels`: pixel-identical to PIL on 96 random
      images (4 modes x 3 filters) and on over-budget renders through the
      whole `export macro` (`tests/test_rust_cli_cadimage.py`,
      `test_rust_cli_commands.py`). Bar: decoded pixels + mode + text
      chunks, not PNG bytes (zlib encoders differ).
- [x] `.FCMacro` emitter (`rust-cli/src/freecad_macro.rs`, `c2s render-macro`):
      byte-identical to all 3 goldens and to Python on full projects (pages
      A3/A1, 1:50, georeference, variants, section markers incl. every
      tag-offset branch) — `tests/test_rust_cli_macro.py`. The fixed
      header/footer moved to `resources/freecad_macro_{header,footer}.txt`,
      read by BOTH implementations (no drift). Oversized images: tiles /
      `_cadview` written as in Python (see the layout file-side item).
- [ ] `run` render pipeline (`rust-cli/src/render.rs`, on the shared
      engine). Done: in-memory X-ray (`generate_xray`) -- project/slab
      filter, numpy-exact `np.histogram`/`np.percentile` bounds trim,
      `fit_cell_size`, tone map; bounds float-exact and pixels identical on
      both real TestProject clouds (`tests/test_rust_cli_render.py`). The
      projection reproduces numpy's BLAS dgemv/ddot FMA order measured on
      this laptop (1-row chunks differ!). Also identical: surface mode
      (auto cell, explicit/disk sizes, per-cloud overrides, no-colour
      grey), plan regions (rotated, overlapping), section cut overlay on
      xray + surface.
- [x] `c2s run` (`rust-cli/src/run.rs`): georeference check + transform,
      resident multi-cloud load (source tags, grey fill for colourless
      clouds), per-element render, numbered filenames, `--only` merge +
      renumber, stale-PNG cleanup, sticky `layout` carry-over,
      sections.json (byte-identical), macro. `tests/test_rust_cli_run.py`
      runs Python then Rust on the TestProject clouds: same files, same
      sections.json/macro bytes, same PNG pixels, same warnings, then the
      same for a `--only` re-run, LV95 + `north_deg` transforms, the two
      georeference refusals, a symlinked project folder. Console output
      identical too. The exact-pixel tests skip (naming why) on a CPU whose
      numpy/BLAS rounds differently from the emulated order
      (`tests/_blas_guard.py`), so the Flatpak build gate can't fail there.
- [x] Streaming render (`render::generate_xray_streaming` /
      `generate_surface_streaming`, `run::E57Feed`): same per-job decision,
      20M-record units read forward twice, exact sparse-histogram bounds
      (Python dict insertion order for the densest-bin tie), float64 cut
      pixels, per-cloud groups dilated once, `NAME: streaming NN%` lines.
      `test_run_streaming` forces it on both sides (Python: monkeypatched
      RAM / chunk size in a wrapper; Rust: `C2S_AVAILABLE_RAM_GB`,
      `C2S_STREAM_CHUNK_PTS`), incl. 300k-record chunks: identical files.
      **Improvement over Python**: streaming elements over the same clouds
      share each read (`render::run_stream_jobs`: pass 1 for all at once,
      pass 2 in batches fitting half the free RAM, >= 256 MB) -- Python
      decodes the file twice PER element (a 10-element project on a 28 GB
      scan = 20 full reads; Rust ~2-3). Same per-element arithmetic, same
      images; only the order of "▸ rendering" / progress lines differs.
      TestProject bench (4 streamed elements): rust 1.9 s / 266 MB vs
      python 2.55 s / 388 MB (was 3.2 s before sharing). The E57 decode
      itself is ~1.4x slower than pye57 (e57 crate's per-value queues);
      per-record conversion was trimmed (358 -> 331 ms on 2.1M pts).
- Parallel worker processes deliberately NOT ported: every Rust job
  already uses all cores; outputs are identical. Only console difference:
  Python's `--jobs 0` prints "with N parallel job(s)" and skips the
  per-job "▸ rendering" lines when it actually runs a pool.
- [x] `c2s init` (template now in `resources/init_template.toml.txt`, read
      by both CLIs -- Python output verified byte-identical before/after
      the move) and `c2s probe` (same text, histogram included).
- [x] DXF export (`rust-cli/src/dxf.rs`, `c2s export dxf [-o] [--no-split]`):
      bar "same drawing content" (user, 2026-11-20). Fills ezdxf's own empty
      R2010 skeleton (`resources/dxf_template_r2010.dxf`, regenerate with
      `tools/gen_dxf_template.py`) with layers, LINE/POINT/MTEXT/IMAGE
      entities, IMAGEDEF + reactors, image dictionary, handle seed -- the
      way ezdxf does. `tests/test_rust_cli_dxf.py`: ezdxf reads both
      outputs, every entity/layer/image def identical, Rust files audit
      clean, same object types + classes, same console output, incl. CAD
      tiles / `_cadview` images. Not yet opened in QCAD/LibreCAD by hand.
- [x] First whole commands (`rust-cli/src/commands.rs`): `c2s info`,
      `c2s export macro` (template variants + sticky-anchor persist, via a
      byte-exact port of Python's `json.dump(indent=2)` in `pyjson.rs`),
      `c2s export images`. `tests/test_rust_cli_commands.py` runs Python
      then Rust in the same folder: identical stdout/stderr, macro and
      sections.json bytes, same parsed SVGs, same copied files, same tile /
      `_cadview` pixels for an over-budget render. Resources
      are found via `C2S_RESOURCES` or the `cloud2section/resources` folder
      above the binary.
- [ ] Commands: init / run (jobs, streaming decision) / probe / export dxf|ifc
- [ ] IFC4 export (last; keep Python until then)
- [ ] AppImage / .deb / .rpm packaging (roadmap item 3)

## Stage 3 — GUI in egui

- [ ] Main window: Clouds / Sections tree / Parameters, tabbed canvases
- [ ] Canvases: zoom (wheel + pinch, clamped), pans, facade/section/plan/
      region items, handles, align tool + grid
- [ ] Undo/redo snapshots, background render queue (spawns the Rust CLI,
      process-group cancel), Log window, status-bar progress
- [ ] Dialogs: project settings (all tabs), about + licences
- [ ] Every "do not regress" note in gui-behavior.md re-checked

## Building the Rust core (dev venv only)

One-time toolchain install (user-local, no sudo; the user runs this — it
downloads and runs the official rustup installer):

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
.venv/bin/python -m pip install maturin
```

Build + install into the venv (ALWAYS `--release` — debug builds are ~20x
slower and make benchmarks meaningless):

```bash
VIRTUAL_ENV=$PWD/.venv PATH=$HOME/.cargo/bin:$PATH \
  .venv/bin/maturin develop --release -m rust/Cargo.toml
```

Re-run that after every change under `rust/`. Check it's active:
`.venv/bin/python -c "from cloud2section import projection; print(projection._rust)"`.

## Numeric-equivalence rules (found while porting)

- numpy 2 (NEP 50): `float32_array - python_float` stays **float32** — the
  Rust side must do pixel/layer index maths in `f32`, with the Python
  float operands cast to `f32` first, to match bit-for-bit.
- `ndarray.astype(int32/int64)` on x86 truncates toward zero but turns NaN
  and out-of-range values into the type's MIN value (then `np.clip` → 0);
  Rust `as` saturates instead. The Rust code emulates numpy's behaviour.
- Facade `w_min` is `cli._INF_DEPTH = -10000.0` (finite), not `-inf`.

## Log

- 2026-11-19 — plan decided; FreeCAD workbench dropped; stage-1 X-ray
  accumulator written (not yet compiled: rustup install was blocked) and
  wired into `generate_xray` behind the optional import; numpy path
  unchanged, 641 tests pass; dual-path tests + benchmark written.
- 2026-11-19 (later) — previous session crashed after the first build;
  resumed. Build clean, all tests pass both ways. Benchmark, X-ray
  accumulation only: synthetic 60M pts (7200x2880 @ 5 mm) rust 0.31 s vs
  numpy 78.9 s (+3.8 GB peak for numpy, ~0 for rust); Roof LAZ 2.9M pts
  rust 0.06 s vs numpy 1.15 s; identical output. Did NOT bench the 1 GB
  House LAZ: `bench_rust.py` loads it whole as float64 and it likely is
  what crashed the previous session on the 32 GB laptop (~18 GB free).
- 2026-11-19 (later) — `add_chunk_ranges` (per-point z-range, emulates
  `np.maximum`'s NaN propagation) wired into plan regions + full-res
  streaming; per-worker thread count. 25 Rust tests, 666 / 641 suite.
  Real "Scan data to keep.e57" (2.1M pts) plan with a rotated region at
  5 mm: rust 0.08 s vs numpy 0.23 s, identical image + bounds.
- 2026-11-19 (later) — preview streaming + surface rasterize ported. 38
  Rust tests, 680 / 642 suite. Synthetic 40M-pt full-depth surface facade
  @ 5 mm: 18.0 s -> 4.2 s (rasterize was 14 of the 18 s). Roof LAZ surface
  0.59 -> 0.27 s, identical. Real TestProject preview (2 E57 + roof LAZ)
  1.78 -> 1.12 s, identical (now file-read bound). 40M-pt X-ray render
  total 1.5 s: project/filter 0.8, grid bounds 0.5, accumulate 0.1.
- 2026-11-19 (later) — peak memory measured (own process each, like
  bench_rust.py). In-memory 40M-pt surface facade: rust 4.2 s / +0.39 GB
  vs numpy 16.8 s / +1.44 GB. Streaming surface, 30 x 1M-pt units, 138M-px
  grid: rust 33.2 s / +5.52 GB vs numpy 33.5 s / +5.56 GB — no regression,
  but no gain either (per-unit full-grid merge dominates, see item above).
- 2026-11-19 (later) — `DepthAccumulator` for streaming surface. Same 30 x
  1M-pt / 138M-px benchmark: rust 17.8 s / +4.61 GB vs numpy 31.4 s /
  +5.56 GB. Of the rest, `_dilate_points` is 8.6 s -> next.
- 2026-11-19 (later) — dilation ported. 61 Rust tests, 704 / 643 suite.
  In-memory 40M-pt surface facade: rust 2.35 s / +0.38 GB vs numpy
  15.8 s / +1.48 GB. Streaming 138M px: 8.45 s / +4.58 GB vs 29.3 s /
  +5.56 GB. Dilation alone, 90M px: point_size 2 0.28 vs 7.7 s; 6: 1.3 vs
  31 s. All identical.
- 2026-11-19 (night, user asleep, asked to keep going) — verified Stage 1
  end-to-end: real `cloud2section run` on a scratch project over the
  TestProject E57s + roof LAZ (surface facade w/ per-cloud size, xray
  section w/ cut, plan w/ rotated region, pages on, tiling on): every PNG
  sha256-identical rust vs numpy at --jobs 1 and --jobs 3 (fork path +
  per-worker threads), sections.json/macro identical modulo run folder;
  forced streaming path also rust == numpy. Then Stage 2 foundations in
  `rust-cli/`: project loader, layout + tile grid, FCMacro writer (all 3
  goldens byte-identical), LAS/LAZ reader — each with an oracle test.
  Stage 3 (GUI) deliberately NOT started: it needs the Stage 2 CLI to
  drive and can't be checked against gui-behavior.md overnight.
- 2026-11-20 — user smoke-tested the first Rust Flatpak (fine), answered
  both open questions (see Decisions). Tooltips shortened to 1-2
  sentences. E57 reader in rust-cli, bit-identical (see its item).
  Title-block SVG variants ported too (see its item).
  First end-to-end Rust commands: info, export macro, export images.
  (The dev `.venv` was found replaced by an empty system-Python 3.15 venv
  at 07:31 by something outside this session; rebuilt per CLAUDE.md.)
  CAD tile / `_cadview` PNG writing ported (Pillow's resize reimplemented,
  pixel-identical), so `c2s export macro` now handles oversized renders.
  Render engine split out of the PyO3 bindings (shared with rust-cli).
  First render in Rust: in-memory X-ray, identical bounds + pixels.
  `c2s run` works end to end on real clouds, identical outputs.
  Float repr fixed for exact decimal ties (Python half-even), BLAS guard
  for the exact render tests, transform/georef/symlink run coverage.
  Streaming render ported (identical, forced via test hooks). Remaining in
  stage 2: DXF (waiting on the user's equivalence-bar answer), IFC (last),
  packaging. Stage 3 (GUI) not started.
  init template fixed (v0.68.1, user OK). DXF export ported (same content).
  Streaming jobs share reads (faster than Python); E57 decode trimmed.
- 2026-11-20 (later) — v0.69.0: c2s shipped and used by the Python GUI
  (setsid for Cancel, C2S_RESOURCES from the GUI, licences + update
  tooling for rust-cli/Cargo.lock). Waiting on the user's smoke test on a
  real project before Stage 3.
