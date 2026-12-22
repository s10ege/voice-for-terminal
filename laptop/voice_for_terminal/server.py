"""HTTP receiver for /voice for terminal implementing the shared dictation contract."""

from __future__ import annotations

import argparse
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import signal
import socket
import socketserver
import ssl
import sys
import threading
import time
from typing import Callable, Protocol
from urllib.parse import urlsplit

from voice_for_terminal.config import Config, ConfigError, load_config
from voice_for_terminal.discovery import LanAdvertiser
from voice_for_terminal.engine import load_transcriber
from voice_for_terminal.hotkey import register_start_dictation
from voice_for_terminal.macos import MacMainLoop
from voice_for_terminal.paste import PasteError, paste_text, sanitize_for_paste
from voice_for_terminal.tls import TlsIdentity, ensure_identity, server_ssl_context
from voice_for_terminal.transcribe import AudioDecodeError, TranscriptionError
from voice_for_terminal.win32 import WinHotkeys
from voice_for_terminal.wordlist import WordLists


logger = logging.getLogger(__name__)
MAX_BODY_BYTES = 25 * 1024 * 1024  # 25 MB contract limit
TLS_HANDSHAKE_TIMEOUT = 10.0
LAN_IDLE_TIMEOUT = 60.0
CLOSE_DRAIN_TIMEOUT = 1.0
REQUEST_HEADER_TIMEOUT = 10.0
MAX_CONNECTIONS = 32
LAN_BIND_HOST = "0.0.0.0"
LANGUAGE_HEADER = "X-Voice-For-Terminal-Language"
LANGUAGE_HEADER_VALUES = frozenset({"tr", "en"})


class Transcriber(Protocol):
    # `initial_prompt` is passed only when word lists are configured.
    def transcribe(self, audio_bytes: bytes, *, language: str | None = None) -> str: ...


class _PayloadTooLarge(Exception):
    pass


class _BadRequest(Exception):
    pass


class VoiceForTerminalServer(ThreadingHTTPServer):
    """Threaded stdlib HTTP server holding receiver state."""

    daemon_threads = True
    # On Windows this option lets two programs share a port, so a stale Receiver could keep answering.
    allow_reuse_address = os.name == "posix"

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        token: str,
        transcriber: Transcriber,
        paste_enabled: bool = True,
        paster: Callable[[str], str] = paste_text,
        max_body_bytes: int = MAX_BODY_BYTES,
        ssl_context: ssl.SSLContext | None = None,
        word_lists: WordLists | None = None,
        max_connections: int = MAX_CONNECTIONS,
        request_header_timeout: float = REQUEST_HEADER_TIMEOUT,
    ) -> None:
        self._connection_slots = threading.BoundedSemaphore(max_connections)
        self._request_header_timeout = request_header_timeout
        self._awaiting_request: dict[socket.socket, float] = {}
        self._awaiting_lock = threading.Lock()
        self._watchdog_stop = threading.Event()
        self._watchdog = threading.Thread(
            target=self._close_overdue_connections, name="request-timeout", daemon=True
        )
        self.token = token
        self.word_lists = word_lists
        self.transcriber = transcriber
        self.paste_enabled = paste_enabled
        self.paster = paster
        self.max_body_bytes = max_body_bytes
        self.ssl_context = ssl_context
        super().__init__(server_address, VoiceForTerminalHandler)
        self._watchdog.start()

    def server_close(self) -> None:
        self._watchdog_stop.set()
        super().server_close()

    def request_received(self, request: socket.socket) -> None:
        with self._awaiting_lock:
            self._awaiting_request.pop(request, None)

    def _close_overdue_connections(self) -> None:
        # Each connection has one fixed deadline from accept to its first request's headers.
        interval = min(0.5, self._request_header_timeout / 4)
        while not self._watchdog_stop.wait(interval):
            now = time.monotonic()
            with self._awaiting_lock:
                overdue = [r for r, deadline in self._awaiting_request.items() if deadline <= now]
                for request in overdue:
                    del self._awaiting_request[request]
            for request in overdue:
                logger.info("Connection closed: request not completed in time")
                try:
                    # Bypass SSLSocket.shutdown so the handler thread's blocked read ends cleanly.
                    socket.socket.shutdown(request, socket.SHUT_RDWR)
                except OSError:
                    pass

    def server_bind(self) -> None:
        # HTTPServer.server_bind resolves the bind address with getfqdn(), which can stall for
        # seconds on 0.0.0.0 when reverse DNS is slow; the name is never used.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def get_request(self) -> tuple[socket.socket, object]:
        conn, addr = super().get_request()
        if self.ssl_context is not None:
            # The handshake runs in the handler thread so a stalled client cannot block accept().
            conn = self.ssl_context.wrap_socket(
                conn, server_side=True, do_handshake_on_connect=False
            )
        return conn, addr

    def process_request(self, request: socket.socket, client_address: object) -> None:
        # Connections past the cap are closed here, before a handler thread is started.
        if not self._connection_slots.acquire(blocking=False):
            logger.info("Connection from %s dropped: too many open connections", client_address)
            self.shutdown_request(request)
            return
        with self._awaiting_lock:
            self._awaiting_request[request] = time.monotonic() + self._request_header_timeout
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.request_received(request)
            self._connection_slots.release()
            raise

    def process_request_thread(self, request: socket.socket, client_address: object) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.request_received(request)
            self._connection_slots.release()

    def handle_error(self, request: object, client_address: object) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ssl.SSLError, ConnectionError, TimeoutError)):
            logger.info("Connection from %s dropped: %s", client_address, exc)
            return
        super().handle_error(request, client_address)


