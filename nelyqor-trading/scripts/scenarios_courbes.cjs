// PATCH 18 — scénarios RÉELS de la page graphique (courbes) sur iPhone émulés, contre la VRAIE API du banc
// (scripts/banc_vps.py + scripts/banc_flux_direct.py). Mesures : largeur de la page (aucun débordement), taille du
// canvas STABLE après mises à jour en direct, 11 périodes (délai d'affichage), changements rapides de période,
// évolution en direct (prix et courbe), lecture au doigt, coupure réseau et reconnexion, autres onglets à 320/390 px.
// Usage : node scripts/scenarios_courbes.cjs <port> <mot de passe> <marché> [dossier des captures]
const { chromium, devices } = require("playwright");
const [port, mdp, marche, captures] = process.argv.slice(2);
const base = `http://127.0.0.1:${port}`;
const PERIODES = ["1m", "5m", "15m", "1h", "4h", "24h", "7j", "30j", "90j", "1a", "tout"];
const res = { appareils: {}, erreurs_js: [] };

async function connexion(p) {
  await p.goto(`${base}/`); await p.waitForSelector("#pw");
  await p.fill("#pw", mdp); await p.click("#go"); await p.waitForSelector("#capital-card", { timeout: 30000 });
}
async function ouvrir(p, mk) {
  await p.click('.tabs [data-tab="marches"]'); await p.waitForSelector("#mk-q");
  const q = mk.split("-")[0];
  for (let i = 0; i < 6 && !(await p.$(`[data-graph="${mk}"]`)); i++) { await p.fill("#mk-q", ""); await p.fill("#mk-q", q); await p.waitForTimeout(500); }
  await p.click(`[data-graph="${mk}"]`);
  await p.waitForSelector("#g-chart", { timeout: 30000 });
}
const largeur = (p) => p.evaluate(() => {
  const c = document.querySelector("#g-chart");
  const deborde = [...document.querySelectorAll("#view *")].filter((e) => { const r = e.getBoundingClientRect(); return r.width && (r.right > innerWidth + 1 || r.left < -1); })
    .filter((e) => { for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) { const o = getComputedStyle(a).overflowX; if (o === "auto" || o === "scroll" || o === "hidden") return false; } return true; }).slice(0, 5)
    .map((e) => `${e.tagName}#${e.id}.${String(e.className).slice(0, 30)} ${Math.round(e.getBoundingClientRect().right)}`);
  return { innerWidth, scrollWidth: document.documentElement.scrollWidth, canvas_css: c ? [Math.round(c.getBoundingClientRect().width), Math.round(c.getBoundingClientRect().height)] : null,
    canvas_px: c ? [c.width, c.height] : null, deborde };
});

(async () => {
  const b = await chromium.launch();
  for (const nom of ["iPhone 13", "iPhone SE", "iPhone 15 Pro Max"]) {
    const ctx = await b.newContext({ ...devices[nom] });
    const p = await ctx.newPage();
    p.on("pageerror", (e) => res.erreurs_js.push(`${nom}: ${String(e).slice(0, 200)}`));
    p.on("dialog", (d) => d.dismiss());
    const r = (res.appareils[nom] = {});
    await connexion(p);
    let t = Date.now();
    await ouvrir(p, marche);
    r.ouverture_ms = Date.now() - t;
    r.largeur_ouverture = await largeur(p);
    // mises à jour en direct pendant 8 s : le canvas ne doit PAS grandir ; le prix doit changer
    const prix0 = await p.textContent("#g-prix");
    await p.waitForTimeout(8000);
    r.largeur_apres_8s_direct = await largeur(p);
    r.prix_change_en_direct = (await p.textContent("#g-prix")) !== prix0;
    r.etat_direct = await p.textContent("#direct-etat");
    r.derniere_donnee = await p.textContent("#g-maj");
    // les 11 périodes : délai jusqu'à la courbe de la période choisie
    r.periodes_ms = {};
    for (const per of PERIODES) {
      // délai MESURÉ DANS LA PAGE : du toucher jusqu'à la nouvelle courbe dessinée (image suivante)
      r.periodes_ms[per] = await p.evaluate((per) => new Promise((ok) => {
        const ancien = document.querySelector("#g-chart"), t0 = performance.now();
        document.querySelector(`[data-gper="${per}"]`).click();
        const tour = () => { const c = document.querySelector("#g-chart");
          if (c && c !== ancien && c.width > 0) requestAnimationFrame(() => ok(Math.round(performance.now() - t0))); else requestAnimationFrame(tour); };
        tour(); setTimeout(() => ok(null), 20000);
      }), per);
      if (captures && nom === "iPhone 13" && ["1m", "24h", "1a"].includes(per)) { await p.waitForTimeout(400); await p.screenshot({ path: `${captures}/courbe_${per}.png` }); }
    }
    // changements RAPIDES (10 clics en 1 s) : la dernière période choisie est affichée, aucune erreur
    for (const per of ["1m", "1a", "5m", "7j", "1h", "tout", "15m", "30j", "4h", "24h"]) { await p.click(`[data-gper="${per}"]`); await p.waitForTimeout(100); }
    await p.waitForTimeout(1500);
    r.changements_rapides = await p.evaluate(() => ({ choisie: (document.querySelector("[data-gper].on") || {}).dataset?.gper, courbe: !!document.querySelector("#g-chart"), titre: document.querySelector("#g-prix")?.textContent }));
    // lecture au doigt (glisser horizontal)
    const box = await p.locator("#g-chart").boundingBox();
    await p.mouse.move(box.x + box.width * 0.3, box.y + box.height / 2); await p.mouse.down();
    await p.mouse.move(box.x + box.width * 0.6, box.y + box.height / 2, { steps: 5 });
    r.lecture_doigt = await p.textContent("#g-tip"); await p.mouse.up();
    // coupure réseau 6 s puis retour : reconnexion automatique, nouvelles données sans recharger
    await p.click('[data-gper="1m"]'); await p.waitForTimeout(1500);
    await ctx.setOffline(true); await p.evaluate(() => window.dispatchEvent(new Event("offline")));
    await p.waitForTimeout(6000);
    r.pendant_coupure = await p.textContent("#direct-etat");
    await ctx.setOffline(false); t = Date.now(); await p.evaluate(() => window.dispatchEvent(new Event("online")));
    try { await p.waitForFunction(() => /En direct/.test(document.querySelector("#direct-etat")?.textContent || ""), null, { timeout: 40000 }); r.reconnexion_ms = Date.now() - t; }
    catch (_) { r.reconnexion_ms = null; }
    const px1 = await p.textContent("#g-prix"); await p.waitForTimeout(3000);
    r.prix_change_apres_reconnexion = (await p.textContent("#g-prix")) !== px1;
    r.largeur_fin = await largeur(p);
    // autres onglets : aucune page plus large que l'écran
    r.onglets = {};
    for (const o of ["accueil", "marches", "actus", "strategies", "ia", "reglages"]) {
      await p.click(`.tabs [data-tab="${o}"]`); await p.waitForTimeout(1200);
      const l = await largeur(p); r.onglets[o] = { scrollWidth: l.scrollWidth, innerWidth: l.innerWidth, deborde: l.deborde };
    }
    await ctx.close();
  }
  console.log(JSON.stringify(res, null, 1));
  await b.close();
})().catch((e) => { console.log(JSON.stringify({ ...res, echec: String(e).slice(0, 400) }, null, 1)); process.exit(1); });
