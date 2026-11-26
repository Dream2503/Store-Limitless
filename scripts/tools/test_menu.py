"""Dependency-free terminal multi-select for the StoreLimitless test gate."""
import os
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
    ("discord", "Live: Discord upload/download"),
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
ROWS = CHECKS + ACTIONS


class Selection:
    def __init__(self):
        self.selected = set(OFFLINE)
        self.cursor = 0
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
        elif key in self.selected:
            self.selected.remove(key)
            if key == "unit":
                self.selected.discard("coverage")
        else:
            self.selected.add(key)
            if key == "coverage":
                self.selected.add("unit")
        return None

    def arguments(self):
        # Full release selections use the existing strict release-gate path.
        if RELEASE <= self.selected:
            return ["--all", *["--" + key for key in ("android", "device", "coverage") if key in self.selected]]
        return ["--select=" + ",".join(key for key, _ in CHECKS if key in self.selected)]


def menu(screen, curses):
    state = Selection()
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    screen.keypad(True)
    if hasattr(curses, "set_escdelay"):
        curses.set_escdelay(100)
    while True:
        screen.erase()
        height, width = screen.getmaxyx()
        def line(y, content, style=0):
            if 0 <= y < height and width > 1:
                try:
                    screen.addnstr(y, 0, content, width - 1, style)
                except curses.error:
                    pass
        if height < 7 or width < 25:
            line(0, "Resize terminal, or Esc to quit.")
        else:
            line(0, " StoreLimitless | Select tests", curses.A_BOLD)
            line(1, f" {len(state.selected)} selected | Python runtime always checked")
            visible = height - 5
            start = max(0, min(state.cursor - visible + 1, len(ROWS) - visible))
            for index in range(start, min(start + visible, len(ROWS))):
                key, title = ROWS[index]
                prefix = "[x]" if key in state.selected else "[ ]" if index < len(CHECKS) else "   "
                line(index - start + 2, f" {'>' if index == state.cursor else ' '} {prefix} {title}",
                     curses.A_REVERSE if index == state.cursor else curses.A_BOLD if key == "run" else 0)
            line(height - 3, state.message or " Live checks require disposable configured services.")
            line(height - 2, " Up/Down navigate | Enter/Space toggle | End: Run")
            line(height - 1, " Home: top | Esc/q: cancel | scroll with arrows")
        screen.refresh()
        key = screen.getch()
        if key in (27, ord("q"), ord("Q")):
            return None
        if height < 7 or width < 25:
            continue
        if key == curses.KEY_UP:
            state.cursor = max(0, state.cursor - 1)
        elif key == curses.KEY_DOWN:
            state.cursor = min(len(ROWS) - 1, state.cursor + 1)
        elif key == curses.KEY_HOME:
            state.cursor = 0
        elif key == curses.KEY_END:
            state.cursor = len(ROWS) - 1
        elif key in (10, 13, ord(" "), curses.KEY_ENTER):
            result = state.activate()
            if result is not None:
                return result


def main():
    try:
        import curses
        args = curses.wrapper(menu, curses)
    except ImportError:
        print("Terminal menu requires Python curses. Use ./run_tests.sh --all or --select=CHECKS instead.", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except curses.error:
        print("Terminal menu unavailable. Use ./run_tests.sh --all or --select=CHECKS instead.", file=sys.stderr)
        return 2
    if args is None:
        print("Test selection cancelled. No tests were run.")
        return 130
    root = Path(__file__).resolve().parents[2]
    print("Starting selected tests: " + " ".join(args), flush=True)
    os.execvp("bash", ["bash", str(root / "run_tests.sh"), *args])


if __name__ == "__main__":
    sys.exit(main())
