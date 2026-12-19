"""Application core: ties config, downloads, catalog and orbit maths together."""

from __future__ import annotations

import math
import re
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional

from . import mapdata
from .config import Config, Paths, SecretStore, preset_sources, valid_source_id
from .fetch import AutoUpdater, Downloader, FetchResult
from .geo import (
    Observer,
    footprint_angle_deg,
    gmst_unix,
    is_sunlit,
    subpoint,
    sun_position,
    sun_subpoint,
    unix_to_jd,
    wrap180,
)
from .passes import predict_passes
from .sgp4 import SGP4Error
from .store import Catalog
from .tle import Elements

HOST_MIN_MINUTES = {"celestrak.org": 120, "www.space-track.org": 60, "space-track.org": 60}
AUTH_TYPES = ("none", "basic", "form", "bearer", "header")
MAX_TRACKED = 64


class ValidationError(ValueError):
    pass


def _num(v, lo, hi, what):
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValidationError(f"{what} must be a number") from None
    if not (lo <= f <= hi) or math.isnan(f):
        raise ValidationError(f"{what} must be between {lo} and {hi}")
    return f


class Engine:
    def __init__(self, paths: Paths, start_background: bool = True):
        self.paths = paths
        paths.ensure()
        self.config = Config(paths)
        self.secrets = SecretStore(paths)
        self.downloader = Downloader(paths, self.config, self.secrets)
        self.catalog = Catalog()
        self.land = mapdata.load_land(paths)
        self._passes_cache: Dict[Any, Any] = {}
        self._lock = threading.RLock()
        self._update_thread: Optional[threading.Thread] = None
        self.updater: Optional[AutoUpdater] = None
        self.last_update_results: List[Dict[str, Any]] = []
        self.reload_catalog()
        if start_background:
            self.start_background()

    # ------------------------------------------------------------ background
    def start_background(self) -> None:
        upd = self.config.snapshot().get("update", {})
        if upd.get("auto", True) and upd.get("on_start", True):
            self.updater = AutoUpdater(self.downloader, self._on_updated, upd.get("check_minutes", 30))
            self.updater.start()
        if mapdata.needs_refresh(self.paths):
            threading.Thread(target=self._refresh_land, daemon=True, name="orbitspy-map").start()

    def stop(self) -> None:
        if self.updater:
            self.updater.stop()

    def _refresh_land(self) -> None:
        try:
            mapdata.refresh(self.paths)
            self.land = mapdata.load_land(self.paths)
        except Exception:
            pass

    def _on_updated(self, results: List[FetchResult]) -> None:
        self.last_update_results = [r.to_dict() for r in results]
        self.reload_catalog()

    def reload_catalog(self) -> int:
        self.catalog.replace(self.downloader.load_cached())
        with self._lock:
            self._passes_cache.clear()
        return len(self.catalog)

    def update_now(self, force: bool = False, only: Optional[List[str]] = None) -> bool:
        """Start a download in the background; False if one is already running."""
        with self._lock:
            if self._update_thread and self._update_thread.is_alive():
                return False

            def work():
                res = self.downloader.update_all(force=force, only=only)
                self.last_update_results = [r.to_dict() for r in res]
                self.reload_catalog()

            self._update_thread = threading.Thread(target=work, daemon=True, name="orbitspy-update")
            self._update_thread.start()
            return True

    @property
    def updating(self) -> bool:
        t = self._update_thread
        return bool((t and t.is_alive()) or (self.updater and self.updater.running))

    # --------------------------------------------------------------- observer
    def observer(self) -> Optional[Observer]:
        o = self.config.snapshot()["observer"]
        if o.get("lat") is None or o.get("lon") is None:
            return None
        return Observer(float(o["lat"]), float(o["lon"]), float(o.get("alt_m") or 0.0), o.get("name", ""))

    # ------------------------------------------------------------------ state
    def sat_state(self, el: Elements, ts: float, obs: Optional[Observer], sun, gmst: float) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "catnr": el.catnr,
            "name": el.name,
            "epoch_age_days": round((ts - el.epoch_unix) / 86400.0, 2),
            "period_min": round(el.period_min, 2),
            "inclination": el.inclination,
        }
        try:
            r, v = el.propagator().propagate_jd(unix_to_jd(ts))
        except SGP4Error as exc:
            d["error"] = str(exc)
            return d
        lat, lon, alt = subpoint(r, gmst)
        d.update(
            lat=round(lat, 4),
            lon=round(wrap180(lon), 4),
            alt_km=round(alt, 2),
            speed_kms=round(math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2), 4),
            sunlit=is_sunlit(r, sun),
            footprint_deg=round(footprint_angle_deg(alt, 0.0), 3),
        )
        if obs is not None:
            lk = obs.look(r, v, gmst)
            d.update(az=round(lk.az, 2), el=round(lk.el, 2), range_km=round(lk.range_km, 1), range_rate=round(lk.range_rate, 3))
            d["visible"] = bool(lk.el > 0 and d["sunlit"] and obs.sun_elevation(sun, gmst) < -6.0)
        return d

    def state(self, ts: Optional[float] = None) -> Dict[str, Any]:
        ts = time.time() if ts is None else ts
        cfg = self.config.snapshot()
        obs = self.observer()
        gmst = gmst_unix(ts)
        sun = sun_position(unix_to_jd(ts))
        sl, so = sun_subpoint(unix_to_jd(ts))
        sats = []
        for n in cfg["tracked"]:
            el = self.catalog.get(int(n))
            if el is None:
                sats.append({"catnr": int(n), "name": f"#{n}", "missing": True})
            else:
                sats.append(self.sat_state(el, ts, obs, sun, gmst))
        out = {
            "time": ts,
            "sun": {"lat": round(sl, 3), "lon": round(so, 3)},
            "sats": sats,
            "primary": cfg["primary"],
            "catalog_size": len(self.catalog),
        }
        if obs is not None:
            out["observer"] = {"lat": obs.lat, "lon": obs.lon, "alt_m": obs.alt_m, "name": obs.name,
                               "sun_el": round(obs.sun_elevation(sun, gmst), 2)}
        return out

    def track(self, catnr: int, t0: float, t1: float, step: float = 30.0) -> List[List[float]]:
        el = self.catalog.get(catnr)
        if el is None:
            raise ValidationError("unknown satellite")
        if t1 <= t0 or (t1 - t0) / step > 4000:
            step = max(step, (t1 - t0) / 4000.0)
        prop = el.propagator()
        pts: List[List[float]] = []
        t = t0
        while t <= t1:
            try:
                r, _ = prop.propagate_jd(unix_to_jd(t))
                lat, lon, _a = subpoint(r, gmst_unix(t))
                pts.append([round(lat, 3), round(wrap180(lon), 3), t])
            except SGP4Error:
                pass
            t += step
        return pts

    def passes(self, catnr: int, start: float, days: float, min_el: Optional[float] = None) -> List[Dict[str, Any]]:
        obs = self.observer()
        if obs is None:
            raise ValidationError("set your observing location first")
        el = self.catalog.get(catnr)
        if el is None:
            raise ValidationError("unknown satellite")
        if min_el is None:
            min_el = float(self.config.snapshot().get("min_elevation", 10.0))
        days = max(0.1, min(float(days), 14.0))
        key = (catnr, round(start / 600), days, min_el, obs.lat, obs.lon, obs.alt_m, el.epoch_jd)
        with self._lock:
            hit = self._passes_cache.get(key)
        if hit is not None:
            return hit
        res = [p.to_dict() for p in predict_passes(el.propagator(), obs, start, days, min_el)]
        with self._lock:
            if len(self._passes_cache) > 200:
                self._passes_cache.clear()
            self._passes_cache[key] = res
        return res

    # ----------------------------------------------------------------- config
    def public_config(self) -> Dict[str, Any]:
        c = self.config.snapshot()
        c.pop("sources", None)
        c["secret_backend"] = self.secrets.backend
        return c

    def patch_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self.config._lock:
            d = self.config.data
            if "observer" in patch:
                o = patch["observer"] or {}
                if o.get("lat") in (None, "") or o.get("lon") in (None, ""):
                    d["observer"] = {"name": "", "lat": None, "lon": None, "alt_m": 0.0}
                else:
                    d["observer"] = {
                        "name": str(o.get("name", ""))[:60],
                        "lat": _num(o["lat"], -90, 90, "latitude"),
                        "lon": _num(o["lon"], -180, 180, "longitude"),
                        "alt_m": _num(o.get("alt_m", 0) or 0, -500, 9000, "altitude"),
                    }
            if "min_elevation" in patch:
                d["min_elevation"] = _num(patch["min_elevation"], 0, 89, "minimum elevation")
            if "tracked" in patch:
                lst = patch["tracked"]
                if not isinstance(lst, list) or len(lst) > MAX_TRACKED:
                    raise ValidationError(f"tracked must be a list of at most {MAX_TRACKED} satellites")
                ids = []
                for x in lst:
                    n = int(x)
                    if n not in ids:
                        ids.append(n)
                d["tracked"] = ids
                if d.get("primary") not in ids:
                    d["primary"] = ids[0] if ids else None
            if "primary" in patch:
                p = patch["primary"]
                if p is not None and int(p) not in d["tracked"]:
                    raise ValidationError("primary satellite must be tracked")
                d["primary"] = None if p is None else int(p)
            if "map" in patch and isinstance(patch["map"], dict):
                allowed = {"projection": ("rect", "globe"), "night_vision": bool, "show_labels": bool,
                           "show_footprints": bool, "show_contours": bool}
                for k, rule in allowed.items():
                    if k in patch["map"]:
                        v = patch["map"][k]
                        if isinstance(rule, tuple):
                            if v not in rule:
                                raise ValidationError(f"invalid {k}")
                        else:
                            v = bool(v)
                        d["map"][k] = v
                for k in ("track_minutes_before", "track_minutes_after"):
                    if k in patch["map"]:
                        d["map"][k] = int(_num(patch["map"][k], 0, 1440, k))
            if "update" in patch and isinstance(patch["update"], dict):
                u = patch["update"]
                if "auto" in u:
                    d["update"]["auto"] = bool(u["auto"])
                if "check_minutes" in u:
                    d["update"]["check_minutes"] = int(_num(u["check_minutes"], 5, 1440, "check interval"))
            self.config.save()
        with self._lock:
            self._passes_cache.clear()
        return self.public_config()

    # ---------------------------------------------------------------- sources
    def sources_view(self) -> List[Dict[str, Any]]:
        meta = self.downloader.meta()
        out = []
        for s in self.config.sources():
            m = meta.get(s["id"], {})
            auth = dict(s.get("auth") or {"type": "none"})
            view = {
                "id": s["id"],
                "name": s.get("name", s["id"]),
                "url": s.get("url", ""),
                "enabled": bool(s.get("enabled")),
                "min_interval_minutes": s.get("min_interval_minutes", 120),
                "notes": s.get("notes", ""),
                "allow_insecure": bool(s.get("allow_insecure")),
                "auth": auth,
                "needs_login": auth.get("type", "none") != "none",
                "has_password": self.secrets.has(s["id"]) if auth.get("type", "none") != "none" else False,
                "last_success": m.get("last_success"),
                "last_attempt": m.get("last_attempt"),
                "count": m.get("count"),
                "error": m.get("error") or "",
            }
            out.append(view)
        return out

    def presets(self) -> List[Dict[str, Any]]:
        have = {s["id"] for s in self.config.sources()}
        return [p for p in preset_sources() if p["id"] not in have]

    def save_source(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        name = str(payload.get("name") or "").strip()[:80]
        sid = str(payload.get("id") or "").strip().lower()
        if not sid:
            sid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "source"
        if not valid_source_id(sid):
            raise ValidationError("source id may only contain a-z, 0-9, '-' and '_'")
        url = str(payload.get("url") or "").strip()
        if not url:
            raise ValidationError("URL is required")
        parsed = urllib.parse.urlsplit(url)
        local = parsed.scheme in ("", "file") or (len(parsed.scheme) == 1)
        if not local and parsed.scheme not in ("http", "https"):
            raise ValidationError("URL must start with https://, http://, file:// or be a local path")
        if not local and not parsed.hostname:
            raise ValidationError("URL has no host name")
        existing = self.config.get_source(sid) or {}
        a = payload.get("auth") or existing.get("auth") or {"type": "none"}
        atype = a.get("type", "none")
        if atype not in AUTH_TYPES:
            raise ValidationError("unknown authentication type")
        auth: Dict[str, Any] = {"type": atype}
        if atype in ("basic", "form"):
            auth["username"] = str(a.get("username", "")).strip()[:200]
            if not auth["username"]:
                raise ValidationError("username is required for this login type")
        if atype == "form":
            login = str(a.get("login_url", "")).strip()
            if not login.lower().startswith("https://") and not (payload.get("allow_insecure") and login.lower().startswith("http://")):
                raise ValidationError("login URL must start with https://")
            auth["login_url"] = login
            auth["username_field"] = str(a.get("username_field") or "identity")[:60]
            auth["password_field"] = str(a.get("password_field") or "password")[:60]
        if atype == "header":
            hn = str(a.get("header_name") or "X-API-Key").strip()
            if not re.fullmatch(r"[A-Za-z0-9-]{1,60}", hn):
                raise ValidationError("invalid header name")
            auth["header_name"] = hn
        if atype != "none" and not local and parsed.scheme != "https" and not payload.get("allow_insecure"):
            raise ValidationError("authenticated sources must use https:// (or tick 'allow insecure')")
        minutes = int(_num(payload.get("min_interval_minutes", 120), 1, 100000, "minimum interval"))
        host = (parsed.hostname or "").lower()
        floor = max([m for h, m in HOST_MIN_MINUTES.items() if host == h or host.endswith("." + h)] or [15])
        if not local:
            minutes = max(minutes, floor)
        src = {
            "id": sid,
            "name": name or sid,
            "url": url,
            "enabled": bool(payload.get("enabled", True)),
            "auth": auth,
            "min_interval_minutes": minutes,
            "notes": str(payload.get("notes") or existing.get("notes") or "")[:300],
        }
        if payload.get("allow_insecure"):
            src["allow_insecure"] = True
        pw = payload.get("password")
        if pw:
            self.secrets.set(sid, str(pw))
        if payload.get("clear_password") or atype == "none":
            self.secrets.delete(sid)
        self.config.upsert_source(src)
        return next(v for v in self.sources_view() if v["id"] == sid)

    def delete_source(self, sid: str) -> bool:
        ok = self.config.delete_source(sid)
        if ok:
            self.secrets.delete(sid)
            try:
                self.downloader.cache_path(sid).unlink()
            except OSError:
                pass
            self.reload_catalog()
        return ok

    def search(self, q: str, limit: int = 40) -> List[Dict[str, Any]]:
        return [
            {"catnr": e.catnr, "name": e.name, "intl": e.intl_designator, "period_min": round(e.period_min, 1),
             "inclination": e.inclination, "epoch": e.epoch_unix, "sources": self.catalog.sources_for(e.catnr)}
            for e in self.catalog.search(q, limit)
        ]
