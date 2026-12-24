"""HTTP receiver for /voice for terminal implementing the shared dictation contract."""

from __future__ import annotations

import argparse
import asyncio
import base64
from concurrent.futures import Future
import contextlib
import hmac
import logging
import os
import re
import signal
import socket
import ssl
import sys
import threading
import time
from typing import Protocol

from tornado.http1connection import HTTP1ServerConnection
from tornado.httpserver import HTTPServer
from tornado.ioloop import PeriodicCallback
from tornado.iostream import IOStream
from tornado.web import Application, RequestHandler, stream_request_body

from voice_for_terminal.config import Config, ConfigError, load_config
from voice_for_terminal.discovery import LanAdvertiser
from voice_for_terminal.engine import load_transcriber
from voice_for_terminal.hotkey import register_start_dictation
from voice_for_terminal.macos import MacMainLoop
from voice_for_terminal.paste import PasteError, Paster, paste_text, sanitize_for_paste
from voice_for_terminal.tls import TlsIdentity, ensure_identity, server_ssl_context
from voice_for_terminal.transcribe import AudioDecodeError, AudioTooLongError, TranscriptionError
from voice_for_terminal.win32 import WinHotkeys
from voice_for_terminal.windows_task import MAX_LOG_BYTES
from voice_for_terminal.wordlist import WordLists


logger = logging.getLogger(__name__)
MAX_BODY_BYTES = 25 * 1024 * 1024  # 25 MB contract limit
LAN_IDLE_TIMEOUT = 60.0
REQUEST_HEADER_TIMEOUT = 10.0
# For everything but an accepted Clip. Leaves room for a slow phone's /health check (10 s), the headers
# of its upload (10 s) and the rest of a body that is refused (60 s).
CONNECTION_TIMEOUT = 90.0
MAX_CONNECTIONS = 32
# A phone holds one or two at a time, so several phones behind one address still fit.
MAX_CONNECTIONS_PER_ADDRESS = 16
LAN_BIND_HOST = "0.0.0.0"
LANGUAGE_HEADER = "X-Voice-For-Terminal-Language"
LANGUAGE_HEADER_VALUES = frozenset({"tr", "en"})
CHALLENGE_HEADER = "X-Voice-For-Terminal-Challenge"
# 16 to 64 bytes in Base64.
CHALLENGE = re.compile(r"[A-Za-z0-9+/]{22,86}={0,2}")
ANSWER_LABEL = "voice-for-terminal paired receiver v1"
CLIP_HEADER = "X-Voice-For-Terminal-Clip"
CLIP_ID = re.compile(r"[A-Za-z0-9._-]{1,100}")
RECENT_CLIP_LIFETIME = 60 * 60.0
MAX_RECENT_CLIPS = 1000


class Transcriber(Protocol):
    # `initial_prompt` is passed only when word lists are configured.
    def transcribe(self, audio_bytes: bytes, *, language: str | None = None) -> str: ...


class _LogHandler(logging.StreamHandler):
    """Log to stderr. When that is a log file, keep it and one older part at MAX_LOG_BYTES each or less.

    launchd opens the log on macOS and the logon task on Windows, so the file is emptied, not replaced.
    """

    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        # A log that cannot be shortened must not stop the Receiver.
        with contextlib.suppress(AttributeError, OSError, ValueError):
            log_fd = self.stream.fileno()
            log = os.fstat(log_fd)
            if log.st_size > MAX_LOG_BYTES:
                if log.st_nlink == 0:  # Deleted while in use: there is no file to keep a part of.
                    os.ftruncate(log_fd, 0)
                else:
                    self._start_over(log_fd)

    def _start_over(self, log_fd: int) -> None:
        path = self.stream.name
        if sys.platform == "darwin":  # launchd passes an open file without its name.
            import fcntl

            path = os.fsdecode(fcntl.fcntl(log_fd, fcntl.F_GETPATH, bytes(1024)).rstrip(b"\0"))
        if not os.path.isfile(path):
            return
        try:
            with open(path, "rb") as log, open(f"{path}.1", "wb") as older:
                log.seek(-MAX_LOG_BYTES, os.SEEK_END)
                older.write(log.read(MAX_LOG_BYTES))
        finally:
            os.ftruncate(log_fd, 0)
            os.lseek(log_fd, 0, os.SEEK_SET)


