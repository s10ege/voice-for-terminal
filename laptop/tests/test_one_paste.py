"""One Clip, one paste: phones that leave, Clips sent again, and what the Receiver remembers of them."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
import http.client
import json
import logging
from pathlib import Path
import socket
import ssl
import threading
import time
from unittest.mock import Mock

import pytest

from voice_for_terminal import server as server_module, tls
from voice_for_terminal.config import Config
from voice_for_terminal.paste import OMARCHY_PASTE_CMD, PasteError, paste_text
from voice_for_terminal.server import VoiceForTerminalServer
from voice_for_terminal.transcribe import AudioDecodeError, TranscriptionError


CLIP_HEADER = "X-Voice-For-Terminal-Clip"
CLIP = "dictation-3F2504E0-4F89-11D3-9A0C-0305E82C3301.m4a"
OTHER_CLIP = "dictation-7D444840-9DC0-11D1-B245-5FFDCE74FAD2.m4a"


class GatedTranscriber:
    """Makes "text of <audio>" and can be held in the middle of it."""

    def __init__(self) -> None:
        self.received: list[bytes] = []
        self.started = threading.Semaphore(0)
        self.gate = threading.Event()
        self.gate.set()
        self.make: Callable[[bytes], str] = lambda audio: f"text of {audio.decode()}"

    def transcribe(self, audio_bytes: bytes, *, language: str | None = None) -> str:
        gate = self.gate  # A test may replace it for later Clips as soon as this one has started.
        self.received.append(audio_bytes)
        self.started.release()
        assert gate.wait(timeout=10)
        return self.make(audio_bytes)


class Receiver:
    def __init__(self, server: VoiceForTerminalServer, transcriber: GatedTranscriber, trust: ssl.SSLContext | None,
                 hostname: str) -> None:
        self.server, self.transcriber, self.trust, self.hostname = server, transcriber, trust, hostname
        self.pasted: list[str] = []
        server.paster = self.paste
        self.arrived = threading.Semaphore(0)
        find = server.recent_clips.find

        def find_and_tell(clip_id: str | None) -> object:
            found = find(clip_id)
            self.arrived.release()
            return found

        server.recent_clips.find = find_and_tell

    def paste(self, text: str, *, before_paste: Callable[[], None] = lambda: None) -> str:
        before_paste()
        self.pasted.append(text)
        return "stub"

    def connect(self) -> http.client.HTTPConnection:
        conn = http.client.HTTPConnection("127.0.0.1", timeout=10)
        conn.sock = socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=10)
        if self.trust:
            conn.sock = self.trust.wrap_socket(conn.sock, server_hostname=self.hostname)
        return conn

    def send(self, clip_id: str | None, audio: bytes = b"a") -> http.client.HTTPConnection:
        """Send a Clip and return its connection without waiting for the answer."""
        conn = self.connect()
        headers = {"Authorization": "Bearer secret"} | ({CLIP_HEADER: clip_id} if clip_id is not None else {})
        conn.request("POST", "/dictate", body=audio, headers=headers)
        return conn

    def dictate(self, clip_id: str | None, audio: bytes = b"a") -> tuple[int, dict[str, object]]:
        return answer(self.send(clip_id, audio))

    def leave(self, conn: http.client.HTTPConnection) -> None:
        """Close the phone's connection, and return once the Receiver has seen that."""
        conn.close()
        check = self.connect()
        check.request("GET", "/health")
        assert answer(check) == (200, {"ok": True})

    def wait_until_idle(self) -> None:
        deadline = time.monotonic() + 10
        while any(thread.name == "dictation" for thread in threading.enumerate()):
            assert time.monotonic() < deadline
            time.sleep(0.01)


def answer(conn: http.client.HTTPConnection) -> tuple[int, dict[str, object]]:
    try:
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


