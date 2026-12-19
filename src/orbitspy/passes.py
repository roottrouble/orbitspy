"""Satellite pass prediction for a ground station."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from math import pi
from typing import Callable, List, Optional

from .geo import Observer, gmst_unix, is_sunlit, sun_position, unix_to_jd
from .sgp4 import SGP4, SGP4Error


@dataclass
class Pass:
    aos: float  # unix seconds
    tca: float
    los: float
    aos_az: float
    tca_az: float
    los_az: float
    max_el: float
    duration: float
    in_progress: bool  # already above the horizon at the start of the search
    cut_off: bool  # still above the horizon at the end of the search
    visibility: str  # "visible", "daylight", "eclipsed" or "radio" (never optically visible)
    sunlit_fraction: float

    def to_dict(self):
        return asdict(self)


def _state(prop: SGP4, ts: float):
    jd = unix_to_jd(ts)
    r, v = prop.propagate_jd(jd)
    return r, v, gmst_unix(ts)


def _el(prop: SGP4, obs: Observer, ts: float) -> float:
    try:
        r, _v, g = _state(prop, ts)
    except SGP4Error:
        return -90.0
    return obs.elevation(r, g)


def _bisect(prop, obs, t_lo, t_hi, threshold, rising: bool, tol=0.5):
    """Find the time in [t_lo, t_hi] where elevation crosses *threshold*."""
    for _ in range(40):
        if t_hi - t_lo < tol:
            break
        mid = 0.5 * (t_lo + t_hi)
        above = _el(prop, obs, mid) >= threshold
        if above == rising:
            t_hi = mid
        else:
            t_lo = mid
    return 0.5 * (t_lo + t_hi)


def _peak(prop, obs, t_lo, t_hi):
    """Golden-section search for the maximum elevation in [t_lo, t_hi]."""
    gr = 0.6180339887498949
    a, b = t_lo, t_hi
    c = b - gr * (b - a)
    d = a + gr * (b - a)
    fc, fd = _el(prop, obs, c), _el(prop, obs, d)
    while b - a > 0.5:
        if fc > fd:
            b, d, fd = d, c, fc
            c = b - gr * (b - a)
            fc = _el(prop, obs, c)
        else:
            a, c, fc = c, d, fd
            d = a + gr * (b - a)
            fd = _el(prop, obs, d)
    t = 0.5 * (a + b)
    return t, _el(prop, obs, t)


def _az(prop, obs, ts) -> float:
    try:
        r, v, g = _state(prop, ts)
    except SGP4Error:
        return 0.0
    return obs.look(r, v, g).az


def _classify(prop, obs, aos, los, step=10.0):
    n = lit = vis = 0
    t = aos
    while t <= los:
        try:
            r, _v, g = _state(prop, t)
            sun = sun_position(unix_to_jd(t))
            n += 1
            if is_sunlit(r, sun):
                lit += 1
                if obs.sun_elevation(sun, g) < -6.0:
                    vis += 1
        except SGP4Error:
            pass
        t += step
    if n == 0:
        return "radio", 0.0
    frac = lit / n
    if vis:
        return "visible", frac
    if lit:
        return "daylight", frac
    return "eclipsed", frac


def predict_passes(
    prop: SGP4,
    obs: Observer,
    start_unix: float,
    days: float = 3.0,
    min_el: float = 0.0,
    max_passes: int = 200,
    step: Optional[float] = None,
    cancel: Optional[Callable[[], bool]] = None,
) -> List[Pass]:
    """Predict passes above *min_el* degrees within the time window."""
    if step is None:
        period_min = (2.0 * pi / prop.no) if prop.no > 0 else 100.0
        step = 30.0 if period_min < 150.0 else 120.0
    end = start_unix + days * 86400.0
    passes: List[Pass] = []

    t = start_unix
    prev_el = _el(prop, obs, t)
    prev_t = t
    in_pass = prev_el >= min_el
    aos_t = start_unix if in_pass else 0.0
    started_in_progress = in_pass
    max_sample = (t, prev_el)

    def finish(aos, los, in_prog, cut):
        t_lo = max(aos, max_sample[0] - step)
        t_hi = min(los, max_sample[0] + step)
        tca, mel = _peak(prop, obs, t_lo, t_hi) if t_hi - t_lo > 1.0 else max_sample
        vis, frac = _classify(prop, obs, aos, los)
        passes.append(
            Pass(
                aos=aos,
                tca=tca,
                los=los,
                aos_az=_az(prop, obs, aos),
                tca_az=_az(prop, obs, tca),
                los_az=_az(prop, obs, los),
                max_el=mel,
                duration=los - aos,
                in_progress=in_prog,
                cut_off=cut,
                visibility=vis,
                sunlit_fraction=frac,
            )
        )

    while t < end and len(passes) < max_passes:
        if cancel and cancel():
            break
        t = min(t + step, end)
        el = _el(prop, obs, t)
        if not in_pass and el >= min_el:
            aos_t = _bisect(prop, obs, prev_t, t, min_el, rising=True)
            in_pass = True
            started_in_progress = False
            max_sample = (t, el)
        elif in_pass:
            if el > max_sample[1]:
                max_sample = (t, el)
            if el < min_el:
                los_t = _bisect(prop, obs, prev_t, t, min_el, rising=False)
                finish(aos_t, los_t, started_in_progress, False)
                in_pass = False
                started_in_progress = False
                max_sample = (t, -90.0)
        prev_t, prev_el = t, el

    if in_pass and len(passes) < max_passes:
        finish(aos_t, end, started_in_progress, True)

    # A geostationary satellite that is always up produces one endless "pass";
    # keep it, the caller can decide what to show.
    return passes

