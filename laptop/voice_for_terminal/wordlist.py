"""Global and per-project word lists: hints for the Whisper `initial_prompt`, and snippets to paste.

Everything here is local: plain text files the user writes, the focused window as the
desktop reports it, and the names and working directories of its processes. Nothing is scraped from
project source files and nothing is written to disk.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys

from voice_for_terminal.macos import MacAccessibility
from voice_for_terminal.paste import sanitize_for_paste
from voice_for_terminal.win32 import Win32Desktop


logger = logging.getLogger(__name__)

GLOBAL_FILE_NAME = "dictionary.txt"
PROJECT_FILE_NAME = ".voice-for-terminal.txt"
WORDS_SECTION = "words"
SNIPPETS_SECTION = "snippets"
SNIPPET_SEPARATOR = "=>"
# Whisper reads at most 223 prompt tokens (the end of the prompt wins). Technical and Turkish
# terms cost 2-3 characters a token, so 400 characters stays safely inside that on every language.
PROMPT_BUDGET_CHARS = 400
MAX_TERM_CHARS = 64
_TRAILING_PUNCTUATION = ".,;:!?\u2026"
_FOLD_TURKISH_I = str.maketrans("İIı", "iii")
_SECTION_HEADER = re.compile(r"^\[([^\]]*)\]$")
# A path written in a window title, only where a word starts: C:\code\app on Windows, else ~, ~/code/app
# or /home/me/app. Group 1 is the rest of the title; the path in it ends at one of the _PATH_CUT matches.
_PATH_START = r"[A-Za-z]:[\\/](?=[^\s\\/])" if sys.platform == "win32" else r"~(?=[\s/:)\]]|$)|/(?=[^\s/])"
_TITLE_PATH = re.compile(rf"""(?<![^\s:;"'<>|(\[])(?=((?:{_PATH_START}).*))""")
_PATH_CUT = re.compile(r"""(\s+|[:;"'<>|)\]])""")
# Windows ignores spaces and periods at the end of a path.
_IGNORED_PATH_END = " ." if sys.platform == "win32" else " "
# Programs whose visible shell runs outside the window's process tree. tmux names its client "tmux: client".
_DETACHED_SHELL_PROGRAM = re.compile(
    r"(?:tmux|tmate|screen|zellij|herdr|byobu|abduco|dtach|ssh|autossh|plink|mosh|mosh-client|et)"
    r"(?:\.exe|:.*|-\d.*)?",
    re.IGNORECASE,
)
_COMMAND_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True)
class FocusedWindow:
    """What the desktop says about the window that has the focus."""

    title: str
    pid: int


@dataclass(frozen=True)
class WindowProcesses:
    """The programs running in a window; a working directory that cannot be read is None."""

    names: list[str] = field(default_factory=list)
    cwds: list[Path | None] = field(default_factory=list)


def _section_lines(text: str, wanted: str) -> Iterator[str]:
    """The lines of one section, without blank lines and `#` comments.

    Lines before any `[section]` header belong to `[words]`.
    """
    section = WORDS_SECTION
    for line in text.lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        header = _SECTION_HEADER.match(line)
        if header:
            section = header.group(1).strip().lower()
        elif section == wanted:
            yield line


def parse_word_list(text: str) -> list[str]:
    """Read the `[words]` terms of a word list file.

    One term per line. Blank lines and lines starting with `#` are ignored. Lines before
    any `[section]` header belong to `[words]`; every other section (such as `[snippets]`)
    is skipped up to the next header. Over-long lines are dropped.
    """
    return [line for line in _section_lines(text, WORDS_SECTION) if len(line) <= MAX_TERM_CHARS]


def normalize_trigger(text: str) -> str:
    """A trigger phrase or Transcript compared ignoring case, extra spaces and trailing punctuation."""
    phrase = " ".join(text.split()).rstrip(_TRAILING_PUNCTUATION + " ")
    return phrase.translate(_FOLD_TURKISH_I).casefold()


def _snippet_pairs(text: str) -> Iterator[tuple[str, str]]:
    """The `(trigger as written, expanded text)` of each valid `[snippets]` line."""
    for line in _section_lines(text, SNIPPETS_SECTION):
        trigger, separator, expansion = line.partition(SNIPPET_SEPARATOR)
        trigger, expansion = trigger.strip(), expansion.strip()
        if separator and normalize_trigger(trigger) and expansion:
            yield trigger, expansion


def parse_snippets(text: str) -> dict[str, str]:
    """Read the `[snippets]` lines of a word list file as `{normalized trigger: expanded text}`.

    One `trigger phrase => expanded text` per line. Blank lines, `#` comments and lines
    outside `[snippets]` are ignored, as are lines with no `=>` or an empty trigger or
    text. A trigger written twice keeps its last text.
    """
    return {normalize_trigger(trigger): expansion for trigger, expansion in _snippet_pairs(text)}