@contextmanager
def running(server: VoiceForTerminalServer) -> Iterator[None]:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture(params=[False, True], ids=["http", "https"])
def receiver(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Receiver]:
    identity = tls.ensure_identity(tmp_path / "tls")
    transcriber = GatedTranscriber()
    server = VoiceForTerminalServer(
        ("127.0.0.1", 0), token="secret", transcriber=transcriber,
        ssl_context=tls.server_ssl_context(identity) if request.param else None,
    )
    trust = ssl.create_default_context(cafile=str(identity.cert_path)) if request.param else None
    with running(server):
        try:
            yield Receiver(server, transcriber, trust, identity.hostname)
        finally:
            transcriber.gate.set()


@pytest.mark.parametrize("bad_id", ["", "  ", "a b", "a/b", "a,b", "a\tb", "x" * 101, "\u00e7"])
def test_a_bad_clip_id_is_refused_like_a_bad_language(receiver: Receiver, bad_id: str) -> None:
    status, payload = receiver.dictate(bad_id)
    assert (status, payload) == (400, {"error": f"unsupported {CLIP_HEADER} value"})
    assert receiver.transcriber.received == receiver.pasted == []


def test_two_clip_ids_in_one_request_are_refused(receiver: Receiver) -> None:
    conn = receiver.connect()
    conn.putrequest("POST", "/dictate")
    for name, value in (("Authorization", "Bearer secret"), ("Content-Length", "1"),
                        (CLIP_HEADER, CLIP), (CLIP_HEADER, OTHER_CLIP)):
        conn.putheader(name, value)
    conn.endheaders(b"a")
    assert answer(conn) == (400, {"error": f"multiple {CLIP_HEADER} headers"})
    assert receiver.transcriber.received == receiver.pasted == []


def test_send_again_after_a_lost_answer_does_not_paste_twice(receiver: Receiver) -> None:
    answers = [receiver.dictate(CLIP) for _ in range(2)]
    assert receiver.pasted == ["text of a"]
    assert receiver.transcriber.received == [b"a"]
    assert answers == [(200, {"text": "text of a", "pasted": True})] * 2


