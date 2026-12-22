"""Tests for phrase snippets in the word list files."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from voice_for_terminal.wordlist import (
    PROJECT_FILE_NAME,
    FocusedWindow,
    WindowProcesses,
    WordLists,
    normalize_trigger,
    parse_snippets,
    parse_word_list,
    read_snippets,
)


def _lists(tmp_path: Path, global_text: str, project_text: str | None, *, sure: bool = True) -> WordLists:
    (tmp_path / "dictionary.txt").write_text(global_text, encoding="utf-8")
    app = tmp_path / "app"
    app.mkdir()
    if project_text is not None:
        (app / PROJECT_FILE_NAME).write_text(project_text, encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    (other / PROJECT_FILE_NAME).write_text("[snippets]\nreview => from the other project\n", encoding="utf-8")
    cwds = [app] if sure else [app, other]
    return WordLists(
        tmp_path / "dictionary.txt",
        focused_window=lambda: FocusedWindow("", 1),
        window_processes=lambda _pid: WindowProcesses(names=["terminal", "bash"], cwds=cwds),
    )


# --- parsing -----------------------------------------------------------------


def test_parses_trigger_and_text_ignoring_comments_blank_lines_and_other_sections() -> None:
    text = "words first\n# c\n[snippets]\n\nreview => Check tests, naming and docs.\n# x => y\n[words]\nfoo => bar\n"
    assert parse_snippets(text) == {"review": "Check tests, naming and docs."}


def test_snippet_text_may_contain_the_separator_and_punctuation() -> None:
    assert parse_snippets("[snippets]\nok => a => b\n") == {"ok": "a => b"}


@pytest.mark.parametrize(
    "line", ["no separator", "=> no trigger", "trigger =>", "trigger =>   ", "  ! => text", "=>"]
)
def test_malformed_and_empty_snippet_lines_are_skipped(line: str) -> None:
    assert parse_snippets(f"[snippets]\n{line}\nkept => yes\n") == {"kept": "yes"}


def test_last_definition_of_a_trigger_wins_and_bom_is_stripped() -> None:
    assert parse_snippets("\ufeff[Snippets]\na => one\nA. => two\n") == {"a": "two"}


def test_snippet_lines_are_not_words() -> None:
    assert parse_word_list("[snippets]\na => b\n") == []


def test_unreadable_snippet_file_has_none(tmp_path: Path) -> None:
    bad = tmp_path / "bad.txt"
    bad.write_bytes(b"\xff\xfe")
    assert read_snippets(bad) == {}
    assert read_snippets(tmp_path / "missing.txt") == {}


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [("Code  Review.", "code review"), ("  COMMIT message!?  ", "commit message"), ("wait...", "wait")],
)
def test_normalize_trigger(raw: str, normalized: str) -> None:
    assert normalize_trigger(raw) == normalized


# --- expansion ---------------------------------------------------------------


def test_exact_and_normalized_trigger_expands(tmp_path: Path) -> None:
    lists = _lists(tmp_path, "[snippets]\ncode review => Review for bugs.\n", None)
    for spoken in ("code review", "Code Review.", "  CODE   review!  "):
        assert lists.expand(spoken) == "Review for bugs."


@pytest.mark.parametrize(
    ("trigger", "spoken"),
    [("inceleme yap", "İnceleme yap."), ("ışık aç", "Işık aç."), ("IŞIK AÇ", "ışık aç"), ("is it done", "IS IT DONE?")],
)
def test_turkish_and_english_i_match_in_either_case(tmp_path: Path, trigger: str, spoken: str) -> None:
    assert _lists(tmp_path, f"[snippets]\n{trigger} => text\n", None).expand(spoken) == "text"


def test_project_snippet_overrides_global_and_global_still_applies(tmp_path: Path) -> None:
    lists = _lists(
        tmp_path,
        "[snippets]\nreview => global review\ncommit => global commit\n",
        "[snippets]\nreview => project review\n",
    )
    assert lists.expand("review") == "project review"
    assert lists.expand("commit") == "global commit"


def test_unsure_project_uses_global_snippets_only(tmp_path: Path) -> None:
    lists = _lists(tmp_path, "[snippets]\nreview => global review\n", "[snippets]\nreview => project review\nonly => project\n", sure=False)
    assert lists.expand("review") == "global review"
    assert lists.expand("only") == "only"


def test_unmatched_transcripts_pass_through_unchanged(tmp_path: Path) -> None:
    lists = _lists(tmp_path, "[snippets]\nreview => text\n", None)
    for spoken in ("please review the diff", "reviews", "", "  ", "unknown"):
        assert lists.expand(spoken) == spoken


def test_expansion_is_a_single_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lists = _lists(tmp_path, "", None)
    monkeypatch.setattr("voice_for_terminal.wordlist.read_snippets", lambda _path: {"review": "first\r\nsecond\n"})
    assert lists.expand("review") == "first second"


def test_failed_project_detection_uses_global_snippets(tmp_path: Path) -> None:
    def boom() -> FocusedWindow:
        raise RuntimeError("compositor gone")

    (tmp_path / "dictionary.txt").write_text("[snippets]\nreview => text\n", encoding="utf-8")
    assert WordLists(tmp_path / "dictionary.txt", focused_window=boom).expand("review") == "text"


def test_edits_apply_without_restart(tmp_path: Path) -> None:
    lists = _lists(tmp_path, "[snippets]\nreview => old\n", None)
    assert lists.expand("review") == "old"
    (tmp_path / "dictionary.txt").write_text("[snippets]\nreview => new\n", encoding="utf-8")
    assert lists.expand("review") == "new"


def test_whisper_hint_ends_with_the_triggers_as_written(tmp_path: Path) -> None:
    # Without them, code words such as OrderService make Whisper join a spoken trigger ("commitMessage").
    lists = _lists(
        tmp_path,
        "kubectl\n[snippets]\ncommit message => global\nIşık aç => light\nno separator\nempty =>\n",
        "OrderService\n[snippets]\nrun the checks => tests\nCommit message => project\n",
    )
    assert lists.prompt() == "OrderService, kubectl, run the checks, Commit message, Işık aç"


def test_whisper_hint_has_only_global_triggers_when_the_project_is_unsure(tmp_path: Path) -> None:
    lists = _lists(tmp_path, "[snippets]\nreview => a\n", "[snippets]\nonly project => b\n", sure=False)
    assert lists.prompt() == "review"


def test_server_pastes_the_expanded_snippet(tmp_path: Path) -> None:
    import http.client
    import threading

    from voice_for_terminal.server import VoiceForTerminalServer

    pasted: list[str] = []

    class Stub:
        def transcribe(self, audio_bytes: bytes, *, language: str | None = None, initial_prompt: str | None = None) -> str:
            return "Code review."

    lists = _lists(tmp_path, "[snippets]\ncode review => Check tests.\n", None)
    server = VoiceForTerminalServer(
        ("127.0.0.1", 0), token="t", transcriber=Stub(), paster=lambda t: pasted.append(t) or "x", word_lists=lists  # type: ignore[arg-type]
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("POST", "/dictate", body=b"audio", headers={"Authorization": "Bearer t"})
        assert conn.getresponse().status == 200
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    assert pasted == ["Check tests."]
