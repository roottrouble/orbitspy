import base64
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from orbitspy.config import Config, Paths, SecretStore
from orbitspy.fetch import Downloader

TLE = (
    "ISS (TEST)\n"
    "1 00005U 58002B   00179.78495062  .00000023  00000-0  28098-4 0  4753\n"
    "2 00005  34.2682 348.7242 1859667 331.7664  19.3264 10.82419157413667\n"
    "HEAVY DRAG\n"
    "1 28350U 04020A   06167.21788666  .16154492  76267-5  18678-3 0  8894\n"
    "2 28350  64.9977 345.6130 0024870 260.7578  99.9590 16.47856722116490\n"
)
CSV = (
    "OBJECT_NAME,OBJECT_ID,EPOCH,MEAN_MOTION,ECCENTRICITY,INCLINATION,RA_OF_ASC_NODE,ARG_OF_PERICENTER,"
    "MEAN_ANOMALY,EPHEMERIS_TYPE,CLASSIFICATION_TYPE,NORAD_CAT_ID,ELEMENT_SET_NO,REV_AT_EPOCH,BSTAR,"
    "MEAN_MOTION_DOT,MEAN_MOTION_DDOT\n"
    "NEW SAT,2026-200A,2026-12-18T01:02:03.456789,15.5,0.0005,51.6,100.0,50.0,10.0,0,U,100123,999,1000,0.0001,0.0,0.0\n"
)
CALLS = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reply(self, code, body=b"", headers=None, ctype="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        CALLS.append((self.path, dict(self.headers)))
        if self.path == "/public.tle":
            if self.headers.get("If-None-Match") == '"v1"':
                return self._reply(304)
            return self._reply(200, TLE.encode(), {"ETag": '"v1"'})
        if self.path == "/limited":
            return self._reply(403, b"GP data has not updated since your last successful download of GROUP=x")
        if self.path == "/html":
            return self._reply(200, b"<html><body>Please log in</body></html>", ctype="text/html")
        if self.path == "/garbage":
            return self._reply(200, b"No GP data found")
        if self.path == "/basic.tle":
            good = "Basic " + base64.b64encode(b"alice:s3cret").decode()
            if self.headers.get("Authorization") != good:
                return self._reply(401, b"no")
            return self._reply(200, TLE.encode())
        if self.path == "/bearer.tle":
            if self.headers.get("Authorization") != "Bearer tok123":
                return self._reply(401, b"no")
            return self._reply(200, TLE.encode())
        if self.path == "/header.tle":
            if self.headers.get("X-API-Key") != "k":
                return self._reply(401, b"no")
            return self._reply(200, TLE.encode())
        if self.path == "/secure.tle":
            if "sess=abc" not in (self.headers.get("Cookie") or ""):
                return self._reply(401, b"no")
            return self._reply(200, TLE.encode())
        if self.path == "/redir":
            port = self.server.server_address[1]
            return self._reply(302, b"", {"Location": f"http://localhost:{port}/basic.tle"})
        if self.path == "/omm.csv":
            return self._reply(200, CSV.encode())
        if self.path == "/omm.json":
            rec = dict(zip(CSV.splitlines()[0].split(","), CSV.splitlines()[1].split(",")))
            return self._reply(200, json.dumps([rec]).encode())
        self._reply(404, b"nf")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(n).decode())
        if self.path == "/login":
            if form.get("identity") == ["bob"] and form.get("password") == ["pw"]:
                return self._reply(200, b'""', {"Set-Cookie": "sess=abc; Path=/"})
            return self._reply(200, b'{"Login":"Failed"}')
        self._reply(404)


@pytest.fixture()
def server():
    CALLS.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture()