def test_a_phone_that_left_gets_no_late_paste_and_send_again_pastes_the_ready_text(
    receiver: Receiver, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    receiver.transcriber.gate.clear()
    phone = receiver.send(CLIP)
    assert receiver.transcriber.started.acquire(timeout=5)
    receiver.leave(phone)
    receiver.transcriber.gate.set()
    receiver.wait_until_idle()
    assert receiver.pasted == []
    assert "Not pasted: the phone closed the connection" in caplog.text

    receiver.transcriber.gate.clear()  # Another Transcript would never finish.
    assert receiver.dictate(CLIP) == (200, {"text": "text of a", "pasted": True})
    assert receiver.transcriber.received == [b"a"]
    assert receiver.pasted == ["text of a"]
    assert "text of a" not in caplog.text


def test_a_client_without_an_id_that_left_gets_no_late_paste_either(receiver: Receiver) -> None:
    receiver.transcriber.gate.clear()
    phone = receiver.send(None)
    assert receiver.transcriber.started.acquire(timeout=5)
    receiver.leave(phone)
    receiver.transcriber.gate.set()
    receiver.wait_until_idle()
    assert receiver.pasted == []

    assert receiver.dictate(None) == (200, {"text": "text of a", "pasted": True})
    assert receiver.transcriber.received == [b"a", b"a"]
    assert receiver.pasted == ["text of a"]


@pytest.mark.parametrize("leaving", [(), (0,), (1,), (0, 1)], ids=["none", "first", "second", "both"])
def test_a_second_request_during_the_first_shares_its_transcript_and_paste(
    receiver: Receiver, leaving: tuple[int, ...]
) -> None:
    receiver.transcriber.gate.clear()
    phones = [receiver.send(CLIP)]
    assert receiver.transcriber.started.acquire(timeout=5)
    phones.append(receiver.send(CLIP))
    for _ in phones:
        assert receiver.arrived.acquire(timeout=5)
    for index in leaving:
        receiver.leave(phones[index])
    receiver.transcriber.gate.set()
    for index in {0, 1} - set(leaving):
        assert answer(phones[index]) == (200, {"text": "text of a", "pasted": True})
    receiver.wait_until_idle()
    assert receiver.pasted == ([] if len(leaving) == 2 else ["text of a"])

    assert receiver.dictate(CLIP) == (200, {"text": "text of a", "pasted": True})
    assert receiver.transcriber.received == [b"a"]
    assert receiver.pasted == ["text of a"]


def test_a_phone_that_leaves_while_another_paste_runs_gets_no_late_paste(receiver: Receiver) -> None:
    pasting, finish = threading.Event(), threading.Event()

    def slow_paste(text: str, *, before_paste: Callable[[], None]) -> str:
        pasting.set()
        assert finish.wait(timeout=10)
        return receiver.paste(text, before_paste=before_paste)

    receiver.server.paster = slow_paste
    first = receiver.send(CLIP, b"a")
    assert pasting.wait(timeout=5)
    second = receiver.send(OTHER_CLIP, b"b")
    for _ in range(2):
        assert receiver.transcriber.started.acquire(timeout=5)
    time.sleep(0.2)  # The second Transcript is ready and waits for the first paste.
    receiver.leave(second)
    finish.set()
    assert answer(first) == (200, {"text": "text of a", "pasted": True})
    receiver.wait_until_idle()
    assert receiver.pasted == ["text of a"]
    assert receiver.dictate(OTHER_CLIP, b"b") == (200, {"text": "text of b", "pasted": True})
    assert receiver.transcriber.received == [b"a", b"b"]


def test_clips_of_two_phones_are_each_pasted_once(receiver: Receiver) -> None:
    receiver.transcriber.gate.clear()
    phones = [receiver.send(CLIP, b"a"), receiver.send(OTHER_CLIP, b"b")]
    for _ in phones:
        assert receiver.transcriber.started.acquire(timeout=5)
    receiver.transcriber.gate.set()
    assert [answer(phone)[1]["text"] for phone in phones] == ["text of a", "text of b"]
    assert sorted(receiver.pasted) == ["text of a", "text of b"]


def test_a_failed_paste_is_reported_and_send_again_pastes_without_a_new_transcript(receiver: Receiver) -> None:
    def broken_paste(_text: str, *, before_paste: Callable[[], None]) -> str:
        before_paste()
        raise PasteError("no Wayland display")

    receiver.server.paster = broken_paste
    assert receiver.dictate(CLIP) == (200, {"text": "text of a", "pasted": False})
    assert receiver.dictate(None) == (200, {"text": "text of a", "pasted": False})
    receiver.server.paster = receiver.paste
    assert receiver.dictate(CLIP) == (200, {"text": "text of a", "pasted": True})
    assert receiver.transcriber.received == [b"a", b"a"]
    assert receiver.pasted == ["text of a"]


def test_with_pasting_off_the_answer_says_nothing_about_a_paste(receiver: Receiver) -> None:
    receiver.server.paste_enabled = False
    for _ in range(2):
        assert receiver.dictate(CLIP) == (200, {"text": "text of a"})
    assert receiver.transcriber.received == [b"a"]
    assert receiver.pasted == []


@pytest.mark.parametrize("failure,expected", [
    (AudioDecodeError("corrupt"), (400, {"error": "undecodable audio"})),
    (TranscriptionError("CUDA OOM"), (503, {"error": "transcription failed"})),
    (None, (200, {"text": "", "pasted": False})),
], ids=["undecodable", "failed", "empty"])
def test_a_failed_or_empty_transcript_is_not_remembered(
    receiver: Receiver, failure: Exception | None, expected: tuple[int, dict[str, object]]
) -> None:
    def fail(_audio: bytes) -> str:
        if failure:
            raise failure
        return " \n"

    works, receiver.transcriber.make = receiver.transcriber.make, fail
    receiver.transcriber.gate.clear()
    phones = [receiver.send(CLIP)]
    assert receiver.transcriber.started.acquire(timeout=5)
    phones.append(receiver.send(CLIP))
    for _ in phones:
        assert receiver.arrived.acquire(timeout=5)
    receiver.transcriber.gate.set()
    assert [answer(phone) for phone in phones] == [expected] * 2
    assert receiver.pasted == []

    receiver.transcriber.make = works
    assert receiver.dictate(CLIP) == (200, {"text": "text of a", "pasted": True})
    assert receiver.transcriber.received == [b"a", b"a"]
    assert receiver.pasted == ["text of a"]


def test_the_receiver_remembers_a_fixed_number_of_clips(
    receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server_module, "MAX_RECENT_CLIPS", 2, raising=False)
    transcriber = receiver.transcriber
    transcriber.gate = held = threading.Event()
    slow = receiver.send("slow", b"slow")
    assert transcriber.started.acquire(timeout=5)
    transcriber.gate = threading.Event()  # Only the first Clip stays held.
    transcriber.gate.set()

    for name in ("one", "two", "three", "two", "three"):
        assert receiver.dictate(name, name.encode()) == (200, {"text": f"text of {name}", "pasted": True})
    assert transcriber.received == [b"slow", b"one", b"two", b"three"]
    assert receiver.dictate("one", b"one")[0] == 200  # Forgotten, so it counts as a new Clip.
    assert transcriber.received[4:] == [b"one"]

    # A Clip that is still being transcribed is not forgotten, however many others finish.
    while receiver.arrived.acquire(blocking=False):
        pass
    slow_again = receiver.send("slow", b"slow")
    assert receiver.arrived.acquire(timeout=5)
    held.set()
    assert answer(slow) == answer(slow_again) == (200, {"text": "text of slow", "pasted": True})
    assert receiver.pasted.count("text of slow") == 1


def test_the_receiver_forgets_a_clip_after_its_time_without_another_request(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server_module, "RECENT_CLIP_LIFETIME", 0.5, raising=False)
    transcriber = GatedTranscriber()
    server = VoiceForTerminalServer(("127.0.0.1", 0), token="secret", transcriber=transcriber)
    with running(server):
        receiver = Receiver(server, transcriber, None, "example-host")
        assert receiver.dictate(CLIP)[0] == 200
        assert receiver.dictate(CLIP)[0] == 200
        assert receiver.transcriber.received == [b"a"]
        remembered = receiver.server.recent_clips
        assert list(remembered._clips) == [CLIP]
        deadline = time.monotonic() + 10
        while remembered._clips:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert receiver.dictate(CLIP)[0] == 200
        assert receiver.transcriber.received == [b"a", b"a"]


def test_clips_are_remembered_as_long_as_the_app_keeps_an_unsent_clip() -> None:
    assert server_module.RECENT_CLIP_LIFETIME >= 60 * 60


@pytest.mark.parametrize("backend", ["omarchy", "wayland", "macos", "windows"])
def test_a_phone_leaving_during_clipboard_preparation_gets_no_keystroke(
    receiver: Receiver, backend: str
) -> None:
    preparing, finish = threading.Event(), threading.Event()
    injected: list[str] = []
    clipboard: list[str] = []
    lookups = 0

    def pause() -> None:
        preparing.set()
        assert finish.wait(timeout=10)

    def which(name: str) -> str | None:
        nonlocal lookups
        if name == OMARCHY_PASTE_CMD:
            if backend != "omarchy":
                return None
            lookups += 1
            if lookups == 2:
                pause()
        return f"/fake/{name}"

    def run(cmd: list[str], **kwargs: object) -> None:
        if cmd[0].endswith("pbcopy") or cmd == ["/fake/wl-copy", "--primary"]:
            pause()
        if "input" in kwargs:
            clipboard[:] = [kwargs["input"].decode("utf-8")]
        elif cmd[0].endswith(OMARCHY_PASTE_CMD):
            injected.append(cmd[-1])
        else:
            injected.append(clipboard[-1])

    desktop, keyboard = Mock(), Mock()
    desktop.set_clipboard_text.side_effect = lambda text: clipboard.append(text)
    desktop.foreground.side_effect = lambda: pause() or Mock(exe_name="terminal.exe")
    desktop.send_chord.side_effect = lambda _: injected.append(clipboard[-1])
    keyboard.send_cmd_v.side_effect = lambda: injected.append(clipboard[-1])

    def paste(text: str, **kwargs: object) -> str:
        return paste_text(
            text, which=which, run=run, sleep=lambda _: None,
            platform={"macos": "darwin", "windows": "win32"}.get(backend, "linux"),
            desktop=desktop, keyboard=keyboard, **kwargs,
        )

    receiver.server.paster = paste
    phone = receiver.send(CLIP)
    try:
        assert preparing.wait(timeout=5)
        receiver.leave(phone)
    finally:
        finish.set()
    receiver.wait_until_idle()
    assert injected == []
    assert receiver.dictate(CLIP) == (200, {"text": "text of a", "pasted": True})
    assert injected == ["text of a"]
    assert receiver.transcriber.received == [b"a"]


@pytest.mark.parametrize("pressure", ["capacity", "expiry"])
def test_a_ready_clip_waiting_to_paste_is_not_forgotten(
    receiver: Receiver, monkeypatch: pytest.MonkeyPatch, pressure: str
) -> None:
    remembered = receiver.server.recent_clips
    monkeypatch.setattr(server_module, "MAX_RECENT_CLIPS", 2)
    phones = []
    with remembered.paste_lock:
        for name in (CLIP, "two", "three", "four"):
            phones.append(receiver.send(name))
            assert receiver.arrived.acquire(timeout=5)
            clip = remembered._clips[name]
            deadline = time.monotonic() + 5
            while not clip.answer.done():
                assert time.monotonic() < deadline
                time.sleep(0.01)
            if pressure == "expiry":
                clip.forget_at = time.monotonic() - 1
                remembered.forget_old()
        phones.append(receiver.send(CLIP))
        assert receiver.arrived.acquire(timeout=5)
    for phone in phones:
        assert answer(phone) == (200, {"text": "text of a", "pasted": True})
    assert receiver.transcriber.received == [b"a"] * 4
    assert receiver.pasted == ["text of a"] * 4


def test_lookup_does_not_reuse_an_expired_clip_before_cleanup(receiver: Receiver) -> None:
    assert receiver.dictate(CLIP)[0] == 200
    receiver.server.recent_clips._clips[CLIP].forget_at = time.monotonic() - 1
    assert receiver.dictate(CLIP)[0] == 200
    assert receiver.transcriber.received == [b"a", b"a"]
    assert receiver.pasted == ["text of a", "text of a"]


def test_the_receiver_remembers_one_thousand_completed_clips() -> None:
    remembered = server_module.RecentClips()
    for number in range(1001):
        clip, is_new = remembered.find(str(number))
        assert is_new
        clip.answer.set_result((200, {"text": "words"}))
        remembered.release(str(number))
    for number in range(1, 1001):
        _, is_new = remembered.find(str(number))
        assert not is_new
        remembered.release(str(number))
    _, is_new = remembered.find("0")
    assert is_new


def test_cleanup_timers_do_not_accumulate_with_retries_or_unnamed_clips(receiver: Receiver) -> None:
    def pending_timers() -> int:
        count: Future[int] = Future()
        loop = receiver.server._loop
        loop.call_soon_threadsafe(lambda: count.set_result(sum(not timer.cancelled() for timer in loop._scheduled)))
        return count.result(timeout=5)

    baseline = pending_timers()
    for _ in range(20):
        assert receiver.dictate(CLIP)[0] == 200
        assert receiver.dictate(None)[0] == 200
    assert pending_timers() <= baseline + 4
