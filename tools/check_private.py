#!/usr/bin/env python3
"""Stop personal or client data from entering the repository.

    python3 tools/check_private.py --staged   # what is about to be committed (git hook)
    python3 tools/check_private.py --all      # every tracked file (Flatpak build)
    bash tools/install_hooks.sh               # run --staged before every commit

Flags: home and server folder paths, phone numbers other than the ScanArc
office line, e-mail addresses outside an allow-list, words from a private list
kept OUTSIDE the repository (~/.config/cloud-viewer/private-words.txt, one
client name, street or place per line), and new pictures or clouds over 100 KB
(a render of a real scan is client data). The commit's own author and
committer, and in --all every commit's, are checked against the private list
too (a personal e-mail there is published with the commit).

A file that must hold a flagged item on purpose: C2S_ALLOW_PRIVATE=1.
Standard library only.
"""
import os
import re
import subprocess
import sys

OFFICE_PHONE = "+41 81 508 14 01"
ALLOWED_MAIL = ("scan-arc.com", "scan-arc.ch", "example.com", "example.org",
                "anthropic.com", "users.noreply.github.com")
# generated lists of third-party authors: their e-mails are public credits
SKIP_FILES = re.compile(r"(^|/)(Cargo\.lock|THIRD_PARTY_LICENSES[^/]*|three\.js)$|^tools/licences/")
BIG_EXT = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".pdf",
           ".e57", ".las", ".laz", ".ply", ".pts", ".fcstd", ".raw")
BIG_BYTES = 100_000
WORDS_FILE = os.path.expanduser("~/.config/cloud-viewer/private-words.txt")

PATTERNS = [
    ("home folder path", re.compile(r"/(?:home|Users)/(?!user/|u/|runner/|clients/|<)[A-Za-z][\w.-]*/")),
    ("server folder path", re.compile(r"/mnt/(?!server/|share/|data/|<)[\w.-]+")),
    ("phone number", re.compile(r"\+41[\s\d]{9,13}\d|\b0\d{2} \d{3} \d{2} \d{2}\b")),
    ("e-mail address", re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}")),
]


def private_words():
    try:
        with open(WORDS_FILE, encoding="utf-8") as f:
            return [w.strip() for w in f if w.strip() and not w.startswith("#")]
    except FileNotFoundError:
        return []


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


def line_problems(line, words):
    out = []
    for what, rx in PATTERNS:
        for m in rx.finditer(line):
            hit = m.group(0).strip()
            if what == "phone number" and hit == OFFICE_PHONE:
                continue
            if what == "e-mail address" and hit.lower().split("@")[1].endswith(ALLOWED_MAIL):
                continue
            out.append(f"{what}: {hit}")
    low = line.lower()
    out += [f"private word: {w}" for w in words if w.lower() in low]
    return out


def is_text(data):
    return b"\0" not in data[:8000]


def check_staged(words):
    problems = []
    diff = git("diff", "--cached", "-U0", "--no-color", "--diff-filter=AM").decode("utf-8", "replace")
    path = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("+") and path and not SKIP_FILES.search(path):
            problems += [f"{path}: {p}" for p in line_problems(line[1:], words)]
    added = git("diff", "--cached", "--name-only", "--diff-filter=A", "-z").decode().split("\0")
    for p in filter(None, added):
        if p.lower().endswith(BIG_EXT):
            size = int(git("cat-file", "-s", f":{p}").decode())
            if size > BIG_BYTES:
                problems.append(f"{p}: new {size // 1000} KB picture or cloud -- make sure it is not from a real scan")
    return problems


def check_identity(words):
    """The author and committer this commit will carry."""
    out = []
    for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        ident = git("var", var).decode("utf-8", "replace").rsplit(">", 1)[0] + ">"
        out += [f"commit identity {ident}: private word: {w}" for w in words if w.lower() in ident.lower()]
    return out


def check_history(words):
    """Every author and committer already in the history."""
    names = set(git("log", "--all", "--format=%an <%ae>%n%cn <%ce>").decode("utf-8", "replace").splitlines())
    return [f"history: commits by {n}: private word: {w}" for n in sorted(names) for w in words if w.lower() in n.lower()]


def check_all(words):
    problems = []
    for p in filter(None, git("ls-files", "-z").decode().split("\0")):
        if SKIP_FILES.search(p) or not os.path.isfile(p):
            continue
        with open(p, "rb") as f:
            data = f.read()
        if not is_text(data):
            continue
        for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            problems += [f"{p}:{n}: {x}" for x in line_problems(line, words)]
    return problems


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "--staged"
    if mode not in ("--staged", "--all"):
        print(__doc__)
        return 2
    words = private_words()
    # who the commits are by is never allowed through, not even with C2S_ALLOW_PRIVATE
    problems = check_identity(words) if mode == "--staged" else check_history(words)
    if os.environ.get("C2S_ALLOW_PRIVATE") != "1":
        problems += check_staged(words) if mode == "--staged" else check_all(words)
    if not problems:
        print("PRIVATE DATA CHECK: OK" + ("" if words else f" (no private word list at {WORDS_FILE})"))
        return 0
    print("PRIVATE DATA CHECK: personal or client data found:")
    for p in problems:
        print("  " + p)
    if any(p.startswith(("commit identity", "history:")) for p in problems):
        print("Commit as the office: git config user.name ScanArc; git config user.email office@scan-arc.com")
    print("Remove it, or if it is meant to be public, rerun with C2S_ALLOW_PRIVATE=1 (not for who commits).")
    return 1


if __name__ == "__main__":
    sys.exit(main())