def dl(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBITSPY_NO_KEYRING", "1")
    paths = Paths(tmp_path / "cfg", tmp_path / "cache")
    paths.ensure()
    cfg = Config(paths)
    return Downloader(paths, cfg, SecretStore(paths))


def src(url, sid="t", auth=None, **kw):
    d = {"id": sid, "name": sid, "url": url, "enabled": True, "auth": auth or {"type": "none"},
         "min_interval_minutes": 120, "allow_insecure": True}
    d.update(kw)
    return d


def test_public_download_and_conditional_get(dl, server):
    r = dl.update_source(src(server + "/public.tle"))
    assert r.status == "updated" and r.count == 2
    assert dl.cache_path("t").exists()
    r2 = dl.update_source(src(server + "/public.tle"), force=True)
    assert r2.status == "unchanged"
    assert CALLS[-1][1].get("If-None-Match") == '"v1"'


def test_min_interval_is_respected(dl, server):
    dl.update_source(src(server + "/public.tle"))
    n = len(CALLS)
    r = dl.update_source(src(server + "/public.tle"))
    assert r.status == "skipped" and len(CALLS) == n


def test_celestrak_style_403_is_not_an_error(dl, server):
    r = dl.update_source(src(server + "/limited"))
    assert r.status == "unchanged"


def test_html_and_garbage_rejected_and_cache_kept(dl, server):
    assert dl.update_source(src(server + "/public.tle")).status == "updated"
    before = dl.cache_path("t").read_bytes()
    assert dl.update_source(src(server + "/html"), force=True).status == "error"
    assert dl.update_source(src(server + "/garbage"), force=True).status == "error"
    assert dl.cache_path("t").read_bytes() == before
    assert len(dl.load_cached()) == 0  # source 't' not in config; load_cached only reads configured ones


def test_basic_auth(dl, server):
    s = src(server + "/basic.tle", "b", {"type": "basic", "username": "alice"})
    assert dl.update_source(s).status == "error"  # no password stored yet
    dl.secrets.set("b", "wrong")
    assert dl.update_source(s, force=True).message.startswith("HTTP 401")
    dl.secrets.set("b", "s3cret")
    assert dl.update_source(s, force=True).status == "updated"


def test_form_login_session_cookie(dl, server):
    auth = {"type": "form", "login_url": server + "/login", "username": "bob",
            "username_field": "identity", "password_field": "password"}
    s = src(server + "/secure.tle", "f", auth)
    dl.secrets.set("f", "nope")
    r = dl.update_source(s)
    assert r.status == "error" and "login failed" in r.message
    dl.secrets.set("f", "pw")
    assert dl.update_source(s, force=True).status == "updated"


def test_form_login_requires_https_by_default(dl, server):
    auth = {"type": "form", "login_url": server + "/login", "username": "bob"}
    s = src(server + "/secure.tle", "f", auth, allow_insecure=False)
    dl.secrets.set("f", "pw")
    assert dl.update_source(s).status == "error"


def test_bearer_and_header_auth(dl, server):
    dl.secrets.set("bt", "tok123")
    assert dl.update_source(src(server + "/bearer.tle", "bt", {"type": "bearer"})).status == "updated"
    dl.secrets.set("hk", "k")
    assert dl.update_source(src(server + "/header.tle", "hk", {"type": "header", "header_name": "X-API-Key"})).status == "updated"


def test_credentials_refused_over_plain_http(dl, server):
    dl.secrets.set("b", "s3cret")
    s = src(server + "/basic.tle", "b", {"type": "basic", "username": "alice"})
    s["allow_insecure"] = False
    r = dl.update_source(s)
    assert r.status == "error" and "plain HTTP" in r.message


def test_credentials_not_forwarded_on_cross_host_redirect(dl, server):
    dl.secrets.set("b", "s3cret")
    s = src(server + "/redir", "b", {"type": "basic", "username": "alice"})
    r = dl.update_source(s)
    assert r.status == "error"
    assert not any(p == "/basic.tle" for p, _ in CALLS), "credentials leaked to the redirect target"


def test_omm_csv_and_json_and_local_file(dl, server, tmp_path):
    for path in ("/omm.csv", "/omm.json"):
        r = dl.update_source(src(server + path, "o"), force=True)
        assert r.status == "updated", r.message
        els = dl.config.sources() and None
    from orbitspy.tle import sniff_and_parse

    els = sniff_and_parse(dl.cache_path("o").read_text())
    assert els[0].catnr == 100123 and abs(els[0].mean_motion - 15.5) < 1e-9
    assert els[0].propagator() is not None
    f = tmp_path / "my.tle"
    f.write_text(TLE)
    r = dl.update_source(src(str(f), "loc"), force=True)
    assert r.status == "updated" and r.count == 2


def test_network_failure_is_reported_and_backoff_applies(dl):
    s = src("http://127.0.0.1:9/none", "dead")
    r = dl.update_source(s)
    assert r.status == "error"
    assert dl.update_source(s).status == "skipped"
