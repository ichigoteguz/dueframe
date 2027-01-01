const VERSION = 'dueframe-public-v29';
const PUBLIC_ASSETS = new Set([
  '/static/ledger/app.css?v=22', '/static/ledger/app.js?v=15', '/static/ledger/theme.js?v=2', '/static/ledger/workspace.js?v=1', '/static/ledger/icon-192.png',
  '/static/ledger/icon-512.png', '/offline/'
]);

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(VERSION).then((cache) => cache.addAll([...PUBLIC_ASSETS])));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(keys
    .filter((key) => key.startsWith('dueframe-public-') && key !== VERSION)
    .map((key) => caches.delete(key)))));
});

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.mode === 'navigate') {
    event.respondWith(fetch(request).catch(() => caches.match('/offline/')));
  } else if (PUBLIC_ASSETS.has(url.pathname + url.search)) {
    event.respondWith(fetch(request).catch(() => caches.match(request)));
  }
});
