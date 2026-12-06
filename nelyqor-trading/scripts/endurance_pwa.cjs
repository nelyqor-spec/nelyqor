// PATCH 17 — endurance de la PWA (iPhone 13 émulé, CPU ÷4, API simulée avec les données de DÉMO, aucune donnée réelle).
// Usage : node scripts/endurance_pwa.cjs <dossier contenant frontend/> <port> [secondes_premier_plan] [secondes_arriere_plan]
// Mesure, application laissée ouverte sur l'accueil :
//  - reconstructions complètes de la page (#view remplacé) — chacune recrée graphiques et listes (saccades, batterie) ;
//  - requêtes réseau par minute, au premier plan PUIS en arrière-plan (document caché : iPhone verrouillé / autre app) ;
//  - tâches longues (> 50 ms) du fil principal, mémoire JS au début et à la fin ;
//  - position de défilement conservée ou non après les rafraîchissements.
const { chromium, devices } = require('playwright');
const path = require('path');
const http = require('http'), fs = require('fs');
const [dir, port] = [process.argv[2], +process.argv[3]];
const avant = +(process.argv[4] || 120), cache = +(process.argv[5] || 60);
const srv = http.createServer((q, r) => { const f = path.join(dir, decodeURIComponent(q.url.split('?')[0]).replace(/\/$/, '/index.html'));
  fs.readFile(f, (e, d) => { if (e) { r.writeHead(404); return r.end(); } r.writeHead(200, { 'Content-Type': f.endsWith('.js') ? 'application/javascript' : f.endsWith('.css') ? 'text/css' : f.endsWith('.json') ? 'application/json' : f.endsWith('.svg') ? 'image/svg+xml' : 'text/html' }); r.end(d); }); }).listen(port);
(async () => {
  const { DEMO } = await import(path.join(dir, 'frontend', 'demo.js'));
  const b = await chromium.launch({ args: ['--enable-precise-memory-info'] });
  const ctx = await b.newContext({ ...devices['iPhone 13'] });
  const p = await ctx.newPage();
  const cdp = await ctx.newCDPSession(p);
  await cdp.send('Emulation.setCPUThrottlingRate', { rate: 4 });
  let n = 0; const parChemin = {};
  await p.route('**/api/**', async (r) => { n++; const u = new URL(r.request().url()); parChemin[u.pathname] = (parChemin[u.pathname] || 0) + 1;
    const d = r.request().method() === 'POST' ? { command_id: 'x', status: 'pending' } : await DEMO(u.pathname + u.search);
    await new Promise((ok) => setTimeout(ok, 200));
    r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(d) }); });
  await p.addInitScript(() => {
    window.__longues = 0; window.__reconstr = 0;
    try { new PerformanceObserver((l) => { window.__longues += l.getEntries().length; }).observe({ type: 'longtask', buffered: true }); } catch (_) { /* non pris en charge */ }
    document.addEventListener('DOMContentLoaded', () => {
      const v = document.querySelector('#view');
      if (v) new MutationObserver((ms) => { if (ms.some((m) => m.target === v && m.type === 'childList' && m.addedNodes.length)) window.__reconstr++; }).observe(v, { childList: true });
    });
  });
  await p.goto(`http://localhost:${port}/frontend/index.html`);
  await p.waitForSelector('#capital-card', { timeout: 20000 });
  await p.waitForTimeout(3000);
  await p.evaluate(() => { window.scrollTo(0, 600); window.__reconstr = 0; window.__longues = 0; });
  const mem0 = await p.evaluate(() => performance.memory ? performance.memory.usedJSHeapSize : null);
  n = 0; for (const k in parChemin) delete parChemin[k];
  await p.waitForTimeout(avant * 1000);
  const premier = await p.evaluate(() => ({ reconstructions: window.__reconstr, taches_longues: window.__longues, defilement: window.scrollY }));
  const reqPremier = n, cheminsPremier = { ...parChemin };
  // arrière-plan : document caché (comme un iPhone verrouillé)
  await p.evaluate(() => { Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true }); Object.defineProperty(document, 'hidden', { value: true, configurable: true }); document.dispatchEvent(new Event('visibilitychange')); });
  n = 0;
  await p.waitForTimeout(cache * 1000);
  const reqCache = n;
  await p.evaluate(() => { Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true }); Object.defineProperty(document, 'hidden', { value: false, configurable: true }); document.dispatchEvent(new Event('visibilitychange')); });
  await p.waitForTimeout(3000);
  const mem1 = await p.evaluate(() => performance.memory ? performance.memory.usedJSHeapSize : null);
  const ok = await p.evaluate(() => !!document.querySelector('#capital-card'));
  console.log(JSON.stringify({
    duree_premier_plan_s: avant, reconstructions_completes: premier.reconstructions,
    requetes_par_min_premier_plan: Math.round(reqPremier / avant * 60 * 10) / 10,
    requetes_par_chemin: cheminsPremier,
    duree_arriere_plan_s: cache, requetes_par_min_arriere_plan: Math.round(reqCache / cache * 60 * 10) / 10,
    taches_longues: premier.taches_longues, defilement_conserve: premier.defilement === 600 ? 'oui' : `non (${premier.defilement})`,
    memoire_js_mo: mem0 && mem1 ? [Math.round(mem0 / 1e5) / 10, Math.round(mem1 / 1e5) / 10] : null,
    accueil_toujours_affiche: ok,
  }, null, 1));
  await b.close(); srv.close();
})();
