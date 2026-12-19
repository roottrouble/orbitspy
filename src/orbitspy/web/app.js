'use strict';
/* OrbitSpy - browser UI. No dependencies; all dynamic text goes through textContent. */

const TOKEN = document.querySelector('meta[name="orbitspy-token"]').content;
const RE = 6378.135;
const rad = d => d * Math.PI / 180, deg = r => r * 180 / Math.PI;
const $ = (s, el = document) => el.querySelector(s);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const wrapLon = l => ((l + 540) % 360) - 180;

function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'value') e.value = v;
    else if (k === 'checked') e.checked = !!v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) e.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return e;
}

function setKids(el, ...kids) { el.replaceChildren(...kids.flat().filter(k => k != null && k !== false)); }

async function api(path, method = 'GET', body) {
  const opt = { method, headers: {} };
  if (method !== 'GET') {
    opt.headers['X-OrbitSpy-Token'] = TOKEN;
    opt.headers['Content-Type'] = 'application/json';
    if (body !== undefined) opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  let data = {};
  try { data = await r.json(); } catch (e) { /* empty */ }
  if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
  return data;
}

const S = {
  cfg: null, land: null, st: null, tracks: {}, passes: null, passKey: '', passDays: 3, selPass: null,
  tab: 'track', clock: { aReal: Date.now() / 1000, aSim: Date.now() / 1000, speed: 1, paused: false },
  globe: { lat: 20, lon: 0, follow: true }, wasUpdating: false, rowKey: '', rows: {}, detail: null,
  srcEdit: null, firstRun: true, catQuery: '', hits: [],
};

/* ------------------------------------------------------------------ time */
const realNow = () => Date.now() / 1000;
const simNow = () => { const c = S.clock; return c.paused ? c.aSim : c.aSim + (realNow() - c.aReal) * c.speed; };
function rebase(opts) {
  const c = S.clock, now = simNow();
  c.aSim = opts.t != null ? opts.t : now; c.aReal = realNow();
  if (opts.speed != null) c.speed = opts.speed;
  if (opts.paused != null) c.paused = opts.paused;
}
const p2 = n => String(n).padStart(2, '0');
function fmtUTC(ts) { const d = new Date(ts * 1000); return `${p2(d.getUTCHours())}:${p2(d.getUTCMinutes())}:${p2(d.getUTCSeconds())}`; }
function fmtLocalTime(ts) { const d = new Date(ts * 1000); return `${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`; }
function fmtLocalDay(ts) { return new Date(ts * 1000).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' }); }
function fmtDur(s) { s = Math.max(0, Math.round(s)); const m = Math.floor(s / 60); return m >= 60 ? `${Math.floor(m / 60)}h ${p2(m % 60)}m` : `${m}m ${p2(s % 60)}s`; }
function ago(ts) { if (!ts) return 'never'; const s = realNow() - ts; return s < 90 ? 'just now' : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`; }
const fmt = (v, d = 1) => (v == null || Number.isNaN(v)) ? '–' : Number(v).toFixed(d);

/* ----------------------------------------------------------------- toast */
let toastTimer;
function toast(msg, ms = 4500) {
  const t = $('#toast'); t.textContent = msg; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, ms);
}

/* ---------------------------------------------------------------- map */
const canvas = $('#map'), ctx = canvas.getContext('2d');
const shadeCv = document.createElement('canvas');
let W = 0, H = 0;

function palette() {
  return document.body.classList.contains('night')
    ? { sea: '#120202', land: '#2b0a07', grid: '#3a100c', track: '#ff6a5a', trackOld: '#7a2a22', fp: 'rgba(255,90,70,.12)', fpLine: '#ff6a5a',
        obs: '#ff9a8a', sat: '#ff7a6a', vis: '#ffd0c8', text: '#ff8a7a', contour: '#80302a', sun: '#ff9a8a', limb: '#5a1a14' }
    : { sea: '#0a1a2c', land: '#1f3b2f', grid: '#1c3347', track: '#4fc3f7', trackOld: '#2c6a88', fp: 'rgba(79,195,247,.10)', fpLine: '#4fc3f7',
        obs: '#ff9f43', sat: '#e8f1f8', vis: '#9dff7a', text: '#d6e2ee', contour: '#6b5a2a', sun: '#ffd34d', limb: '#2a4a63' };
}

function makeProj() {
  if (S.cfg.map.projection === 'globe') {
    const R = Math.min(W, H) * 0.47, cx = W / 2, cy = H / 2;
    const lat0 = rad(S.globe.lat), lon0 = rad(S.globe.lon), sl0 = Math.sin(lat0), cl0 = Math.cos(lat0);
    return {
      kind: 'globe', cx, cy, R, box: [cx - R, cy - R, 2 * R, 2 * R],
      fwd(lat, lon) {
        const la = rad(lat), dl = rad(lon) - lon0, cc = sl0 * Math.sin(la) + cl0 * Math.cos(la) * Math.cos(dl);
        const x = Math.cos(la) * Math.sin(dl), y = cl0 * Math.sin(la) - sl0 * Math.cos(la) * Math.cos(dl);
        return [cx + x * R, cy - y * R, cc >= 0, x, y];
      },
      inv(px, py) {
        const x = (px - cx) / R, y = -(py - cy) / R, rho = Math.hypot(x, y);
        if (rho > 1) return null;
        if (rho < 1e-9) return [deg(lat0), deg(lon0)];
        const c = Math.asin(rho);
        const lat = Math.asin(Math.cos(c) * sl0 + y * Math.sin(c) * cl0 / rho);
        const lon = lon0 + Math.atan2(x * Math.sin(c), rho * cl0 * Math.cos(c) - y * sl0 * Math.sin(c));
        return [deg(lat), wrapLon(deg(lon))];
      },
      clip() { ctx.beginPath(); ctx.arc(cx, cy, R, 0, 2 * Math.PI); ctx.clip(); },
    };
  }
  const mw = Math.min(W, 2 * H), mh = mw / 2, ox = (W - mw) / 2, oy = (H - mh) / 2;
  return {
    kind: 'rect', ox, oy, mw, mh, box: [ox, oy, mw, mh],
    fwd: (lat, lon) => [ox + (lon + 180) / 360 * mw, oy + (90 - lat) / 180 * mh, true, 0, 0],
    inv(px, py) { const lon = (px - ox) / mw * 360 - 180, lat = 90 - (py - oy) / mh * 180; return (lon < -180 || lon > 180 || lat < -90 || lat > 90) ? null : [lat, lon]; },
    clip() { ctx.beginPath(); ctx.rect(ox, oy, mw, mh); ctx.clip(); },
  };
}

function pt(P, lat, lon) { // projected point; far-side points are pushed onto the limb
  const q = P.fwd(lat, lon);
  if (P.kind === 'globe' && !q[2]) { const m = Math.hypot(q[3], q[4]) || 1; return [P.cx + q[3] / m * P.R, P.cy - q[4] / m * P.R]; }
  return [q[0], q[1]];
}

function polyline(P, pts) { // pts: [[lat, lon], ...]; breaks at the date line / horizon
  ctx.beginPath();
  let prev = null;
  for (const p of pts) {
    const q = P.fwd(p[0], p[1]);
    if (!q[2]) { prev = null; continue; }
    if (prev && !(P.kind === 'rect' && Math.abs(p[1] - prev[1]) > 180)) ctx.lineTo(q[0], q[1]); else ctx.moveTo(q[0], q[1]);
    prev = p;
  }
  ctx.stroke();
}

function circlePts(lat, lon, r, n = 120) { // unwrapped small circle of angular radius r (deg)
  const la = rad(lat), rr = rad(r), out = [];
  let prev = null;
  for (let i = 0; i <= n; i++) {
    const b = 2 * Math.PI * i / n;
    const lat2 = Math.asin(clamp(Math.sin(la) * Math.cos(rr) + Math.cos(la) * Math.sin(rr) * Math.cos(b), -1, 1));
    let lon2 = lon + deg(Math.atan2(Math.sin(b) * Math.sin(rr) * Math.cos(la), Math.cos(rr) - Math.sin(la) * Math.sin(lat2)));
    if (prev != null) { while (lon2 - prev > 180) lon2 -= 360; while (lon2 - prev < -180) lon2 += 360; }
    prev = lon2; out.push([deg(lat2), lon2]);
  }
  const d = out[out.length - 1][1] - out[0][1];
  if (Math.abs(d) > 180) { // encloses a pole: close the outline around it
    const pole = lat >= 0 ? 90 : -90;
    out.push([pole, out[out.length - 1][1]], [pole, out[0][1]]);
  }
  return out;
}

function drawCircle(P, lat, lon, r, fill, stroke, width = 1) {
  const pts = circlePts(lat, lon, r);
  const offs = P.kind === 'rect' ? [-360, 0, 360] : [0];
  ctx.lineWidth = width;
  for (const off of offs) {
    ctx.beginPath();
    pts.forEach((p, i) => { const q = pt(P, p[0], p[1] + off); i ? ctx.lineTo(q[0], q[1]) : ctx.moveTo(q[0], q[1]); });
    ctx.closePath();
    if (fill) { ctx.fillStyle = fill; ctx.fill(); }
    if (stroke) { ctx.strokeStyle = stroke; ctx.stroke(); }
  }
}

function footprintAngle(alt, el) {
  const e = rad(el), ratio = clamp(RE * Math.cos(e) / (RE + alt), -1, 1);
  return deg(Math.acos(ratio) - e);
}

function drawLand(P, pal) {
  if (!S.land) return;
  ctx.fillStyle = pal.land; ctx.beginPath();
  for (const poly of S.land.polys) for (const ring of poly) {
    for (let i = 0; i < ring.length; i++) { const q = pt(P, ring[i][1], ring[i][0]); i ? ctx.lineTo(q[0], q[1]) : ctx.moveTo(q[0], q[1]); }
    ctx.closePath();
  }
  ctx.fill('evenodd');
}

function drawGrid(P, pal) {
  ctx.strokeStyle = pal.grid; ctx.lineWidth = 1;
  for (let lon = -180; lon <= 180; lon += 30) { const pts = []; for (let lat = -90; lat <= 90; lat += 3) pts.push([lat, lon]); polyline(P, pts); }
  for (let lat = -60; lat <= 60; lat += 30) { const pts = []; for (let lon = -180; lon <= 180; lon += 3) pts.push([lat, lon]); polyline(P, pts); }
}

function drawShade(P, sun) {
  const [bx, by, bw, bh] = P.box, sc = 4, w = Math.max(1, Math.ceil(bw / sc)), hh = Math.max(1, Math.ceil(bh / sc));
  shadeCv.width = w; shadeCv.height = hh;
  const sctx = shadeCv.getContext('2d'), img = sctx.createImageData(w, hh), d = img.data;
  const sdec = Math.sin(rad(sun.lat)), cdec = Math.cos(rad(sun.lat));
  for (let y = 0; y < hh; y++) for (let x = 0; x < w; x++) {
    const ll = P.inv(bx + (x + .5) * sc, by + (y + .5) * sc);
    if (!ll) continue;
    const se = sdec * Math.sin(rad(ll[0])) + cdec * Math.cos(rad(ll[0])) * Math.cos(rad(ll[1] - sun.lon));
    const el = deg(Math.asin(clamp(se, -1, 1)));
    const a = el > 0 ? 0 : Math.min(1, -el / 18);
    const o = (y * w + x) * 4; d[o] = 0; d[o + 1] = 0; d[o + 2] = 8; d[o + 3] = Math.round(a * 150);
  }
  sctx.putImageData(img, 0, 0);
  ctx.imageSmoothingEnabled = true; ctx.drawImage(shadeCv, bx, by, bw, bh);
}

function satColor(s, pal) { return s.visible ? pal.vis : (s.sunlit ? pal.sat : pal.fpLine); }

function render() {
  if (!S.cfg || !W) return;
  const pal = palette(), P = makeProj(), st = S.st;
  ctx.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
  ctx.clearRect(0, 0, W, H);
  ctx.save(); P.clip();
  ctx.fillStyle = pal.sea; ctx.fillRect(0, 0, W, H);
  drawLand(P, pal);
  if (st) drawShade(P, st.sun);
  drawGrid(P, pal);
  const prim = st && st.sats.find(s => s.catnr === st.primary && s.lat != null);
  const m = S.cfg.map;

  if (st) {
    for (const s of st.sats) { // ground tracks
      const tr = S.tracks[s.catnr]; if (!tr) continue;
      const isP = s.catnr === st.primary; if (!isP && st.sats.length > 6) continue;
      const now = st.time, past = tr.pts.filter(p => p[2] <= now), fut = tr.pts.filter(p => p[2] >= now);
      ctx.lineWidth = isP ? 1.8 : 1; ctx.setLineDash([]);
      ctx.strokeStyle = pal.trackOld; polyline(P, past.map(p => [p[0], p[1]]));
      ctx.strokeStyle = pal.track; ctx.setLineDash(isP ? [] : [4, 3]); polyline(P, fut.map(p => [p[0], p[1]]));
      ctx.setLineDash([]);
    }
    if (m.show_footprints) for (const s of st.sats) {
      if (s.lat == null) continue; if (s.catnr !== st.primary && st.sats.length > 4) continue;
      drawCircle(P, s.lat, s.lon, s.footprint_deg, pal.fp, pal.fpLine, 1);
    }
    if (m.show_contours && st.observer && prim) {
      ctx.font = '10px system-ui';
      for (const el of [0, 10, 20, 30, 45, 60, 75]) {
        const r = footprintAngle(prim.alt_km, el);
        if (r <= 0.2) continue;
        drawCircle(P, st.observer.lat, st.observer.lon, r, null, pal.contour, el === 0 ? 1.4 : 0.8);
        const q = P.fwd(clamp(st.observer.lat + r, -89, 89), st.observer.lon);
        if (q[2]) { ctx.fillStyle = pal.contour; ctx.fillText(el + '°', q[0] + 2, q[1] - 2); }
      }
    }
    const sq = P.fwd(st.sun.lat, st.sun.lon); // Sun
    if (sq[2]) { ctx.fillStyle = pal.sun; ctx.beginPath(); ctx.arc(sq[0], sq[1], 6, 0, 7); ctx.fill(); }
    if (st.observer) { // station
      const q = P.fwd(st.observer.lat, st.observer.lon);
      if (q[2]) {
        ctx.strokeStyle = pal.obs; ctx.lineWidth = 2; ctx.beginPath();
        ctx.moveTo(q[0], q[1] - 8); ctx.lineTo(q[0] - 7, q[1] + 5); ctx.lineTo(q[0] + 7, q[1] + 5); ctx.closePath(); ctx.stroke();
        if (st.observer.name) { ctx.fillStyle = pal.obs; ctx.font = '11px system-ui'; ctx.fillText(st.observer.name, q[0] + 10, q[1] + 4); }
      }
    }
    ctx.font = '11px system-ui';
    for (const s of st.sats) {
      if (s.lat == null) continue;
      const q = P.fwd(s.lat, s.lon); if (!q[2]) continue;
      const isP = s.catnr === st.primary;
      ctx.fillStyle = satColor(s, pal);
      ctx.beginPath(); ctx.arc(q[0], q[1], isP ? 5 : 3.5, 0, 7); ctx.fill();
      if (isP) { ctx.strokeStyle = pal.sat; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.arc(q[0], q[1], 9, 0, 7); ctx.stroke(); }
      if (m.show_labels) { ctx.fillStyle = pal.text; ctx.fillText(s.name, q[0] + 10, q[1] - 6); }
    }
  }
  ctx.restore();
  if (P.kind === 'globe') { ctx.strokeStyle = pal.limb; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.arc(P.cx, P.cy, P.R, 0, 7); ctx.stroke(); }
  S.proj = P;
}

function resize() {
  const r = canvas.getBoundingClientRect(); W = r.width; H = r.height;
  canvas.width = Math.round(W * devicePixelRatio); canvas.height = Math.round(H * devicePixelRatio);
  render();
}
new ResizeObserver(resize).observe($('#mapwrap'));

/* globe interaction + picking */
let drag = null;
canvas.addEventListener('mousedown', e => { drag = { x: e.clientX, y: e.clientY, moved: false }; });
window.addEventListener('mouseup', e => {
  if (drag && !drag.moved) pickSat(e);
  drag = null;
});
window.addEventListener('mousemove', e => {
  if (!drag || S.cfg.map.projection !== 'globe') return;
  const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
  if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
  if (drag.moved) {
    S.globe.lon = wrapLon(S.globe.lon - dx * 0.35); S.globe.lat = clamp(S.globe.lat + dy * 0.35, -85, 85);
    S.globe.follow = false; drag.x = e.clientX; drag.y = e.clientY; render();
  }
});
canvas.addEventListener('dblclick', () => { S.globe.follow = true; followPrimary(); render(); });
function pickSat(e) {
  if (!S.st || !S.proj) return;
  const r = canvas.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
  let best = null, bd = 14;
  for (const s of S.st.sats) {
    if (s.lat == null) continue;
    const q = S.proj.fwd(s.lat, s.lon); if (!q[2]) continue;
    const d = Math.hypot(q[0] - x, q[1] - y);
    if (d < bd) { bd = d; best = s; }
  }
  if (best && best.catnr !== S.st.primary) setPrimary(best.catnr);
}
function followPrimary() {
  const p = S.st && S.st.sats.find(s => s.catnr === S.st.primary && s.lat != null);
  if (p && S.globe.follow) { S.globe.lon = p.lon; S.globe.lat = clamp(p.lat * 0.7, -70, 70); }
}

/* ------------------------------------------------------------- data loop */
let busy = false;
async function tick() {
  $('#clk-utc').textContent = fmtUTC(simNow());
  $('#clk-local').textContent = fmtLocalDay(simNow()) + ' ' + fmtLocalTime(simNow()) + ' local';
  if (busy || !S.cfg) return;
  busy = true;
  try {
    S.st = await api('/api/state?t=' + simNow().toFixed(2));
    followPrimary();
    await ensureTracks();
    updateTrackPanel();
    updateHud();
    render();
    $('#chip-cat').textContent = `${S.st.catalog_size} sats` + (S.newest ? ` · TLEs ${ago(S.newest)}` : '');
  } catch (e) { /* server restarting etc. */ } finally { busy = false; }
}

async function ensureTracks() {
  const st = S.st, c = S.cfg.map;
  const want = st.sats.filter(s => !s.missing && !s.error && (s.catnr === st.primary || st.sats.length <= 6)).slice(0, 6);
  await Promise.all(want.map(async s => {
    const key = `${Math.floor(st.time / 600)}|${c.track_minutes_before}|${c.track_minutes_after}`;
    const tr = S.tracks[s.catnr];
    if (tr && tr.key === key && !tr.stale) return;
    try {
      const q = `/api/track?catnr=${s.catnr}&t=${st.time}&before=${c.track_minutes_before}&after=${c.track_minutes_after}&step=30`;
      const d = await api(q);
      S.tracks[s.catnr] = { key, pts: d.points };
    } catch (e) { /* ignore */ }
  }));
}

function updateHud() {
  const st = S.st, p = st.sats.find(s => s.catnr === st.primary);
  const c = S.clock, live = !c.paused && c.speed === 1 && Math.abs(simNow() - realNow()) < 3;
  let t = live ? '' : (c.paused ? 'PAUSED ' : `SIMULATION ×${c.speed} `) + fmtUTC(st.time) + ' UTC\n';
  if (p && p.lat != null) {
    t += `${p.name}\n${fmt(p.lat, 2)}°, ${fmt(p.lon, 2)}°  alt ${fmt(p.alt_km, 0)} km  ${fmt(p.speed_kms, 2)} km/s`;
    if (p.az != null) t += `\naz ${fmt(p.az, 1)}°  el ${fmt(p.el, 1)}°  range ${fmt(p.range_km, 0)} km`;
  } else if (!st.catalog_size) t += 'Waiting for element sets…';
  $('#hud').textContent = t;
}

/* ------------------------------------------------------------ track panel */
async function setPrimary(n) { try { S.cfg = await api('/api/config', 'POST', { primary: n }); S.rowKey = ''; S.passKey = ''; tick(); loadPassesIfOpen(); } catch (e) { toast(e.message); } }
async function setTracked(list) { try { S.cfg = await api('/api/config', 'POST', { tracked: list }); S.rowKey = ''; S.passKey = ''; tick(); } catch (e) { toast(e.message); } }

function statusBadge(s) {
  if (s.missing) return h('span', { class: 'badge err' }, 'no data');
  if (s.error) return h('span', { class: 'badge err', title: s.error }, 'error');
  return s.visible ? h('span', { class: 'badge vis' }, 'visible') : s.sunlit ? h('span', { class: 'badge lit' }, 'sunlit') : h('span', { class: 'badge' }, 'eclipsed');
}

function updateTrackPanel() {
  const st = S.st, panel = $('#panel-track');
  const key = st.sats.map(s => s.catnr).join(',') + '|' + st.primary + '|' + (st.observer ? 1 : 0);
  if (S.rowKey !== key) {
    S.rowKey = key; S.rows = {};
    const tb = h('tbody');
    for (const s of st.sats) {
      const refs = { name: h('td'), el: h('td', { class: 'r' }), az: h('td', { class: 'r' }), alt: h('td', { class: 'r' }), badge: h('td') };
      const tr = h('tr', { class: 'click' + (s.catnr === st.primary ? ' sel' : ''), onclick: () => setPrimary(s.catnr) },
        h('td', {}, h('button', { class: 'star' + (s.catnr === st.primary ? ' on' : ''), title: 'Primary satellite' }, '★')),
        refs.name, refs.el, refs.az, refs.alt, refs.badge,
        h('td', {}, h('button', { class: 'x', title: 'Stop tracking', onclick: ev => { ev.stopPropagation(); setTracked(st.sats.map(x => x.catnr).filter(n => n !== s.catnr)); } }, '✕')));
      S.rows[s.catnr] = refs; tb.append(tr);
    }
    S.detail = {};
    const kv = h('div', { class: 'kv' });
    for (const [k, label] of [['lat', 'Latitude'], ['lon', 'Longitude'], ['alt', 'Altitude'], ['vel', 'Velocity'], ['az', 'Azimuth'], ['el', 'Elevation'],
      ['rng', 'Range'], ['rr', 'Range rate'], ['inc', 'Inclination'], ['per', 'Period'], ['age', 'Element age'], ['next', 'Next pass']]) {
      S.detail[k] = h('span'); kv.append(h('span', {}, label), S.detail[k]);
    }
    setKids(panel,
      st.observer ? null : h('div', { class: 'banner' }, 'Set your location in Settings to see azimuth/elevation and pass predictions.'),
      h('h3', {}, 'Tracked satellites'),
      st.sats.length ? h('table', {}, h('thead', {}, h('tr', {}, h('th'), h('th', {}, 'Name'), h('th', { class: 'r' }, 'El'), h('th', { class: 'r' }, 'Az'), h('th', { class: 'r' }, 'Alt km'), h('th', {}, 'Light'), h('th'))), tb)
        : h('p', { class: 'dim' }, 'Nothing tracked yet. Open the Catalog tab to add satellites.'),
      h('h3', {}, 'Primary satellite'), kv);
  }
  for (const s of st.sats) {
    const r = S.rows[s.catnr]; if (!r) continue;
    r.name.textContent = s.name;
    r.el.textContent = s.el != null ? fmt(s.el, 1) + '°' : '–';
    r.az.textContent = s.az != null ? fmt(s.az, 0) + '°' : '–';
    r.alt.textContent = fmt(s.alt_km, 0);
    r.badge.replaceChildren(statusBadge(s));
  }
  const p = st.sats.find(s => s.catnr === st.primary), d = S.detail;
  if (p && d && d.lat) {
    d.lat.textContent = fmt(p.lat, 3) + '°'; d.lon.textContent = fmt(p.lon, 3) + '°'; d.alt.textContent = fmt(p.alt_km, 1) + ' km';
    d.vel.textContent = fmt(p.speed_kms, 3) + ' km/s'; d.az.textContent = p.az != null ? fmt(p.az, 1) + '°' : '–'; d.el.textContent = p.el != null ? fmt(p.el, 1) + '°' : '–';
    d.rng.textContent = p.range_km != null ? fmt(p.range_km, 0) + ' km' : '–'; d.rr.textContent = p.range_rate != null ? fmt(p.range_rate, 3) + ' km/s' : '–';
    d.inc.textContent = fmt(p.inclination, 2) + '°'; d.per.textContent = fmt(p.period_min, 1) + ' min';
    d.age.textContent = fmt(p.epoch_age_days, 1) + ' d' + (Math.abs(p.epoch_age_days) > 14 ? ' (stale)' : '');
    d.next.textContent = nextPassText();
  }
}

function nextPassText() {
  const ps = S.passes && S.passes.catnr === (S.st && S.st.primary) ? S.passes.list : null;
  if (!S.st || !S.st.observer) return 'set location';
  if (!ps) return 'computing…';
  const now = S.st.time, n = ps.find(p => p.los > now);
  if (!n) return 'none in window';
  if (n.aos <= now) return `now, until ${fmtLocalTime(n.los)}`;
  return `in ${fmtDur(n.aos - now)} (max ${fmt(n.max_el, 0)}°)`;
}

/* ------------------------------------------------------------ passes panel */
async function loadPasses(force) {
  const st = S.st; if (!st || !st.observer || st.primary == null) return;
  const key = `${st.primary}|${S.passDays}|${st.observer.lat},${st.observer.lon}|${Math.floor(st.time / 3600)}`;
  if (!force && key === S.passKey) return;
  S.passKey = key; S.loadingPasses = true; renderPasses();
  try {
    const d = await api(`/api/passes?catnr=${st.primary}&days=${S.passDays}&t=${st.time}`);
    S.passes = { catnr: st.primary, list: d.passes };
  } catch (e) { S.passes = { catnr: st.primary, list: [], error: e.message }; }
  S.loadingPasses = false; renderPasses();
}
const loadPassesIfOpen = () => { if (S.st) loadPasses(); };

function renderPasses() {
  const panel = $('#panel-passes'), st = S.st;
  if (!st) return;
  const prim = st.sats.find(s => s.catnr === st.primary);
  const body = [];
  body.push(h('div', { class: 'row' }, h('label', {}, 'Days ahead'),
    h('select', { onchange: e => { S.passDays = +e.target.value; loadPasses(true); } }, [1, 2, 3, 5, 7, 10].map(n => h('option', { value: n, selected: n === S.passDays }, n))),
    h('button', { onclick: () => loadPasses(true) }, 'Recompute')));
  if (!st.observer) body.push(h('div', { class: 'banner' }, 'Set your location in Settings first.'));
  else if (S.loadingPasses) body.push(h('p', { class: 'dim' }, 'Computing passes…'));
  else if (S.passes && S.passes.error) body.push(h('p', { class: 'err' }, S.passes.error));
  else if (S.passes) {
    const tb = h('tbody');
    for (const p of S.passes.list) {
      tb.append(h('tr', { class: 'click', title: 'Jump the clock to closest approach', onclick: () => { rebase({ t: p.tca - 5, paused: true }); tick(); } },
        h('td', {}, h('div', {}, fmtLocalDay(p.aos)), h('div', { class: 'dim' }, fmtLocalTime(p.aos))),
        h('td', { class: 'r' }, fmt(p.aos_az, 0) + '°'), h('td', { class: 'r' }, fmt(p.max_el, 0) + '°'),
        h('td', { class: 'r' }, fmtLocalTime(p.tca)), h('td', { class: 'r' }, fmtDur(p.duration)),
        h('td', {}, h('span', { class: 'badge ' + (p.visibility === 'visible' ? 'vis' : p.visibility === 'daylight' ? 'lit' : '') }, p.visibility))));
    }
    body.push(h('h3', {}, `Passes of ${prim ? prim.name : ''} above ${fmt(S.cfg.min_elevation, 0)}°`),
      S.passes.list.length ? h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Rise'), h('th', { class: 'r' }, 'Az'), h('th', { class: 'r' }, 'Max el'), h('th', { class: 'r' }, 'Peak'), h('th', { class: 'r' }, 'Length'), h('th', {}, 'Light'))), tb)
        : h('p', { class: 'dim' }, 'No passes in this window.'),
      h('p', { class: 'dim' }, '"visible" = satellite sunlit while the Sun is more than 6° below your horizon. "daylight" = sunlit but sky too bright. "eclipsed" = in Earth\'s shadow (radio only).'));
  }
  panel.replaceChildren(...body);
}

/* ----------------------------------------------------------- catalog panel */
let catTimer;
function renderCatalog() {
  const panel = $('#panel-catalog');
  const input = h('input', { type: 'text', placeholder: 'Search by name or catalog number…', value: S.catQuery, oninput: e => { S.catQuery = e.target.value; clearTimeout(catTimer); catTimer = setTimeout(doSearch, 220); } });
  S.catBody = h('div');
  panel.replaceChildren(h('div', { class: 'row' }, input), S.catBody);
  doSearch(); input.focus();
}
async function doSearch() {
  try { const d = await api('/api/search?limit=60&q=' + encodeURIComponent(S.catQuery)); S.hits = d.results; } catch (e) { S.hits = []; }
  if (!S.catBody) return;
  const tracked = new Set((S.st ? S.st.sats : []).map(s => s.catnr));
  const tb = h('tbody');
  for (const r of S.hits) {
    const on = tracked.has(r.catnr);
    tb.append(h('tr', {}, h('td', {}, r.name), h('td', { class: 'r dim' }, r.catnr), h('td', { class: 'r' }, fmt(r.period_min, 0) + 'm'),
      h('td', { class: 'r' }, h('button', { disabled: on, onclick: () => addSat(r.catnr) }, on ? '✓' : '+'))));
  }
  S.catBody.replaceChildren(S.hits.length ? h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Satellite'), h('th', { class: 'r' }, 'Cat #'), h('th', { class: 'r' }, 'Period'), h('th'))), tb)
    : h('p', { class: 'dim' }, S.st && S.st.catalog_size ? 'No matches.' : 'The catalog is empty. Element sets are downloaded automatically; use "Update TLEs" or check the Repositories tab.'));
}
async function addSat(n) {
  const cur = S.st ? S.st.sats.map(s => s.catnr) : [];
  if (cur.includes(n)) return;
  await setTracked([...cur, n]);
  if (cur.length === 0) await setPrimary(n);
  doSearch();
}

/* --------------------------------------------------------- repositories */
async function loadSources() { try { S.srcData = await api('/api/sources'); } catch (e) { toast(e.message); } if (S.tab === 'sources') renderSources(); }

function renderSources() {
  const panel = $('#panel-sources'), d = S.srcData;
  if (!d) { panel.textContent = 'Loading…'; return; }
  if (S.srcEdit) { panel.replaceChildren(sourceForm(S.srcEdit)); return; }
  const cards = d.sources.map(s => h('div', { class: 'card' },
    h('div', { class: 'row' },
      h('input', { type: 'checkbox', checked: s.enabled, title: 'Use this repository', onchange: e => saveSource({ ...s, enabled: e.target.checked, auth: s.auth }) }),
      h('span', { class: 't' }, s.name), s.needs_login ? h('span', { class: 'badge' + (s.has_password ? '' : ' err') }, s.has_password ? 'login' : 'login: no password') : h('span', { class: 'badge' }, 'public')),
    h('div', { class: 'u' }, s.url),
    h('div', { class: s.error ? 'err' : 'dim' }, s.error ? s.error : (s.last_success ? `Updated ${ago(s.last_success)} · ${s.count ?? '?'} element sets` : (s.enabled ? 'Not downloaded yet' : 'Disabled'))),
    h('div', { class: 'row' },
      h('button', { onclick: () => startUpdate(false, [s.id]) }, 'Update'),
      h('button', { title: 'Ignore the minimum interval (the server may block you if you do this too often)', onclick: () => startUpdate(true, [s.id]) }, 'Force'),
      h('button', { onclick: () => { S.srcEdit = { ...s }; renderSources(); } }, 'Edit'),
      h('button', { class: 'danger', onclick: async () => { if (confirm(`Remove repository "${s.name}"?`)) { await api('/api/sources/' + encodeURIComponent(s.id), 'DELETE'); loadSources(); } } }, 'Remove'))));
  const presetSel = h('select', { onchange: e => { const p = d.presets.find(x => x.id === e.target.value); if (p) { S.srcEdit = { ...p, isNew: true }; renderSources(); } } },
    h('option', { value: '' }, 'Add from preset…'), d.presets.map(p => h('option', { value: p.id }, p.name + (p.auth.type !== 'none' ? '  (login)' : ''))));
  panel.replaceChildren(
    h('div', { class: 'row' }, presetSel, h('button', { onclick: () => { S.srcEdit = { isNew: true, name: '', url: '', enabled: true, min_interval_minutes: 120, auth: { type: 'none' } }; renderSources(); } }, 'Custom…')),
    h('p', { class: 'dim' }, 'Element sets are re-downloaded automatically, never more often than each repository\'s minimum interval. Repositories that need a login (e.g. Space-Track) are supported: add one, enter the account details and tick "Use".'),
    ...cards);
}

function sourceForm(src) {
  const a = src.auth || { type: 'none' };
  const f = {};
  const inp = (name, label, val, type = 'text', ph = '') => { f[name] = h('input', { type, value: val ?? '', placeholder: ph, autocomplete: 'off' }); return h('div', { class: 'row', 'data-f': name }, h('label', {}, label), f[name]); };
  f.type = h('select', { onchange: sync }, [['none', 'None (public)'], ['basic', 'HTTP Basic'], ['form', 'Web form login (cookie session)'], ['bearer', 'Bearer token'], ['header', 'API key header']].map(([v, l]) => h('option', { value: v, selected: v === a.type }, l)));
  const typeRow = h('div', { class: 'row' }, h('label', {}, 'Login type'), f.type);
  const rows = [
    inp('name', 'Name', src.name), inp('url', 'Download URL', src.url, 'text', 'https://…'), typeRow,
    inp('username', 'Username', a.username), inp('password', 'Password / token', '', 'password', src.has_password ? '(stored – leave blank to keep)' : ''),
    inp('login_url', 'Login URL', a.login_url, 'text', 'https://…/login'), inp('username_field', 'Username field', a.username_field || 'identity'), inp('password_field', 'Password field', a.password_field || 'password'),
    inp('header_name', 'Header name', a.header_name || 'X-API-Key'), inp('min_interval_minutes', 'Min. minutes between downloads', src.min_interval_minutes ?? 120, 'number'),
  ];
  function sync() {
    const t = f.type.value, show = { username: t === 'basic' || t === 'form', password: t !== 'none', login_url: t === 'form', username_field: t === 'form', password_field: t === 'form', header_name: t === 'header' };
    for (const r of rows) { const n = r.getAttribute && r.getAttribute('data-f'); if (n in show) r.style.display = show[n] ? '' : 'none'; }
  }
  setTimeout(sync, 0);
  return h('div', {}, h('h3', {}, src.isNew ? 'Add repository' : 'Edit repository'), ...rows,
    h('div', { class: 'row' }, h('button', { class: 'primary', onclick: async () => {
      const t = f.type.value;
      const auth = { type: t };
      if (t === 'basic' || t === 'form') auth.username = f.username.value;
      if (t === 'form') { auth.login_url = f.login_url.value; auth.username_field = f.username_field.value; auth.password_field = f.password_field.value; }
      if (t === 'header') auth.header_name = f.header_name.value;
      const body = { id: src.id, name: f.name.value, url: f.url.value, enabled: src.enabled !== false, min_interval_minutes: +f.min_interval_minutes.value, auth, allow_insecure: !!src.allow_insecure, notes: src.notes };
      if (f.password.value) body.password = f.password.value;
      if (await saveSource(body)) { S.srcEdit = null; renderSources(); }
    } }, 'Save'), h('button', { onclick: () => { S.srcEdit = null; renderSources(); } }, 'Cancel')),
    src.notes ? h('p', { class: 'dim' }, src.notes) : null,
    h('p', { class: 'dim' }, 'Passwords are kept in your operating system keyring when available, otherwise in a private file in the config folder, and are never sent back to the browser. Credentials are only sent over https.'));
}

async function saveSource(body) {
  try { const v = await api('/api/sources', 'POST', body); await loadSources(); if (body.enabled) startUpdate(false, [v.id]); return true; }
  catch (e) { toast(e.message); return false; }
}

async function startUpdate(force, only) {
  try {
    const r = await api('/api/update', 'POST', { force: !!force, only: only && only.length ? only : undefined });
    toast(r.started ? 'Downloading element sets…' : 'An update is already running…');
    S.wasUpdating = true; pollStatus();
  } catch (e) { toast(e.message); }
}

async function pollStatus() {
  try {
    const s = await api('/api/status');
    S.newest = s.newest_fetch || 0;
    $('#btn-update').disabled = s.updating;
    $('#btn-update').textContent = s.updating ? 'Updating…' : 'Update TLEs';
    if (S.wasUpdating && !s.updating) {
      S.wasUpdating = false;
      const lines = (s.results || []).map(r => `${r.source_id}: ${r.status}${r.message ? ' – ' + r.message : ''}`);
      if (lines.length) toast(lines.join('\n'), 8000);
      S.passKey = ''; S.tracks = {}; loadSources(); loadPassesIfOpen();
    }
    if (s.updating) S.wasUpdating = true;
    if (S.land === null || (S.mapSource && S.mapSource !== s.map_source)) { S.mapSource = s.map_source; loadLand(); }
    S.mapSource = s.map_source;
  } catch (e) { /* ignore */ }
}
async function loadLand() { try { S.land = await api('/api/land'); render(); } catch (e) { /* ignore */ } }

/* ---------------------------------------------------------------- settings */
function renderSettings() {
  const panel = $('#panel-settings'), c = S.cfg, o = c.observer, f = {};
  const num = (k, label, val, step = 'any') => { f[k] = h('input', { type: 'number', step, value: val ?? '' }); return h('div', { class: 'row' }, h('label', {}, label), f[k]); };
  f.name = h('input', { type: 'text', value: o.name || '' });
  const chk = (k, label, val) => { f[k] = h('input', { type: 'checkbox', checked: val }); return h('div', { class: 'row' }, h('label', {}, label), f[k]); };
  setKids(panel,
    c.observer.lat == null ? h('div', { class: 'banner' }, 'Enter your location (or use the button) to get look angles, contours and pass predictions.') : null,
    h('h3', {}, 'Observing location'),
    h('div', { class: 'row' }, h('label', {}, 'Name'), f.name),
    num('lat', 'Latitude (°N)', o.lat), num('lon', 'Longitude (°E)', o.lon), num('alt', 'Altitude (m)', o.alt_m),
    h('div', { class: 'row' }, h('button', { onclick: () => {
      if (!navigator.geolocation) return toast('Geolocation is not available in this browser.');
      navigator.geolocation.getCurrentPosition(p => { f.lat.value = p.coords.latitude.toFixed(4); f.lon.value = p.coords.longitude.toFixed(4); f.alt.value = Math.round(p.coords.altitude || 0); },
        err => toast('Could not get location: ' + err.message));
    } }, 'Use my location')),
    h('h3', {}, 'Passes'), num('minel', 'Minimum elevation (°)', c.min_elevation, 1),
    h('h3', {}, 'Map'),
    chk('labels', 'Satellite labels', c.map.show_labels), chk('fp', 'Footprints', c.map.show_footprints), chk('contours', 'Elevation contours', c.map.show_contours),
    num('before', 'Ground track before (min)', c.map.track_minutes_before, 1), num('after', 'Ground track after (min)', c.map.track_minutes_after, 1),
    h('h3', {}, 'Element-set updates'), chk('auto', 'Download automatically', c.update.auto),
    h('p', { class: 'dim' }, `Credential storage: ${c.secret_backend}. Config and cache folders can be shown with "orbitspy where".`),
    h('p', { class: 'dim' }, 'OrbitSpy is inspired by STSPLUS by David H. Ransom, Jr. It is an independent implementation and is not affiliated with him.'),
    h('div', { class: 'row' }, h('button', { class: 'primary', onclick: async () => {
      const lat = f.lat.value, lon = f.lon.value;
      try {
        S.cfg = await api('/api/config', 'POST', {
          observer: lat === '' || lon === '' ? {} : { name: f.name.value, lat: +lat, lon: +lon, alt_m: +f.alt.value || 0 },
          min_elevation: +f.minel.value,
          map: { show_labels: f.labels.checked, show_footprints: f.fp.checked, show_contours: f.contours.checked, track_minutes_before: +f.before.value, track_minutes_after: +f.after.value },
          update: { auto: f.auto.checked },
        });
        S.tracks = {}; S.passKey = ''; S.rowKey = ''; toast('Settings saved.'); tick(); loadPassesIfOpen();
      } catch (e) { toast(e.message); }
    } }, 'Save')));
}

/* ------------------------------------------------------------- controls */
function showTab(name) {
  S.tab = name;
  document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === name));
  document.querySelectorAll('.panel').forEach(p => p.classList.toggle('on', p.id === 'panel-' + name));
  if (name === 'passes') { renderPasses(); loadPasses(); }
  if (name === 'catalog') renderCatalog();
  if (name === 'sources') { renderSources(); loadSources(); }
  if (name === 'settings') renderSettings();
}
document.querySelectorAll('#tabs button').forEach(b => b.addEventListener('click', () => showTab(b.dataset.tab)));

function applyMapButtons() {
  $('#btn-proj').textContent = S.cfg.map.projection === 'globe' ? 'Flat map' : 'Globe';
  document.body.classList.toggle('night', !!S.cfg.map.night_vision);
  $('#btn-night').classList.toggle('on', !!S.cfg.map.night_vision);
}
async function mapPatch(p) { try { S.cfg = await api('/api/config', 'POST', { map: p }); applyMapButtons(); render(); } catch (e) { toast(e.message); } }
const toggleProj = () => mapPatch({ projection: S.cfg.map.projection === 'globe' ? 'rect' : 'globe' });
const toggleNight = () => mapPatch({ night_vision: !S.cfg.map.night_vision });
const togglePause = () => { rebase({ paused: !S.clock.paused }); $('#btn-pause').textContent = S.clock.paused ? 'Resume' : 'Pause'; tick(); };
$('#btn-proj').onclick = toggleProj; $('#btn-night').onclick = toggleNight; $('#btn-pause').onclick = togglePause;
$('#btn-live').onclick = () => { S.clock = { aReal: realNow(), aSim: realNow(), speed: 1, paused: false }; $('#sel-speed').value = '1'; $('#btn-pause').textContent = 'Pause'; tick(); };
$('#sel-speed').onchange = e => { rebase({ speed: +e.target.value }); tick(); };
$('#btn-back').onclick = () => { rebase({ t: simNow() - 600 }); tick(); };
$('#btn-fwd').onclick = () => { rebase({ t: simNow() + 600 }); tick(); };
$('#btn-update').onclick = () => startUpdate(false);
window.addEventListener('keydown', e => {
  if (/^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName) || e.ctrlKey || e.metaKey || e.altKey) return;
  const k = e.key.toLowerCase();
  if (k === 'u') startUpdate(false); else if (k === 'm') toggleProj(); else if (k === 'n') toggleNight();
  else if (k === ' ') { e.preventDefault(); togglePause(); } else if (k === 'l') mapPatch({ show_labels: !S.cfg.map.show_labels });
});

/* ------------------------------------------------------------------ boot */
(async function boot() {
  try {
    [S.cfg, S.land] = await Promise.all([api('/api/config'), api('/api/land')]);
  } catch (e) { document.body.textContent = 'Cannot reach the OrbitSpy server: ' + e.message; return; }
  applyMapButtons(); resize();
  if (S.cfg.observer.lat == null) showTab('settings');
  await tick();
  setInterval(tick, 1000);
  setInterval(pollStatus, 2500); pollStatus();
  setInterval(() => { if (S.tab === 'track' || S.tab === 'passes') loadPassesIfOpen(); }, 60000);
  loadPassesIfOpen();
})();
