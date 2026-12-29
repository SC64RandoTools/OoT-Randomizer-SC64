// Live map: runs the PopTracker pack's own Lua scripts (through poptracker_shim.lua in wasmoon)
// on the memory snapshots the SC64 bridge uploads to data/state.json.
'use strict';

const POLL_MS = 2000;
const STALE_AFTER_S = 30;

// PopTracker's map colours (src/ui/mapwidget.cpp), indexed by location state
const STATE_COLORS = [
  '#3f3f3f', '#20ff20', '#cf1010', '#ff9f20', '#ffff20', '#afff20', '#ef5500', '#ff9f20',
  '#3040ff', '#20ffff', '#c010ff', '#ff9f20', '#20d0d0', '#ff9f20', '#20d0d0', '#ff9f20',
];
// state bits -> colours of the top, left, bottom and right triangles (PopTracker's split pins)
const TRIANGLES = [
  [0, 0, 0, 0], [1, 1, 1, 1], [2, 2, 2, 2], [2, 2, 1, 1], [4, 4, 4, 4], [4, 4, 1, 1], [2, 2, 4, 4], [4, 2, 1, 1],
  [8, 8, 8, 8], [8, 8, 1, 1], [2, 2, 8, 8], [8, 2, 1, 1], [4, 4, 8, 8], [4, 8, 1, 1], [4, 2, 8, 8], [4, 2, 1, 8],
];
const LEVEL_COLORS = { 0: '#cf1010', 1: '#ff9f20', 3: '#3040ff', 5: '#ffff20', 6: '#20ff20', 7: '#3f3f3f' };
const MAP_LABELS = { child: 'Kind', adult: 'Erwachsen' };

const $ = (id) => document.getElementById(id);
let items = {};
let lua, view = null, currentMap = null, lastHintTab = null, lastStamp = null, lastUpdate = 0, openPopup = null;

function setStatus(text, cls) {
  const el = $('status');
  el.textContent = text;
  el.className = cls || '';
}

function pinBackground(state) {
  const t = TRIANGLES[state] || [state, state, state, state];
  const c = t.map((v) => STATE_COLORS[v] || '#000');
  if (c.every((x) => x === c[0])) return c[0];
  // conic gradient starting at the top-right corner: top, right, bottom, left
  return `conic-gradient(from -45deg, ${c[0]} 0 25%, ${c[3]} 0 50%, ${c[2]} 0 75%, ${c[1]} 0)`;
}

function renderTabs() {
  const tabs = $('tabs');
  tabs.textContent = '';
  for (const m of view.maps) {
    const b = document.createElement('button');
    b.textContent = MAP_LABELS[m.name] || m.name;
    b.className = m.name === currentMap ? 'active' : '';
    b.onclick = () => { currentMap = m.name; $('followAge').checked = false; render(); };
    tabs.appendChild(b);
  }
}

function closePopup() {
  if (openPopup) openPopup.remove();
  openPopup = null;
}

function showPopup(loc, pinEl) {
  closePopup();
  const box = document.createElement('div');
  box.id = 'popup';
  const h = document.createElement('h2');
  h.textContent = loc.full;
  box.appendChild(h);
  const ul = document.createElement('ul');
  const showItems = $('showItems').checked;
  for (const s of Array.isArray(loc.sections) ? loc.sections : []) {
    const li = document.createElement('li');
    const dot = document.createElement('span');
    dot.className = 'dot';
    dot.style.background = LEVEL_COLORS[s.level] || '#000';
    const name = document.createElement('span');
    name.textContent = s.short || s.name;
    li.append(dot, name);
    if (s.total > 1) {
      const n = document.createElement('span');
      n.className = 'n';
      n.textContent = `${s.left}/${s.total}`;
      li.appendChild(n);
    }
    if (s.level === 7) li.className = 'done';
    ul.appendChild(li);
    const here = showItems ? items[`${loc.full}/${s.name}`.toLowerCase()] : null;
    for (const [check, item] of Array.isArray(here) ? here : []) {
      const it = document.createElement('li');
      it.className = 'item' + (s.level === 7 ? ' done' : '');
      const what = document.createElement('span');
      what.textContent = item;
      it.appendChild(what);
      if (here.length > 1 || check !== s.name) {
        const where = document.createElement('span');
        where.className = 'check';
        where.textContent = check;
        it.appendChild(where);
      }
      ul.appendChild(it);
    }
  }
  box.appendChild(ul);
  const wrap = $('mapwrap');
  wrap.appendChild(box);
  const pr = pinEl.getBoundingClientRect(), wr = wrap.getBoundingClientRect();
  let left = pr.right - wr.left + 6, top = pr.top - wr.top;
  if (left + box.offsetWidth > wr.width) left = pr.left - wr.left - box.offsetWidth - 6;
  box.style.left = `${Math.max(0, left)}px`;
  box.style.top = `${Math.max(0, top)}px`;
  openPopup = box;
  openPopup.dataset.id = loc.id;
}

