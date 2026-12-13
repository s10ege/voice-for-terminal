"""HTTP receiver for VoiceBridge implementing the shared dictation contract."""

from __future__ import annotations

import argparse
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import signal
import sys
import time
from typing import Callable, Protocol
from urllib.parse import urlsplit

from voicebridge.config import Config, ConfigError, load_config
from voicebridge.paste import PasteError, paste_text, sanitize_for_paste
from voicebridge.transcribe import AudioDecodeError, TranscriptionError, WhisperTranscriber


logger = logging.getLogger(__name__)
MAX_BODY_BYTES = 25 * 1024 * 1024  # 25 MB contract limit


class Transcriber(Protocol):
    def transcribe(self, audio_bytes: bytes) -> str: ...


class _PayloadTooLarge(Exception):
    pass


class _BadRequest(Exception):
    pass


class VoiceBridgeServer(ThreadingHTTPServer):
    """Threaded stdlib HTTP server holding receiver state."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        token: str,
        transcriber: Transcriber,
        paste_enabled: bool = True,
        paster: Callable[[str], str] = paste_text,
        max_body_bytes: int = MAX_BODY_BYTES,
    ) -> None:
        self.token = token
        self.transcriber = transcriber
        self.paste_enabled = paste_enabled
        self.paster = paster
        self.max_body_bytes = max_body_bytes
        super().__init__(server_address, VoiceBridgeHandler)


class VoiceBridgeHandler(BaseHTTPRequestHandler):
    """Request handler for GET /health and POST /dictate."""

    protocol_version = "HTTP/1.1"
    server: VoiceBridgeServer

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
        return hmac.compare_digest(supplied, self.server.token)

    def _read_chunked_body(self) -> bytes:
        chunks: list[bytes] = []
        total = 0
        limit = self.server.max_body_bytes
        while True:
            size_line = self.rfile.readline(64)
            if not size_line or not size_line.endswith(b"\n"):
                raise _BadRequest("malformed chunked encoding")
            size_token = size_line.split(b";", 1)[0].strip()
            try:
                chunk_size = int(size_token, 16)
            except ValueError as exc:
                raise _BadRequest("invalid chunk size") from exc
            if chunk_size < 0:
                raise _BadRequest("invalid chunk size")
            if chunk_size == 0:
                # Consume optional trailer headers up to the terminating empty line.
                while True:
                    trailer = self.rfile.readline(8192)
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        break
                break
            total += chunk_size
            if total > limit:
                raise _PayloadTooLarge("body exceeds 25 MB limit")
            chunk = self.rfile.read(chunk_size)
            if len(chunk) != chunk_size:
                raise _BadRequest("truncated chunked body")
            crlf = self.rfile.read(2)
            if crlf != b"\r\n":
                raise _BadRequest("malformed chunk terminator")
            chunks.append(chunk)
        body = b"".join(chunks)
        if not body:
            raise _BadRequest("empty body")
        return body

    def _read_request_body(self) -> bytes:
        transfer_encoding = self.headers.get("Transfer-Encoding", "").lower()
        if "chunked" in transfer_encoding:
            return self._read_chunked_body()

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
        path = urlsplit(self.path).path
        if path != "/dictate":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return

        if not self._is_authorized():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"}, close=True)
            return

        try:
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
            raw_text = self.server.transcriber.transcribe(body)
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
    preload_model: bool = True,
) -> VoiceBridgeServer:
    """Create a configured VoiceBridgeServer ready to serve requests."""
    config.validate_for_server()
    if transcriber is None:
        whisper = WhisperTranscriber(
            model_path=config.model_path,
            device=config.device,
            compute_type=config.compute_type,
            language=config.language,
            initial_prompt=config.initial_prompt,
        )
        if preload_model:
            whisper.load()
        transcriber = whisper

    return VoiceBridgeServer(
        (config.host, config.port),
        token=config.token,
        transcriber=transcriber,
        paste_enabled=config.paste_enabled,
        paster=paster,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voicebridge-server",
        description="VoiceBridge local Whisper HTTP dictation receiver.",
    )
    parser.add_argument("--config", help="Path to config.toml (default: ~/.config/voicebridge/config.toml)")
    parser.add_argument("--host", help="Bind address override (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, help="Bind port override (default: 8765)")
    parser.add_argument(
        "--no-paste",
        action="store_true",
        help="Disable pasting into the focused window (return JSON transcript only)",
    )
    parser.add_argument(
        "--lazy-load",
        action="store_true",
        help="Defer Whisper model loading until the first /dictate request",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Logging verbosity (default: INFO)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        config = load_config(config_path=args.config)
        if args.host:
            config.host = args.host
        if args.port is not None:
            config.port = args.port
        if args.no_paste:
            config.paste_enabled = False
        server = create_server(config, preload_model=not args.lazy_load)
    except (ConfigError, TranscriptionError) as exc:
        logger.error("Startup failed: %s", exc)
        return 1

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info("Received signal %d; shutting down", signum)
        # shutdown() must be called from another thread than serve_forever().
        import threading

        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    bound_host, bound_port = server.server_address[:2]
    logger.info(
        "VoiceBridge listening on http://%s:%d (paste=%s)",
        bound_host,
        bound_port,
        "on" if config.paste_enabled else "off",
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
