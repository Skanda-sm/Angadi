const CACHE_NAME = "angadi-shell-__SW_VERSION__";
const SHELL_ASSETS = [
  "/",
  "/index.html",
  "/manifest.webmanifest",
  "/css/app.css",
  "/js/app.js",
  "/js/api.js",
  "/js/ui.js",
  "/js/pwa.js",
  "/js/voice.js",
  "/js/pages/auth.js",
  "/js/pages/home.js",
  "/js/pages/customers.js",
  "/js/pages/ledger.js",
  "/js/pages/reports.js",
  "/js/pages/transactions.js",
  "/js/pages/reminders.js",
  "/js/pages/staff.js",
  "/js/pages/settings.js",
  "/js/pages/account.js",
  "/js/pages/shops.js",
  "/js/pages/platform.js",
  "/js/pages/more.js",
  "/lang/en.json",
  "/lang/kn.json",
  "/lang/hi.json",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
  "/icons/icon.svg"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  // Security rule: NEVER cache /api responses or non-GET requests
  if (url.pathname.startsWith("/api/") || event.request.method !== "GET") {
    return;
  }

  // Network-first for HTML/JS/CSS/manifest/lang so deploys take effect immediately,
  // falling back to cached shell when offline. Cache-first for static icons.
  const isStaticIcon = url.pathname.startsWith("/icons/");
  if (isStaticIcon) {
    event.respondWith(
      caches.match(event.request).then((cached) => cached || fetch(event.request))
    );
    return;
  }

  event.respondWith(
    fetch(event.request)
      .then((resp) => {
        if (resp && resp.status === 200 && resp.type === "basic") {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
        }
        return resp;
      })
      .catch(() => caches.match(event.request).then((c) => c || caches.match("/index.html")))
  );
});