def _log_request(handler: RequestHandler) -> None:
    """Log the method, status and start of the path, never the query."""
    status = handler.get_status()
    level = logging.INFO if status < 400 else logging.WARNING if status < 500 else logging.ERROR
    path = handler.request.path[:100].encode("ascii", "backslashreplace").decode("ascii")
    logger.log(level, "%d %.16s %s", status, handler.request.method, path)


def _shorten(record: logging.LogRecord) -> bool:
    """Keep Tornado's reason in plain ASCII, without the header values and queries it puts after that."""
    message = record.getMessage()
    end = r"[?\n]"
    if message.startswith("Malformed HTTP"):
        end += r"|['\"]|(?<=Only integer Content-Length is allowed)|(?<=Unsupported Transfer-Encoding)"
    message = re.split(end, message, maxsplit=1)[0].rstrip(": ")
    record.msg, record.args = message.encode("ascii", "backslashreplace").decode("ascii")[:200], None
    return True


class _CappedHTTPServer(HTTPServer):
    def handle_stream(self, stream: IOStream, address: tuple) -> None:
        receiver: VoiceForTerminalServer = self.request_callback.settings["receiver"]
        # Tornado tracks these even while their TLS handshake is still pending.
        if len(self._connections) >= receiver.max_connections:
            logger.info("Connection dropped: too many open connections")
            stream.close()
            return
        # Tailscale passes on the connections of all phones from this computer's own address.
        if address[0] != "127.0.0.1" and MAX_CONNECTIONS_PER_ADDRESS <= sum(
            connection.context.remote_ip == address[0] for connection in self._connections
        ):
            logger.info("Connection dropped: too many open connections from one address")
            stream.close()
            return
        receiver.start_deadline(stream)
        super().handle_stream(stream, address)

    def on_close(self, server_conn: HTTP1ServerConnection) -> None:
        self.request_callback.settings["receiver"].cancel_deadline(server_conn.stream)
        super().on_close(server_conn)


class _Clip:
    """The answer to one Clip, shared by every request that brings this Clip."""

    def __init__(self) -> None:
        self.answer: Future[tuple[int, dict[str, str]]] = Future()
        self.pasted = False
        self.users = 0
        self.forget_at: float | None = None


class RecentClips:
    """Transcripts by Clip id, so that a Clip sent again is not transcribed or pasted twice. Never on disk."""

    def __init__(self) -> None:
        # Held from the check that the phone still waits until the Clip is marked as pasted.
        self.paste_lock = threading.Lock()
        self._lock = threading.Lock()
        self._clips: dict[str, _Clip] = {}

    def find(self, clip_id: str | None) -> tuple[_Clip, bool]:
        """Return the Clip, and whether it is new, so that this request has to make its Transcript."""
        with self._lock:
            self._prune()
            if clip_id in self._clips:
                clip = self._clips[clip_id]
                clip.users += 1
                return clip, False
            clip = _Clip()
            clip.users = 1
            if clip_id is not None:
                self._clips[clip_id] = clip
            return clip, True

    def release(self, clip_id: str | None) -> None:
        """Remember a Clip whose Transcript is ready for RECENT_CLIP_LIFETIME, or forget it now."""
        if clip_id is None:
            return
        with self._lock:
            clip = self._clips[clip_id]
            clip.users -= 1
            if clip.users:
                return
            clip = self._clips.pop(clip_id)
            if clip.answer.exception() is None and clip.answer.result()[1].get("text"):
                clip.forget_at = time.monotonic() + RECENT_CLIP_LIFETIME
                self._clips[clip_id] = clip
            self._prune()

    def forget_old(self) -> None:
        with self._lock:
            self._prune()

    def _prune(self) -> None:
        now = time.monotonic()
        for key, clip in list(self._clips.items()):
            if not clip.users and clip.forget_at is not None and clip.forget_at <= now:
                del self._clips[key]
        ready = [key for key, clip in self._clips.items() if not clip.users]
        for key in ready[:-MAX_RECENT_CLIPS]:
            del self._clips[key]


