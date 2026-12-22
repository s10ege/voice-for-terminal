"""Tests for the global and per-project word lists, with injected windows and process trees."""

from __future__ import annotations

import http.client
import logging
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

from voice_for_terminal.config import Config
from voice_for_terminal.server import VoiceForTerminalServer
from voice_for_terminal.speed import SAMPLE_CLIP
from voice_for_terminal.transcribe import WhisperTranscriber
from voice_for_terminal.wordlist import (
    PROJECT_FILE_NAME,
    FocusedWindow,
    WordLists,
    build_prompt,
    detect_project_file,
    find_project_file,
    parse_word_list,
    proc_cwds,
    read_word_list,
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


def _no_cwds(_pid: int) -> list[Path]:
    raise AssertionError("process working directories must not be read")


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
    window = FocusedWindow(title=f"me@host: {workspace.app}/src", pid=None)
    assert detect_project_file(window, process_cwds=_no_cwds) == workspace.app / PROJECT_FILE_NAME


def test_detects_the_project_from_the_process_working_directory(workspace: SimpleNamespace) -> None:
    window = FocusedWindow(title="Terminal", pid=42)
    found = detect_project_file(window, process_cwds=lambda pid: [workspace.app / "src"] if pid == 42 else [])
    assert found == workspace.app / PROJECT_FILE_NAME


def test_title_path_wins_over_process_working_directories(workspace: SimpleNamespace) -> None:
    window = FocusedWindow(title=str(workspace.other), pid=42)
    assert detect_project_file(window, process_cwds=_no_cwds) == workspace.other / PROJECT_FILE_NAME


def test_same_project_from_several_processes_is_not_ambiguous(workspace: SimpleNamespace) -> None:
    window = FocusedWindow(pid=1)
    found = detect_project_file(window, process_cwds=lambda _pid: [workspace.app, workspace.app / "src"])
    assert found == workspace.app / PROJECT_FILE_NAME


@pytest.mark.parametrize(
    "case",
    ["no-window", "no-pid", "unknown-title", "no-file", "two-projects", "project-and-bare"],
)
def test_falls_back_to_global_only_whenever_unsure(workspace: SimpleNamespace, case: str) -> None:
    window: FocusedWindow | None = FocusedWindow(title="Untitled", pid=7)
    cwds: list[Path] = []
    if case == "no-window":
        window = None
    elif case == "no-pid":
        window = FocusedWindow(title="Terminal")
    elif case == "unknown-title":
        window = FocusedWindow(title="/nowhere/at/all", pid=None)
    elif case == "no-file":
        cwds = [workspace.bare]
    elif case == "two-projects":
        cwds = [workspace.app, workspace.other]
    elif case == "project-and-bare":
        cwds = [workspace.app, workspace.bare]
    assert detect_project_file(window, process_cwds=lambda _pid: cwds) is None


# --- /proc process tree -----------------------------------------------------


def _fake_proc(root: Path, pid: int, parent: int, cwd: Path | None, comm: str = "proc") -> None:
    entry = root / str(pid)
    entry.mkdir()
    (entry / "stat").write_text(f"{pid} ({comm}) S {parent} 1 1 0\n", encoding="utf-8")
    if cwd is not None:
        (entry / "cwd").symlink_to(cwd, target_is_directory=True)


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_proc_cwds_collects_the_window_process_and_its_descendants(tmp_path: Path, workspace: SimpleNamespace) -> None:
    proc = tmp_path / "proc"
    proc.mkdir()
    _fake_proc(proc, 10, 1, workspace.bare, comm="my term (x)")
    _fake_proc(proc, 11, 10, workspace.app)
    _fake_proc(proc, 12, 11, workspace.app)  # same directory is listed once
    _fake_proc(proc, 13, 1, workspace.other)  # not a descendant
    _fake_proc(proc, 14, 10, None)  # exited: no cwd link
    (proc / "self").mkdir()  # non-numeric entries are skipped
    assert proc_cwds(10, proc) == [workspace.bare.resolve(), workspace.app.resolve()]
    assert proc_cwds(999, proc_root=proc) == []
    assert proc_cwds(10, tmp_path / "no-proc") == []


# --- the prompt of one Dictation --------------------------------------------


def _lists(tmp_path: Path, window: FocusedWindow | None, cwds: list[Path], base: str = "") -> WordLists:
    (tmp_path / "dictionary.txt").write_text("Hyprland\nshared\n", encoding="utf-8")
    return WordLists(
        tmp_path / "dictionary.txt",
        base,
        focused_window=lambda: window,
        process_cwds=lambda _pid: cwds,
    )


def test_prompt_merges_project_and_global_words_and_logs_the_file(
    tmp_path: Path, workspace: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    (workspace.app / PROJECT_FILE_NAME).write_text("appterm\nshared\n", encoding="utf-8")
    lists = _lists(tmp_path, FocusedWindow(pid=1), [workspace.app], base="GitHub")
    with caplog.at_level(logging.INFO):
        assert lists.prompt() == "GitHub, appterm, shared, Hyprland"
    assert f"Applied project word list {workspace.app / PROJECT_FILE_NAME}" in caplog.text


def test_prompt_is_global_only_when_the_project_is_unclear(tmp_path: Path, workspace: SimpleNamespace) -> None:
    lists = _lists(tmp_path, FocusedWindow(pid=1), [workspace.app, workspace.other])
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
