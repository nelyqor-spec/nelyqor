// PATCH 12 — mesure de fluidité (API simulée avec les données de DÉMO, 4G simulée). Usage : node scripts/perf_pwa.cjs <dossier contenant frontend/> <port>
// Mesure : délai entre la pression sur un onglet et (a) la réaction visuelle (onglet actif), (b) le contenu affiché.
// API simulée (données de démo, aucune donnée réelle) avec latence « 4G » : 170 ms aller-retour + 120 ms serveur par requête,
// débit 9 Mbit/s émulé par CDP. Mode NORMAL (non démo) : le code réseau réel de l'application est exercé.
const { chromium, devices } = require('playwright');
const path = require('path');
const http = require('http'), fs = require('fs');
const [dir, port] = [process.argv[2], +process.argv[3]];
const srv = http.createServer((q, r) => { const f = path.join(dir, decodeURIComponent(q.url.split('?')[0]).replace(/\/$/, '/index.html'));
  fs.readFile(f, (e, d) => { if (e) { r.writeHead(404); return r.end(); } r.writeHead(200, { 'Content-Type': f.endsWith('.js') ? 'application/javascript' : f.endsWith('.css') ? 'text/css' : f.endsWith('.json') ? 'application/json' : f.endsWith('.svg') ? 'image/svg+xml' : 'text/html' }); r.end(d); }); }).listen(port);
(async () => {
  const { DEMO } = await import(path.join(dir, 'frontend', 'demo.js'));
  const b = await chromium.launch();
  const ctx = await b.newContext({ ...devices['iPhone 13'] });
  const p = await ctx.newPage();
  const cdp = await ctx.newCDPSession(p);
  await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 170, downloadThroughput: 9e6 / 8, uploadThroughput: 3e6 / 8 });
  let n = 0;
  await cdp.send('Emulation.setCPUThrottlingRate', { rate: 4 });
  await p.route('**/api/**', async (r) => { n++; const u = new URL(r.request().url());
    const d = r.request().method() === 'POST' ? { command_id: 'x', status: 'pending' } : await DEMO(u.pathname + u.search);
    const body = JSON.stringify(d);  // 4G : 170 ms aller-retour + 300 ms serveur + transfert à 9 Mbit/s
    await new Promise((ok) => setTimeout(ok, 170 + 300 + body.length / 1100));
    r.fulfill({ status: 200, contentType: 'application/json', body }); });
  await p.goto(`http://localhost:${port}/frontend/index.html`);
  await p.waitForSelector('#capital-card', { timeout: 20000 });
  await p.waitForTimeout(2500);
  const res = {};
  const marque = { marches: '#view .mk, #view [data-mk]', actus: '#view .news, #view [data-news]', strategies: '#view [data-profil]', ia: '#view .card', reglages: '#maj, #view #btn-logout', accueil: '#capital-card' };
  for (let tour = 0; tour < 2; tour++) for (const t of ['marches', 'actus', 'strategies', 'ia', 'reglages', 'accueil']) {
    n = 0;
    const r = await p.evaluate(async ([t, sel]) => {
      const t0 = performance.now(); const bt = document.querySelector(`.tabs [data-tab="${t}"]`);
      const ancien = document.querySelector('#view').innerHTML;
      bt.click();
      let reac = null, cont = null;
      await new Promise((ok) => { const f = () => { const now = performance.now();
        if (reac === null && (bt.classList.contains('on'))) reac = now - t0;
        if (cont === null && document.querySelector(sel) && document.querySelector('#view').innerHTML !== ancien) cont = now - t0;
        if (reac !== null && cont !== null || now - t0 > 15000) ok(); else requestAnimationFrame(f); }; f(); });
      return { reac: Math.round(reac), cont: Math.round(cont) };
    }, [t, marque[t]]);
    await p.waitForTimeout(1200);
    res[`${tour ? '2e' : '1re'} visite ${t}`] = { ...r, requetes: n };
  }
  console.table(res);
  await b.close(); srv.close();
})();
