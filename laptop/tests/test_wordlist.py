"""Tests for the global and per-project word lists, with injected windows and process trees."""

from __future__ import annotations

from collections.abc import Callable
import http.client
import logging
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest

from voice_for_terminal.config import Config
from voice_for_terminal.macos import MacAccessibility
from voice_for_terminal.server import VoiceForTerminalServer
from voice_for_terminal.speed import SAMPLE_CLIP
from voice_for_terminal.transcribe import WhisperTranscriber
from voice_for_terminal.win32 import Win32Desktop
from voice_for_terminal.wordlist import (
    PROJECT_FILE_NAME,
    FocusedWindow,
    WindowProcesses,
    WordLists,
    build_prompt,
    detect_project_file,
    find_project_file,
    focused_window,
    parse_word_list,
    read_word_list,
    window_processes,
)


# --- parsing -----------------------------------------------------------------


def test_parses_plain_terms_comments_and_blank_lines() -> None:
    text = "# my words\n\nHyprland\n  Tailscale  \n#59\nC#\n"
    assert parse_word_list(text) == ["Hyprland", "Tailscale", "C#"]


def test_words_header_is_optional_and_case_insensitive() -> None:
    assert parse_word_list("early\n[Words]\nlate\n") == ["early", "late"]


def test_unknown_sections_are_skipped_until_the_next_words_header() -> None:
    text = "one\n[snippets]\nsig = best regards\nother\n[words]\ntwo\n[later]\nthree\n"
    assert parse_word_list(text) == ["one", "two"]


def test_drops_over_long_lines_and_strips_a_byte_order_mark() -> None:
    assert parse_word_list("\ufeffkept\n" + "x" * 65 + "\n") == ["kept"]


@pytest.mark.parametrize("text", ["", "\n\n", "# only a comment\n", "[words]\n", "[snippets]\na = b\n"])
def test_empty_and_comment_only_files_have_no_terms(text: str) -> None:
    assert parse_word_list(text) == []


def test_malformed_lines_never_raise() -> None:
    # `[]` is a header with an empty name, so it starts a skipped section.
    assert parse_word_list("[unclosed\n]\n\x00\n[]\nskipped\n") == ["[unclosed", "]", "\x00"]


