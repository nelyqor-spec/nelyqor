// PATCH 19 — contrôle de l'interface iPhone : pages de détail, zones de sécurité iOS ÉMULÉES (encoche 47 px, barre
// d'accueil 34 px : variables --sat/--sab de app.css), texte agrandi (zoom 130 %), 11 périodes, texte vertical,
// débordement horizontal, chevauchement de la barre d'état et de la navigation. Une position BCH-EUR d'AFFICHAGE est
// injectée dans le navigateur de test seulement (interception des réponses) : aucune donnée de production n'est lue
// ni modifiée. Usage : node scripts/verifier_iphone_patch19.cjs <port> <mot de passe> <marché du banc> [captures]
const { chromium, devices } = require("playwright");
const [port, mdp, marche, captures] = process.argv.slice(2);
const base = `http://127.0.0.1:${port}`;
const res = { cas: [], erreurs_js: [], defauts: [] };
const NOW = Date.now();
const BCH = "BCH-EUR";
const od = { esperance_nette: 0.0047, t_statistique: 0.29, seuil_t: 3.95, n_signaux_independants: 31, regime: "neutre",
  cout_aller_retour: 0.0071, objectifs: { prix_favorable: 431.2, favorable: 0.0063, n: 31 }, stop: 400.0,
  perte_estimee_au_stop: 0.0712, budget_perte_eur: 5.5, contrainte_liante: "minimum_protegeable", profil: "equilibre" };

function injecter(page) {
  page.route("**/api/portfolio", async (r) => {
    const rep = await r.fetch(); const j = await rep.json();
    j.positions = { ...(j.positions || {}), [BCH]: { stop: "400.0", strategy: "breakout", entry_ts: NOW - 5 * 36e5 } };
    j.protections = { ...(j.protections || {}), [BCH]: { protege: true, etat: "CONFIRMED", declencheur: "400.0", quantite_couverte: "0.0127", raison: "stop confirmé", stop_souhaite: "400.0" } };
    j.positions_detail = { ...(j.positions_detail || {}), [BCH]: { quantite: "0.0127", cout_moyen_eur: "430.0", cout_eur: "5.4737" } };
    r.fulfill({ response: rep, json: j });
  });
  page.route(`**/api/positions/${BCH}`, (r) => r.fulfill({ json: { marche: BCH, mode: "simulation", graphique: { prix: 428.5 },
    ouverture: { ts: NOW - 5 * 36e5, strategie: "breakout", montant_eur: "5.46", type_ordre: "market", raisons: ["montant 3.20 porté au minimum protégeable 5.46 : plafonds durs, perte de stress et budget de risque respectés"], risque: 38, confiance: 55, details: od, version_regles: "patch19-1", instantane_ms: NOW - 5 * 36e5 },
    meta: { stop: "400.0" }, stops: [{ ts: NOW - 5 * 36e5, statut: "new", type: "stopLoss", declencheur: "400.0" }],
    executions: [{ id: "f1", ts: NOW - 5 * 36e5, side: "buy", amount: "0.0127", price: "430.0", fee_eur: "0.0137", nature: null }],
    cloturees: [], frais_taux: 0.0025 } }));
}

const verifications = ([sat, sab]) => {
  const out = { vertical: [], deborde: [], sous_barre_etat: [], sous_navigation: [] };
  const vis = (e) => { const s = getComputedStyle(e); return s.visibility !== "hidden" && s.display !== "none" && e.getClientRects().length; };
  for (const e of document.querySelectorAll("#view *")) {
    if (!vis(e)) continue;
    const r = e.getBoundingClientRect();
    const txt = [...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent.trim()).join("");
    const lh = parseFloat(getComputedStyle(e).lineHeight) || 18;
    if (txt.length >= 4 && r.width > 0 && r.width < 40 && r.height > 3.2 * lh) out.vertical.push(`${e.tagName}.${e.className} « ${txt.slice(0, 30)} » ${Math.round(r.width)}×${Math.round(r.height)}`);
    if (r.width && (r.right > innerWidth + 1 || r.left < -1)) {
      let clip = false;
      for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) { const o = getComputedStyle(a).overflowX; if (o !== "visible") { clip = true; break; } }
      if (!clip) out.deborde.push(`${e.tagName}.${String(e.className).slice(0, 30)} ${Math.round(r.right)}`);
    }
  }
  // barre d'état : ce qui est AFFICHÉ sous l'heure doit appartenir au bandeau opaque (#top), jamais au contenu
  for (const x of [20, innerWidth / 2, innerWidth - 20]) for (const y of [2, sat / 2, sat - 2]) {
    const el = document.elementFromPoint(x, y);
    if (el && !el.closest("#top") && el !== document.body && el !== document.documentElement) out.sous_barre_etat.push(`${el.tagName}.${el.className}@${Math.round(x)},${Math.round(y)}`);
  }
  const nav = document.querySelector("#tabs");
  if (nav && !nav.hidden) { const r = nav.getBoundingClientRect(); for (const b of nav.querySelectorAll("button,a")) { const q = b.getBoundingClientRect(); if (q.bottom > innerHeight - sab + 1) out.sous_navigation.push(`${b.textContent.trim()} ${Math.round(q.bottom)}>${innerHeight - sab}`); } out.nav = [Math.round(r.top), Math.round(r.bottom)]; }
  out.scrollWidth = document.documentElement.scrollWidth; out.innerWidth = innerWidth;
  return out;
};

