import json, threading, urllib.request, urllib.error
from orbitspy import tle, geo
from orbitspy.config import default_paths
from orbitspy.engine import Engine
from orbitspy.server import AppServer, serve_in_thread

L1 = "1 25544U 98067A   24001.50000000  .00016717  00000-0  10270-3 0  9006"
L2 = "2 25544  51.6400 208.9163 0006317  69.9862  25.2906 15.49560532 10001"
fix = lambda l: l[:68] + str(tle.checksum(l[:68]))


def test_parse_and_alpha5():
    els = tle.parse_tle_text("ISS\n%s\n%s\n" % (fix(L1), fix(L2)))
    assert len(els) == 1 and els[0].catnr == 25544 and els[0].name == "ISS"
    assert tle.alpha5_decode("A0000") == 100000
    assert tle.alpha5_encode(100000) == "A0000"


def test_bad_checksum_rejected():
    assert tle.parse_tle_text("ISS\n%s\n%s\n" % (L1[:68] + "0", fix(L2))) == []


def test_sun_j2000():
    sl, so = geo.sun_subpoint(2451545.0)
    assert abs(sl - (-23.0)) < 0.3


def _make(tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("ISS\n%s\n%s\n" % (fix(L1), fix(L2)))
    eng = Engine(default_paths(str(tmp_path / "home")), start_background=False)
    eng.save_source({"id": "loc", "name": "L", "url": str(f), "enabled": True})
    eng.downloader.update_all(force=True, only=["loc"])
    eng.reload_catalog()
    return eng


def test_server_security(tmp_path):
    eng = _make(tmp_path)
    srv = AppServer(eng, "127.0.0.1", 0)
    serve_in_thread(srv)
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        d = json.load(urllib.request.urlopen(base + "/api/state"))
        assert d["catalog_size"] == 1
        req = urllib.request.Request(base + "/api/update", data=b"{}", method="POST")
        try:
            urllib.request.urlopen(req)
            assert False
        except urllib.error.HTTPError as e:
            assert e.code == 403
        req = urllib.request.Request(base + "/api/state", headers={"Host": "evil.example"})
        try:
            urllib.request.urlopen(req)
            assert False
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        srv.shutdown()


def test_password_never_returned(tmp_path):
    eng = _make(tmp_path)
    eng.save_source({"id": "st", "name": "ST", "url": "https://example.com/x", "auth": {"type": "basic", "username": "u"}, "password": "hunter2-secret"})
    blob = json.dumps(eng.sources_view()) + json.dumps(eng.public_config())
    assert "hunter2-secret" not in blob