def test_read_word_list_handles_missing_directory_and_bad_bytes(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    assert read_word_list(tmp_path / "missing.txt") == []
    assert read_word_list(tmp_path) == []  # a directory cannot be read
    bad = tmp_path / "bad.txt"
    bad.write_bytes(b"\xff\xfe\x00bad")
    with caplog.at_level(logging.WARNING):
        assert read_word_list(bad) == []
    assert "Ignoring word list" in caplog.text
    good = tmp_path / "good.txt"
    good.write_text("Müşteri\n", encoding="utf-8")
    assert read_word_list(good) == ["Müşteri"]


# --- merging and prompt bounds ----------------------------------------------


def test_project_terms_come_first_and_duplicates_are_dropped_ignoring_case() -> None:
    prompt = build_prompt("", ["Whisper", "kubectl"], ["whisper", "Hyprland", "KUBECTL"])
    assert prompt == "Whisper, kubectl, Hyprland"


def test_configured_prompt_is_kept_whole_and_first() -> None:
    assert build_prompt(" Claude Code ", ["pytest"], ["Wayland"]) == "Claude Code, pytest, Wayland"
    assert build_prompt("Claude Code", [], []) == "Claude Code"
    assert build_prompt("", [], []) == ""


def test_prompt_never_exceeds_the_budget_and_project_terms_win() -> None:
    project = [f"project{i:02d}" for i in range(10)]
    global_ = [f"global{i:02d}" for i in range(50)]
    prompt = build_prompt("", project, global_, budget=150)
    assert len(prompt) <= 150
    assert prompt.startswith(", ".join(project))
    assert "global00" in prompt and "global49" not in prompt


def test_term_too_big_for_the_rest_of_the_budget_is_skipped_not_fatal() -> None:
    assert build_prompt("", ["a" * 30, "short"], [], budget=20) == "short"


def test_long_configured_prompt_is_kept_and_leaves_no_room_for_terms() -> None:
    base = "x" * 500
    assert build_prompt(base, ["term"], ["other"]) == base


# --- project file lookup and detection --------------------------------------


@pytest.fixture
def workspace(tmp_path: Path) -> SimpleNamespace:
    app = tmp_path / "app"
    (app / "src" / "deep").mkdir(parents=True)
    (app / PROJECT_FILE_NAME).write_text("appterm\n", encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    (other / PROJECT_FILE_NAME).write_text("otherterm\n", encoding="utf-8")
    bare = tmp_path / "bare"
    bare.mkdir()
    return SimpleNamespace(root=tmp_path, app=app, other=other, bare=bare)


def _in_window(*cwds: Path | None, names: tuple[str, ...] = ("terminal", "bash")) -> Callable[[int], WindowProcesses]:
    return lambda _pid: WindowProcesses(names=list(names), cwds=list(cwds))


def test_find_project_file_walks_up_to_the_nearest_file(workspace: SimpleNamespace) -> None:
    nested = workspace.app / "src" / "deep"
    assert find_project_file(nested) == workspace.app / PROJECT_FILE_NAME
    (workspace.app / "src" / PROJECT_FILE_NAME).write_text("inner\n", encoding="utf-8")
    assert find_project_file(nested) == workspace.app / "src" / PROJECT_FILE_NAME


def test_find_project_file_is_none_when_no_ancestor_has_one(tmp_path: Path) -> None:
    lonely = tmp_path / "a" / "b"
    lonely.mkdir(parents=True)
    # Anything above tmp_path is outside the test; only require that tmp_path itself has none.
    found = find_project_file(lonely)
    assert found is None or tmp_path not in found.parents


def test_detects_the_project_from_a_path_in_the_window_title(workspace: SimpleNamespace) -> None:
    window = FocusedWindow(title=f"me@host: {workspace.app / 'src'}", pid=1)
    assert detect_project_file(window, window_processes=_in_window()) == workspace.app / PROJECT_FILE_NAME


def test_detects_the_project_from_the_process_working_directory(workspace: SimpleNamespace) -> None:
    window = FocusedWindow(title="Terminal", pid=42)
    found = detect_project_file(window, window_processes=_in_window(workspace.app / "src"))
    assert found == workspace.app / PROJECT_FILE_NAME


def test_title_path_picks_the_project_among_the_working_directories(workspace: SimpleNamespace) -> None:
    window = FocusedWindow(title=str(workspace.other), pid=42)
    found = detect_project_file(window, window_processes=_in_window(workspace.app, workspace.bare, workspace.other))
    assert found == workspace.other / PROJECT_FILE_NAME


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_a_project_reached_through_a_symlink_is_one_project(workspace: SimpleNamespace) -> None:
    link = workspace.root / "code"
    link.symlink_to(workspace.app, target_is_directory=True)
    # Shells show the path as typed in the title; /proc always reports the resolved one.
    window = FocusedWindow(title=f"me@host:{link}/src", pid=1)
    found = detect_project_file(window, window_processes=_in_window(workspace.app / "src"))
    assert found == workspace.app / PROJECT_FILE_NAME
    both = FocusedWindow(title=f"{link}: {workspace.app}", pid=1)
    assert detect_project_file(both, window_processes=_in_window()) == workspace.app / PROJECT_FILE_NAME


@pytest.mark.parametrize("unreadable", [False, True])
def test_title_path_that_no_working_directory_confirms_is_unsure(workspace: SimpleNamespace, unreadable: bool) -> None:
    window = FocusedWindow(title=f"git -C {workspace.other} log", pid=42)
    processes = _in_window(None if unreadable else workspace.app)
    assert detect_project_file(window, window_processes=processes) is None


def test_title_path_to_a_directory_without_a_project_file_is_not_overruled(workspace: SimpleNamespace) -> None:
    window = FocusedWindow(title=str(workspace.bare), pid=42)
    assert detect_project_file(window, window_processes=_in_window(workspace.app)) is None


def test_title_path_with_spaces_is_not_cut_to_another_project(workspace: SimpleNamespace) -> None:
    spaced = workspace.root / "app two"
    spaced.mkdir()
    window = FocusedWindow(title=f"{spaced} - Code", pid=1)
    assert detect_project_file(window, window_processes=_in_window()) is None
    (spaced / PROJECT_FILE_NAME).write_text("spaced\n", encoding="utf-8")
    assert detect_project_file(window, window_processes=_in_window()) == spaced / PROJECT_FILE_NAME


@pytest.mark.parametrize(
    ("folder", "title"),
    [
        ("other", "{}/main.py - Editor"),
        ("other", "main.py ({}) - GVIM"),
        ("other", "[{}] main.py"),
        ("other", "'{}': vim src/main.py"),
        ("app two", "{}/main.py - Editor"),
        ("app (two)", "main.py ({}) - GVIM"),
        ("app's", "{} - Editor"),
        ("other", "{} | main"),
        ("other", "{} / main"),
        ("other", "{} "),
        pytest.param(
            "other", "{}... main", marks=pytest.mark.skipif(sys.platform != "win32", reason="a name on other systems")
        ),
    ],
)
def test_title_names_a_file_or_a_folder_with_punctuation(workspace: SimpleNamespace, folder: str, title: str) -> None:
    project = workspace.root / folder
    project.mkdir(exist_ok=True)
    (project / PROJECT_FILE_NAME).write_text("term\n", encoding="utf-8")
    (project / "main.py").touch()
    found = detect_project_file(FocusedWindow(title.format(project), 1), window_processes=_in_window())
    assert found == project / PROJECT_FILE_NAME


def test_title_path_to_a_missing_file_is_not_cut_to_another_project(workspace: SimpleNamespace) -> None:
    (workspace.root / "app two").mkdir()
    window = FocusedWindow(title=f"{workspace.root / 'app two' / 'gone.py'} - Editor", pid=1)
    assert detect_project_file(window, window_processes=_in_window()) is None


@pytest.mark.parametrize(
    "title",
    ["Claude Code / fix", "fix src/tmp handling", "app/home - Code", "~5 min left", "notes.txt~", "https://tmp", "~/a/app", "/clear"],
)
def test_slashes_and_tildes_that_are_not_paths_do_not_hide_the_project(workspace: SimpleNamespace, title: str) -> None:
    found = detect_project_file(FocusedWindow(title, 1), window_processes=_in_window(workspace.app))
    assert found == workspace.app / PROJECT_FILE_NAME


@pytest.mark.skipif(sys.platform == "win32", reason="~ is not a Windows path")
@pytest.mark.parametrize(("title", "project"), [("me@host:~/app", "app"), ("~/other - fish", "other"), ("~ - fish", None)])
def test_home_paths_in_a_title(
    workspace: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, title: str, project: str | None
) -> None:
    monkeypatch.setenv("HOME", str(workspace.root))
    found = detect_project_file(FocusedWindow(title, 1), window_processes=_in_window(workspace.app, workspace.other))
    assert found == (project and workspace.root / project / PROJECT_FILE_NAME)


def test_same_project_from_several_processes_is_not_ambiguous(workspace: SimpleNamespace) -> None:
    found = detect_project_file(
        FocusedWindow("", 1), window_processes=_in_window(workspace.app, workspace.app / "src")
    )
    assert found == workspace.app / PROJECT_FILE_NAME


@pytest.mark.parametrize(
    "case",
    ["no-window", "no-processes", "unknown-title", "no-file", "two-projects", "project-and-bare", "project-and-unreadable"],
)
def test_falls_back_to_global_only_whenever_unsure(workspace: SimpleNamespace, case: str) -> None:
    window: FocusedWindow | None = FocusedWindow(title="Untitled", pid=7)
    processes = _in_window()
    if case == "no-window":
        window = None
    elif case == "no-processes":
        window = FocusedWindow(title=str(workspace.app), pid=7)
        processes = _in_window(names=())
    elif case == "unknown-title":
        window = FocusedWindow(title="/nowhere/at/all", pid=7)
    elif case == "no-file":
        processes = _in_window(workspace.bare)
    elif case == "two-projects":
        processes = _in_window(workspace.app, workspace.other)
    elif case == "project-and-bare":
        # Two shells of a single-instance terminal: the focused one may be the one outside the project.
        processes = _in_window(workspace.app, workspace.bare)
    elif case == "project-and-unreadable":
        processes = _in_window(workspace.app, None)
    assert detect_project_file(window, window_processes=processes) is None


@pytest.mark.parametrize(
    "program", ["tmux: client", "tmux", "screen", "screen-5.0.0", "zellij", "herdr", "ssh", "ssh.exe", "mosh-client"]
)
@pytest.mark.parametrize("titled", [True, False])
def test_multiplexer_or_ssh_client_makes_the_window_unsure(
    workspace: SimpleNamespace, program: str, titled: bool
) -> None:
    window = FocusedWindow(title=str(workspace.app) if titled else "Terminal", pid=1)
    processes = _in_window(workspace.app, names=("terminal", "bash", program))
    assert detect_project_file(window, window_processes=processes) is None


def test_ssh_agent_is_not_an_ssh_client(workspace: SimpleNamespace) -> None:
    processes = _in_window(workspace.app, names=("terminal", "bash", "ssh-agent"))
    found = detect_project_file(FocusedWindow("", 1), window_processes=processes)
    assert found == workspace.app / PROJECT_FILE_NAME


# --- focused window and process lookups -------------------------------------


def _fake_proc(root: Path, pid: int, parent: int, cwd: Path | None, comm: str = "proc") -> None:
    entry = root / str(pid)
    entry.mkdir()
    (entry / "stat").write_text(f"{pid} ({comm}) S {parent} 1 1 0\n", encoding="utf-8")
    if cwd is not None:
        (entry / "cwd").symlink_to(cwd, target_is_directory=True)


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_linux_window_processes_are_the_programs_inside_the_window(tmp_path: Path, workspace: SimpleNamespace) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    _fake_proc(proc, 10, 1, workspace.bare, comm="my term (x)")
    _fake_proc(proc, 11, 10, workspace.app, comm="bash")
    _fake_proc(proc, 12, 11, workspace.app, comm="claude")  # same directory is listed once
    _fake_proc(proc, 13, 1, workspace.other)  # not a descendant
    _fake_proc(proc, 14, 10, None, comm="gone")  # exited: no cwd link
    (proc / "self").mkdir()  # non-numeric entries are skipped

    def look(pid: int, root: Path = proc) -> WindowProcesses:
        return window_processes(pid, platform="linux", proc_root=root)

    inside = look(10)
    assert sorted(inside.names) == ["bash", "claude", "gone", "my term (x)"]
    assert inside.cwds == [workspace.app]  # not the directory the terminal was started from
    assert detect_project_file(FocusedWindow("Claude Code", 10), window_processes=look) == (
        workspace.app / PROJECT_FILE_NAME
    )
    assert look(13).cwds == [workspace.other]  # a window with nothing inside speaks for itself
    assert look(999) == WindowProcesses()
    assert look(10, tmp_path / "no-proc") == WindowProcesses()


def test_hyprland_window_comes_from_hyprctl() -> None:
    def hyprctl(out: str) -> FocusedWindow | None:
        return focused_window(platform="linux", run=lambda *_a, **_k: SimpleNamespace(stdout=out))

    assert hyprctl('{"title": "~/app", "pid": 5}') == FocusedWindow("~/app", 5)
    for nothing in ("{}", "[]", "not json", '{"title": "x", "pid": -1}'):
        assert hyprctl(nothing) is None

    def missing(*_args: object, **_kwargs: object) -> None:
        raise FileNotFoundError("hyprctl")

    assert focused_window(platform="linux", run=missing) is None


class FakeWindows:
    def __init__(self, title: str, child: str) -> None:
        self.title = title
        self.child = child

    def foreground_window(self) -> tuple[str, int] | None:
        return (self.title, 20) if self.title else None

    def processes(self) -> dict[int, tuple[int, str]]:
        return {20: (1, "WindowsTerminal.exe"), 21: (20, "pwsh.exe"), 22: (21, self.child), 30: (1, "ssh.exe")}


@pytest.mark.parametrize(
    ("child", "in_title", "detected"), [("node.exe", True, True), ("ssh.exe", True, False), ("node.exe", False, False)]
)
def test_windows_project_comes_from_the_focused_window_title(
    workspace: SimpleNamespace, child: str, in_title: bool, detected: bool
) -> None:
    desktop = FakeWindows(f"Administrator: {workspace.app}" if in_title else "PowerShell", child)
    found = detect_project_file(
        focused_window(platform="win32", desktop=desktop),  # type: ignore[arg-type]
        window_processes=lambda pid: window_processes(pid, platform="win32", desktop=desktop),  # type: ignore[arg-type]
    )
    assert found == (workspace.app / PROJECT_FILE_NAME if detected else None)


def test_windows_without_a_focused_window() -> None:
    assert focused_window(platform="win32", desktop=FakeWindows("", "")) is None  # type: ignore[arg-type]


@pytest.mark.skipif(sys.platform != "win32", reason="needs the Windows desktop")
def test_real_windows_lookups() -> None:
    desktop = Win32Desktop()
    assert desktop.processes()[os.getpid()][0] == os.getppid()
    found = desktop.foreground_window()  # a CI runner may have no focused window
    assert found is None or found[1] > 0


def _mac(title: str, *, trusted: bool = True, missing: str = "") -> tuple[Mock, MacAccessibility]:
    """System frameworks that serve one frontmost app (pid 20) as numbered elements."""
    api = Mock()
    attributes = {(1, "AXFocusedApplication"): 2, (2, "AXFocusedWindow"): 3, (3, "AXTitle"): 4}
    names: dict[int, str] = {}

    def create_string(_allocator: None, name: bytes, _encoding: int) -> int:
        reference = 100 + len(names)
        names[reference] = name.decode()
        return reference

    def copy_attribute(element: int, attribute: int, out: Any) -> int:
        name = names[attribute]
        if name == missing:
            return -25212  # kAXErrorNoValue
        out._obj.value = attributes[element, name]
        return 0

    def get_pid(element: int, out: Any) -> int:
        out._obj.value = {2: 20}[element]
        return 0

    def get_c_string(_string: int, buffer: Any, _size: int, _encoding: int) -> bool:
        buffer.value = title.encode()
        return True

    api.AXIsProcessTrusted.return_value = trusted
    api.AXUIElementCreateSystemWide.return_value = 1
    api.AXUIElementCopyAttributeValue.side_effect = copy_attribute
    api.AXUIElementGetPid.side_effect = get_pid
    api.CFStringCreateWithCString.side_effect = create_string
    api.CFStringGetLength.return_value = len(title)
    api.CFStringGetMaximumSizeForEncoding.side_effect = lambda length, _encoding: length * 3
    api.CFStringGetCString.side_effect = get_c_string
    with patch("ctypes.CDLL", return_value=api):
        return api, MacAccessibility()


@pytest.mark.parametrize(
    ("child", "in_title", "detected"),
    [("/usr/local/bin/node", True, True), ("/usr/bin/ssh", True, False), ("-zsh", False, False)],
)
def test_macos_project_comes_from_the_focused_window_title(
    workspace: SimpleNamespace, child: str, in_title: bool, detected: bool
) -> None:
    api, accessibility = _mac(str(workspace.app) if in_title else "Terminal çalış")
    ps = (
        "    1     0 /sbin/launchd\n"
        "   20     1 /Applications/My Term.app/Contents/MacOS/My Term\n"
        "   21    20 -zsh\n"
        f"   22    21 {child}\n"
        "   30     1 /usr/bin/ssh\n"
    )
    found = detect_project_file(
        focused_window(platform="darwin", accessibility=accessibility),
        window_processes=lambda pid: window_processes(
            pid, platform="darwin", run=lambda *_a, **_k: SimpleNamespace(stdout=ps)
        ),
    )
    assert found == (workspace.app / PROJECT_FILE_NAME if detected else None)
    # Everything created or copied is released exactly once.
    assert sorted(call.args[0] for call in api.CFRelease.call_args_list) == [1, 2, 3, 4, 100, 101, 102]


def test_macos_window_is_unknown_without_access_or_a_title() -> None:
    api, accessibility = _mac("/x", trusted=False)
    assert focused_window(platform="darwin", accessibility=accessibility) is None
    api.AXUIElementCopyAttributeValue.assert_not_called()
    api.AXIsProcessTrustedWithOptions.assert_not_called()
    for missing in ("AXFocusedApplication", "AXFocusedWindow", "AXTitle"):
        assert focused_window(platform="darwin", accessibility=_mac("/x", missing=missing)[1]) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS frameworks")
def test_real_macos_lookups() -> None:
    found = MacAccessibility().focused_window()  # None unless the runner has Accessibility access
    assert found is None or found[1] > 0
    assert window_processes(os.getpid()).names


# --- the prompt of one Dictation --------------------------------------------


def _lists(tmp_path: Path, window: FocusedWindow | None, cwds: list[Path], base: str = "") -> WordLists:
    (tmp_path / "dictionary.txt").write_text("Hyprland\nshared\n", encoding="utf-8")
    return WordLists(
        tmp_path / "dictionary.txt",
        base,
        focused_window=lambda: window,
        window_processes=_in_window(*cwds),
    )


def test_prompt_merges_project_and_global_words_and_logs_the_file(
    tmp_path: Path, workspace: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    (workspace.app / PROJECT_FILE_NAME).write_text("appterm\nshared\n", encoding="utf-8")
    lists = _lists(tmp_path, FocusedWindow("", 1), [workspace.app], base="GitHub")
    with caplog.at_level(logging.INFO):
        assert lists.prompt() == "GitHub, appterm, shared, Hyprland"
    assert f"Applied project word list {workspace.app / PROJECT_FILE_NAME}" in caplog.text


def test_log_does_not_claim_an_unreadable_project_list_was_applied(
    tmp_path: Path, workspace: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    (workspace.app / PROJECT_FILE_NAME).write_bytes(b"\xff\xfe")
    with caplog.at_level(logging.INFO):
        assert _lists(tmp_path, FocusedWindow("", 1), [workspace.app]).prompt() == "Hyprland, shared"
    assert "Ignoring word list" in caplog.text
    assert "Applied" not in caplog.text


def test_log_says_how_many_terms_did_not_fit(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        build_prompt("base", ["fits"], ["alsofits"])
        assert caplog.text == ""
        build_prompt("x" * 400, ["one", "two"], ["TWO", "three"])
    assert "3 of 3 word list terms did not fit" in caplog.text


def test_prompt_is_global_only_when_the_project_is_unclear(tmp_path: Path, workspace: SimpleNamespace) -> None:
    lists = _lists(tmp_path, FocusedWindow("", 1), [workspace.app, workspace.other])
    assert lists.prompt() == "Hyprland, shared"
    assert _lists(tmp_path, None, []).prompt() == "Hyprland, shared"


def test_prompt_survives_a_failing_window_lookup_and_a_missing_global_file(tmp_path: Path) -> None:
    def boom() -> FocusedWindow:
        raise RuntimeError("compositor gone")

    assert WordLists(tmp_path / "none.txt", "base", focused_window=boom).prompt() == "base"
    assert WordLists(tmp_path / "none.txt", focused_window=lambda: None).prompt() == ""


def test_config_places_the_global_file_next_to_config_toml(tmp_path: Path) -> None:
    assert Config(config_path=tmp_path / "cfg" / "config.toml").dictionary_path == tmp_path / "cfg" / "dictionary.txt"


# --- reaching Whisper ---------------------------------------------------------


def test_whisper_uses_the_prompt_of_each_dictation(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    class FakeModel:
        def transcribe(self, audio, *, initial_prompt, **_kwargs):
            seen.append(initial_prompt)
            return [SimpleNamespace(text=" hi ")], SimpleNamespace(duration=1.0, language="en", language_probability=1.0)

    transcriber = WhisperTranscriber(initial_prompt="configured")
    transcriber._model = FakeModel()
    clip = SAMPLE_CLIP.read_bytes()
    assert transcriber.transcribe(clip) == "hi"
    assert transcriber.transcribe(clip, initial_prompt=" merged, words ") == "hi"
    assert transcriber.transcribe(clip, initial_prompt="  ") == "hi"
    assert seen == ["configured", "merged, words", None]


def test_server_gives_each_dictation_a_fresh_prompt() -> None:
    prompts: list[str | None] = []
    current = ["first"]

    class Stub:
        def transcribe(self, audio_bytes: bytes, *, language: str | None = None, initial_prompt: str | None = None) -> str:
            prompts.append(initial_prompt)
            return "ok"

    class Lists:
        def prompt(self) -> str:
            return current[0]

        def expand(self, transcript: str) -> str:
            return transcript

    server = VoiceForTerminalServer(
        ("127.0.0.1", 0), token="t", transcriber=Stub(), paste_enabled=False, word_lists=Lists()  # type: ignore[arg-type]
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for value in ("first", "second"):
            current[0] = value
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            conn.request("POST", "/dictate", body=b"audio", headers={"Authorization": "Bearer t"})
            assert conn.getresponse().status == 200
            conn.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    assert prompts == ["first", "second"]
