// PATCH 17 — audit de TOUS les boutons de la PWA (iPhone 13 émulé, API simulée avec les données de DÉMO, aucune
// donnée réelle, aucun ordre). Pour chaque onglet, chaque bouton visible est pressé sur une page fraîche ; un bouton
// (éléments d'une section repliée exclus : ils ne sont visibles qu'après dépliage) « sans effet » (ni page, ni feuille, ni requête, ni défilement, ni état modifiés) est signalé, ainsi que toute erreur JS.
// Usage : node scripts/audit_boutons_pwa.cjs <dossier contenant frontend/> <port>
const { chromium, devices } = require('playwright');
const path = require('path'), http = require('http'), fs = require('fs');
const [dir, port] = [process.argv[2], +process.argv[3]];
const srv = http.createServer((q, r) => { const f = path.join(dir, decodeURIComponent(q.url.split('?')[0]));
  fs.readFile(f, (e, d) => { if (e) { r.writeHead(404); return r.end(); } r.writeHead(200, { 'Content-Type': f.endsWith('.js') ? 'application/javascript' : f.endsWith('.css') ? 'text/css' : f.endsWith('.json') ? 'application/json' : f.endsWith('.svg') ? 'image/svg+xml' : 'text/html' }); r.end(d); }); }).listen(port);
(async () => {
  const { DEMO } = await import(path.join(dir, 'frontend', 'demo.js'));
  const b = await chromium.launch(); const ctx = await b.newContext({ ...devices['iPhone 13'] });
  await ctx.grantPermissions([]);
  const p = await ctx.newPage();
  const errs = []; p.on('pageerror', (e) => errs.push(String(e).slice(0, 200)));
  p.on('dialog', (d) => d.dismiss());
  let req = 0;
  await p.route('**/api/**', async (r) => { req++; const u = new URL(r.request().url()), m = r.request().method();
    const d = m === 'POST' ? { command_id: 'x', status: 'pending', ok: true } : u.pathname.startsWith('/api/commands/') ? { status: 'done', result: { ok: true } } : await DEMO(u.pathname + u.search);
    r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(d ?? {}) }); });
  await p.goto(`http://localhost:${port}/frontend/index.html`);
  await p.waitForSelector('#capital-card', { timeout: 20000 });
  const onglets = ['accueil', 'marches', 'actus', 'strategies', 'ia', 'reglages'];
  const etat = () => p.evaluate(() => ({ v: document.querySelector('#view').innerHTML,
    sh: document.querySelector('#sheet').hidden ? '' : document.querySelector('#sheet').innerHTML.slice(0, 2000),
    on: [...document.querySelectorAll('.on,[aria-selected="true"],[aria-pressed="true"],details[open]')].map((e) => e.outerHTML.slice(0, 80)).join('|'),
    y: Math.round(window.scrollY), fs: !!document.querySelector('.fs'), url: location.href, theme: document.documentElement.dataset.theme || '' }));
  const res = { boutons_testes: 0, sans_effet: [], erreurs_js: errs, par_onglet: {} };
  const ignores = /Se déconnecter|btn-logout/;
  for (const t of onglets) {
    const aller = async () => { await p.evaluate(() => { const s = document.querySelector('#sheet'); if (!s.hidden) { const c = s.querySelector('[data-close],.close,#sheet-close'); if (c) c.click(); else s.hidden = true; } });
      await p.click(`.tabs [data-tab="${t}"]`); await p.waitForTimeout(700); await p.evaluate(() => window.scrollTo(0, 0)); };
    await aller();
    const n = await p.evaluate(() => [...document.querySelectorAll('#view button, #view [role="button"], #view summary')].filter((x) => x.offsetParent !== null && !x.disabled && !x.parentElement.closest('details:not([open])')).length);
    res.par_onglet[t] = n;
    for (let i = 0; i < n; i++) {
      await aller();
      const info = await p.evaluate((i) => { document.querySelectorAll('[data-audit-cible]').forEach((y) => y.removeAttribute('data-audit-cible')); const x = [...document.querySelectorAll('#view button, #view [role="button"], #view summary')].filter((y) => y.offsetParent !== null && !y.disabled && !y.parentElement.closest('details:not([open])'))[i];
        if (!x) return null; x.scrollIntoView({ block: 'center' }); x.dataset.auditCible = '1';
        return { txt: (x.textContent || x.getAttribute('aria-label') || x.id || '').trim().replace(/\s+/g, ' ').slice(0, 60), id: x.id, html: x.outerHTML.slice(0, 120) }; }, i);
      if (!info || ignores.test(info.txt + info.id)) continue;
      const avant = await etat(); const r0 = req;
      try { await p.click('[data-audit-cible="1"]', { timeout: 2000 }); } catch (e) { res.sans_effet.push({ onglet: t, bouton: info.txt, raison: 'non cliquable' }); continue; }
      await p.waitForTimeout(500);
      const apres = await etat();
      res.boutons_testes++;
      const change = apres.v !== avant.v || apres.sh !== avant.sh || apres.on !== avant.on || apres.y !== avant.y || apres.fs !== avant.fs || apres.url !== avant.url || apres.theme !== avant.theme || req !== r0;
      if (!change) res.sans_effet.push({ onglet: t, bouton: info.txt, id: info.id, html: info.html });
    }
  }
  console.log(JSON.stringify(res, null, 1));
  await b.close(); srv.close();
})();
