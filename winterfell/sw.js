const CACHE_VERSION = '2611281802';
const CACHE_NAME = `winterfell-${CACHE_VERSION}`;
const OFFLINE_URL = '/winterfell/';
const PRECACHE_URLS = [
    '/winterfell/',
    '/winterfell/manifest.json',
    '/winterfell/js/game.js',
    '/winterfell/js/sfx.js',
    '/winterfell/js/textures.js',
    '/winterfell/js/models.js',
    '/winterfell/lib/three.module.min.js',
    '/winterfell/lib/addons/libs/meshopt_decoder.module.js',
    '/winterfell/lib/addons/loaders/GLTFLoader.js',
    '/winterfell/lib/addons/postprocessing/EffectComposer.js',
    '/winterfell/lib/addons/postprocessing/MaskPass.js',
    '/winterfell/lib/addons/postprocessing/OutputPass.js',
    '/winterfell/lib/addons/postprocessing/Pass.js',
    '/winterfell/lib/addons/postprocessing/RenderPass.js',
    '/winterfell/lib/addons/postprocessing/SMAAPass.js',
    '/winterfell/lib/addons/postprocessing/ShaderPass.js',
    '/winterfell/lib/addons/postprocessing/UnrealBloomPass.js',
    '/winterfell/lib/addons/shaders/CopyShader.js',
    '/winterfell/lib/addons/shaders/LuminosityHighPassShader.js',
    '/winterfell/lib/addons/shaders/OutputShader.js',
    '/winterfell/lib/addons/shaders/SMAAShader.js',
    '/winterfell/lib/addons/utils/BufferGeometryUtils.js',
    '/img/winterfell-icon-192.png',
    '/img/winterfell-icon-512.png',
    '/img/favicon.ico'
];

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(CACHE_NAME).then((cache) =>
            Promise.all(
                PRECACHE_URLS.map((url) =>
                    cache.add(url).catch((err) => console.warn(`Precache failed for ${url}`, err))
                )
            )
        )
    );
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((cacheNames) =>
            Promise.all(
                cacheNames.map((cacheName) => {
                    if (cacheName !== CACHE_NAME && cacheName.startsWith('winterfell-')) {
                        return caches.delete(cacheName);
                    }
                    return Promise.resolve();
                })
            )
        ).then(() => self.clients.claim())
    );
});

self.addEventListener('message', (event) => {
    if (event.data && event.data.type === 'SKIP_WAITING') {
        self.skipWaiting();
    }
});

self.addEventListener('fetch', (event) => {
    if (event.request.method !== 'GET') return;

    if (event.request.mode === 'navigate') {
        event.respondWith(
            fetch(event.request)
                .then((networkResponse) => {
                    const clone = networkResponse.clone();
                    caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
                    return networkResponse;
                })
                .catch(() =>
                    caches.match(event.request).then((cached) => cached || caches.match(OFFLINE_URL))
                )
        );
        return;
    }

    if (event.request.url.startsWith(self.location.origin)) {
        event.respondWith(
            caches.match(event.request).then((cachedResponse) => {
                const networkFetch = fetch(event.request)
                    .then((networkResponse) => {
                        if (networkResponse.ok) {
                            const clone = networkResponse.clone();
                            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
                        }
                        return networkResponse;
                    })
                    .catch(() => cachedResponse);
                return cachedResponse || networkFetch;
            })
        );
    }
});