def parse_triggers(text: str) -> list[str]:
    """The trigger phrases of the `[snippets]` lines as written. Over-long ones are dropped."""
    return [trigger for trigger, _ in _snippet_pairs(text) if len(trigger) <= MAX_TERM_CHARS]


def _read_file(path: Path) -> str:
    """The text of a word list file; a missing, unreadable or undecodable file is empty."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Ignoring word list %s: %s", path, exc)
        return ""


def read_snippets(path: Path) -> dict[str, str]:
    """The snippets in `path`; a missing, unreadable or undecodable file has none."""
    return parse_snippets(_read_file(path))


def read_triggers(path: Path) -> list[str]:
    """The trigger phrases in `path`; a missing, unreadable or undecodable file has none."""
    return parse_triggers(_read_file(path))


def read_word_list(path: Path) -> list[str]:
    """The terms in `path`; a missing, unreadable or undecodable file has none."""
    return parse_word_list(_read_file(path))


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
    skipped = 0
    for term in (*project_terms, *global_terms):
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        cost = len(term) + 2  # ", "
        if used + cost > budget:
            skipped += 1
            continue
        chosen.append(term)
        used += cost
    if skipped:
        logger.info("%d of %d word list terms did not fit the %d-character prompt budget", skipped, len(seen), budget)
    return ", ".join(part for part in (base_prompt, ", ".join(chosen)) if part)


def find_project_file(directory: Path) -> Path | None:
    """Walk up from `directory`, with symlinks resolved, to the nearest `.voice-for-terminal.txt`."""
    directory = Path(os.path.realpath(directory))
    for candidate in (directory, *directory.parents):
        file = candidate / PROJECT_FILE_NAME
        try:
            if file.is_file():
                return file
        except OSError:
            return None
    return None


def _trim_path_end(path: Path) -> Path:
    return Path(str(path).rstrip(_IGNORED_PATH_END)) if path.name.rstrip(_IGNORED_PATH_END) else path


def _title_directories(title: str) -> list[Path]:
    """The directories that the paths in `title` name; a path to a file names its directory.

    Names may contain spaces and brackets, so each path is cut at every place it could end and the
    longest existing one wins. When a longer piece of it exists than any cut (`/code/app two` in
    `/code/app two/gone.py`), the title names something missing and no shorter cut is used.
    """
    found: list[Path] = []
    for match in _TITLE_PATH.finditer(title):
        pieces = _PATH_CUT.split(match.group(1))
        cuts = {
            _trim_path_end(Path(os.path.expanduser("".join(pieces[:end])))) for end in range(1, len(pieces) + 1, 2)
        }
        prefixes = cuts.union(_trim_path_end(parent) for cut in cuts for parent in cut.parents)
        existing = [path for path in prefixes if os.path.exists(path)]
        longest = max(existing, key=lambda path: len(str(path)), default=None)
        if longest in cuts:
            found.append(longest.parent if longest.is_file() else longest)
    return found


def detect_project_file(
    window: FocusedWindow | None,
    *,
    window_processes: Callable[[int], WindowProcesses],
) -> Path | None:
    """The word list of the project open in `window`, or None whenever that is not certain.

    A path in the window title (terminals show their working directory there) is the most
    specific evidence; without one, the working directories of the programs in the window are
    used. Every directory must lead to the same project file, and where working directories are
    known, one of them must lead to the title's project too: anything else means None, never a
    guess. Neither source is trusted when the window runs a terminal multiplexer or ssh, whose
    visible shell is not in the window's process tree, or when the processes cannot be listed to
    rule that out.
    """
    if window is None:
        logger.info("No focused window; using the global word list only")
        return None
    processes = window_processes(window.pid)
    if not processes.names or any(_DETACHED_SHELL_PROGRAM.fullmatch(name) for name in processes.names):
        logger.info("Active project hidden by a multiplexer, ssh or unknown processes; using the global word list only")
        return None
    cwd_files = {cwd and find_project_file(cwd) for cwd in processes.cwds}
    title_files = {find_project_file(directory) for directory in _title_directories(window.title)}
    files = title_files or cwd_files
    if len(files) != 1 or None in files or (cwd_files and not files <= cwd_files):
        logger.info(
            "Active project unclear (%d project files from the title, %d from programs); using the global word list only",
            len(title_files - {None}),
            len(cwd_files - {None}),
        )
        return None
    return files.pop()


def focused_window(
    *,
    platform: str = sys.platform,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    desktop: Win32Desktop | None = None,
    accessibility: MacAccessibility | None = None,
) -> FocusedWindow | None:
    """The focused window on Windows, macOS and Hyprland, or None when it is unknown."""
    if platform == "win32":
        found = (desktop or Win32Desktop()).foreground_window()
        return FocusedWindow(*found) if found else None
    if platform == "darwin":
        found = (accessibility or MacAccessibility()).focused_window()
        return FocusedWindow(*found) if found else None
    return _hyprland_focused_window(run)


def _hyprland_focused_window(run: Callable[..., subprocess.CompletedProcess[str]]) -> FocusedWindow | None:
    try:
        out = run(
            ["hyprctl", "-j", "activewindow"],
            check=True,
            capture_output=True,
            text=True,
            timeout=_COMMAND_TIMEOUT_SECONDS,
        ).stdout
        data = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    title = data.get("title")
    if not isinstance(pid, int) or pid <= 0:
        return None
    return FocusedWindow(title=title if isinstance(title, str) else "", pid=pid)


def window_processes(
    pid: int,
    *,
    platform: str = sys.platform,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    desktop: Win32Desktop | None = None,
    proc_root: Path = Path("/proc"),
) -> WindowProcesses:
    """The process `pid` and its descendants, with working directories on Linux only."""
    if platform == "win32":
        table = (desktop or Win32Desktop()).processes()
    elif platform == "darwin":
        table = _ps_table(run)
    else:
        table = _proc_table(proc_root)
    if pid not in table:
        return WindowProcesses()
    family = [pid]
    for member in family:
        family += [child for child, (parent, _) in table.items() if parent == member and child not in family]
    # A terminal keeps the directory it was started from; only the programs inside it say what is open.
    cwds = _proc_cwds(family[1:] or family, proc_root) if platform == "linux" else []
    return WindowProcesses(names=[table[member][1] for member in family], cwds=cwds)


def _ps_table(run: Callable[..., subprocess.CompletedProcess[str]]) -> dict[int, tuple[int, str]]:
    """Parent pid and program name of every process, from macOS `ps`."""
    try:
        out = run(
            ["/bin/ps", "-axo", "pid=,ppid=,comm="],
            check=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=_COMMAND_TIMEOUT_SECONDS,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    rows = (line.split(maxsplit=2) for line in out.splitlines())
    return {int(row[0]): (int(row[1]), row[2].rsplit("/", 1)[-1]) for row in rows if len(row) == 3}


def _proc_table(proc_root: Path) -> dict[int, tuple[int, str]]:
    """Parent pid and program name of every process, from Linux `/proc`."""
    table: dict[int, tuple[int, str]] = {}
    try:
        for entry in proc_root.iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                stat = (entry / "stat").read_text(encoding="utf-8", errors="replace")
                # The program name (field 2) may contain spaces and parentheses.
                head, tail = stat.rsplit(")", 1)
                table[int(entry.name)] = (int(tail.split()[1]), head.split("(", 1)[1])
            except (OSError, ValueError, IndexError):
                continue
    except OSError:
        return {}
    return table


def _proc_cwds(pids: Iterable[int], proc_root: Path) -> list[Path | None]:
    cwds: list[Path | None] = []
    for pid in pids:
        try:
            cwd = Path(os.readlink(proc_root / str(pid) / "cwd"))
        except (FileNotFoundError, ProcessLookupError):
            continue  # the process has exited
        except OSError:
            cwd = None
        if cwd not in cwds:
            cwds.append(cwd)
    return cwds


class WordLists:
    """Builds the `initial_prompt` and expands snippets for one Dictation from the global and project files."""

    def __init__(
        self,
        global_path: Path,
        base_prompt: str = "",
        *,
        focused_window: Callable[[], FocusedWindow | None] = focused_window,
        window_processes: Callable[[int], WindowProcesses] = window_processes,
    ) -> None:
        self._global_path = global_path
        self._base_prompt = base_prompt
        self._focused_window = focused_window
        self._window_processes = window_processes

    def prompt(self) -> str:
        """The prompt for a Dictation that starts now. Never raises.

        Snippet triggers come last, where Whisper weighs them most: after code words such as
        `OrderService` alone it joins a spoken trigger ("commitMessage"), which then matches nothing.
        """
        project_terms: list[str] = []
        project_triggers: list[str] = []
        try:
            project_file = detect_project_file(self._focused_window(), window_processes=self._window_processes)
            if project_file is not None:
                project_terms = read_word_list(project_file)
                project_triggers = read_triggers(project_file)
                if project_terms:
                    logger.info("Applied project word list %s", project_file)
        except Exception:
            logger.exception("Project detection failed; using the global word list only")
        return build_prompt(
            self._base_prompt,
            project_terms,
            [*read_word_list(self._global_path), *project_triggers, *read_triggers(self._global_path)],
        )

    def expand(self, transcript: str) -> str:
        """The snippet text when the Transcript is exactly a saved trigger phrase, else the Transcript.

        Project snippets win over global ones. The result still goes through `sanitize_for_paste`.
        Never raises.
        """
        trigger = normalize_trigger(transcript)
        if not trigger:
            return transcript
        snippets = read_snippets(self._global_path)
        try:
            project_file = detect_project_file(self._focused_window(), window_processes=self._window_processes)
            if project_file is not None:
                snippets.update(read_snippets(project_file))
        except Exception:
            logger.exception("Project detection failed; using the global snippets only")
        expansion = snippets.get(trigger)
        if expansion is None:
            return transcript
        logger.info("Expanded snippet %r", trigger)
        return sanitize_for_paste(expansion)
