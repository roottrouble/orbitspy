"""Configuration, per-user directories, and credential storage.

Everything here uses only the standard library and works on Windows, macOS
and Linux.  Set ``ORBITSPY_HOME`` (or pass ``--home``) to keep every file in a
single folder, e.g. on a USB stick for a fully portable install.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

APP_NAME = "OrbitSpy"

# ----------------------------------------------------------------- locations


@dataclass
class Paths:
    config_dir: Path
    cache_dir: Path

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.json"

    @property
    def secrets_file(self) -> Path:
        return self.config_dir / "secrets.json"

    @property
    def tle_dir(self) -> Path:
        return self.cache_dir / "elements"

    @property
    def meta_file(self) -> Path:
        return self.cache_dir / "elements" / "meta.json"

    @property
    def land_file(self) -> Path:
        return self.cache_dir / "land.json"

    def ensure(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.tle_dir.mkdir(parents=True, exist_ok=True)


def default_paths(home: Optional[str] = None) -> Paths:
    home = home or os.environ.get("ORBITSPY_HOME")
    if home:
        base = Path(home).expanduser().resolve()
        return Paths(base / "config", base / "cache")
    if sys.platform.startswith("win"):
        roaming = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return Paths(roaming / APP_NAME, local / APP_NAME / "Cache")
    if sys.platform == "darwin":
        lib = Path.home() / "Library"
        return Paths(lib / "Application Support" / APP_NAME, lib / "Caches" / APP_NAME)
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return Paths(cfg / "orbitspy", cache / "orbitspy")


def atomic_write(path: Path, data: bytes, mode: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    fd = os.open(str(tmp), flags, mode if mode is not None else 0o666)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ------------------------------------------------------------------ defaults

CELESTRAK = "https://celestrak.org/NORAD/elements/gp.php?GROUP={group}&FORMAT=tle"


def _public(id_, name, url, enabled=False, minutes=120, notes=""):
    return {
        "id": id_,
        "name": name,
        "url": url,
        "enabled": enabled,
        "auth": {"type": "none"},
        "min_interval_minutes": minutes,
        "notes": notes,
    }


def _spacetrack(id_, name, query, notes=""):
    return {
        "id": id_,
        "name": name,
        "url": "https://www.space-track.org/basicspacedata/query/" + query,
        "enabled": False,
        "auth": {
            "type": "form",
            "login_url": "https://www.space-track.org/ajaxauth/login",
            "username": "",
            "username_field": "identity",
            "password_field": "password",
        },
        # Space-Track allows one TLE query per hour per class; stay well clear.
        "min_interval_minutes": 180,
        "notes": notes or "Requires a free Space-Track.org account. Enter your login, then enable.",
    }


def preset_sources() -> List[Dict[str, Any]]:
    """Sources offered in the UI as one-click presets."""
    groups = [
        ("celestrak-stations", "CelesTrak: Space stations", "stations", True),
        ("celestrak-visual", "CelesTrak: 100 brightest", "visual", True),
        ("celestrak-tdrss", "CelesTrak: TDRS relay satellites", "tdrss", False),
        ("celestrak-weather", "CelesTrak: Weather", "weather", False),
        ("celestrak-amateur", "CelesTrak: Amateur radio", "amateur", False),
        ("celestrak-gps", "CelesTrak: GPS operational", "gps-ops", False),
        ("celestrak-geo", "CelesTrak: Geostationary", "geo", False),
        ("celestrak-science", "CelesTrak: Science", "science", False),
        ("celestrak-active", "CelesTrak: All active (large)", "active", False),
    ]
    out = [_public(i, n, CELESTRAK.format(group=g), e) for i, n, g, e in groups]
    out.append(
        _public(
            "amsat-daily",
            "AMSAT: Daily amateur-satellite elements",
            "https://www.amsat.org/tle/dailytle.txt",
            True,
            360,
            "Published by AMSAT, updated daily.",
        )
    )
    out.append(
        _spacetrack(
            "spacetrack-stations",
            "Space-Track: ISS and Hubble",
            "class/gp/norad_cat_id/25544,20580/orderby/norad_cat_id/format/3le",
        )
    )
    out.append(
        _spacetrack(
            "spacetrack-recent",
            "Space-Track: all objects, last 30 days (large)",
            "class/gp/decay_date/null-val/epoch/%3Enow-30/orderby/norad_cat_id/format/3le",
        )
    )
    return out


DEFAULT_CONFIG: Dict[str, Any] = {
    "version": 1,
    "observer": {"name": "", "lat": None, "lon": None, "alt_m": 0.0},
    "min_elevation": 10.0,
    "tracked": [25544],
    "primary": 25544,
    "map": {
        "projection": "rect",
        "night_vision": False,
        "track_minutes_before": 90,
        "track_minutes_after": 180,
        "show_labels": True,
        "show_footprints": True,
        "show_contours": True,
    },
    "update": {"auto": True, "on_start": True, "check_minutes": 30},
    "server": {"host": "127.0.0.1", "port": 8765, "open_browser": True},
    "sources": [],  # filled from presets below
}


def default_config() -> Dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg["sources"] = preset_sources()
    return cfg


def _merge_defaults(cfg: Dict[str, Any], defaults: Dict[str, Any]) -> Dict[str, Any]:
    for k, v in defaults.items():
        if k not in cfg:
            cfg[k] = copy.deepcopy(v)
        elif isinstance(v, dict) and isinstance(cfg[k], dict) and k != "auth":
            _merge_defaults(cfg[k], v)
    return cfg


_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


def valid_source_id(s: str) -> bool:
    return bool(_ID_RE.match(s))


class Config:
    """Thread-safe JSON configuration file."""

    def __init__(self, paths: Paths):
        self.paths = paths
        self._lock = threading.RLock()
        self.data: Dict[str, Any] = {}
        self.load()

    def load(self) -> None:
        with self._lock:
            f = self.paths.config_file
            if f.exists():
                try:
                    self.data = json.loads(f.read_text(encoding="utf-8"))
                    if not isinstance(self.data, dict):
                        raise ValueError("not an object")
                except (OSError, ValueError):
                    try:
                        f.replace(f.with_suffix(".json.bad"))
                    except OSError:
                        pass
                    self.data = default_config()
            else:
                self.data = default_config()
                self.save()
            _merge_defaults(self.data, DEFAULT_CONFIG)

    def save(self) -> None:
        with self._lock:
            atomic_write(self.paths.config_file, (json.dumps(self.data, indent=2) + "\n").encode("utf-8"))

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.data)

    # ------------------------------------------------------------- sources
    def sources(self) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self.data.get("sources", []))

    def get_source(self, source_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            for s in self.data.get("sources", []):
                if s.get("id") == source_id:
                    return copy.deepcopy(s)
        return None

    def upsert_source(self, src: Dict[str, Any]) -> None:
        with self._lock:
            lst = self.data.setdefault("sources", [])
            for i, s in enumerate(lst):
                if s.get("id") == src["id"]:
                    lst[i] = src
                    break
            else:
                lst.append(src)
            self.save()

    def delete_source(self, source_id: str) -> bool:
        with self._lock:
            lst = self.data.setdefault("sources", [])
            n = len(lst)
            self.data["sources"] = [s for s in lst if s.get("id") != source_id]
            if len(self.data["sources"]) != n:
                self.save()
                return True
        return False


# ------------------------------------------------------------------- secrets

SERVICE = "orbitspy"


class SecretStore:
    """Passwords and tokens for sources that need a login.

    Lookup order for a source id ``spacetrack-stations``:

    1. Environment variable ``ORBITSPY_SECRET_SPACETRACK_STATIONS``
       (or, for convenience, ``ORBITSPY_SECRET_<auth type>``-less global
       ``ORBITSPY_PASSWORD_SPACETRACK_STATIONS``).
    2. The operating-system keyring, if the optional ``keyring`` package is
       installed and works (Windows Credential Manager, macOS Keychain,
       Secret Service / KWallet).
    3. ``secrets.json`` in the config folder, created with owner-only
       permissions (0600 on POSIX systems).
    """

    def __init__(self, paths: Paths, use_keyring: bool = True):
        self.paths = paths
        self._lock = threading.Lock()
        self._keyring = None
        if use_keyring and not os.environ.get("ORBITSPY_NO_KEYRING"):
            try:  # pragma: no cover - depends on the host
                import keyring  # type: ignore

                backend = keyring.get_keyring()
                # The "fail" and "null" backends mean there is no usable store.
                if "fail" not in type(backend).__module__ and "null" not in type(backend).__module__:
                    self._keyring = keyring
            except Exception:
                self._keyring = None

    @staticmethod
    def env_name(source_id: str) -> str:
        return "ORBITSPY_SECRET_" + re.sub(r"[^A-Za-z0-9]", "_", source_id).upper()

    @property
    def backend(self) -> str:
        return "keyring" if self._keyring else "file"

    def _read_file(self) -> Dict[str, str]:
        try:
            return json.loads(self.paths.secrets_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def get(self, source_id: str) -> Optional[str]:
        env = os.environ.get(self.env_name(source_id))
        if env:
            return env
        with self._lock:
            if self._keyring:
                try:
                    v = self._keyring.get_password(SERVICE, source_id)
                    if v:
                        return v
                except Exception:
                    pass
            return self._read_file().get(source_id) or None

    def has(self, source_id: str) -> bool:
        return bool(self.get(source_id))

    def set(self, source_id: str, value: str) -> None:
        with self._lock:
            if self._keyring:
                try:
                    self._keyring.set_password(SERVICE, source_id, value)
                    # make sure no stale plaintext copy remains
                    data = self._read_file()
                    if source_id in data:
                        del data[source_id]
                        self._write_file(data)
                    return
                except Exception:
                    pass
            data = self._read_file()
            data[source_id] = value
            self._write_file(data)

    def _write_file(self, data: Dict[str, str]) -> None:
        atomic_write(self.paths.secrets_file, json.dumps(data).encode("utf-8"), mode=0o600)

    def delete(self, source_id: str) -> None:
        with self._lock:
            if self._keyring:
                try:
                    self._keyring.delete_password(SERVICE, source_id)
                except Exception:
                    pass
            data = self._read_file()
            if source_id in data:
                del data[source_id]
                self._write_file(data)
