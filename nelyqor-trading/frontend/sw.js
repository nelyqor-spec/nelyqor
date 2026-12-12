// Service worker : met en cache UNIQUEMENT la coquille statique (HTML, CSS, JS, icônes). Les données /api/ et le sel
// de signature /meta/ ne sont JAMAIS mis en cache ni servis depuis le cache (pas de chiffres périmés affichés comme
// actuels, aucune donnée sensible stockée sur l'iPhone). Requêtes non GET ou d'une autre origine : non interceptées.
// Version de l'application : identique dans index.html (app.css, app.js) et dans les imports de app.js (test dédié).
const VERSION = "20261212-30";
const CACHE = `nelyqor-shell-${VERSION}`;
const SHELL = ["./", "index.html", "app.css", "app.js", "vue.js", "ui.js", "icons.js", "sig.js", "passkey.js", "demo.js", "position.js", "direct.js", "courbe.js", "bilan.js", "demo_bilan.json", "manifest.webmanifest",
  "icons/icon-180.png", "icons/icon-192.png"];
const NEVER = ["/api/", "/meta/"];
self.addEventListener("install", (e) => e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting())));
self.addEventListener("activate", (e) => e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
  .then(() => self.clients.claim())));
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (url.origin !== self.location.origin || e.request.method !== "GET" || NEVER.some((p) => url.pathname.startsWith(p))) return;
  // réseau d'abord (version à jour), cache seulement hors connexion ; la réponse réseau n'est pas réécrite en cache.
  // PATCH 17 (P0) : réseau muet plus de 6 s -> la coquille en cache s'affiche (si elle existe) au lieu d'un écran blanc
  e.respondWith(new Promise((ok, ko) => {
    let fini = false;
    const cache = () => caches.match(e.request, { ignoreSearch: true });
    const t = setTimeout(() => cache().then((r) => { if (r && !fini) { fini = true; ok(r); } }), 6000);
    fetch(e.request).then((r) => { clearTimeout(t); if (!fini) { fini = true; ok(r); } })
      .catch(() => { clearTimeout(t); cache().then((r) => { if (!fini) { fini = true; r ? ok(r) : ko(new Error("hors connexion")); } }); });
  }));
});
