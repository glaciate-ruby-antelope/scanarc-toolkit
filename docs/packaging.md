# Packaging

Distribution via **Flatpak** (`packaging/flatpak/`) and **AppImage**
(`packaging/appimage/build-appimage.sh`, below). App ID
`com.scanarc.Cloud2Section`. `build-flatpak.sh` builds against the
`org.freedesktop.Platform//26.08` runtime and emits one
`ScanArc-toolkit-<version>.flatpak` bundle installable on any distro.

- **What it ships**: the desktop app `cloud2section-ui` (the `command`, from
  `rust-gui/`) and the command line `c2s` (`rust-cli/`), also installed as
  `cloud2section`, the name people type (`flatpak run
  --command=cloud2section ...`). The app runs renders and exports by starting
  itself with `--cli`. Both link the engine in `rust/`.
- **Resources** (templates, macro header/footer, ScanArc macros, licence
  lists) are copied from `resources/` to `/app/share/cloud2section/resources`,
  where the programs look for them; without them `c2s` alone fails.
- **Crates** are fetched at build time (build-time network only) and built
  with `cargo --locked`: exactly the versions and checksums in each
  `Cargo.lock`. No network at run time.
- The manifest ends with smoke checks (`dump-layout`, `init`), so a broken
  bundle fails the build instead of the first render.
- The bundle carries `--runtime-repo` (Flathub), so a double-click install
  fetches the runtime itself; releases on GitHub carry the bundle.
- Sandbox uses `--filesystem=host`: the generated `.FCMacro` embeds absolute
  image paths, and clouds are read from anywhere.
- Desktop/icon/metainfo basenames must equal the app ID.
- **Version** comes from `rust-gui/Cargo.toml`; `sync_metainfo.py` refuses to
  go on when `rust-cli/Cargo.toml` says something else.

**Test gate**: before building, `build-flatpak.sh` runs `cargo test` in
`rust/`, `rust-cli/` (with the recorded cases) and `rust-gui/`, and
`gen_licenses.py --check`. It is skipped only on a machine without Rust.

**AppStream version**: `flatpak list` and GNOME Software show the version
from the `<releases>` list in `com.scanarc.Cloud2Section.metainfo.xml`, not
from the program. `sync_metainfo.py` (run by `build-flatpak.sh`) inserts an
entry for the current version, idempotently. Its description comes from a
`"feat: v<version> — <summary>"` commit if one exists, else it stays bare.

## Updates, pins and licences

The tools in `tools/` are plain `python3` scripts (standard library only) or
bash; they are build tooling, not part of the app.

- `tools/check_updates.py`: read-only, newer crates (`cargo update
  --dry-run`), Rust toolchain, Flatpak runtime end-of-life or newer branch.
  Claude runs it at the start of each session (see CLAUDE.md).
- `tools/update.sh`: update the three `Cargo.lock`, rebuild, regenerate the
  licence lists, run every test; automatic rollback on any failure.
- `tools/gen_licenses.py`: writes `resources/THIRD_PARTY_LICENSES.md` (shown
  in the app's About) and `THIRD_PARTY_LICENSES_RUST.txt` (full texts), and
  fails on a licence outside its open-source list. Fonts that a crate's own
  licence file doesn't cover are listed in its `EMBEDDED` (texts in
  `tools/licences/`).
- Runtime bumps are deliberate, not automatic: edit `runtime-version`
  (manifest) and `RUNTIME_VERSION` (script) together and do a full build.

## AppImage

- Compiled in an Ubuntu 22.04 podman container: glibc 2.35, so it runs on
  older distros too (built on Fedora it would not).
- Only glibc is linked; GL, Wayland/X11 and the file dialog (portal) come
  from the host at run time, so nothing else is bundled.
- appimagetool and the type2 runtime are pinned by SHA-256 in the script;
  the static runtime needs no libfuse2.
- AppRun is `cloud2section-ui`; resources sit in `usr/share/cloud2section`,
  found by `resources_dir`. The mount path changes each run: never store
  the executable's path in a project, macro or setting.
- No sandbox, no app-menu entry, no self-update.
