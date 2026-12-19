"""Command-line interface: ``orbitspy`` (UI), ``orbitspy update``, ``orbitspy passes`` ..."""

from __future__ import annotations

import argparse
import getpass
import sys
import threading
import time
import webbrowser
from datetime import datetime
from typing import List, Optional

from . import __version__
from .config import default_paths
from .engine import Engine, ValidationError


def _engine(args, background=False) -> Engine:
    return Engine(default_paths(args.home), start_background=background)


def _resolve(eng: Engine, text: str):
    if text.isdigit():
        el = eng.catalog.get(int(text))
        if el:
            return el
    matches = eng.catalog.search(text, 10)
    if not matches:
        return None
    return matches[0]


def _fmt_time(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def cmd_serve(args) -> int:
    from .server import AppServer

    eng = _engine(args, background=True)
    cfg = eng.config.snapshot()["server"]
    host = args.host or cfg.get("host", "127.0.0.1")
    port = args.port or int(cfg.get("port", 8765))
    try:
        srv = AppServer(eng, host, port, verbose=args.verbose)
    except OSError as exc:
        print(f"Cannot listen on {host}:{port}: {exc}", file=sys.stderr)
        return 2
    url = srv.url
    print(f"OrbitSpy {__version__} running at {url}   (Ctrl+C to quit)")
    if not args.no_browser and cfg.get("open_browser", True):
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    finally:
        eng.stop()
        srv.server_close()
    return 0


def cmd_update(args) -> int:
    eng = _engine(args)
    srcs = [s for s in eng.config.sources() if s.get("enabled")]
    if not srcs:
        print("No enabled sources. Use 'orbitspy sources' to configure.")
        return 1
    bad = 0
    for s in srcs:
        if args.source and s["id"] not in args.source:
            continue
        r = eng.downloader.update_source(s, force=args.force)
        print(f"{s['id']:24s} {r.status:10s} {r.message}")
        bad += r.status == "error"
    eng.reload_catalog()
    print(f"{len(eng.catalog)} satellites in catalog")
    return 1 if bad else 0


def cmd_list(args) -> int:
    eng = _engine(args)
    for e in eng.catalog.search(args.query or "", args.limit):
        print(f"{e.catnr:>9d}  {e.name:28s} {e.period_min:8.1f} min  inc {e.inclination:6.2f}  {','.join(eng.catalog.sources_for(e.catnr))}")
    return 0


def cmd_now(args) -> int:
    eng = _engine(args)
    if args.sats:
        ids = []
        for s in args.sats:
            el = _resolve(eng, s)
            if not el:
                print(f"not found: {s}", file=sys.stderr)
                return 1
            ids.append(el.catnr)
        eng.patch_config({"tracked": ids})
    while True:
        st = eng.state()
        obs = "observer" in st
        print(f"\n{_fmt_time(st['time'])}   Sun at {st['sun']['lat']:+.1f}, {st['sun']['lon']:+.1f}")
        hdr = f"{'Satellite':24s} {'Lat':>8s} {'Lon':>9s} {'Alt km':>8s} {'Vel':>6s}"
        if obs:
            hdr += f" {'Az':>6s} {'El':>6s} {'Range':>8s} {'Sun':>4s}"
        print(hdr)
        for s in st["sats"]:
            if s.get("missing") or s.get("error"):
                print(f"{s['name']:24s} {s.get('error') or 'not in catalog'}")
                continue
            row = f"{s['name'][:24]:24s} {s['lat']:+8.3f} {s['lon']:+9.3f} {s['alt_km']:8.1f} {s['speed_kms']:6.2f}"
            if obs:
                flag = "VIS" if s.get("visible") else ("lit" if s["sunlit"] else "ecl")
                row += f" {s['az']:6.1f} {s['el']:+6.1f} {s['range_km']:8.0f} {flag:>4s}"
            print(row)
        if not args.watch:
            return 0
        try:
            time.sleep(args.watch)
        except KeyboardInterrupt:
            return 0


def cmd_passes(args) -> int:
    eng = _engine(args)
    el = _resolve(eng, args.sat)
    if not el:
        print(f"'{args.sat}' not found in catalog (run 'orbitspy update' first?)", file=sys.stderr)
        return 1
    catnr = el.catnr
    try:
        res = eng.passes(catnr, time.time(), args.days, args.min_el)
    except ValidationError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Passes of {el.name} ({catnr}), next {args.days:g} days, min elevation {args.min_el if args.min_el is not None else eng.config.snapshot()['min_elevation']:g} deg")
    print(f"{'AOS':22s} {'Az':>4s} {'Max el':>6s} {'TCA':>9s} {'LOS':>9s} {'Dur':>6s}  Visibility")
    for p in res:
        print(
            f"{datetime.fromtimestamp(p['aos']).astimezone().strftime('%a %m-%d %H:%M:%S'):22s} {p['aos_az']:4.0f} {p['max_el']:6.1f} "
            f"{datetime.fromtimestamp(p['tca']).astimezone().strftime('%H:%M:%S'):>9s} "
            f"{datetime.fromtimestamp(p['los']).astimezone().strftime('%H:%M:%S'):>9s} {p['duration'] / 60:5.1f}m  {p['visibility']}"
        )
    if not res:
        print("(no passes)")
    return 0


def cmd_observer(args) -> int:
    eng = _engine(args)
    eng.patch_config({"observer": {"lat": args.lat, "lon": args.lon, "alt_m": args.alt, "name": args.name or ""}})
    print("Observer saved.")
    return 0


def cmd_where(args) -> int:
    p = default_paths(args.home)
    print(f"config : {p.config_file}\nsecrets: {p.secrets_file}\ncache  : {p.cache_dir}")
    return 0


def cmd_sources(args) -> int:
    eng = _engine(args)
    a = args.action
    if a == "list":
        for s in eng.sources_view():
            login = "login" + (" (password set)" if s["has_password"] else " (NO password)") if s["needs_login"] else "public"
            state = "on " if s["enabled"] else "off"
            print(f"[{state}] {s['id']:24s} {login:26s} {s['name']}\n        {s['url']}")
            if s["error"]:
                print(f"        last error: {s['error']}")
        return 0
    if a == "presets":
        for p in eng.presets():
            print(f"{p['id']:24s} {p['name']}")
        return 0
    if a == "add-preset":
        match = [p for p in eng.presets() if p["id"] == args.id]
        if not match:
            print("unknown or already added preset", file=sys.stderr)
            return 1
        eng.save_source({**match[0], "enabled": True})
        print("added")
        return 0
    if a == "add":
        auth = {"type": args.auth}
        if args.user:
            auth["username"] = args.user
        if args.auth == "form":
            auth["login_url"] = args.login_url or ""
        if args.auth == "header":
            auth["header_name"] = args.header_name or "X-API-Key"
        pw = None
        if args.auth != "none":
            pw = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else getpass.getpass("Password / token: ")
        try:
            v = eng.save_source({"id": args.id, "name": args.name or args.id, "url": args.url, "auth": auth,
                                 "password": pw, "enabled": True})
        except ValidationError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"saved source '{v['id']}'")
        return 0
    if a == "set-password":
        pw = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else getpass.getpass("Password / token: ")
        eng.secrets.set(args.id, pw)
        print(f"stored ({eng.secrets.backend})")
        return 0
    if a in ("enable", "disable"):
        s = eng.config.get_source(args.id)
        if not s:
            print("no such source", file=sys.stderr)
            return 1
        s["enabled"] = a == "enable"
        eng.config.upsert_source(s)
        return 0
    if a == "remove":
        print("removed" if eng.delete_source(args.id) else "no such source")
        return 0
    return 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="orbitspy", description="OrbitSpy - satellite tracking")
    ap.add_argument("--home", help="keep all files in this folder (portable mode); also ORBITSPY_HOME")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")

    s = sub.add_parser("serve", help="start the tracker UI (default)")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--no-browser", action="store_true")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_serve)

    u = sub.add_parser("update", help="download element sets now")
    u.add_argument("--force", action="store_true", help="ignore the minimum re-download interval")
    u.add_argument("--source", action="append", help="only this source id (repeatable)")
    u.set_defaults(fn=cmd_update)

    l = sub.add_parser("list", help="list/search the catalog")
    l.add_argument("query", nargs="?")
    l.add_argument("--limit", type=int, default=40)
    l.set_defaults(fn=cmd_list)

    n = sub.add_parser("now", help="current positions as a text table")
    n.add_argument("sats", nargs="*", help="names or catalog numbers (default: tracked list)")
    n.add_argument("--watch", type=float, metavar="SECONDS")
    n.set_defaults(fn=cmd_now)

    p = sub.add_parser("passes", help="predict passes over your location")
    p.add_argument("sat")
    p.add_argument("--days", type=float, default=3)
    p.add_argument("--min-el", type=float)
    p.set_defaults(fn=cmd_passes)

    o = sub.add_parser("observer", help="set your location")
    o.add_argument("lat", type=float)
    o.add_argument("lon", type=float)
    o.add_argument("alt", type=float, nargs="?", default=0.0, help="metres")
    o.add_argument("--name")
    o.set_defaults(fn=cmd_observer)

    w = sub.add_parser("where", help="show config/cache locations")
    w.set_defaults(fn=cmd_where)

    so = sub.add_parser("sources", help="manage element-set repositories")
    so.add_argument("action", choices=["list", "presets", "add-preset", "add", "set-password", "enable", "disable", "remove"])
    so.add_argument("id", nargs="?")
    so.add_argument("--url")
    so.add_argument("--name")
    so.add_argument("--auth", choices=["none", "basic", "form", "bearer", "header"], default="none")
    so.add_argument("--user")
    so.add_argument("--login-url")
    so.add_argument("--header-name")
    so.add_argument("--password-stdin", action="store_true", help="read the password from stdin instead of prompting")
    so.set_defaults(fn=cmd_sources)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        args = ap.parse_args((argv or []) + ["serve"])
    if args.cmd in ("sources",) and args.action in ("add-preset", "add", "set-password", "enable", "disable", "remove") and not args.id:
        ap.error("this action needs a source id")
    if args.cmd == "sources" and args.action == "add" and not args.url:
        ap.error("--url is required")
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
