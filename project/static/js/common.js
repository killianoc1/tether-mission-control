/* Shared helpers for the TETHER front-end (no build step, plain browser JS). */
(function () {
  'use strict';

  function getCookie(name) {
    const match = document.cookie.split('; ').find((row) => row.startsWith(name + '='));
    return match ? decodeURIComponent(match.split('=')[1]) : '';
  }

  /** Escape text before inserting it into HTML strings (popups, tables). */
  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (c) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
    ));
  }

  /** Flatten the API's error envelope into a readable message. */
  function errorMessage(body) {
    const err = body && body.error;
    if (!err) return 'Something went wrong.';
    const parts = [];
    const walk = (node, label) => {
      if (Array.isArray(node)) node.forEach((n) => walk(n, label));
      else if (node && typeof node === 'object') Object.entries(node).forEach(([k, v]) => walk(v, k === 'non_field_errors' ? '' : k));
      else if (node) parts.push(label ? `${label}: ${node}` : String(node));
    };
    walk(err.details, '');
    return parts.length ? parts.join(' ') : (err.message || 'Something went wrong.');
  }

  /** Read the server's `Server-Timing: db;dur=4.2;desc="3 queries"` header into {ms, queries} (null when absent). */
  function parseTiming(response) {
    const match = /dur=([\d.]+)(?:;desc="(\d+) queries")?/.exec(response.headers.get('Server-Timing') || '');
    return match ? { ms: parseFloat(match[1]), queries: match[2] ? parseInt(match[2], 10) : null } : null;
  }

  /** "12.3 ms" style label for a timing from `onTiming`, so every panel words it the same way. */
  const timingLabel = (t) => (t ? `database ${t.ms < 10 ? t.ms.toFixed(1) : Math.round(t.ms)} ms` : '');

  /**
   * fetch() wrapper: JSON in/out, CSRF header, and errors thrown as Error(message).
   * Pass `onTiming(t)` to learn how long the database took for this one request (from the Server-Timing header).
   */
  async function api(path, { onTiming, ...options } = {}) {
    const opts = { credentials: 'same-origin', headers: { Accept: 'application/json' }, ...options };
    if (opts.body && typeof opts.body !== 'string') {
      opts.body = JSON.stringify(opts.body);
      opts.headers['Content-Type'] = 'application/json';
    }
    if (opts.method && opts.method !== 'GET') opts.headers['X-CSRFToken'] = getCookie('csrftoken');
    const response = await fetch(path, opts);
    if (onTiming) onTiming(parseTiming(response));
    if (response.status === 204) return null;
    let body = null;
    try { body = await response.json(); } catch (_) { /* non-JSON body */ }
    if (!response.ok) {
      // No JSON envelope means the failure happened outside the API code (a crash page, a proxy timeout): say what HTTP said.
      const fallback = `The server could not complete the request (HTTP ${response.status}${response.statusText ? ' ' + response.statusText : ''}).` +
        (response.status === 502 || response.status === 504 ? ' It may have taken too long; try again.' : '');
      const error = new Error(body && body.error ? errorMessage(body) : fallback);
      error.status = response.status;
      throw error;
    }
    return body;
  }

  /* ----------------------------------------------------------------------------- colour theme */
  // Bootstrap 5.3 restyles every component from the data-bs-theme attribute on <html>; app.css does the rest.
  // localStorage may be unavailable (private window), so every access is wrapped: the theme still switches, it just is not remembered.
  const store = {
    get(key) { try { return localStorage.getItem(key); } catch (_) { return null; } },
    set(key, value) { try { localStorage.setItem(key, value); } catch (_) { /* not remembered */ } },
  };
  const getTheme = () => document.documentElement.getAttribute('data-bs-theme') || 'dark';
  function setTheme(theme) {
    document.documentElement.setAttribute('data-bs-theme', theme);
    store.set('tether.theme', theme);
    const icon = document.getElementById('theme-icon');
    if (icon) icon.innerHTML = theme === 'dark' ? '&#9728;' : '&#9790;';   // the icon shows what a click switches TO
    window.dispatchEvent(new CustomEvent('tether:theme', { detail: theme }));
  }
  document.addEventListener('DOMContentLoaded', () => {
    setTheme(getTheme());
    const btn = document.getElementById('theme-btn');
    if (btn) btn.addEventListener('click', () => setTheme(getTheme() === 'dark' ? 'light' : 'dark'));
  });

  /* ----------------------------------------------------------------------------- base maps */
  const OSM_ATTR = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
  /** The three base maps.  All are built from OpenStreetMap data; only the styling differs. */
  function baseLayers() {
    return {
      standard: L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 19, crossOrigin: true,   // CORS request, so the service worker can cache the tiles
        attribution: OSM_ATTR,
      }),
      // Dark map: the same OpenStreetMap tiles, inverted by a CSS filter (see .tiles-dark in app.css).
      // No third-party tile server, no API key, and the service worker caches one set of tiles for both styles.
      dark: L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 19, crossOrigin: true, className: 'tiles-dark', attribution: OSM_ATTR,
      }),
      terrain: L.tileLayer('https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png', {
        maxZoom: 17, subdomains: 'abc',
        attribution: 'Map data: ' + OSM_ATTR + ', <a href="https://viewfinderpanoramas.org">SRTM</a> | Style: <a href="https://opentopomap.org">OpenTopoMap</a> (CC-BY-SA)',
      }),
    };
  }

  /** Create the Leaflet map with a base-map switcher.  The default follows the colour theme until the user picks one. */
  function createMap(elementId, options = {}) {
    const map = L.map(elementId, { zoomSnap: 0.25, ...options });
    const layers = baseLayers();
    const names = { standard: 'Standard', dark: 'Dark', terrain: 'Terrain' };
    let current = null;
    const show = (key) => {
      if (current) map.removeLayer(layers[current]);
      current = key;
      layers[key].addTo(map);
    };
    const saved = store.get('tether.basemap');
    show(layers[saved] ? saved : (getTheme() === 'dark' ? 'dark' : 'standard'));
    const control = L.control.layers(Object.fromEntries(Object.entries(layers).map(([k, l]) => [names[k], l])), null, { position: 'topright', collapsed: true }).addTo(map);
    // Only a click on the control counts as the user's choice.  Leaflet also fires 'baselayerchange' when the
    // default layer is added by code, and that must not be remembered or the map would stop following the theme.
    let userClick = false;
    control.getContainer().addEventListener('click', () => { userClick = true; setTimeout(() => { userClick = false; }, 0); }, true);
    map.on('baselayerchange', (e) => {
      current = Object.keys(names).find((k) => layers[k] === e.layer);
      if (userClick) store.set('tether.basemap', current);
    });
    // No explicit choice yet: switching theme switches the map between the standard and dark styles.
    window.addEventListener('tether:theme', (e) => {
      if (store.get('tether.basemap') || (current !== 'dark' && current !== 'standard')) return;
      const want = e.detail === 'dark' ? 'dark' : 'standard';
      if (want !== current) { map.removeLayer(layers[current]); current = want; layers[want].addTo(map); }
    });
    return map;
  }

  const TYPE_META = {
    earthquake: { label: 'Earthquake', letter: 'E', colour: '#8a6bc9' },
    wildfire: { label: 'Wildfire', letter: 'W', colour: '#d55e00' },
    flood: { label: 'Flood', letter: 'F', colour: '#2f8fd8' },
    industrial: { label: 'Industrial accident', letter: 'I', colour: '#8a6d00' },
  };

  /** Round-number formatting that never prints "null". */
  function fmt(value, digits = 1, suffix = '') {
    return value === null || value === undefined ? '-' : `${Number(value).toFixed(digits)}${suffix}`;
  }

  window.Tether = { api, timingLabel, esc, createMap, TYPE_META, fmt, getCookie, store, getTheme, currentUser: document.body.dataset.user || '' };
})();
