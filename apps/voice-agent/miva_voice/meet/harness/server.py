"""Serves the fake Meet page on 127.0.0.1 (a secure context, so getUserMedia/WebRTC work)."""

from __future__ import annotations

import functools
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_DIR = Path(__file__).parent


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass


class HarnessServer:
    def __init__(self, port: int = 0) -> None:
        self._srv = ThreadingHTTPServer(("127.0.0.1", port), functools.partial(_Quiet, directory=str(_DIR)))
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._srv.server_address[1]}/fake_meet.html"

    def __enter__(self) -> HarnessServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._srv.shutdown()
        self._srv.server_close()
