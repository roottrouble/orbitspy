"""Downloading element sets from public and login-protected repositories."""

from __future__ import annotations

import http.cookiejar
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import __version__
from .config import Config, Paths, SecretStore, atomic_write
from .tle import Elements, sniff_and_parse

USER_AGENT = f"OrbitSpy/{__version__} (satellite tracker; Python urllib)"
MAX_BYTES = 128 * 1024 * 1024
ERROR_RETRY_MINUTES = 15
BLOCKED_RETRY_MINUTES = 120


class FetchError(Exception):
    pass


@dataclass
class FetchResult:
    source_id: str
    status: str  # updated | unchanged | skipped | error
    message: str = ""
    count: int = 0
    http_status: Optional[int] = None
    bytes: int = 0
    finished: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    try:
        if ctx.cert_store_stats().get("x509_ca", 0) == 0 and not os.environ.get("SSL_CERT_FILE"):
            import certifi  # type: ignore

            ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    return ctx


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Never carry credentials to another host or onto plain HTTP."""

    def __init__(self, authed: bool):
        self.authed = authed

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(newurl)
        if self.authed:
            if new.scheme != "https" or new.hostname != old.hostname:
                raise urllib.error.URLError(
                    f"refusing redirect of an authenticated request to {new.scheme}://{new.hostname}"
                )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _meta_load(paths: Paths) -> Dict[str, Any]:
    try:
        return json.loads(paths.meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class Downloader:
    def __init__(self, paths: Paths, config: Config, secrets: SecretStore, timeout: float = 30.0):
        self.paths = paths
        self.config = config
        self.secrets = secrets
        self.timeout = timeout
        self._lock = threading.RLock()
        self._ctx = None
        self.last_results: Dict[str, FetchResult] = {}

    # ------------------------------------------------------------ metadata
    def meta(self) -> Dict[str, Any]:
        with self._lock:
            return _meta_load(self.paths)

    def _save_meta(self, source_id: str, **updates) -> None:
        with self._lock:
            m = _meta_load(self.paths)
            entry = m.setdefault(source_id, {})
            entry.update(updates)
            atomic_write(self.paths.meta_file, json.dumps(m, indent=1).encode("utf-8"))

    def cache_path(self, source_id: str) -> Path:
        return self.paths.tle_dir / f"{source_id}.dat"

    # ---------------------------------------------------------- scheduling
    def due(self, src: Dict[str, Any], now: Optional[float] = None) -> Optional[str]:
        """Return None if the source may be fetched now, else a reason to wait."""
        now = now or time.time()
        entry = self.meta().get(src["id"], {})
        last = entry.get("last_attempt", 0)
        interval = float(src.get("min_interval_minutes", 120)) * 60
        if entry.get("error") and not entry.get("blocked"):
            interval = min(interval, ERROR_RETRY_MINUTES * 60)
        if entry.get("blocked"):
            interval = max(interval, BLOCKED_RETRY_MINUTES * 60)
        wait = last + interval - now
        if wait > 0:
            return f"checked {int((now - last) / 60)} min ago; next allowed in {int(wait / 60) + 1} min"
        return None

    # -------------------------------------------------------------- fetch
    def update_source(self, src: Dict[str, Any], force: bool = False) -> FetchResult:
        sid = src["id"]
        if not force:
            why = self.due(src)
            if why:
                return self._remember(FetchResult(sid, "skipped", why))
        self._save_meta(sid, last_attempt=time.time())
        try:
            res = self._download(src)
        except FetchError as exc:
            res = FetchResult(sid, "error", str(exc))
        except urllib.error.HTTPError as exc:
            res = self._http_error(sid, exc)
        except (urllib.error.URLError, OSError, ssl.SSLError, TimeoutError) as exc:
            reason = getattr(exc, "reason", exc)
            res = FetchResult(sid, "error", f"network error: {reason}")
        if res.status == "error":
            self._save_meta(sid, error=res.message, blocked=(res.http_status in (403, 429)))
        return self._remember(res)

    def _remember(self, res: FetchResult) -> FetchResult:
        self.last_results[res.source_id] = res
        return res

    def _http_error(self, sid: str, exc: urllib.error.HTTPError) -> FetchResult:
        body = ""
        try:
            body = exc.read(2000).decode("utf-8", "replace")
        except Exception:
            pass
        # CelesTrak answers 403 with an explanatory text when the same data is
        # requested again before it has been updated.  That is not a failure.
        if exc.code == 403 and "has not updated" in body.lower():
            self._save_meta(sid, error="", blocked=False, last_success=time.time())
            return FetchResult(sid, "unchanged", "server reports no new data", http_status=exc.code)
        hint = {
            401: "authentication failed - check username/password",
            403: "access refused (rate limit, or login required/blocked)",
            404: "not found - check the URL",
            429: "rate limited - will retry later",
        }.get(exc.code, exc.reason)
        return FetchResult(sid, "error", f"HTTP {exc.code}: {hint}", http_status=exc.code)

    def _download(self, src: Dict[str, Any]) -> FetchResult:
        sid = src["id"]
        url = str(src.get("url", "")).strip()
        if not url:
            raise FetchError("no URL configured")
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme in ("", "file") or (len(parsed.scheme) == 1 and os.name == "nt"):
            return self._load_local(src, url, parsed)
        if parsed.scheme not in ("http", "https"):
            raise FetchError(f"unsupported URL scheme {parsed.scheme!r}")

        auth = src.get("auth") or {"type": "none"}
        atype = auth.get("type", "none")
        authed = atype != "none"
        if authed and parsed.scheme != "https" and not src.get("allow_insecure"):
            raise FetchError("refusing to send credentials over plain HTTP (use https:// or set allow_insecure)")

        if self._ctx is None:
            self._ctx = ssl_context()
        jar = http.cookiejar.CookieJar()
        handlers: List[Any] = [
            urllib.request.HTTPSHandler(context=self._ctx),
            urllib.request.HTTPCookieProcessor(jar),
            _SafeRedirect(authed),
        ]
        opener = urllib.request.build_opener(*handlers)
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}

        secret = self.secrets.get(sid) if authed else None
        if authed and not secret:
            raise FetchError("no password/token stored for this source - add credentials in Sources")

        if atype == "basic":
            import base64

            user = auth.get("username", "")
            token = base64.b64encode(f"{user}:{secret}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = "Basic " + token
        elif atype == "bearer":
            headers["Authorization"] = "Bearer " + secret
        elif atype == "header":
            name = auth.get("header_name") or "X-API-Key"
            if any(c in name for c in "\r\n:"):
                raise FetchError("invalid header name")
            headers[name] = secret
        elif atype == "form":
            self._form_login(opener, jar, auth, secret, headers, bool(src.get("allow_insecure")))
        elif atype != "none":
            raise FetchError(f"unknown auth type {atype!r}")

        entry = self.meta().get(sid, {})
        if entry.get("etag") and not authed:
            headers["If-None-Match"] = entry["etag"]
        if entry.get("last_modified") and not authed:
            headers["If-Modified-Since"] = entry["last_modified"]
        if not self.cache_path(sid).exists():
            headers.pop("If-None-Match", None)
            headers.pop("If-Modified-Since", None)

        req = urllib.request.Request(url, headers=headers)
        try:
            resp = opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                self._save_meta(sid, error="", blocked=False, last_success=time.time())
                return FetchResult(sid, "unchanged", "not modified", http_status=304)
            raise
        with resp:
            raw = resp.read(MAX_BYTES + 1)
            etag = resp.headers.get("ETag")
            last_mod = resp.headers.get("Last-Modified")
            code = resp.status
        if len(raw) > MAX_BYTES:
            raise FetchError("download too large")
        return self._ingest(src, raw, code, etag, last_mod)

    def _form_login(self, opener, jar, auth, secret, headers, allow_insecure=False) -> None:
        login_url = auth.get("login_url")
        ok_scheme = ("https://", "http://") if allow_insecure else ("https://",)
        if not login_url or not login_url.lower().startswith(ok_scheme):
            raise FetchError("form login needs an https login_url")
        fields = {
            auth.get("username_field") or "identity": auth.get("username", ""),
            auth.get("password_field") or "password": secret,
        }
        for k, v in (auth.get("extra_fields") or {}).items():
            fields[str(k)] = str(v)
        data = urllib.parse.urlencode(fields).encode("utf-8")
        req = urllib.request.Request(
            login_url,
            data=data,
            headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                body = resp.read(4096).decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise FetchError("login rejected - check username/password") from None
            raise
        # Some sites answer 200 even for a failed login.
        if "fail" in body.lower() and "login" in body.lower():
            raise FetchError("login failed - check username/password")
        if not any(True for _ in jar):
            raise FetchError("login did not start a session (no cookie returned)")

    def _load_local(self, src, url, parsed) -> FetchResult:
        if parsed.scheme == "file":
            p = Path(urllib.request.url2pathname(parsed.path))
        else:
            p = Path(url).expanduser()
        try:
            raw = p.read_bytes()
        except OSError as exc:
            raise FetchError(f"cannot read {p}: {exc.strerror or exc}") from None
        return self._ingest(src, raw, None, None, None)

    def _ingest(self, src, raw: bytes, code, etag, last_mod) -> FetchResult:
        sid = src["id"]
        text = raw.decode("utf-8", errors="replace")
        problems: List[str] = []
        sample = text.lstrip()[:200].lower()
        if sample.startswith("<!doctype html") or sample.startswith("<html"):
            raise FetchError("server returned a web page instead of element data (login required or wrong URL?)")
        elements = sniff_and_parse(text, sid, problems)
        if not elements:
            snippet = " ".join(text.strip().split())[:100]
            raise FetchError(f"no valid element sets in response: {snippet!r}")
        atomic_write(self.cache_path(sid), raw)
        self._save_meta(
            sid,
            etag=etag or "",
            last_modified=last_mod or "",
            count=len(elements),
            skipped=len(problems),
            last_success=time.time(),
            error="",
            blocked=False,
        )
        msg = f"{len(elements)} element sets"
        if problems:
            msg += f" ({len(problems)} entries skipped)"
        return FetchResult(sid, "updated", msg, len(elements), code, len(raw))

    # --------------------------------------------------------------- bulk
    def update_all(self, force: bool = False, only: Optional[List[str]] = None) -> List[FetchResult]:
        results = []
        for src in self.config.sources():
            if not src.get("enabled"):
                continue
            if only and src["id"] not in only:
                continue
            results.append(self.update_source(src, force=force))
        return results

    def load_cached(self) -> List[Elements]:
        """Parse every cached file of an enabled source, in configured order."""
        out: List[Elements] = []
        for src in self.config.sources():
            if not src.get("enabled"):
                continue
            p = self.cache_path(src["id"])
            if not p.exists():
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            out.extend(sniff_and_parse(text, src["id"]))
        return out


class AutoUpdater(threading.Thread):
    """Background thread that refreshes sources whose minimum interval elapsed."""

    def __init__(self, downloader: Downloader, on_change: Callable[[List[FetchResult]], None], check_minutes: float = 30):
        super().__init__(daemon=True, name="orbitspy-updater")
        self.dl = downloader
        self.on_change = on_change
        self.check_s = max(60.0, check_minutes * 60.0)
        self._halt = threading.Event()
        self._kick = threading.Event()
        self.running = False

    def stop(self):
        self._halt.set()
        self._kick.set()

    def kick(self):
        self._kick.set()

    def run(self):
        while not self._halt.is_set():
            self.running = True
            try:
                res = self.dl.update_all()
                if any(r.status == "updated" for r in res):
                    self.on_change(res)
            except Exception:  # keep the thread alive no matter what
                pass
            self.running = False
            self._kick.wait(self.check_s)
            self._kick.clear()