(async () => {
  const b = await chromium.launch();
  for (const nom of ["iPhone SE", "iPhone 13", "iPhone 15 Pro Max"]) for (const zoom of [1, 1.3]) {
    const ctx = await b.newContext({ ...devices[nom] });
    const p = await ctx.newPage();
    p.on("pageerror", (e) => res.erreurs_js.push(`${nom}: ${String(e).slice(0, 200)}`));
    p.on("dialog", (d) => d.dismiss());
    injecter(p);
    const sat = nom === "iPhone SE" ? 20 : 47, sab = nom === "iPhone SE" ? 0 : 34;
    await p.addInitScript(([sat, sab, zoom]) => {
      document.addEventListener("DOMContentLoaded", () => {
        const s = document.createElement("style");
        s.textContent = `:root{--sat:${sat}px!important;--sab:${sab}px!important} body{zoom:${zoom}}`;
        document.head.appendChild(s);
      });
    }, [sat, sab, zoom]);
    await p.goto(`${base}/`); await p.waitForSelector("#pw"); await p.fill("#pw", mdp); await p.click("#go");
    await p.waitForSelector("#capital-card", { timeout: 30000 });
    const etape = async (cle) => {
      await p.waitForTimeout(700);
      for (const dy of [0, 400]) {
        await p.evaluate((d) => window.scrollTo(0, d), dy);
        await p.waitForTimeout(150);
        const v = await p.evaluate(verifications, [sat * zoom, sab * zoom]);
        const d = [...v.vertical, ...v.deborde, ...v.sous_barre_etat, ...v.sous_navigation];
        res.cas.push({ appareil: nom, zoom, page: cle, defiler: dy, defauts: d.length, ...v });
        if (d.length) res.defauts.push({ appareil: nom, zoom, page: cle, defiler: dy, d });
      }
      if (captures && zoom === 1) await p.screenshot({ path: `${captures}/${nom.replace(/ /g, "_")}_${cle}.png` });
    };
    await etape("accueil");
    // fiche position BCH : 4 onglets
    await p.click(`[data-pos="${BCH}"]`); await p.waitForSelector("#pos-back");
    for (const t of ["graphique", "details", "analyse", "historique"]) { await p.click(`[data-ptab="${t}"]`); await p.waitForTimeout(300); await etape(`position_${t}`); }
    await p.click("#pos-back"); await p.waitForTimeout(500);
    // page graphique d'un marché : 11 périodes accessibles
    await p.click('.tabs [data-tab="marches"]'); await p.waitForSelector("#mk-q");
    const q = marche.split("-")[0];
    for (let i = 0; i < 6 && !(await p.$(`[data-graph="${marche}"]`)); i++) { await p.fill("#mk-q", ""); await p.fill("#mk-q", q); await p.waitForTimeout(500); }
    await p.click(`[data-graph="${marche}"]`); await p.waitForSelector("[data-gper]", { timeout: 30000 });
    const per = await p.$$eval("[data-gper]", (bs) => bs.map((x) => x.dataset.gper));
    const ok = [];
    for (const k of per) {
      const bt = await p.$(`[data-gper="${k}"]`); await bt.scrollIntoViewIfNeeded();
      const bb = await bt.boundingBox();
      await bt.click(); await p.waitForTimeout(250);
      ok.push({ k, h: bb && Math.round(bb.height / zoom), actif: await p.$eval(`[data-gper="${k}"]`, (x) => x.classList.contains("on") || x.getAttribute("aria-pressed") === "true" || x.getAttribute("aria-selected") === "true") });
    }
    res.cas.push({ appareil: nom, zoom, page: "periodes", n: per.length, periodes: ok });
    if (per.length !== 11 || ok.some((x) => !x.actif)) res.defauts.push({ appareil: nom, zoom, page: "periodes", d: ok });
    await etape("graphique_marche");
    for (const t of ["portefeuilles", "ia", "reglages"]) {
      const lien = await p.$(`.tabs [data-tab="${t}"]`);
      if (lien) { await lien.click(); await p.waitForTimeout(600); await etape(t); }
    }
    await ctx.close();
  }
  await b.close();
  console.log(JSON.stringify({ defauts: res.defauts, erreurs_js: res.erreurs_js, pages_controlees: res.cas.length }, null, 1));
  require("fs").writeFileSync(process.env.SORTIE || "iphone_patch19.json", JSON.stringify(res, null, 1));
  process.exit(res.defauts.length || res.erreurs_js.length ? 1 : 0);
})();
