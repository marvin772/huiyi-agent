// 会意 PWA service worker - 极简版（仅缓存静态资源，API 不缓存）
const CACHE = 'huiyi-v6';
const ASSETS = [
  '/chat',
  '/static/manifest.json',
  '/static/icon-192.png',
  '/static/icon-512.png',
  '/static/vendor/marked.min.js',
  '/static/vendor/purify.min.js',
  '/static/vendor/mermaid.min.js',
  '/static/vendor/html2canvas.min.js',
  '/static/vendor/frappe-gantt.min.js',
  '/static/vendor/frappe-gantt.css',
];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(ASSETS).catch(() => {})));
  self.skipWaiting();
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))));
  self.clients.claim();
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  // API 请求永远走网络
  if (url.pathname.startsWith('/v1/')) return;
  // 首页外壳优先走网络，避免前端改版后浏览器继续显示旧 UI
  if (url.pathname === '/chat') {
    e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
    return;
  }
  // 静态资源 cache-first
  if (ASSETS.includes(url.pathname)) {
    e.respondWith(caches.match(e.request).then(r => r || fetch(e.request)));
  }
});