class VoiceForTerminalHandler(BaseHTTPRequestHandler):
    """Request handler for GET /health and POST /dictate."""

    protocol_version = "HTTP/1.1"
    server: VoiceForTerminalServer

    def setup(self) -> None:
        self._request_body_unread = False
        if isinstance(self.request, ssl.SSLSocket):
            self.request.settimeout(TLS_HANDSHAKE_TIMEOUT)
            self.request.do_handshake()
            self.request.settimeout(LAN_IDLE_TIMEOUT)
        super().setup()

    def parse_request(self) -> bool:
        try:
            return super().parse_request()
        finally:
            self.server.request_received(self.request)

    def finish(self) -> None:
        super().finish()
        if not self._request_body_unread:
            return
        # Closing a socket with unread request bytes resets the connection, which can discard a
        # rejection before the client reads it. End our side, then read until the client closes.
        deadline = time.monotonic() + CLOSE_DRAIN_TIMEOUT
        try:
            self.request.shutdown(socket.SHUT_WR)
            while (remaining := deadline - time.monotonic()) > 0:
                self.request.settimeout(remaining)
                if not self.request.recv(65536):
                    break
        except OSError:
            pass  # The client is already gone or never closed; the server closes the socket next.

    def log_message(self, format: str, *args: object) -> None:
        logger.info("%s - %s", self.address_string(), format % args)

    def _send_json(
        self,
        status: HTTPStatus,
        payload: dict[str, object],
        *,
        close: bool = False,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if close:
            self.close_connection = True
        self.send_response(status.value, status.phrase)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if close:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _is_authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        scheme, sep, supplied = header.partition(" ")
        if not sep or scheme.lower() != "bearer" or not supplied:
            return False
        return hmac.compare_digest(
            supplied.encode("latin-1"), self.server.token.encode("utf-8")
        )

    def _parse_language_header(self) -> str | None:
        values = self.headers.get_all(LANGUAGE_HEADER)
        if not values:
            return None
        if len(values) > 1:
            raise _BadRequest(f"multiple {LANGUAGE_HEADER} headers")
        language = values[0].strip(" \t")
        if language not in LANGUAGE_HEADER_VALUES:
            raise _BadRequest(f"unsupported {LANGUAGE_HEADER} value")
        return language

    def _read_request_body(self) -> bytes:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise _BadRequest("missing Content-Length header")
        try:
            length = int(raw_length.strip())
        except ValueError as exc:
            raise _BadRequest("invalid Content-Length header") from exc
        if length < 0:
            raise _BadRequest("invalid Content-Length header")
        if length == 0:
            raise _BadRequest("empty body")
        if length > self.server.max_body_bytes:
            raise _PayloadTooLarge("body exceeds 25 MB limit")

        body = self.rfile.read(length)
        self._request_body_unread = False
        if len(body) != length or not body:
            raise _BadRequest("incomplete request body")
        return body

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/health":
            self._send_json(HTTPStatus.OK, {"ok": True})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:
        self._request_body_unread = self.headers.get("Content-Length", "").strip() != "0"
        path = urlsplit(self.path).path
        if path != "/dictate":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"}, close=True)
            return

        if not self._is_authorized():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"}, close=True)
            return

        try:
            language = self._parse_language_header()
            body = self._read_request_body()
        except _PayloadTooLarge as exc:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)}, close=True
            )
            return
        except _BadRequest as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)}, close=True)
            return

        started = time.perf_counter()
        try:
            options: dict[str, str] = {}
            if self.server.word_lists is not None:
                options["initial_prompt"] = self.server.word_lists.prompt()
            raw_text = self.server.transcriber.transcribe(body, language=language, **options)
        except AudioDecodeError as exc:
            logger.warning("Rejected undecodable audio (%d bytes): %s", len(body), exc)
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "undecodable audio"})
            return
        except (TranscriptionError, Exception) as exc:
            logger.exception("Transcription failed: %s", exc)
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE, {"error": "transcription failed"}
            )
            return

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        text = sanitize_for_paste(raw_text)
        if self.server.word_lists is not None:
            text = self.server.word_lists.expand(text)
        logger.info("Dictate completed in %.0f ms (%d chars)", elapsed_ms, len(text))

        if self.server.paste_enabled and text:
            try:
                backend = self.server.paster(text)
                logger.info("Pasted transcript via %s backend", backend)
            except PasteError as exc:
                logger.error("Paste failed (still returning transcript): %s", exc)

        self._send_json(HTTPStatus.OK, {"text": text})


def create_server(
    config: Config,
    *,
    transcriber: Transcriber | None = None,
    paster: Callable[[str], str] = paste_text,
    word_lists: WordLists | None = None,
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
    )


def create_lan_server(
    config: Config,
    identity: TlsIdentity,
    *,
    transcriber: Transcriber,
    paster: Callable[[str], str] = paste_text,
    word_lists: WordLists | None = None,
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


def _serve_beside_main_loop(server: ThreadingHTTPServer, config: Config, stop: threading.Event) -> None:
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
    )

    try:
        config = load_config(config_path=args.config)
        if args.no_paste:
            config.paste_enabled = False
        word_lists = WordLists(config.dictionary_path, config.initial_prompt)
        server = create_server(config, word_lists=word_lists)
        identity = ensure_identity(config.tls_dir)
        lan_server = create_lan_server(
            config, identity, transcriber=server.transcriber, paster=server.paster, word_lists=word_lists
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
