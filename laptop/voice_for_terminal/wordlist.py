"""Global and per-project word lists that become Whisper's `initial_prompt`.

Everything here is local: plain text files the user writes, the focused window as the
desktop reports it, and the working directories of its processes. Nothing is scraped from
project source files and nothing is written to disk.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
import subprocess
import sys


logger = logging.getLogger(__name__)

GLOBAL_FILE_NAME = "dictionary.txt"
PROJECT_FILE_NAME = ".voice-for-terminal.txt"
WORDS_SECTION = "words"
# Whisper reads at most 223 prompt tokens (the end of the prompt wins). Technical and Turkish
# terms cost 2-3 characters a token, so 400 characters stays safely inside that on every language.
PROMPT_BUDGET_CHARS = 400
MAX_TERM_CHARS = 64
_SECTION_HEADER = re.compile(r"^\[([^\]]*)\]$")
# A path written in a window title: ~/code/app, /home/me/app or C:\code\app.
_TITLE_PATH = re.compile(r"(?:~|[A-Za-z]:)?[\\/][^\s:;\"'<>|]*|~")
_HYPRCTL_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True)
class FocusedWindow:
    """What the desktop says about the window that has the focus."""

    title: str = ""
    pid: int | None = None


def parse_word_list(text: str) -> list[str]:
    """Read the `[words]` terms of a word list file.

    One term per line. Blank lines and lines starting with `#` are ignored. Lines before
    any `[section]` header belong to `[words]`; every other section (such as a future
    `[snippets]`) is skipped up to the next header. Over-long lines are dropped.
    """
    terms: list[str] = []
    section = WORDS_SECTION
    for line in text.lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        header = _SECTION_HEADER.match(line)
        if header:
            section = header.group(1).strip().lower()
        elif section == WORDS_SECTION and len(line) <= MAX_TERM_CHARS:
            terms.append(line)
    return terms


def read_word_list(path: Path) -> list[str]:
    """The terms in `path`; a missing, unreadable or undecodable file has none."""
    try:
        return parse_word_list(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Ignoring word list %s: %s", path, exc)
        return []


def build_prompt(
    base_prompt: str,
    project_terms: Iterable[str],
    global_terms: Iterable[str],
    *,
    budget: int = PROMPT_BUDGET_CHARS,
) -> str:
    """Append word list terms to the `initial_prompt` from config.toml.

    The configured prompt is kept whole. Terms are deduplicated ignoring case, project
    terms come before global ones, and a term that does not fit the remaining budget is skipped.
    """
    base_prompt = base_prompt.strip()
    used = len(base_prompt)
    seen: set[str] = set()
    chosen: list[str] = []
    for term in (*project_terms, *global_terms):
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        cost = len(term) + 2  # ", "
        if used + cost > budget:
            continue
        chosen.append(term)
        used += cost
    return ", ".join(part for part in (base_prompt, ", ".join(chosen)) if part)


def find_project_file(directory: Path) -> Path | None:
    """Walk up from `directory` to the nearest `.voice-for-terminal.txt`."""
    for candidate in (directory, *directory.parents):
        file = candidate / PROJECT_FILE_NAME
        try:
            if file.is_file():
                return file
        except OSError:
            return None
    return None


def _title_directories(title: str) -> list[Path]:
    found: list[Path] = []
    for match in _TITLE_PATH.findall(title):
        path = Path(match.rstrip("/\\") or match).expanduser()
        try:
            if path.is_dir() and path not in found:
                found.append(path)
        except OSError:
            continue
    return found


def detect_project_file(
    window: FocusedWindow | None,
    *,
    process_cwds: Callable[[int], list[Path]],
) -> Path | None:
    """The word list of the project open in `window`, or None whenever that is not certain.

    A path in the window title (terminals show their working directory there) is the most
    specific evidence; without one, the working directories of the window's process and its
    children are used. Every directory must lead to the same project file: no window, no
    project file, or two different project files all mean None, never a guess.
    """
    if window is None:
        logger.info("No focused window; using the global word list only")
        return None
    directories = _title_directories(window.title)
    if not directories and window.pid is not None:
        directories = process_cwds(window.pid)
    files = {find_project_file(directory) for directory in directories}
    if len(files) != 1 or None in files:
        logger.info(
            "Active project unclear (%d directories, %d project files); using the global word list only",
            len(directories),
            len(files - {None}),
        )
        return None
    return files.pop()


def hyprland_focused_window() -> FocusedWindow | None:
    """The focused window under Hyprland, or None on any other desktop."""
    if sys.platform != "linux":
        return None
    try:
        out = subprocess.run(
            ["hyprctl", "-j", "activewindow"],
            check=True,
            capture_output=True,
            text=True,
            timeout=_HYPRCTL_TIMEOUT_SECONDS,
        ).stdout
        data = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not isinstance(data, dict) or not data:
        return None
    pid = data.get("pid")
    title = data.get("title")
    return FocusedWindow(
        title=title if isinstance(title, str) else "",
        pid=pid if isinstance(pid, int) and pid > 0 else None,
    )


def proc_cwds(pid: int, proc_root: Path = Path("/proc")) -> list[Path]:
    """Working directories of `pid` and all its descendants (Linux `/proc`; empty elsewhere)."""
    parent_of: dict[int, int] = {}
    try:
        for entry in proc_root.iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                stat = (entry / "stat").read_text(encoding="utf-8", errors="replace")
                # The command name (field 2) may contain spaces and parentheses.
                parent_of[int(entry.name)] = int(stat.rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
    except OSError:
        return []
    family = {pid}
    grew = True
    while grew:
        grew = False
        for child, parent in parent_of.items():
            if parent in family and child not in family:
                family.add(child)
                grew = True
    cwds: list[Path] = []
    for member in sorted(family):
        try:
            cwd = (proc_root / str(member) / "cwd").resolve(strict=True)
        except OSError:
            continue
        if cwd not in cwds:
            cwds.append(cwd)
    return cwds


class WordLists:
    """Builds the `initial_prompt` for one Dictation from the global and project word lists."""

    def __init__(
        self,
        global_path: Path,
        base_prompt: str = "",
        *,
        focused_window: Callable[[], FocusedWindow | None] = hyprland_focused_window,
        process_cwds: Callable[[int], list[Path]] = proc_cwds,
        budget: int = PROMPT_BUDGET_CHARS,
    ) -> None:
        self._global_path = global_path
        self._base_prompt = base_prompt
        self._focused_window = focused_window
        self._process_cwds = process_cwds
        self._budget = budget

    def prompt(self) -> str:
        """The prompt for a Dictation that starts now. Never raises."""
        project_terms: list[str] = []
        try:
            project_file = detect_project_file(self._focused_window(), process_cwds=self._process_cwds)
            if project_file is not None:
                project_terms = read_word_list(project_file)
                logger.info("Applied project word list %s", project_file)
        except Exception:
            logger.exception("Project detection failed; using the global word list only")
        return build_prompt(
            self._base_prompt,
            project_terms,
            read_word_list(self._global_path),
            budget=self._budget,
        )
