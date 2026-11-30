// PATCH 12 — parcours fonctionnel iPhone (API simulée avec les données de DÉMO). Usage : node scripts/fonctionnel_pwa.cjs <dossier contenant frontend/> <port>
const { chromium, devices } = require('playwright');
const path = require('path'), http = require('http'), fs = require('fs');
const [dir, port] = [process.argv[2], +process.argv[3]];
const srv = http.createServer((q, r) => { const f = path.join(dir, decodeURIComponent(q.url.split('?')[0]));
  fs.readFile(f, (e, d) => { if (e) { r.writeHead(404); return r.end(); } r.writeHead(200, { 'Content-Type': f.endsWith('.js') ? 'application/javascript' : f.endsWith('.css') ? 'text/css' : f.endsWith('.json') ? 'application/json' : f.endsWith('.svg') ? 'image/svg+xml' : 'text/html' }); r.end(d); }); }).listen(port);
(async () => {
  const { DEMO } = await import(path.join(dir, 'frontend', 'demo.js'));
  const b = await chromium.launch(); const ctx = await b.newContext({ ...devices['iPhone 13'] }); const p = await ctx.newPage();
  const errs = []; p.on('pageerror', (e) => errs.push(String(e)));
  const posts = [];
  await p.route('**/api/**', async (r) => { const u = new URL(r.request().url()), m = r.request().method();
    await new Promise((ok) => setTimeout(ok, 300));
    if (m === 'POST') { posts.push(u.pathname); return r.fulfill({ json: { command_id: 'c' + posts.length, status: 'pending' } }); }
    if (u.pathname.startsWith('/api/commands/')) { await new Promise((ok) => setTimeout(ok, 1200)); return r.fulfill({ json: { status: 'done', result: { ok: true } } }); }
    r.fulfill({ json: await DEMO(u.pathname + u.search) }); });
  await p.goto(`http://localhost:${port}/frontend/index.html`); await p.waitForSelector('#capital-card');
  const ok = [];
  for (const t of ['marches', 'actus', 'strategies', 'ia', 'reglages', 'accueil']) { await p.click(`.tabs [data-tab="${t}"]`); await p.waitForTimeout(700); ok.push(t + ':' + ((await p.innerText('#view')).length > 50)); }
  // défilement conservé
  await p.click('.tabs [data-tab="marches"]'); await p.waitForTimeout(500); await p.evaluate(() => window.scrollTo(0, 600)); await p.waitForTimeout(100);
  await p.click('.tabs [data-tab="accueil"]'); await p.waitForTimeout(400); await p.click('.tabs [data-tab="marches"]'); await p.waitForTimeout(400);
  const y = await p.evaluate(() => window.scrollY);
  // fiche de position et onglets
  await p.click('.tabs [data-tab="accueil"]'); await p.waitForTimeout(400); await p.click('[data-pos="BTC-EUR"]'); await p.waitForSelector('#pos-chart');
  for (const t of ['details', 'analyse', 'historique', 'graphique']) { await p.click(`[data-ptab="${t}"]`); await p.waitForTimeout(250); }
  await p.click('#pos-back'); await p.waitForTimeout(400);
  // commande : prise en compte immédiate, jamais « fait » avant le moteur ; double pression ignorée
  await p.click('.tabs [data-tab="reglages"]'); await p.waitForSelector('#btn-pause');
  await p.click('#btn-pause'); await p.click('#btn-pause', { force: true }).catch(() => {});
  await p.waitForTimeout(450); const pendant = await p.innerText('#sheet');
  await p.waitForTimeout(1800); const apres = await p.innerText('#sheet');
  const nPause = posts.filter((x) => x.endsWith('/pause')).length;
  // STOP prioritaire même pendant une autre commande
  await p.keyboard.press('Escape').catch(() => {});
  await p.evaluate(() => { const s = document.querySelector('#sheet'); if (s) s.hidden = true; });
  await p.click('#btn-pause'); await p.waitForTimeout(50);
  await p.evaluate(() => document.querySelector('#fab-stop').click()); await p.waitForSelector('#stop-confirm'); await p.click('#stop-confirm');
  await p.waitForTimeout(600);
  console.log(JSON.stringify({ onglets: ok, scrollY_restaure: y, pendant: pendant.slice(0, 90), apres: apres.slice(0, 30), envois_pause_double_pression: nPause,
    stop_envoye: posts.includes('/api/control/emergency_stop'), erreurs: errs }, null, 1));
  await b.close(); srv.close();
})();
