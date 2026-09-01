# Packaging

Distribution via **Flatpak** — `packaging/flatpak/`. App ID
`com.scanarc.Cloud2Section`. `build-flatpak.sh` builds against the
`org.freedesktop.Platform//24.08` runtime (Python 3.12), emits a single
`cloud2section-<version>.flatpak` bundle installable on any distro. Deps
pip-installed from PyPI manylinux wheels at build time (no runtime
network). Sandbox uses `--filesystem=host` (the generated `.FCMacro`
embeds absolute image paths; the app reads/writes clouds anywhere). GUI is
the `command` (`cloud2section-ui`); CLI via `flatpak run
--command=cloud2section …`. Desktop/icon/metainfo basenames must equal the
app ID. `build-flatpak.sh` reads the version from `__init__.py`.

**Rebuilding keeps the app content current — the AppStream metadata does
not by itself.** `flatpak list`/GNOME Software display the version from
the exported AppStream `<releases>` list in
`com.scanarc.Cloud2Section.metainfo.xml`, NOT the installed binary — this
list must be kept current by tooling, not by hand (it previously went ~15
versions stale while the app's own About dialog, reading `__version__`
directly, stayed correct). `build-flatpak.sh` runs
`packaging/flatpak/sync_metainfo.py` first, which inserts a `<release
version="…" date="…">` entry for the CURRENT `__version__` as the first
child of `<releases>` (descending-by-version order) — idempotent, a
re-run without a version bump is a no-op. Description is best-effort,
derived from this repo's `"feat: v<version> — <summary>"` commit
convention (`git log --grep`); if no matching commit exists yet, the entry
is inserted bare rather than guessing, and stays bare even after a later
matching commit (idempotency check only looks at whether an entry for
that version exists, not whether it has a description).

For local dev use an editable venv install (`pip install -e ".[gui]"`).
