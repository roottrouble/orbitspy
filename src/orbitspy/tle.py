"""Parsing of orbital element data: TLE / 3LE / 2LE text and OMM (CSV, JSON).

Catalog numbers are kept as plain integers so objects beyond the legacy
five-digit limit work.  Alpha-5 catalog numbers (e.g. ``A0081``), which are
the stop-gap used in TLE files since the catalog passed 99999 in July 2026,
are decoded transparently.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Iterator, List, Optional, Tuple

from .sgp4 import SGP4

_ALPHA5 = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # I and O are skipped


class TLEError(ValueError):
    pass


def alpha5_decode(field_text: str) -> int:
    """Decode a five character TLE catalog field (digits or Alpha-5)."""
    s = field_text.strip()
    if not s:
        raise TLEError("empty catalog number")
    if s[0].isalpha():
        c = s[0].upper()
        if c not in _ALPHA5:
            raise TLEError(f"invalid Alpha-5 letter {c!r}")
        return (10 + _ALPHA5.index(c)) * 10000 + int(s[1:])
    return int(s)


def alpha5_encode(n: int) -> str:
    if n < 100000:
        return f"{n:05d}"
    hi, lo = divmod(n, 10000)
    if hi > 33:
        raise TLEError("catalog number too large for Alpha-5")
    return _ALPHA5[hi - 10] + f"{lo:04d}"


def checksum(line: str) -> int:
    total = 0
    for ch in line[:68]:
        if ch.isdigit():
            total += int(ch)
        elif ch == "-":
            total += 1
    return total % 10


def julian_date(year: int, month: int, day: int, hour=0, minute=0, second=0.0) -> float:
    """Julian date (UTC) for a Gregorian calendar date."""
    if month <= 2:
        year -= 1
        month += 12
    a = year // 100
    b = 2 - a + a // 4
    jd0 = int(365.25 * (year + 4716)) + int(30.6001 * (month + 1)) + day + b - 1524.5
    return jd0 + (hour + (minute + second / 60.0) / 60.0) / 24.0


def jd_from_datetime(dt: datetime) -> float:
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return julian_date(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second + dt.microsecond / 1e6)


def unix_to_jd(ts: float) -> float:
    return ts / 86400.0 + 2440587.5


def jd_to_unix(jd: float) -> float:
    return (jd - 2440587.5) * 86400.0


@dataclass
class Elements:
    catnr: int
    name: str
    epoch_jd: float
    inclination: float  # deg
    raan: float  # deg
    eccentricity: float
    arg_perigee: float  # deg
    mean_anomaly: float  # deg
    mean_motion: float  # rev/day
    bstar: float = 0.0
    ndot: float = 0.0
    nddot: float = 0.0
    intl_designator: str = ""
    rev_number: int = 0
    elset_no: int = 0
    classification: str = "U"
    source: str = ""
    line1: str = ""
    line2: str = ""
    _prop: Optional[SGP4] = field(default=None, repr=False, compare=False)

    @property
    def period_min(self) -> float:
        return 1440.0 / self.mean_motion if self.mean_motion > 0 else float("inf")

    @property
    def is_deep_space(self) -> bool:
        return self.period_min >= 225.0

    @property
    def epoch_unix(self) -> float:
        return jd_to_unix(self.epoch_jd)

    def propagator(self) -> SGP4:
        if self._prop is None:
            self._prop = SGP4(
                self.epoch_jd,
                self.bstar,
                self.inclination,
                self.raan,
                self.eccentricity,
                self.arg_perigee,
                self.mean_anomaly,
                self.mean_motion,
            )
        return self._prop

    def to_tle(self) -> Tuple[str, str]:
        """Original two lines if the element set came from a TLE."""
        return self.line1, self.line2


# --------------------------------------------------------------------- TLE
def _implied_decimal(text: str) -> float:
    """Parse the TLE '12345-3' (== 0.12345e-3) style fields."""
    s = text.strip()
    if not s:
        return 0.0
    sign = 1.0
    if s[0] == "-":
        sign = -1.0
        s = s[1:]
    elif s[0] in "+ ":
        s = s[1:]
    m = re.fullmatch(r"(\d+)([+-]\d+)", s)
    if not m:
        raise TLEError(f"bad exponent field {text!r}")
    return sign * float("0." + m.group(1)) * 10.0 ** int(m.group(2))


def parse_tle_lines(line1: str, line2: str, name: str = "", verify_checksum: bool = True) -> Elements:
    l1 = line1.rstrip("\r\n")
    l2 = line2.rstrip("\r\n")
    if len(l1) < 64 or len(l2) < 64:
        raise TLEError("TLE lines are too short")
    l1 = l1.ljust(69)
    l2 = l2.ljust(69)
    if l1[0] != "1" or l2[0] != "2":
        raise TLEError("TLE lines must start with '1' and '2'")
    if verify_checksum:
        for ln in (l1, l2):
            if ln[68].isdigit() and int(ln[68]) != checksum(ln):
                raise TLEError("checksum mismatch")
    try:
        cat1 = alpha5_decode(l1[2:7])
        cat2 = alpha5_decode(l2[2:7])
    except ValueError as exc:
        raise TLEError(f"bad catalog number: {exc}") from None
    if cat1 != cat2:
        raise TLEError("catalog numbers on the two lines differ")
    try:
        yy = int(l1[18:20])
        doy = float(l1[20:32])
        year = 2000 + yy if yy < 57 else 1900 + yy
        epoch_jd = julian_date(year, 1, 1) + doy - 1.0
        ndot = float(l1[33:43].strip() or 0.0) * 2.0
        nddot = _implied_decimal(l1[44:52]) * 6.0
        bstar = _implied_decimal(l1[53:61])
        elset = int(l1[64:68].strip() or 0)
        incl = float(l2[8:16])
        raan = float(l2[17:25])
        ecc = float("0." + l2[26:33].strip())
        argp = float(l2[34:42])
        ma = float(l2[43:51])
        mm = float(l2[52:63])
        rev = int(l2[63:68].strip() or 0)
    except (ValueError, TLEError) as exc:
        raise TLEError(f"bad field in TLE: {exc}") from None
    if not (0 < mm < 100):
        raise TLEError("mean motion out of range")
    name = name.strip()
    if name.startswith("0 "):
        name = name[2:].strip()
    return Elements(
        catnr=cat1,
        name=name or f"SAT {cat1}",
        epoch_jd=epoch_jd,
        inclination=incl,
        raan=raan,
        eccentricity=ecc,
        arg_perigee=argp,
        mean_anomaly=ma,
        mean_motion=mm,
        bstar=bstar,
        ndot=ndot,
        nddot=nddot,
        intl_designator=l1[9:17].strip(),
        rev_number=rev,
        elset_no=elset,
        classification=l1[7],
        line1=l1[:69],
        line2=l2[:69],
    )


def parse_tle_text(text: str, source: str = "", errors: Optional[List[str]] = None) -> List[Elements]:
    """Parse 2LE or 3LE text; bad entries are skipped (and reported)."""
    out: List[Elements] = []
    lines = [ln.rstrip("\r\n") for ln in text.splitlines()]
    i = 0
    pending_name = ""
    n = len(lines)
    while i < n:
        ln = lines[i]
        if not ln.strip():
            i += 1
            continue
        if ln.startswith("1 ") and i + 1 < n and lines[i + 1].startswith("2 "):
            try:
                el = parse_tle_lines(ln, lines[i + 1], pending_name)
                el.source = source
                out.append(el)
            except TLEError as exc:
                if errors is not None:
                    errors.append(f"line {i + 1}: {exc}")
            pending_name = ""
            i += 2
            continue
        # anything else is treated as a name line for the next pair
        pending_name = ln.strip()
        i += 1
    return out


# --------------------------------------------------------------------- OMM
def _parse_iso(text: str) -> datetime:
    s = text.strip().replace("Z", "+00:00")
    # Python < 3.11 fromisoformat is picky about fractional digits
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})(\.\d+)?([+-]\d{2}:\d{2})?", s)
    if not m:
        raise TLEError(f"bad EPOCH {text!r}")
    base, frac, tz = m.groups()
    dt = datetime.strptime(base.replace(" ", "T"), "%Y-%m-%dT%H:%M:%S")
    if frac:
        dt = dt.replace(microsecond=int(round(float(frac) * 1e6)) % 1000000)
    return dt.replace(tzinfo=timezone.utc)


def _omm_record(rec: dict, source: str) -> Elements:
    def g(key, default=None):
        for k in (key, key.lower()):
            if k in rec and rec[k] not in (None, ""):
                return rec[k]
        return default

    try:
        dt = _parse_iso(str(g("EPOCH")))
        return Elements(
            catnr=int(g("NORAD_CAT_ID")),
            name=str(g("OBJECT_NAME", "") or "").strip(),
            epoch_jd=jd_from_datetime(dt),
            inclination=float(g("INCLINATION")),
            raan=float(g("RA_OF_ASC_NODE")),
            eccentricity=float(g("ECCENTRICITY")),
            arg_perigee=float(g("ARG_OF_PERICENTER")),
            mean_anomaly=float(g("MEAN_ANOMALY")),
            mean_motion=float(g("MEAN_MOTION")),
            bstar=float(g("BSTAR", 0.0)),
            ndot=float(g("MEAN_MOTION_DOT", 0.0)),
            nddot=float(g("MEAN_MOTION_DDOT", 0.0)),
            intl_designator=str(g("OBJECT_ID", "") or ""),
            rev_number=int(float(g("REV_AT_EPOCH", 0))),
            elset_no=int(float(g("ELEMENT_SET_NO", 0))),
            classification=str(g("CLASSIFICATION_TYPE", "U") or "U")[:1],
            source=source,
        )
    except (TypeError, ValueError) as exc:
        raise TLEError(f"bad OMM record: {exc}") from None


def parse_omm_json(text: str, source: str = "", errors: Optional[List[str]] = None) -> List[Elements]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise TLEError(f"invalid JSON: {exc}") from None
    if isinstance(data, dict):
        data = [data]
    out = []
    for i, rec in enumerate(data):
        try:
            out.append(_omm_record(rec, source))
        except TLEError as exc:
            if errors is not None:
                errors.append(f"record {i}: {exc}")
    return out


def parse_omm_csv(text: str, source: str = "", errors: Optional[List[str]] = None) -> List[Elements]:
    reader = csv.DictReader(io.StringIO(text))
    out = []
    for i, rec in enumerate(reader):
        try:
            out.append(_omm_record(rec, source))
        except TLEError as exc:
            if errors is not None:
                errors.append(f"row {i + 2}: {exc}")
    return out


def sniff_and_parse(text: str, source: str = "", errors: Optional[List[str]] = None) -> List[Elements]:
    """Detect the format of downloaded text and parse it."""
    head = text.lstrip()[:2000]
    if head.startswith("[") or head.startswith("{"):
        return parse_omm_json(text, source, errors)
    first_line = head.splitlines()[0] if head else ""
    if "," in first_line and ("MEAN_MOTION" in first_line.upper() or "NORAD_CAT_ID" in first_line.upper()):
        return parse_omm_csv(text, source, errors)
    return parse_tle_text(text, source, errors)
