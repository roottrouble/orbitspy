"""Local HTTP server: JSON API plus the single-page UI.

Because the server can store credentials, state-changing requests require a
per-run token that is only embedded in the page served to the browser, and
(for loopback binds) the Host header must be a loopback name, which blocks
cross-site requests and DNS-rebinding attacks from other web pages.
"""

from __future__ import annotations

import json
import secrets as _secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from .engine import Engine, ValidationError

WEB_DIR = Path(__file__).parent / "web"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
LOOPBACK = {"127.0.0.1", "localhost", "[::1]", "::1"}
MAX_BODY = 64 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "OrbitSpy"
    protocol_version = "HTTP/1.1"

    @property
    def engine(self) -> Engine:
        return self.server.engine  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # quiet
        if getattr(self.server, "verbose", False):
            super().log_message(fmt, *args)

    # ------------------------------------------------------------ helpers
    def _host_ok(self) -> bool:
        if not self.server.loopback_only:  # type: ignore[attr-defined]
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        return name in LOOPBACK

    def _send(self, code: int, body: bytes, ctype: str, extra: Optional[Dict[str, str]] = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html"):
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'",
            )
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any, code: int = 200):
        self._send(code, json.dumps(obj, separators=(",", ":")).encode("utf-8"), "application/json")

    def _error(self, code: int, msg: str):
        self._json({"error": msg}, code)

    def _body(self) -> Dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValidationError("request too large")
        raw = self.rfile.read(n) if n else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            raise ValidationError("invalid JSON") from None
        if not isinstance(data, dict):
            raise ValidationError("JSON object expected")
        return data

    def _authorised_write(self) -> bool:
        tok = self.headers.get("X-OrbitSpy-Token", "")
        if not _secrets.compare_digest(tok, self.server.token):  # type: ignore[attr-defined]
            return False
        origin = self.headers.get("Origin")
        if origin:
            o = urllib.parse.urlsplit(origin)
            if self.server.loopback_only and (o.hostname or "") not in LOOPBACK:  # type: ignore[attr-defined]
                return False
        return True

    # ------------------------------------------------------------- routing
    def do_GET(self):
        if not self._host_ok():
            return self._error(403, "bad host")
        url = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        path = url.path
        try:
            if path in STATIC:
                fn, ctype = STATIC[path]
                data = (WEB_DIR / fn).read_bytes()
                if fn == "index.html":
                    data = data.replace(b"__TOKEN__", self.server.token.encode())  # type: ignore[attr-defined]
                return self._send(200, data, ctype)
            if path == "/api/state":
                ts = float(q["t"]) if "t" in q else None
                return self._json(self.engine.state(ts))
            if path == "/api/track":
                ts = float(q.get("t", time.time()))
                before = float(q.get("before", 90)) * 60
                after = float(q.get("after", 180)) * 60
                pts = self.engine.track(int(q["catnr"]), ts - before, ts + after, float(q.get("step", 30)))
                return self._json({"catnr": int(q["catnr"]), "points": pts})
            if path == "/api/passes":
                res = self.engine.passes(
                    int(q["catnr"]),
                    float(q.get("t", time.time())),
                    float(q.get("days", 3)),
                    float(q["min_el"]) if "min_el" in q else None,
                )
                return self._json({"catnr": int(q["catnr"]), "passes": res})
            if path == "/api/search":
                return self._json({"results": self.engine.search(q.get("q", ""), min(int(q.get("limit", 40)), 200))})
            if path == "/api/config":
                return self._json(self.engine.public_config())
            if path == "/api/sources":
                return self._json({"sources": self.engine.sources_view(), "presets": self.engine.presets()})
            if path == "/api/status":
                return self._json(
                    {
                        "updating": self.engine.updating,
                        "results": self.engine.last_update_results,
                        "catalog_size": len(self.engine.catalog),
                        "newest_fetch": max([m.get("last_success") or 0 for m in self.engine.downloader.meta().values()] or [0]),
                        "map_source": self.engine.land.get("source"),
                    }
                )
            if path == "/api/land":
                return self._json(self.engine.land)
            return self._error(404, "not found")
        except (KeyError, ValueError) as exc:
            return self._error(400, f"bad request: {exc}")
        except Exception as exc:  # pragma: no cover
            return self._error(500, f"internal error: {type(exc).__name__}")

    def do_POST(self):
        self._write("POST")

    def do_DELETE(self):
        self._write("DELETE")

    def _write(self, method: str):
        if not self._host_ok():
            return self._error(403, "bad host")
        if not self._authorised_write():
            return self._error(403, "missing or invalid token")
        path = urllib.parse.urlsplit(self.path).path
        try:
            if method == "POST" and path == "/api/config":
                return self._json(self.engine.patch_config(self._body()))
            if method == "POST" and path == "/api/sources":
                return self._json(self.engine.save_source(self._body()))
            if method == "DELETE" and path.startswith("/api/sources/"):
                sid = urllib.parse.unquote(path.rsplit("/", 1)[1])
                return self._json({"deleted": self.engine.delete_source(sid)})
            if method == "POST" and path == "/api/update":
                body = self._body()
                only = body.get("only")
                started = self.engine.update_now(bool(body.get("force")), only if isinstance(only, list) else None)
                return self._json({"started": started})
            return self._error(404, "not found")
        except ValidationError as exc:
            return self._error(400, str(exc))
        except (KeyError, ValueError, TypeError) as exc:
            return self._error(400, f"bad request: {exc}")
        except Exception as exc:  # pragma: no cover
            return self._error(500, f"internal error: {type(exc).__name__}")


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, engine: Engine, host: str = "127.0.0.1", port: int = 8765, verbose: bool = False):
        super().__init__((host, port), Handler)
        self.engine = engine
        self.token = _secrets.token_urlsafe(24)
        self.loopback_only = host in ("127.0.0.1", "localhost", "::1")
        self.verbose = verbose

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}/"


def serve_in_thread(server: AppServer) -> threading.Thread:
    t = threading.Thread(target=server.serve_forever, daemon=True, name="orbitspy-http")
    t.start()
    return t
