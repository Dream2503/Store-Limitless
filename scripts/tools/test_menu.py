"""Dependency-free terminal multi-select for the StoreLimitless test gate."""
import os
import select
import shutil
from pathlib import Path
import sys

# Keep IDs aligned with run_tests.sh; order is display and execution order.
CHECKS = (
    ("python-syntax", "Python source syntax"),
    ("shell-syntax", "Shell script syntax"),
    ("unit", "Python unit and regression tests"),
    ("react-lint", "React frontend lint"),
    ("react-build", "React frontend build"),
    ("next-lint", "Next.js proxy lint"),
    ("next-build", "Next.js proxy build"),
    ("discord", "Live: Discord + application workflows"),
    ("http", "Live: HTTP file import"),
    ("http_directory", "Live: HTTP directory import"),
    ("drive", "Live: Google Drive file import"),
    ("drive_folder", "Live: Google Drive folder import"),
    ("youtube", "Live: YouTube import"),
    ("torrent", "Live: torrent import"),
    ("ftp", "Live: FTP operations"),
    ("database", "Live: PostgreSQL and Redis"),
    ("android", "Android debug compilation and JVM tests"),
    ("device", "Physical Android launch (ADB)"),
    ("coverage", "Python branch coverage report"),
)
OFFLINE = frozenset(key for key, _ in CHECKS[:7])
RELEASE = frozenset(key for key, _ in CHECKS[:16])
ACTIONS = (("full", "Select full release gate"), ("all", "Select everything"),
           ("clear", "Clear selection"), ("run", "Run selected tests"))
# Present related checks as one toggle while preserving existing CLI check IDs.
CATEGORIES = (
    ("python", "Python & shell regression tests", ("python-syntax", "shell-syntax", "unit")),
    ("web", "Web frontend & proxy (lint/build)", ("react-lint", "react-build", "next-lint", "next-build")),
    ("live-core", "Live application, Discord, FTP & database", ("discord", "ftp", "database")),
    ("live-imports", "Live external imports (fixtures required)",
     ("http", "http_directory", "drive", "drive_folder", "youtube", "torrent")),
    ("android", "Android build & JVM tests", ("android",)),
    ("device", "Physical Android launch (ADB)", ("device",)),
    ("coverage", "Python branch coverage report", ("coverage",)),
)
CATEGORY_CHECKS = {key: frozenset(checks) for key, _, checks in CATEGORIES}
ROWS = tuple((key, title) for key, title, _ in CATEGORIES) + ACTIONS


class Selection:
    def __init__(self):
        self.selected = set(OFFLINE)
        self.cursor = len(ROWS) - 1
        self.message = ""

    def activate(self):
        key = ROWS[self.cursor][0]
        self.message = ""
        if key == "run":
            if not self.selected:
                self.message = "Select at least one test first."
                return None
            return self.arguments()
        if key == "full":
            self.selected = set(RELEASE)
        elif key == "all":
            self.selected = {key for key, _ in CHECKS}
        elif key == "clear":
            self.selected.clear()
        else:
            checks = CATEGORY_CHECKS[key]
            if checks <= self.selected:
                self.selected.difference_update(checks)
                if "unit" in checks:
                    self.selected.discard("coverage")
            else:
                self.selected.update(checks)
                if key == "coverage":
                    self.selected.update(CATEGORY_CHECKS["python"])
        return None

    def category_selected(self, key):
        return CATEGORY_CHECKS[key] <= self.selected

    def arguments(self):
        # Full release selections use the existing strict release-gate path.
        if RELEASE <= self.selected:
            return ["--all", *["--" + key for key in ("android", "device", "coverage") if key in self.selected]]
        return ["--select=" + ",".join(key for key, _ in CHECKS if key in self.selected)]


def read_key(fd):
    """Decode ordinary ANSI and application-mode cursor keys in cbreak mode."""
    first = os.read(fd, 1)
    if first in (b"", b"q", b"Q"):
        return "cancel"
    if first in (b"\r", b"\n", b" "):
        return "enter"
    if first != b"\x1b":
        return "unknown"
    sequence = bytearray()
    while len(sequence) < 12 and select.select([fd], [], [], 0.10)[0]:
        char = os.read(fd, 1)
        if not char:
            break
        sequence.extend(char)
        if len(sequence) >= 2 and (char.isalpha() or char == b"~"):
            break
    if not sequence:
        return "cancel"
    return {
        b"[A": "up", b"OA": "up", b"[B": "down", b"OB": "down",
        b"[H": "home", b"OH": "home", b"[1~": "home", b"[7~": "home",
        b"[F": "end", b"OF": "end", b"[4~": "end", b"[8~": "end",
    }.get(bytes(sequence), "unknown")


def menu(output, get_key, get_size=shutil.get_terminal_size):
    """Redraw only the menu's own lines on the normal terminal screen."""
    state = Selection()
    previous_size = None
    previous_count = 0
    while True:
        width, height = get_size()
        visible = min(len(ROWS), max(1, height - 5))
        start = max(0, min(state.cursor - visible + 1, len(ROWS) - visible))
        lines = ["StoreLimitless | Select tests",
                 f"{sum(state.category_selected(key) for key in CATEGORY_CHECKS)} categories selected ({len(state.selected)} checks)"]
        for index in range(start, start + visible):
            key, title = ROWS[index]
            prefix = ("[x]" if state.category_selected(key) else "[ ]") if key in CATEGORY_CHECKS else "   "
            lines.append(f"{'>' if index == state.cursor else ' '} {prefix} {title}")
        lines.extend([state.message or "Up/Down: move | Enter/Space: toggle or run",
                      "Home/End: top/bottom | Esc/q: cancel"])
        # Never clear the terminal, switch screen buffers, or rewrite the shell
        # prompt. After a resize, start a fresh block rather than guessing where
        # reflowed lines landed. Leave one screen row for the terminal cursor.
        if previous_size == (width, height) and previous_count:
            output.write(f"\x1b[{previous_count}A\r")
        for index, line in enumerate(lines):
            line = line[:max(1, width - 1)]
            highlighted = index == state.cursor - start + 2
            output.write("\x1b[2K" + ("\x1b[7m" + line + "\x1b[0m" if highlighted else line) + "\n")
        output.flush()
        previous_size = (width, height)
        previous_count = len(lines) if len(lines) < height else 0
        key = get_key()
        if key == "cancel":
            return None
        if key == "up":
            state.cursor = max(0, state.cursor - 1)
        elif key == "down":
            state.cursor = min(len(ROWS) - 1, state.cursor + 1)
        elif key == "home":
            state.cursor = 0
        elif key == "end":
            state.cursor = len(ROWS) - 1
        elif key == "enter":
            result = state.activate()
            if result is not None:
                return result


def terminal_menu():
    import termios
    import tty

    fd = sys.stdin.fileno()
    settings = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        return menu(sys.stdout, lambda: read_key(fd))
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, settings)


def main():
    try:
        args = terminal_menu()
    except KeyboardInterrupt:
        print("Test selection cancelled. No tests were run.")
        return 130
    except (ImportError, OSError):
        print("Inline terminal menu unavailable. Use ./run_tests.sh --all or --select=CHECKS instead.", file=sys.stderr)
        return 2
    if args is None:
        print("Test selection cancelled. No tests were run.")
        return 130
    root = Path(__file__).resolve().parents[2]
    print("Starting selected tests: " + " ".join(args), flush=True)
    os.execvp("bash", ["bash", str(root / "run_tests.sh"), *args])


if __name__ == "__main__":
    sys.exit(main())
