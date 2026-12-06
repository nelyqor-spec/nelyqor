// PATCH 17 (P0) — scénarios RÉELS d'utilisation de la PWA (iPhone 13 émulé) contre la VRAIE API (banc_vps.py :
// moteur en temps réel, base d'affichage partagée, magasin des graphiques). Aucune donnée réelle, aucun ordre.
// Mesures : affichage initial, navigation entre onglets, graphique en mémoire / jamais téléchargé (demande
// prioritaire servie pendant que la page attend), route lente, coupure réseau, redémarrage de l'API.
// Usage : node scripts/scenarios_pwa_vps.cjs <port> <mot de passe> <commande qui « télécharge » le marché en attente>
//         [commande qui redémarre l'API]
const { chromium, devices } = require("playwright");
const { execSync } = require("child_process");
const [port, mdp, cmdTelecharger, cmdRedemarrer] = process.argv.slice(2);
const base = `http://127.0.0.1:${port}`;
const res = { onglets_ms: {}, erreurs_js: [], chargement_infini: [] };

(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ ...devices["iPhone 13"] });
  const p = await ctx.newPage();
  p.on("pageerror", (e) => res.erreurs_js.push(String(e).slice(0, 200)));
  p.on("dialog", (d) => d.dismiss());
  // page prête = plus de squelette ni d'animation de chargement dans #view, et du contenu
  const prete = async (max = 20000) => {
    const t = Date.now();
    await p.waitForFunction(() => { const v = document.querySelector("#view");
      return v && v.textContent.trim().length > 20 && !v.querySelector(".squelette") && !v.querySelector('[aria-busy="true"]'); }, null, { timeout: max });
    return Date.now() - t;
  };
  await p.goto(`${base}/`);
  await p.waitForSelector("#pw");
  let t = Date.now();
  await p.fill("#pw", mdp); await p.click("#go");
  await p.waitForSelector("#capital-card", { timeout: 30000 });
  res.affichage_initial_ms = Date.now() - t;
  await p.waitForTimeout(2500);                         // préchargement d'arrière-plan
  for (const tour of [1, 2]) {
    for (const o of ["marches", "actus", "strategies", "ia", "reglages", "accueil"]) {
      t = Date.now();
      await p.click(`.tabs [data-tab="${o}"]`);
      try { await prete(); } catch (_) { res.chargement_infini.push(o); }
      (res.onglets_ms[o] ||= []).push(Date.now() - t);
      await p.waitForTimeout(300);
    }
  }
  // graphique déjà téléchargé (C0-EUR), puis changement d'unité, puis retour (mémoire)
  await p.click('.tabs [data-tab="marches"]'); await prete();
  for (let i = 0; i < 5 && !(await p.$('[data-graph="C0-EUR"]')); i++) { await p.fill("#mk-q", ""); await p.fill("#mk-q", "C0"); await p.waitForTimeout(600); }
  t = Date.now();
  await p.click('[data-graph="C0-EUR"]');
  await p.waitForSelector("#g-chart", { timeout: 20000 });
  res.graphique_premier_affichage_ms = Date.now() - t;
  t = Date.now(); await p.click('[data-gunite="4h"]'); await p.waitForFunction(() => document.querySelector('[data-gunite="4h"].on') && document.querySelector("#g-chart"));
  res.graphique_changement_unite_ms = Date.now() - t;
  t = Date.now(); await p.click('[data-gunite="1d"]'); await p.waitForFunction(() => document.querySelector('[data-gunite="1d"].on') && document.querySelector("#g-chart"));
  res.graphique_deja_en_memoire_ms = Date.now() - t;
  // graphique JAMAIS téléchargé (C5-EUR) : l'historique arrive 4 s après l'ouverture ; aucun clic sur « Réessayer »
  await p.click('[data-goto="marches"]'); await prete();
  for (let i = 0; i < 5 && !(await p.$('[data-graph="C5-EUR"]')); i++) { await p.fill("#mk-q", ""); await p.fill("#mk-q", "C5"); await p.waitForTimeout(600); }
  t = Date.now();
  await p.click('[data-graph="C5-EUR"]');
  await p.waitForSelector("#g-attente", { timeout: 20000 });
  setTimeout(() => execSync(cmdTelecharger), 4000);
  try { await p.waitForSelector("#g-chart", { timeout: 60000 }); res.graphique_non_telecharge_affiche_apres_ms = Date.now() - t; }
  catch (_) { res.graphique_non_telecharge_affiche_apres_ms = null; res.chargement_infini.push("graphique C5-EUR"); }
  // route lente : /api/portefeuilles ne répond plus (30 s) -> l'accueil doit s'afficher quand même
  await p.click('[data-goto="marches"]'); await prete();
  await p.route("**/api/portefeuilles**", async (r) => { await new Promise((ok) => setTimeout(ok, 30000)); r.continue().catch(() => {}); });
  await p.click('.tabs [data-tab="reglages"]'); await prete();
  t = Date.now(); await p.click('.tabs [data-tab="accueil"]');
  try { await p.waitForSelector("#capital-card", { timeout: 20000 }); res.accueil_avec_route_bloquee_ms = Date.now() - t; }
  catch (_) { res.accueil_avec_route_bloquee_ms = null; res.chargement_infini.push("accueil (route bloquée)"); }
  await p.unroute("**/api/portefeuilles**");
  // ouvre le graphique d'un marché JAMAIS consulté (aucune donnée en mémoire : une vraie requête est nécessaire)
  const ouvrirGraphique = async (mk) => {
    if (await p.$('[data-goto="marches"]')) await p.click('[data-goto="marches"]'); else await p.click('.tabs [data-tab="marches"]');
    await p.waitForSelector("#mk-q");
    for (let i = 0; i < 5 && !(await p.$(`[data-graph="${mk}"]`)); i++) { await p.fill("#mk-q", ""); await p.fill("#mk-q", mk.split("-")[0]); await p.waitForTimeout(600); }
    await p.click(`[data-graph="${mk}"]`);
  };
  // reprise = la page du graphique s'affiche (graphique, ou attente du téléchargement prioritaire) SANS aucun clic
  const repris = () => p.waitForFunction(() => document.querySelector("#g-chart") || document.querySelector("#g-attente"), null, { timeout: 90000 });
  // coupure réseau de 15 s : erreur explicite pendant la coupure, retour automatique ensuite (aucun clic)
  await ctx.setOffline(true);
  await ouvrirGraphique("C8-EUR");
  await p.waitForTimeout(4000);
  res.pendant_coupure = await p.evaluate(() => document.querySelector("#view").textContent.replace(/\s+/g, " ").slice(0, 200));
  await p.waitForTimeout(11000);
  await ctx.setOffline(false);
  t = Date.now();
  try { await repris(); res.reprise_apres_coupure_ms = Date.now() - t; }
  catch (_) { res.reprise_apres_coupure_ms = null; res.chargement_infini.push("reprise après coupure"); }
  // redémarrage de l'API (10 s d'indisponibilité) pendant l'ouverture d'un graphique jamais consulté
  if (cmdRedemarrer) {
    await p.click('[data-goto="marches"]'); await prete();
    execSync(cmdRedemarrer);
    await p.waitForTimeout(500);
    t = Date.now();
    await ouvrirGraphique("C9-EUR");
    await p.waitForTimeout(3000);
    res.pendant_redemarrage_api = await p.evaluate(() => document.querySelector("#view").textContent.replace(/\s+/g, " ").slice(0, 200));
    try { await repris(); res.reprise_apres_redemarrage_api_ms = Date.now() - t; }
    catch (_) { res.reprise_apres_redemarrage_api_ms = null; res.chargement_infini.push("reprise après redémarrage API"); }
  }
  for (const k of Object.keys(res.onglets_ms)) res.onglets_ms[k] = { premier: res.onglets_ms[k][0], ensuite: res.onglets_ms[k][1] };
  console.log(JSON.stringify(res, null, 1));
  await b.close();
})().catch((e) => { console.log(JSON.stringify({ ...res, echec: String(e).slice(0, 300) }, null, 1)); process.exit(1); });
