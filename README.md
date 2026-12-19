# OrbitSpy

A cross-platform satellite tracker inspired by STSPLUS ("STSORBIT PLUS Space Shuttle and Satellite Tracking
Software") by David H. Ransom, Jr. It
downloads two-line element sets automatically, tracks satellites on a world map or globe, and predicts passes.

Pure Python 3.9+ standard library, no required dependencies. The UI is a local web page served from
`127.0.0.1`, so it runs the same on Windows, macOS and Linux.

## Run

    python -m pip install .            # or just: PYTHONPATH=src python -m orbitspy
    orbitspy                            # opens http://127.0.0.1:8765/

Portable mode (everything in one folder, e.g. on a USB stick): `orbitspy --home ./orbitsdata` or set `ORBITSPY_HOME`.
`orbitspy where` shows config and cache locations. Optional extras: `pip install ".[secure]"` adds OS-keyring storage and certifi.

## Element-set repositories

Enabled by default (no login): CelesTrak "stations" and "visual" groups, and AMSAT daily TLEs.
Downloads happen at start-up and then periodically, never faster than each host's minimum interval
(CelesTrak 120 min, Space-Track 60 min, others 15 min), using conditional requests where supported.
Bad or HTML responses never overwrite your cached data.

**Repositories that need a login** (for example Space-Track): open the *Repositories* tab, choose a preset or
*Custom...*, pick the login type (HTTP Basic, web-form cookie login, bearer token, API-key header), enter the
account details and tick the box to enable it. CLI equivalent:

    echo 'mypassword' | orbitspy sources add spacetrack --name Space-Track --auth form --user me \
        --login-url https://www.space-track.org/ajaxauth/login --password-stdin \
        --url "https://www.space-track.org/basicspacedata/query/class/gp/norad_cat_id/25544,20580/orderby/norad_cat_id/format/3le"

The Space-Track presets are also listed; fill in your username via *Edit* in the UI.

Passwords are stored in the OS keyring if available, else in a 0600 file in the config folder; or supply
`ORBITSPY_SECRET_<ID>` in the environment. They are never returned to the browser, never sent over plain http
(unless you explicitly allow it), and never forwarded to another host on redirects.

## Features / CLI

Map (flat and globe), day/night shading, ground tracks, footprints, elevation contours around your location,
look angles, pass predictions with visibility, time simulation, night-vision theme. Keys: U update, M projection,
N night, Space pause, L labels. CLI: `update`, `list`, `now`, `passes <sat>`, `observer <lat> <lon>`, `sources ...`.

## Notes and limits

- Own SGP4/SDP4 (Vallado, WGS-72); validated against the published test vectors (~µm agreement).
- Objects with catalog numbers >= 100000 are handled via Alpha-5 TLEs or OMM CSV/JSON, not plain 5-digit TLEs.
- Not included: no TDRS/frequency databases, no rotator or radio control.
- Developed in a sandbox without internet: downloads were tested against a local mock server only, not the live
  CelesTrak, AMSAT or Space-Track services. Offline, the map falls back to a coarse built-in outline until the
  Natural Earth data is downloaded. Please report any live-service problems.

Run tests: `PYTHONPATH=src python -m pytest tests`.

## Credits

Inspired by STSPLUS by David H. Ransom, Jr. (<https://celestrak.org/software/dransom/stsplus.html>), which is
his work and copyright. OrbitSpy is an independent, from-scratch implementation: it contains none of his code
or assets and is not affiliated with or endorsed by him. SGP4/SDP4 follows Vallado, Crawford, Hujsak and Kelso,
"Revisiting Spacetrack Report #3" (AIAA 2006-6753). Map data: Natural Earth (public domain).
