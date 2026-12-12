// Offline support: the app shell is cached on install; map data is cached as you browse.
const CACHE_VERSION = '2612121319';
const SHELL = `conquerors-shell-${CACHE_VERSION}`;
// The map comes from OpenFreeMap. Its tiles, fonts and sprites sit under versioned paths and never change;
// the style and the tile index (/planet) do change, so those are fetched fresh when online.
// (Before Dec 2026 the map came from CARTO, cached as 'conquerors-map-tiles'; activate deletes it.)
const MAP_HOST = 'tiles.openfreemap.org';
const MAP_TILES = 'conquerors-map-v2';
const MAX_MAP_TILES = 1500;

const ASSETS = [
  './', 'manifest.json', 'css/app.css',
  'js/app.js', 'js/geo.js', 'js/engine.js', 'js/demo.js', 'js/store.js', 'js/strava.js', 'js/garmin.js', 'js/map.js', 'js/importer.js',
  'vendor/leaflet/leaflet.js', 'vendor/leaflet/leaflet.css',
  'vendor/maplibre/maplibre-gl.js', 'vendor/maplibre/maplibre-gl.css', 'vendor/maplibre/leaflet-maplibre-gl.js',
  'icons/icon-192.png', 'icons/icon-512.png', 'icons/apple-touch-icon.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(SHELL).then((cache) => cache.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys
        .filter((k) => (k.startsWith('conquerors-shell-') && k !== SHELL) || (k.startsWith('conquerors-map-') && k !== MAP_TILES))
        .map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET') return;

  if (url.hostname === MAP_HOST) {
    const changes = url.pathname.startsWith('/styles/') || url.pathname === '/planet';
    event.respondWith(changes ? networkFirst(event.request) : cacheMapTile(event.request));
    return;
  }
  if (url.origin !== location.origin) return; // Strava API and everything else: straight to the network.

  // App shell: network first so updates show up, cache when offline.
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        const copy = response.clone();
        caches.open(SHELL).then((cache) => cache.put(event.request, copy));
        return response;
      })
      .catch(() => caches.match(event.request, { ignoreSearch: true })),
  );
});

async function cacheMapTile(request) {
  const cache = await caches.open(MAP_TILES);
  const cached = await cache.match(request);
  if (cached) return cached;
  const response = await fetch(request);
  if (response.ok) {
    await cache.put(request, response.clone());
    const keys = await cache.keys();
    for (const key of keys.slice(0, Math.max(0, keys.length - MAX_MAP_TILES))) await cache.delete(key);
  }
  return response;
}

async function networkFirst(request) {
  const cache = await caches.open(MAP_TILES);
  try {
    const response = await fetch(request);
    if (response.ok) await cache.put(request, response.clone());
    return response;
  } catch (error) {
    const cached = await cache.match(request);
    if (cached) return cached;
    throw error;
  }
}
