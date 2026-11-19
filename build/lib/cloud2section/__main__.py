"""Entry point for ``python -m cloud2section``.

The GUI spawns generation as a subprocess via ``sys.executable -m cloud2section``
so it works regardless of how the package is installed (editable venv, Flatpak,
…). ``sys.executable`` always exists and can import this package, whereas the
console-script path is install-location specific (``/app/bin`` in the Flatpak,
``.venv/bin`` in dev) and was previously guessed wrong.

**GUI-launched subprocess: own process group, for a killable Cancel.**
``cloud2section run --jobs 0`` (GUI "Process all") forks a ProcessPoolExecutor
of worker processes -- real OS children of THIS process, not of the GUI. By
default a QProcess child shares its launcher's process group, so the GUI's
Cancel button (QProcess.kill(), one SIGKILL to this direct child only) could
never reach already-forked workers -- they kept running to completion and
wrote their PNG to disk well after the user cancelled (real report: "cancel
doesn't really cancel, more images appear afterward"). ``gui.py``'s
``_spawn_env()`` sets ``CLOUD2SECTION_GUI_SUBPROCESS`` on every subprocess it
spawns; when set, this process calls ``os.setsid()`` before doing anything
else, making it (and everything it later forks) the leader of a NEW process
group distinct from the GUI's own -- ``gui._kill_process_tree()`` then
``os.killpg()``s that whole group. A plain terminal
``python -m cloud2section run`` never sets that env var, so interactive
Ctrl+C keeps working exactly as before (setsid would otherwise detach the
process from the terminal's process group, breaking that)."""

import os

from .cli import main

if os.environ.get("CLOUD2SECTION_GUI_SUBPROCESS") and hasattr(os, "setsid"):
    try:
        os.setsid()
    except OSError:
        pass   # already a session/process-group leader -- nothing to do

if __name__ == "__main__":
    main()
