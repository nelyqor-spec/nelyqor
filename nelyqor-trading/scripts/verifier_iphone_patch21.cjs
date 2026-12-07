// PATCH 21 — contrôle de l'onglet « Baleines » sur iPhone (émulation Chromium) : barre d'onglets à 7 entrées + STOP sans
// débordement ni libellé coupé illisible, page Baleines (texte vertical, débordement, barre d'état, navigation), zoom 130 %.
// Une publication de surveillance d'AFFICHAGE est injectée dans le navigateur de test seulement (interception de
// /api/baleines) : aucune donnée de production n'est lue ni modifiée.
// Usage : node scripts/verifier_iphone_patch21.cjs <port> <mot de passe> [captures]
const { chromium, devices } = require("playwright");
const [port, mdp, captures] = process.argv.slice(2);
const base = `http://127.0.0.1:${port}`;
const res = { cas: [], erreurs_js: [], defauts: [] };
const NOW = Date.now();
const f = (a, v, n) => ({ etat: a > 2 * v ? "accumulation" : v > 2 * a ? "distribution" : "neutre", ordres: n, achat_eur: a, vente_eur: v, solde_eur: a - v, part_volume: 0.12, seuil_eur: 25000, seuil_calibre: true });
const PUB = { ts: NOW - 4000, mode: "observation", publie: true, transactions_recues: 1843221, ordres_regroupes: 902114, marches_suivis: 175,
  maintenant_ms: NOW, parametres: { quantile: 0.995, plancher_eur: 10000, etat_part: 0.6, etat_min_ordres: 3 },
  marches: ["BTC-EUR", "ETH-EUR", "SOL-EUR", "BCH-EUR", "XRP-EUR"].map((m, i) => ({ marche: m, seuil_eur: 25000 + i * 1000, seuil_calibre: i !== 4,
    ordres_observes: 40000, plus_gros_ordre_eur: 412345.67, milieu: 100,
    fenetres: { "15min": f(120000, 30000, 4), "1h": i === 3 ? f(20000, 480000, 9) : f(350000 * (i + 1), 90000, 7), "24h": f(4123456.78, 3987654.32, 112) },
    murs: [{ cote: "achat", prix: 99.123456, eur: 251234.5, distance: -0.0088, duree_s: 340 }, { cote: "vente", prix: 101.2, eur: 180000, distance: 0.012, duree_s: 35 }] })),
  evenements: Array.from({ length: 30 }, (_, i) => ({ ts: NOW - i * 60000, marche: "BCH-EUR", type: ["ordre_baleine", "mur_apparu", "mur_retire", "mur_consomme"][i % 4], cote: i % 2 ? "vente" : "achat", eur: 123456.78, prix: 431.25, transactions: 14, duree_s: 95 })),
  decisions: [{ ts: NOW - 3600000, marche: "BCH-EUR", mode_decision: "simulation", refuse: false, solde_1h_eur: -460000, ordres_1h: 9 }],
  limites: ["Données publiques de Bitvavo seulement : aucune identité, aucun portefeuille, aucune donnée d'autres plateformes ni de la blockchain."] };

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
    await p.route("**/api/baleines", (r) => r.fulfill({ json: PUB }));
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
    // barre d'onglets : 7 onglets + STOP, chacun visible, dans l'écran, libellé non vide et hauteur tactile suffisante
    const barre = await p.evaluate(() => [...document.querySelectorAll("#tabs button")].map((x) => { const r = x.getBoundingClientRect(); return { t: x.textContent.trim(), l: Math.round(r.left), r: Math.round(r.right), h: Math.round(r.height), w: Math.round(r.width), coupe: x.scrollWidth > x.clientWidth + 1 }; }));
    const largeur = await p.evaluate(() => innerWidth);
    const mauvais = barre.filter((x) => x.l < 0 || x.r > largeur + 1 || x.h < 44 || !x.t);
    res.cas.push({ appareil: nom, zoom, page: "barre_onglets", n: barre.length, barre });
    if (barre.length !== 8 || mauvais.length) res.defauts.push({ appareil: nom, zoom, page: "barre_onglets", d: mauvais.length ? mauvais : barre });
    await p.click('.tabs [data-tab="baleines"]'); await p.waitForSelector("#baleines-mode", { timeout: 15000 });
    const actif = await p.$eval('.tabs [data-tab="baleines"]', (x) => x.classList.contains("on"));
    if (!actif) res.defauts.push({ appareil: nom, zoom, page: "baleines", d: ["onglet non marqué actif"] });
    for (const dy of [0, 600, 1400, 99999]) {
      await p.evaluate((d) => window.scrollTo(0, d), dy);
      await p.waitForTimeout(200);
      const v = await p.evaluate(verifications, [sat * zoom, sab * zoom]);
      const d = [...v.vertical, ...v.deborde, ...v.sous_barre_etat, ...v.sous_navigation];
      res.cas.push({ appareil: nom, zoom, page: "baleines", defiler: dy, defauts: d.length, ...v });
      if (d.length) res.defauts.push({ appareil: nom, zoom, page: "baleines", defiler: dy, d });
      if (captures && zoom === 1 && dy < 1000) await p.screenshot({ path: `${captures}/${nom.replace(/ /g, "_")}_baleines_${dy}.png` });
    }
    await ctx.close();
  }
  await b.close();
  console.log(JSON.stringify({ defauts: res.defauts, erreurs_js: res.erreurs_js, pages_controlees: res.cas.length }, null, 1));
  require("fs").writeFileSync(process.env.SORTIE || "iphone_patch21.json", JSON.stringify(res, null, 1));
  process.exit(res.defauts.length || res.erreurs_js.length ? 1 : 0);
})();
