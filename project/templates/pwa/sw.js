{% load static %}/* TETHER service worker (served from /sw.js so its scope is the whole site).
 *
 * Strategies:
 *   - static files        : network-first (so a redeploy shows at once), cache fallback when offline
 *   - HTML pages          : network-first, fall back to the last copy, then to /offline/
 *   - GET /api/scenarios, /api/runs : network-first, fall back to the last response; if there is none
 *                           the client gets a 503 in the same {"error": {...}} envelope as the real API
 *   - OpenStreetMap tiles : cache-first, capped at MAX_TILES so the cache cannot grow without limit
 *   - everything else (POST/PUT/DELETE, /api/docs/, /api/auth/, /admin/, and /location-check/ because every
 *     GPS position is a different URL) goes straight to the network.
 *
 * Bump VERSION when the list of precached files changes; old caches are deleted on activate.
 */
const VERSION = 'v8';
const SHELL_CACHE = `tether-shell-${VERSION}`;
const PAGE_CACHE = `tether-pages-${VERSION}`;
const API_CACHE = `tether-api-${VERSION}`;
const TILE_CACHE = `tether-tiles-${VERSION}`;
const KNOWN_CACHES = [SHELL_CACHE, PAGE_CACHE, API_CACHE, TILE_CACHE];
const MAX_TILES = 300;

const OFFLINE_URL = '{% url "offline" %}';
const SHELL_ASSETS = [
  OFFLINE_URL,
  '{% static "vendor/bootstrap/bootstrap.min.css" %}',
  '{% static "vendor/bootstrap/bootstrap.bundle.min.js" %}',
  '{% static "vendor/leaflet/leaflet.css" %}',
  '{% static "vendor/leaflet/leaflet.js" %}',
  '{% static "vendor/leaflet/images/marker-icon.png" %}',
  '{% static "vendor/leaflet/images/marker-icon-2x.png" %}',
  '{% static "vendor/leaflet/images/marker-shadow.png" %}',
  '{% static "vendor/leaflet/images/layers.png" %}',
  '{% static "vendor/leaflet/images/layers-2x.png" %}',
  '{% static "css/app.css" %}',
  '{% static "js/common.js" %}',
  '{% static "js/pwa.js" %}',
  '{% static "js/dashboard.js" %}',
  '{% static "js/mission.js" %}',
  '{% static "js/replay.js" %}',
  '{% static "js/dispatch.js" %}',
  '{% static "js/location.js" %}',
  '{% static "js/analysis.js" %}',
  '{% static "js/owner.js" %}',
  '{% static "vendor/leaflet-markercluster/leaflet.markercluster.js" %}',
  '{% static "vendor/leaflet-markercluster/MarkerCluster.css" %}',
  '{% static "vendor/leaflet-markercluster/MarkerCluster.Default.css" %}',
  '{% static "icons/icon-192.png" %}',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(SHELL_CACHE).then((cache) => cache.addAll(SHELL_ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((names) => Promise.all(names.filter((n) => !KNOWN_CACHES.includes(n)).map((n) => caches.delete(n))))
      .then(() => self.clients.claim())
  );
});

// The page asks us to forget saved pages when the user signs out (they contain the user's name).
self.addEventListener('message', (event) => {
  if (event.data === 'clear-pages') event.waitUntil(caches.delete(PAGE_CACHE));
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);

  if (url.origin === self.location.origin) {
    if (url.pathname.startsWith('/static/')) {
      event.respondWith(assetNetworkFirst(request));
    } else if (/^\/api\/(scenarios|runs)(\/|$)/.test(url.pathname) && !url.pathname.endsWith('/location-check/')) {
      event.respondWith(apiNetworkFirst(request));
    } else if (request.mode === 'navigate' && isCacheablePage(url.pathname)) {
      event.respondWith(pageNetworkFirst(request));
    }
    return;
  }
  // Map tiles: the standard and dark maps both use tile.openstreetmap.org, so one cache serves both.  Terrain tiles
  // are not cached: that server sends no CORS headers, so the responses would be opaque and cannot be stored reliably.
  if (url.hostname === 'tile.openstreetmap.org') event.respondWith(tileCacheFirst(request));
});

function isCacheablePage(path) {
  return path === '/' || path === '/guide/' || /^\/scenarios\/\d+\/$/.test(path);
}

// Static files: always try the network so new CSS/JS appears immediately after a deploy; offline, use the cached copy.
async function assetNetworkFirst(request) {
  const cache = await caches.open(SHELL_CACHE);
  try {
    const response = await fetch(request);
    if (response.ok) cache.put(request, response.clone());
    return response;
  } catch (_) {
    return (await cache.match(request)) || Response.error();
  }
}

async function pageNetworkFirst(request) {
  const cache = await caches.open(PAGE_CACHE);
  try {
    const response = await fetch(request);
    if (response.ok) cache.put(request, response.clone());
    return response;
  } catch (_) {
    return (await cache.match(request)) || (await caches.match(OFFLINE_URL));
  }
}

async function apiNetworkFirst(request) {
  const cache = await caches.open(API_CACHE);
  try {
    const response = await fetch(request);
    if (response.ok) cache.put(request, response.clone());
    return response;
  } catch (_) {
    const cached = await cache.match(request);
    if (cached) return cached;
    return new Response(
      JSON.stringify({ error: { status: 503, message: 'You are offline and this data has not been saved yet.', details: {} } }),
      { status: 503, headers: { 'Content-Type': 'application/json' } }
    );
  }
}

async function tileCacheFirst(request) {
  const cache = await caches.open(TILE_CACHE);
  const cached = await cache.match(request);
  if (cached) return cached;
  const response = await fetch(request);  // rejects when offline: Leaflet just leaves that tile blank
  if (response.ok) {
    cache.put(request, response.clone());
    trimCache(cache, MAX_TILES);
  }
  return response;
}

async function trimCache(cache, maxItems) {
  const keys = await cache.keys();  // oldest first
  if (keys.length > maxItems) await Promise.all(keys.slice(0, keys.length - maxItems).map((k) => cache.delete(k)));
}
