"""Entry point for ``python -m cloud2section``.

The GUI spawns generation as a subprocess via ``sys.executable -m cloud2section``
so it works regardless of how the package is installed (editable venv, Flatpak,
…). ``sys.executable`` always exists and can import this package, whereas the
console-script path is install-location specific (``/app/bin`` in the Flatpak,
``.venv/bin`` in dev) and was previously guessed wrong.
"""

from .cli import main

if __name__ == "__main__":
    main()