function render() {
  if (!view) return;
  const map = view.maps.find((m) => m.name === currentMap) || view.maps[0];
  if (!map) return;
  currentMap = map.name;
  renderTabs();
  const img = $('mapimg');
  const wrap = $('mapwrap');
  const draw = () => {
    const openId = openPopup && openPopup.dataset.id;
    wrap.querySelectorAll('.pin').forEach((p) => p.remove());
    closePopup();
    const W = img.naturalWidth, H = img.naturalHeight;
    if (!W) return;
    const hideDone = $('hideDone').checked;
    for (const loc of view.locations) {
      if (hideDone && loc.state === 0) continue;
      for (const pin of Array.isArray(loc.pins) ? loc.pins : []) {
        if (pin.map !== map.name) continue;
        const size = pin.size > 0 ? pin.size : (map.location_size || 16);
        const border = pin.border >= 0 ? pin.border : (map.location_border_thickness ?? 1);
        const el = document.createElement('button');
        el.className = 'pin';
        el.title = loc.full;
        el.style.left = `${(pin.x / W) * 100}%`;
        el.style.top = `${(pin.y / H) * 100}%`;
        el.style.width = `${((size + 2 * border) / W) * 100}%`;
        el.style.aspectRatio = '1';
        el.style.borderWidth = `${Math.max(1, (border / W) * wrap.clientWidth)}px`;
        el.style.background = pinBackground(loc.state);
        el.onclick = (e) => { e.stopPropagation(); showPopup(loc, el); };
        wrap.appendChild(el);
        if (openId === loc.id && !openPopup) showPopup(loc, el);
      }
    }
  };
  const src = `pack/${map.img}`;
  if (img.getAttribute('src') !== src) {
    img.onload = draw;
    img.src = src;
  } else {
    draw();
  }
}

function refresh() {
  const serialBefore = view ? view.serial : -1;
  lua.global.get('__tick')();
  const next = JSON.parse(lua.global.get('__export')());
  const tab = next.hints && next.hints.ActivateTab;
  if (tab && tab !== lastHintTab) {
    lastHintTab = tab;
    if ($('followAge').checked) currentMap = tab.toLowerCase();
  }
  const changed = next.serial !== serialBefore || !view;
  view = next;
  if (changed) render();
}

async function poll() {
  try {
    const res = await fetch('data/state.json', { cache: 'no-cache' });
    if (res.ok) {
      const state = await res.json();
      if (state.stamp !== lastStamp) {
        lastStamp = state.stamp;
        items = state.items && typeof state.items === 'object' && !Array.isArray(state.items) ? state.items : {};
        lastUpdate = state.time || Date.now() / 1000;
        lua.global.get('__set_memory')(JSON.stringify(state.regions || []));
        refresh();
      }
    } else if (res.status !== 404) {
      throw new Error(`HTTP ${res.status}`);
    }
    const age = lastUpdate ? Math.round(Date.now() / 1000 - lastUpdate) : null;
    if (age === null) setStatus('Noch keine Daten von der Brücke', 'stale');
    else if (age > STALE_AFTER_S) setStatus(`Keine neuen Daten seit ${Math.round(age / 60)} min`, 'stale');
    else setStatus(`Live · vor ${Math.max(0, age)} s`, 'live');
  } catch (e) {
    setStatus(`Verbindung unterbrochen (${e.message})`, 'stale');
  }
  setTimeout(poll, POLL_MS);
}

async function boot() {
  try {
    setStatus('Lade Pack…');
    const [bundle, shim] = await Promise.all([
      fetch('pack/bundle.json').then((r) => r.json()),
      fetch('poptracker_shim.lua').then((r) => r.text()),
    ]);
    lua = await new wasmoon.LuaFactory('vendor/glue.wasm').createEngine();
    lua.global.set('__host_read', (p) => (Object.prototype.hasOwnProperty.call(bundle.files, p) ? bundle.files[p] : null));
    lua.global.set('__host_log', (t) => console.log('[pack]', t));
    await lua.doString(shim);
    lua.global.get('__init')(bundle.variant || 'standard');
    currentMap = 'child';
    refresh();
    window.addEventListener('resize', render);
    $('hideDone').onchange = render;
    $('showItems').onchange = closePopup;
    $('followAge').onchange = () => {
      if ($('followAge').checked && lastHintTab) currentMap = lastHintTab.toLowerCase();
      render();
    };
    document.addEventListener('click', closePopup);
    poll();
  } catch (e) {
    console.error(e);
    $('error').textContent = `Fehler beim Laden: ${e.message}`;
    setStatus('Fehler', 'stale');
  }
}

boot();