def take_port(address: tuple[str, int]) -> socket.socket:
    """Take the port before the model is loaded. It refuses connections until a server listens on it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setblocking(False)
        try:
            # Without SO_REUSEADDR first: Linux lets sockets bound with it share a port until one of them listens.
            sock.bind(address)
        except OSError:
            # On Windows this option permits two owners of a port.
            if os.name == "nt":
                raise
            # Connections from before a restart can still use the port, and only this option allows that.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(address)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
    except BaseException:
        sock.close()
        raise
    return sock


class VoiceForTerminalServer:
    """Receiver state and lifecycle; Tornado owns connections and HTTP."""

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        token: str,
        transcriber: Transcriber,
        paste_enabled: bool = True,
        paster: Paster = paste_text,
        max_body_bytes: int = MAX_BODY_BYTES,
        ssl_context: ssl.SSLContext | None = None,
        word_lists: WordLists | None = None,
        max_connections: int = MAX_CONNECTIONS,
        request_header_timeout: float = REQUEST_HEADER_TIMEOUT,
        body_idle_timeout: float | None = None,
        connection_timeout: float = CONNECTION_TIMEOUT,
        recent_clips: RecentClips | None = None,
        port: socket.socket | None = None,
    ) -> None:
        self.token = token
        self.word_lists = word_lists
        self.transcriber = transcriber
        self.paste_enabled = paste_enabled
        self.paster = paster
        self.max_body_bytes = max_body_bytes
        self.max_connections = max_connections
        self.ssl_context = ssl_context
        self.request_header_timeout = request_header_timeout
        self.body_idle_timeout = LAN_IDLE_TIMEOUT if body_idle_timeout is None else body_idle_timeout
        self.connection_timeout = connection_timeout
        self.recent_clips = RecentClips() if recent_clips is None else recent_clips
        self._deadlines: dict[IOStream, asyncio.TimerHandle] = {}
        port = take_port(server_address) if port is None else port
        if os.name != "nt":
            port.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        port.listen(128)
        self._sockets = [port]
        self.server_address = self._sockets[0].getsockname()
        self._lock = threading.Lock()
        self._loop = asyncio.new_event_loop()
        self._stop = asyncio.Event()
        self._closed = threading.Event()
        self._started = False

    def serve_forever(self) -> None:
        with self._lock:
            if self._closed.is_set():
                return
            self._started = True

        async def serve() -> None:
            application = Application([(r".*", VoiceForTerminalHandler)], receiver=self, log_function=_log_request)
            for name in ("tornado.general", "tornado.application"):
                logging.getLogger(name).addFilter(_shorten)
            server = _CappedHTTPServer(
                application, ssl_options=self.ssl_context,
                idle_connection_timeout=self.request_header_timeout,
                # Enforce the Clip limit in the route so refused clients can read their JSON error.
                max_body_size=sys.maxsize, body_timeout=None, chunk_size=65536,
            )
            server.add_sockets(self._sockets)
            cleanup = PeriodicCallback(self.recent_clips.forget_old, min(60.0, RECENT_CLIP_LIFETIME) * 1000)
            cleanup.start()
            try:
                await self._stop.wait()
            finally:
                cleanup.stop()
                server.stop()
                await server.close_all_connections()

        try:
            with asyncio.Runner(loop_factory=lambda: self._loop) as runner:
                runner.run(serve())
        finally:
            self._closed.set()

    def start_deadline(self, stream: IOStream) -> None:
        """Close the connection after `connection_timeout`, whatever it does, unless a Clip is accepted on it."""
        self.cancel_deadline(stream)
        self._deadlines[stream] = self._loop.call_later(self.connection_timeout, stream.close)

    def cancel_deadline(self, stream: IOStream) -> None:
        if deadline := self._deadlines.pop(stream, None):
            deadline.cancel()

    def shutdown(self) -> None:
        try:
            self._loop.call_soon_threadsafe(self._stop.set)
        except RuntimeError:
            pass

    def server_close(self) -> None:
        with self._lock:
            if not self._started:
                for sock in self._sockets:
                    sock.close()
                self._loop.close()
                self._closed.set()
        self._closed.wait(timeout=2)


@stream_request_body
class VoiceForTerminalHandler(RequestHandler):
    """The two routes, their checks and a progress-based Clip read limit."""

    def initialize(self) -> None:
        self.receiver: VoiceForTerminalServer = self.settings["receiver"]
        self._body = bytearray()
        self._idle_timer: asyncio.TimerHandle | None = None
        self._rejection: tuple[int, str] | None = None
        self._language: str | None = None
        self._clip_id: str | None = None

    def prepare(self) -> None:
        headers = self.request.headers
        if self.request.method == "POST":
            scheme, _, supplied = headers.get("Authorization", "").partition(" ")
            languages = headers.get_list(LANGUAGE_HEADER)
            clip_ids = [value.strip(" \t") for value in headers.get_list(CLIP_HEADER)]
            lengths = headers.get_list("Content-Length")
            length = lengths[0] if lengths else None
            try:
                size = int(length or "0")
            except ValueError:
                size = 0  # Tornado rejects malformed framing before calling post().
            if self.request.path != "/dictate":
                self._rejection = (404, "not found")
            elif scheme.lower() != "bearer" or not hmac.compare_digest(
                supplied.encode("latin-1"), self.receiver.token.encode("utf-8")
            ):
                self._rejection = (401, "unauthorized")
            elif len(languages) > 1:
                self._rejection = (400, f"multiple {LANGUAGE_HEADER} headers")
            elif languages and languages[0].strip(" \t") not in LANGUAGE_HEADER_VALUES:
                self._rejection = (400, f"unsupported {LANGUAGE_HEADER} value")
            elif len(clip_ids) > 1:
                self._rejection = (400, f"multiple {CLIP_HEADER} headers")
            elif clip_ids and not CLIP_ID.fullmatch(clip_ids[0]):
                self._rejection = (400, f"unsupported {CLIP_HEADER} value")
            elif length is None:
                self._rejection = (400, "missing Content-Length header")
            elif size <= 0:
                self._rejection = (400, "empty body")
            elif size > self.receiver.max_body_bytes:
                self._rejection = (413, "body exceeds 25 MB limit")
            if languages:
                self._language = languages[0].strip(" \t")
            if clip_ids:
                self._clip_id = clip_ids[0]
            if self._rejection is None:
                # From here the idle timer watches the upload, and the Transcript may take minutes.
                self.receiver.cancel_deadline(self.request.connection.stream)
        self._reset_idle_timer()

    def _reset_idle_timer(self) -> None:
        self._cancel_idle_timer()
        self._idle_timer = asyncio.get_running_loop().call_later(
            self.receiver.body_idle_timeout, self.request.connection.stream.close
        )

    def on_finish(self) -> None:
        self._cancel_idle_timer()

    def on_connection_close(self) -> None:
        self._cancel_idle_timer()
        super().on_connection_close()

    def _cancel_idle_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def data_received(self, chunk: bytes) -> None:
        if self.request.method == "POST" and self._rejection is None:
            self._body.extend(chunk)
            self._reset_idle_timer()

    def get(self) -> None:
        self._cancel_idle_timer()
        challenge = self.request.headers.get(CHALLENGE_HEADER)
        if self.request.path != "/health":
            self.set_status(404)
            self.write({"error": "not found"})
        elif challenge is None:
            self.write({"ok": True})
        elif CHALLENGE.fullmatch(challenge):
            self.write({"ok": True, "answer": self._answer(challenge)})
        else:
            self.set_status(400)
            self.write({"error": f"unsupported {CHALLENGE_HEADER} value"})

    def _answer(self, challenge: str) -> str:
        """Show the phone that this Receiver has the token of the Pairing, for the host name the phone asked for."""
        message = f"{ANSWER_LABEL}\n{challenge}\n{self.request.host_name}"
        digest = hmac.digest(self.receiver.token.encode("utf-8"), message.encode("utf-8"), "sha256")
        return base64.b64encode(digest).decode("ascii")

    async def post(self) -> None:
        self._cancel_idle_timer()
        if self._rejection is not None:
            status, error = self._rejection
            self.set_status(status)
            self.set_header("Connection", "close")
            # Tornado does not close the connection for this header, so close it once the reply is sent.
            stream = self.request.connection.stream
            self.finish({"error": error}).add_done_callback(lambda _: stream.close())
            return
        stream = self.request.connection.stream
        future: Future[tuple[int, dict[str, object]]] = Future()
        future.set_running_or_notify_cancel()

        def run() -> None:
            try:
                future.set_result(self._dictate(stream))
            except BaseException as exc:
                future.set_exception(exc)

        threading.Thread(target=run, name="dictation", daemon=True).start()
        try:
            status, payload = await asyncio.wrap_future(future)
        finally:
            if not stream.closed():
                self.receiver.start_deadline(stream)
        self.set_status(status)
        self.write(payload)

    def _dictate(self, stream: IOStream) -> tuple[int, dict[str, object]]:
        recent_clips = self.receiver.recent_clips
        clip, is_new = recent_clips.find(self._clip_id)
        try:
            if is_new:
                try:
                    clip.answer.set_result(self._transcribe())
                except BaseException as exc:
                    clip.answer.set_exception(exc)
            else:
                self._body.clear()  # This request may wait for minutes and does not need its audio.
            return self._paste_once(clip, stream)
        finally:
            recent_clips.release(self._clip_id)

    def _paste_once(self, clip: _Clip, stream: IOStream) -> tuple[int, dict[str, object]]:
        """Wait for the Transcript and paste it, unless that was done already or this phone has left."""
        server = self.receiver
        status, transcript = clip.answer.result()
        if status != 200 or not server.paste_enabled:
            return status, dict(transcript)
        text = transcript["text"]

        def before_paste() -> None:
            if stream.closed() or server._stop.is_set():
                raise PasteError("the phone closed the connection or the Receiver stopped")

        with server.recent_clips.paste_lock:
            if text and not clip.pasted and not server._stop.is_set():
                if stream.closed():
                    logger.info("Not pasted: the phone closed the connection")
                else:
                    try:
                        backend = server.paster(text, before_paste=before_paste)
                        clip.pasted = True
                        logger.info("Pasted transcript via %s backend", backend)
                    except PasteError as exc:
                        logger.error("Paste failed (still returning transcript): %s", exc)
            return status, {"text": text, "pasted": clip.pasted}

    def _transcribe(self) -> tuple[int, dict[str, str]]:
        server = self.receiver
        started = time.perf_counter()
        try:
            options: dict[str, str] = {}
            if server.word_lists is not None:
                options["initial_prompt"] = server.word_lists.prompt()
            raw_text = server.transcriber.transcribe(bytes(self._body), language=self._language, **options)
        except AudioTooLongError as exc:
            logger.warning("Rejected a Clip (%d bytes): %s", len(self._body), exc)
            return 400, {"error": str(exc)}
        except AudioDecodeError as exc:
            logger.warning("Rejected undecodable audio (%d bytes): %s", len(self._body), exc)
            return 400, {"error": "undecodable audio"}
        except Exception as exc:
            logger.exception("Transcription failed: %s", exc)
            return 503, {"error": "transcription failed"}

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        text = sanitize_for_paste(raw_text)
        if server.word_lists is not None:
            text = server.word_lists.expand(text)
        logger.info("Dictate completed in %.0f ms (%d chars)", elapsed_ms, len(text))
        return 200, {"text": text}


def create_server(
    config: Config,
    *,
    transcriber: Transcriber | None = None,
    paster: Paster = paste_text,
    word_lists: WordLists | None = None,
    port: socket.socket | None = None,
) -> VoiceForTerminalServer:
    """Create a configured VoiceForTerminalServer ready to serve requests."""
    config.validate_for_server()
    if transcriber is None:
        transcriber, _choice = load_transcriber(config)

    return VoiceForTerminalServer(
        (config.host, config.port),
        token=config.token,
        transcriber=transcriber,
        paste_enabled=config.paste_enabled,
        paster=paster,
        word_lists=word_lists,
        port=port,
    )


def create_lan_server(
    config: Config,
    identity: TlsIdentity,
    *,
    transcriber: Transcriber,
    paster: Paster = paste_text,
    word_lists: WordLists | None = None,
    recent_clips: RecentClips | None = None,
    port: socket.socket | None = None,
) -> VoiceForTerminalServer:
    """Create the HTTPS receiver that phones on the same network connect to."""
    return VoiceForTerminalServer(
        (LAN_BIND_HOST, config.lan_port),
        token=config.token,
        transcriber=transcriber,
        paste_enabled=config.paste_enabled,
        paster=paster,
        ssl_context=server_ssl_context(identity),
        word_lists=word_lists,
        recent_clips=recent_clips,
        port=port,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voice-for-terminal-server",
        description="/voice for terminal local Whisper HTTP dictation receiver.",
    )
    parser.add_argument("--config", help="Path to config.toml (default: ~/.config/voice-for-terminal/config.toml)")
    parser.add_argument(
        "--no-paste",
        action="store_true",
        help="Disable pasting into the focused window (return JSON transcript only)",
    )
    return parser


def _serve_beside_main_loop(server: VoiceForTerminalServer, config: Config, stop: threading.Event) -> None:
    """Serve HTTP on a thread: the global shortcut, and macOS keyboard layouts, need the main one."""
    def _serve() -> None:
        try:
            server.serve_forever()
        finally:
            stop.set()

    windows = WinHotkeys() if sys.platform == "win32" else None
    hotkey = register_start_dictation(config, backend=windows)
    http_thread = threading.Thread(target=_serve, name="http-server", daemon=True)
    http_thread.start()
    try:
        (windows or MacMainLoop()).run(stop, hotkey.refresh if hotkey else None)
    finally:
        if hotkey:
            hotkey.close()
        server.shutdown()
        http_thread.join(timeout=2)


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[_LogHandler()],
    )

    try:
        config = load_config(config_path=args.config)
        if args.no_paste:
            config.paste_enabled = False
        word_lists = WordLists(config.dictionary_path, config.initial_prompt)
        config.validate_for_server()
        port, lan_port = take_port((config.host, config.port)), take_port((LAN_BIND_HOST, config.lan_port))
        server = create_server(config, word_lists=word_lists, port=port)
        identity = ensure_identity(config.tls_dir)
        lan_server = create_lan_server(
            config, identity, transcriber=server.transcriber, paster=server.paster, word_lists=word_lists,
            recent_clips=server.recent_clips, port=lan_port,
        )
    except (ConfigError, TranscriptionError) as exc:
        logger.error("Startup failed: %s", exc)
        return 1
    except OSError as exc:
        logger.error(
            "Startup failed: %s (is another receiver already using port %d or %d?)",
            exc,
            config.port,
            config.lan_port,
        )
        return 1

    servers = (server, lan_server)
    stop = threading.Event()

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info("Received signal %d; shutting down", signum)
        stop.set()
        # shutdown() must be called from another thread than serve_forever().
        for running in servers:
            threading.Thread(target=running.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    logger.info(
        "/voice for terminal listening on http://%s:%d (this laptop only) and "
        "https://%s:%d (local network, paste=%s)",
        *server.server_address[:2],
        identity.hostname,
        lan_server.server_address[1],
        "on" if config.paste_enabled else "off",
    )
    advertiser = LanAdvertiser(identity, lan_server.server_address[1])
    advertiser.start()
    lan_thread = threading.Thread(target=lan_server.serve_forever, name="lan-server", daemon=True)
    lan_thread.start()
    try:
        if sys.platform in ("darwin", "win32"):
            _serve_beside_main_loop(server, config, stop)
        else:
            server.serve_forever()
    finally:
        lan_server.shutdown()
        lan_thread.join(timeout=2)
        advertiser.stop()
        lan_server.server_close()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
